"""Юнит-тесты ChatService (этап 7 + план, п.1, п.3, п.5): полный RAG-пайплайн с историей диалога.

Пайплайн send_message: (создать чат) -> прочитать историю -> [сохранить
файлы, сконвертировать и проиндексировать] -> записать сообщение(я) ->
RetrievalService ищет чанки (скоуп — вложенные файлы, если есть) ->
шаблон промпта собирает системный промпт с историей диалога -> LLM ->
записать ответ.

План, п.5 (синхронный вариант): вложения обрабатываются до ответа — байты
сохраняются в хранилище файлов, документы индексируются в Qdrant, поиск
ограничен их doc_id, содержимое файлов в промпт целиком не попадает.

Фейки: retrieval отдаёт заданные чанки, LLM — записывает вызов,
чат-репозиторий — in-memory хранилище чатов и сообщений, embedding —
конвертация без docling + журнал индексации, файловое хранилище —
in-memory словарь.
"""

from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock

import pytest

from app.across_layers.entities.chat_entity import ChatEntity, MessageEntity, MessageRole
from app.across_layers.entities.chunk_entity import ChunkEntity
from app.across_layers.entities.converted_document import ConvertedDocument
from app.across_layers.entities.file_entity import FileEntity
from app.across_layers.entities.scored_chunk import ScoredChunk
from app.application_layer.contracts.client_contracts.docling_protocol import DoclingError
from app.application_layer.contracts.client_contracts.llm_protocol import LLMProtocol
from app.application_layer.prompts.rag_prompt import (
    NO_CONTEXT_PLACEHOLDER,
    NO_HISTORY_PLACEHOLDER,
    build_context,
    build_dialog_history,
    build_system_prompt,
)
from app.application_layer.services.chat_service import (
    ChatAttachment,
    ChatNotFoundError,
    ChatService,
)
from app.application_layer.services.retrieval_service import RetrievalError, RetrievalService
from tests.resources.mocks import LLM_RESPONSE, USER_MESSAGE

TEST_USER_ID = 1


def make_chunk(content: str, source: str = "doc.md", index: int = 0) -> ScoredChunk:
    return ScoredChunk(
        chunk=ChunkEntity(doc_id="doc", chunk_index=index, source=source, content=content),
        score=0.9,
    )


class FakeChatRepository:
    """In-memory реализация ChatRepositoryProtocol для юнит-тестов."""

    def __init__(self) -> None:
        self._chats: dict[int, ChatEntity] = {}
        self._messages: dict[int, list[MessageEntity]] = {}
        self._next_chat_id = 1
        self._next_message_id = 1

    async def list_chats(self, user_id: int) -> list[ChatEntity]:
        return [c for c in self._chats.values() if c.user_id == user_id]

    async def get_chat(self, chat_id: int, user_id: int) -> ChatEntity | None:
        chat = self._chats.get(chat_id)
        if chat is None or chat.user_id != user_id:
            return None
        return chat

    async def create_chat(self, user_id: int, title: str) -> ChatEntity:
        chat = ChatEntity(
            chat_id=self._next_chat_id,
            user_id=user_id,
            title=title,
            updated_at=datetime.now(UTC),
        )
        self._chats[chat.chat_id] = chat
        self._next_chat_id += 1
        return chat

    async def add_message(
        self, chat_id: int, role: MessageRole, content: dict[str, Any]
    ) -> MessageEntity:
        message = MessageEntity(
            message_id=self._next_message_id,
            chat_id=chat_id,
            role=role,
            content=content,
            created_at=datetime.now(UTC),
        )
        self._messages.setdefault(chat_id, []).append(message)
        self._next_message_id += 1
        return message

    async def list_messages(self, chat_id: int, limit: int | None = None) -> list[MessageEntity]:
        messages = self._messages.get(chat_id, [])
        return messages[-limit:] if limit is not None else messages


class FakeEmbeddingService:
    """Фейк EmbeddingService: конвертация без сети + журнал индексации."""

    def __init__(self) -> None:
        self.converted: list[tuple[str, bytes]] = []
        self.indexed: list[dict[str, Any]] = []
        self.fail_convert: Exception | None = None

    async def convert_document(self, filename: str, content: bytes) -> ConvertedDocument:
        self.converted.append((filename, content))
        if self.fail_convert is not None:
            raise self.fail_convert
        # Разное содержимое на файл: проверяем, что в промпт идут чанки, а не это
        return ConvertedDocument(
            filename=filename, format="markdown", markdown=f"Сырые данные файла {filename}."
        )

    async def ingest_markdown(
        self,
        markdown: str,
        filename: str,
        doc_id: str | None = None,
        allowed_roles: frozenset[str] = frozenset(),
    ) -> tuple[str, int]:
        self.indexed.append(
            {
                "markdown": markdown,
                "filename": filename,
                "doc_id": doc_id,
                "allowed_roles": allowed_roles,
            }
        )
        return doc_id or filename, 1


class FakeFileRepository:
    """In-memory реализация FileRepositoryProtocol."""

    def __init__(self) -> None:
        self.saved: list[FileEntity] = []
        self._files: dict[str, FileEntity] = {}

    async def save_file(self, file: FileEntity) -> FileEntity:
        self.saved.append(file)
        self._files[file.doc_id] = file
        return file

    async def get_file(self, doc_id: str) -> FileEntity | None:
        return self._files.get(doc_id)


def make_service(
    chunks: list[ScoredChunk],
    repository: FakeChatRepository | None = None,
) -> tuple[ChatService, Mock, Mock, FakeChatRepository, FakeEmbeddingService, FakeFileRepository]:
    mock_retrieval = Mock(spec=RetrievalService)
    mock_retrieval.search.return_value = chunks
    mock_llm = Mock(spec=LLMProtocol)
    mock_llm.generate_response.return_value = LLM_RESPONSE
    repository = repository or FakeChatRepository()
    embedding = FakeEmbeddingService()
    files = FakeFileRepository()
    service = ChatService(
        llm=mock_llm,
        retrieval=mock_retrieval,
        chat_repository=repository,
        embedding=embedding,
        file_repository=files,
    )
    return service, mock_llm, mock_retrieval, repository, embedding, files


class TestChatService:
    async def test_send_message_searches_context_and_passes_system_prompt(self):
        chunks = [make_chunk("Qdrant хранит эмбеддинги чанков.", index=0)]
        service, mock_llm, mock_retrieval, _, _, _ = make_service(chunks)

        result, chat = await service.send_message(
            TEST_USER_ID, USER_MESSAGE, roles=frozenset({"vip_user"})
        )

        assert result == LLM_RESPONSE
        mock_retrieval.search.assert_called_once_with(
            USER_MESSAGE, roles=frozenset({"vip_user"}), doc_ids=None
        )
        kwargs = mock_llm.generate_response.call_args.kwargs
        assert kwargs["system"] is not None
        assert "Qdrant хранит эмбеддинги чанков." in kwargs["system"]
        assert "doc.md" in kwargs["system"]
        # сообщение пользователя передаётся позиционно
        assert mock_llm.generate_response.call_args.args == (USER_MESSAGE,)

    async def test_send_message_creates_new_chat_without_chat_id(self):
        service, _, _, repository, _, _ = make_service([])

        _, chat = await service.send_message(TEST_USER_ID, USER_MESSAGE)

        assert chat.chat_id == 1
        assert chat.user_id == TEST_USER_ID
        assert chat.title == USER_MESSAGE

    async def test_send_message_uses_existing_chat_and_saves_dialog(self):
        service, _, _, repository, _, _ = make_service([])
        existing = await repository.create_chat(TEST_USER_ID, "Старый чат")

        _, chat = await service.send_message(TEST_USER_ID, USER_MESSAGE, chat_id=existing.chat_id)

        assert chat.chat_id == existing.chat_id
        messages = await repository.list_messages(existing.chat_id)
        assert [m.role for m in messages] == ["user", "assistant"]
        assert messages[0].content == {"type": "text", "text": USER_MESSAGE}
        assert messages[1].content == {"type": "text", "text": LLM_RESPONSE}

    async def test_send_message_rejects_foreign_chat(self):
        service, mock_llm, _, repository, _, _ = make_service([])
        foreign = await repository.create_chat(user_id=999, title="Чужой чат")

        with pytest.raises(ChatNotFoundError):
            await service.send_message(TEST_USER_ID, USER_MESSAGE, chat_id=foreign.chat_id)
        mock_llm.generate_response.assert_not_called()

    async def test_history_of_dialog_passed_to_system_prompt(self):
        service, mock_llm, _, repository, _, _ = make_service([])
        _, chat = await service.send_message(TEST_USER_ID, "Первый вопрос")
        mock_llm.reset_mock()

        await service.send_message(TEST_USER_ID, USER_MESSAGE, chat_id=chat.chat_id)

        system = mock_llm.generate_response.call_args.kwargs["system"]
        assert "Пользователь: Первый вопрос" in system
        assert f"Ассистент: {LLM_RESPONSE}" in system
        assert f"Пользователь: {USER_MESSAGE}" in system
        # История для LLM — без текущего сообщения: оно уходит отдельным аргументом
        assert system.count(f"Пользователь: {USER_MESSAGE}") == 1

    async def test_empty_search_builds_no_context_prompt(self):
        service, mock_llm, _, _, _, _ = make_service([])

        await service.send_message(TEST_USER_ID, USER_MESSAGE)

        system = mock_llm.generate_response.call_args.kwargs["system"]
        assert NO_CONTEXT_PLACEHOLDER in system
        assert NO_HISTORY_PLACEHOLDER in system

    async def test_retrieval_error_propagates_without_llm_call(self):
        service, mock_llm, mock_retrieval, _, _, _ = make_service([])
        mock_retrieval.search.side_effect = RetrievalError("Qdrant недоступен")

        with pytest.raises(RetrievalError):
            await service.send_message(TEST_USER_ID, USER_MESSAGE)
        mock_llm.generate_response.assert_not_called()

    async def test_denied_document_reaches_llm_only_as_denial_notice(self):
        """RBAC (план, п.3): закрытый документ доходит до LLM только как
        название + строка отказа (маскирование делает RetrievalService)."""
        from app.application_layer.services.retrieval_service import ACCESS_DENIED_CONTENT

        chunks = [
            ScoredChunk(
                chunk=ChunkEntity(
                    doc_id="secret",
                    chunk_index=0,
                    source="secret.md",
                    content=ACCESS_DENIED_CONTENT,  # то, что вернул RetrievalService
                    allowed_roles=frozenset({"lawyer"}),
                ),
                score=0.9,
            )
        ]
        service, mock_llm, _, _, _, _ = make_service(chunks)

        await service.send_message(TEST_USER_ID, USER_MESSAGE, roles=frozenset({"vip_user"}))

        system = mock_llm.generate_response.call_args.kwargs["system"]
        assert ACCESS_DENIED_CONTENT in system
        assert "secret.md" in system

    async def test_get_messages_rejects_foreign_chat(self):
        service, _, _, repository, _, _ = make_service([])
        foreign = await repository.create_chat(user_id=999, title="Чужой чат")

        with pytest.raises(ChatNotFoundError):
            await service.get_messages(TEST_USER_ID, foreign.chat_id)


class TestChatAttachments:
    """План, п.5: файлы сохраняются и индексируются до ответа; поиск — только по ним."""

    def _attachment(self, filename: str = "notes.txt") -> ChatAttachment:
        return ChatAttachment(
            filename=filename,
            content=b"file-content-bytes",
            content_type="text/plain",
        )

    async def test_single_attachment_saved_indexed_and_scopes_search(self):
        service, mock_llm, mock_retrieval, repository, embedding, files = make_service([])

        await service.send_message(TEST_USER_ID, USER_MESSAGE, attachments=[self._attachment()])

        # Файл сохранён целиком: байты, имя, MIME — для скачивания
        assert len(files.saved) == 1
        saved = files.saved[0]
        assert saved.doc_id == "notes"
        assert saved.filename == "notes.txt"
        assert saved.content_type == "text/plain"
        assert saved.content == b"file-content-bytes"
        # Проиндексирован до ответа
        assert [c["doc_id"] for c in embedding.indexed] == ["notes"]
        assert embedding.indexed[0]["allowed_roles"] == frozenset()  # публичный файл
        # Поиск ограничен чанками вложения
        mock_retrieval.search.assert_called_once_with(USER_MESSAGE, roles=frozenset(), doc_ids=["notes"])
        # Содержимое файла в промпт целиком НЕ идёт — только чанки из retrieval
        system = mock_llm.generate_response.call_args.kwargs["system"]
        assert "Сырые данные файла notes.txt." not in system

    async def test_multiple_attachments_all_processed(self):
        service, _, mock_retrieval, repository, embedding, files = make_service([])
        attachments = [self._attachment("a.txt"), self._attachment("b.txt")]

        _, chat = await service.send_message(TEST_USER_ID, USER_MESSAGE, attachments=attachments)

        assert [f.doc_id for f in files.saved] == ["a", "b"]
        assert [c["doc_id"] for c in embedding.indexed] == ["a", "b"]
        assert len(embedding.converted) == 2  # каждый файл сконвертирован
        mock_retrieval.search.assert_called_once_with(
            USER_MESSAGE, roles=frozenset(), doc_ids=["a", "b"]
        )
        # В истории: file-сообщение на файл, затем текст
        messages = await repository.list_messages(chat.chat_id)
        assert [m.content for m in messages][:2] == [
            {"type": "file", "file_id": "a", "filename": "a.txt"},
            {"type": "file", "file_id": "b", "filename": "b.txt"},
        ]
        assert messages[2].content == {"type": "text", "text": USER_MESSAGE}

    async def test_bind_to_roles_attaches_jwt_roles_to_all_files(self):
        roles = frozenset({"vip_user", "admin"})
        service, _, _, _, embedding, _ = make_service([])

        await service.send_message(
            TEST_USER_ID,
            USER_MESSAGE,
            roles=roles,
            attachments=[self._attachment("a.txt"), self._attachment("b.txt")],
            bind_to_roles=True,
        )

        assert all(c["allowed_roles"] == roles for c in embedding.indexed)

    async def test_failed_conversion_aborts_without_saves_llm_and_indexing(self):
        service, mock_llm, mock_retrieval, repository, embedding, files = make_service([])
        embedding.fail_convert = DoclingError("не содержит извлекаемого текста")

        with pytest.raises(DoclingError):
            await service.send_message(TEST_USER_ID, USER_MESSAGE, attachments=[self._attachment()])

        mock_llm.generate_response.assert_not_called()
        mock_retrieval.search.assert_not_called()
        assert embedding.indexed == []
        assert files.saved == []
        # В чат не записано ни сообщение файла, ни текста: запрос целиком отклонён
        assert repository._messages == {}


class TestGetFile:
    async def test_get_file_returns_saved_bytes(self):
        service, _, _, _, _, files = make_service([])

        await service.send_message(TEST_USER_ID, USER_MESSAGE, attachments=[ChatAttachment(
            filename="report.pdf", content=b"%PDF-bytes", content_type="application/pdf"
        )])

        file = await service.get_file("report")

        assert file is not None
        assert file.filename == "report.pdf"
        assert file.content == b"%PDF-bytes"

    async def test_get_file_returns_none_for_unknown_id(self):
        service, _, _, _, _, _ = make_service([])

        assert await service.get_file("missing") is None


class TestDialogHistory:
    def _message(self, index: int, role: MessageRole, text: str) -> MessageEntity:
        return MessageEntity(
            message_id=index,
            chat_id=1,
            role=role,
            content={"type": "text", "text": text},
            created_at=datetime.now(UTC),
        )

    def test_no_messages_gives_placeholder(self):
        assert build_dialog_history([], recent_limit=2) == NO_HISTORY_PLACEHOLDER

    def test_recent_messages_passed_in_full(self):
        messages = [
            self._message(1, "user", "вопрос"),
            self._message(2, "assistant", "ответ"),
        ]
        history = build_dialog_history(messages, recent_limit=2)

        assert "Пользователь: вопрос" in history
        assert "Ассистент: ответ" in history

    def test_older_messages_compressed(self):
        long_text = "а" * 500
        messages = [
            self._message(i, "user", long_text if i < 2 else f"короткий {i}")
            for i in range(12)
        ]
        history = build_dialog_history(messages, recent_limit=10)

        # 2 старых длинных сообщения ушли в сжатый блок с обрезкой,
        # 10 последних переданы полностью
        assert "сжатая история: 2 более ранних сообщений" in history
        assert long_text not in history
        assert "короткий 11" in history

    def test_file_content_rendered_as_attachment(self):
        message = MessageEntity(
            message_id=1,
            chat_id=1,
            role="user",
            content={"type": "file", "file_id": "abc", "filename": "отчет.pdf"},
            created_at=datetime.now(UTC),
        )
        history = build_dialog_history([message], recent_limit=10)

        assert "[вложен файл: отчет.pdf]" in history


class TestRagPromptTemplate:
    def test_build_context_numbers_chunks_with_sources(self):
        chunks = [
            make_chunk("первый текст", source="a.md", index=0),
            make_chunk("второй текст", source="b.md", index=1),
        ]
        context = build_context(chunks)

        assert "[1] Источник: a.md" in context
        assert "[2] Источник: b.md" in context
        assert "первый текст" in context and "второй текст" in context

    def test_empty_chunks_give_placeholder(self):
        assert NO_CONTEXT_PLACEHOLDER in build_system_prompt([])
