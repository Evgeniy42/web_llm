import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.across_layers.entities.chat_entity import ChatEntity, MessageEntity
from app.across_layers.entities.file_entity import FileEntity
from app.application_layer.contracts.client_contracts.llm_protocol import LLMProtocol
from app.application_layer.contracts.service_contracts.chat_repository_protocol import (
    ChatRepositoryProtocol,
)
from app.application_layer.contracts.service_contracts.file_repository_protocol import (
    FileRepositoryProtocol,
)
from app.application_layer.prompts.rag_prompt import build_dialog_history, build_system_prompt
from app.application_layer.services.embedding_service import EmbeddingService
from app.application_layer.services.retrieval_service import RetrievalService

logger = logging.getLogger(__name__)

# Длина названия нового чата: префикс первого сообщения пользователя
CHAT_TITLE_MAX_CHARS = 50


class ChatNotFoundError(Exception):
    """Чат не найден или принадлежит другому пользователю."""


@dataclass(frozen=True, slots=True)
class ChatAttachment:
    """Файл, прикреплённый к сообщению чата (план, п.5).

    Сырые байты + исходное имя + MIME-тип. Файл полностью обрабатывается
    в рамках запроса: байты сохраняются в хранилище, документ конвертируется
    и индексируется в Qdrant, и только потом идёт поиск и ответ LLM.
    """

    filename: str
    content: bytes
    content_type: str = "application/octet-stream"


@dataclass(slots=True)
class ChatService:
    """Сценарий диалога: история чата -> поиск контекста -> сборка промпта -> ответ LLM.

    Этап 7: сообщение пользователя проходит полный RAG-пайплайн —
    RetrievalService ищет релевантные чанки в Qdrant, шаблон промпта
    (application_layer.prompts.rag_prompt) собирает из них системный
    промпт, LLM отвечает с опорой на контекст.

    План, п.1: диалог хранится на сервере (таблицы chats/messages).
    Входящее сообщение и ответ модели записываются в чат; контекст диалога
    попадает в системный промпт по стратегии: полные 10 последних сообщений
    + сжатая история всех прошлых (см. build_dialog_history).

    План, п.5 (моментальная индексация, синхронный вариант): к сообщению
    можно прикрепить несколько файлов. Каждый файл до ответа пользователю:
    сохраняется в хранилище файлов (исходные байты — для скачивания),
    конвертируется docling-service и записывается в Qdrant. Поиск контекста
    при этом ограничен чанками вложенных файлов (фильтр по doc_id), поэтому
    содержимое файла НЕ подставляется в промпт целиком — большие файлы не
    раздувают контекст LLM. Пользователь ждёт весь пайплайн; ошибка любого
    файла отклоняет весь запрос до обращения к LLM.
    """

    llm: LLMProtocol
    retrieval: RetrievalService
    chat_repository: ChatRepositoryProtocol
    embedding: EmbeddingService
    file_repository: FileRepositoryProtocol
    recent_messages_limit: int = 10

    async def send_message(
        self,
        user_id: int,
        message: str,
        chat_id: int | None = None,
        roles: frozenset[str] = frozenset(),
        attachments: Sequence[ChatAttachment] = (),
        bind_to_roles: bool = False,
    ) -> tuple[str, ChatEntity]:
        """Отвечает на сообщение пользователя, опираясь на загруженные документы.

        Порядок: (создать чат) -> прочитать историю -> [сохранить файлы,
        сконвертировать и проиндексировать] -> записать сообщение(я) ->
        поиск RAG-контекста (скоуп — вложенные файлы, если есть) -> ответ
        LLM -> записать ответ.

        Args:
            user_id: ID локального профиля пользователя.
            message: текст сообщения пользователя.
            chat_id: существующий чат пользователя; None — создаётся новый,
                название — префикс первого сообщения.
            roles: роли пользователя из JWT (RBAC, план п.3): контент
                документов, закрытых другими ролями, в промпт не попадает.
            attachments: файлы к сообщению (план, п.5); может быть
                несколько. Пустой список — обычное сообщение.
            bind_to_roles: привязать индексируемые файлы к ролям JWT:
                True — в векторной БД файлы будут доступны только
                пересечению ролей токена; False (по умолчанию) — любой роли.
                Роли читаются только из валидированного JWT, клиент флагом
                лишь включает/выключает привязку.

        Returns:
            Пара (текст ответа модели, чат диалога).

        Raises:
            ChatNotFoundError: chat_id задан, но чата нет или он чужой.
            DoclingError: файл не сконвертировался (в т.ч. пустой текст);
                весь запрос отклоняется, LLM не вызывается.
            RetrievalError: поиск контекста недоступен (эмбеддинги/Qdrant).
            LLMError: LLM-сервис недоступен или вернул некорректный ответ.
        """
        if chat_id is None:
            chat = await self.chat_repository.create_chat(
                user_id=user_id, title=self._chat_title(message)
            )
        else:
            existing = await self.chat_repository.get_chat(chat_id, user_id)
            if existing is None:
                raise ChatNotFoundError(f"Чат {chat_id} не найден")
            chat = existing

        # История до записи текущего сообщения — это контекст диалога для LLM
        history = await self.chat_repository.list_messages(chat.chat_id)

        doc_ids: list[str] = []
        if attachments:
            await self._ingest_attachments(
                chat.chat_id, attachments, bind_to_roles=bind_to_roles, roles=roles
            )
            doc_ids = [Path(a.filename).stem for a in attachments]

        for attachment in attachments:
            await self.chat_repository.add_message(
                chat.chat_id,
                "user",
                {
                    "type": "file",
                    "file_id": Path(attachment.filename).stem,
                    "filename": attachment.filename,
                },
            )
        await self.chat_repository.add_message(
            chat.chat_id, "user", {"type": "text", "text": message}
        )

        chunks = await self.retrieval.search(message, roles=roles, doc_ids=doc_ids or None)
        system = build_system_prompt(
            chunks,
            history=build_dialog_history(history, self.recent_messages_limit),
        )
        response = await self.llm.generate_response(message, system=system)

        await self.chat_repository.add_message(
            chat.chat_id, "assistant", {"type": "text", "text": response}
        )
        return response, chat

    async def _ingest_attachments(
        self,
        chat_id: int,
        attachments: Sequence[ChatAttachment],
        *,
        bind_to_roles: bool,
        roles: frozenset[str],
    ) -> None:
        """Сохраняет, конвертирует и индексирует все вложения до ответа.

        Конвертация файлов идёт параллельно (asyncio.gather), индексация —
        по очереди, файл за файлом. Ошибка любого файла прерывает весь
        запрос: строки files и сообщения чата откатятся транзакцией
        сессии, а до отказавшего файла записанные в Qdrant чанки остаются
        (внешнее хранилище не транзакционно с БД — приемлемый остаток,
        файл останется доступен поиску как публичный/привязанный).

        Args:
            chat_id: чат, в который позже запишутся file-сообщения.
            attachments: файлы сообщения.
            bind_to_roles: привязать все файлы к ролям JWT.
            roles: роли текущего пользователя (используются только
                при включённой привязке).
        """
        allowed_roles = roles if bind_to_roles else frozenset()
        converted = await asyncio.gather(
            *(self.embedding.convert_document(a.filename, a.content) for a in attachments)
        )
        for attachment, document in zip(attachments, converted, strict=True):
            doc_id = Path(attachment.filename).stem
            await self.file_repository.save_file(
                FileEntity(
                    doc_id=doc_id,
                    filename=attachment.filename,
                    content_type=attachment.content_type,
                    size_bytes=len(attachment.content),
                    content=attachment.content,
                    created_at=datetime.now(UTC),
                )
            )
            _, chunks_count = await self.embedding.ingest_markdown(
                document.markdown,
                attachment.filename,
                doc_id=doc_id,
                allowed_roles=allowed_roles,
            )
            logger.info(
                "Файл '%s' из чата %d проиндексирован: doc_id=%s, чанков: %d",
                attachment.filename,
                chat_id,
                doc_id,
                chunks_count,
            )

    async def get_file(self, doc_id: str) -> FileEntity | None:
        """Файл по doc_id для скачивания (план, п.5): байты + исходное имя."""
        return await self.file_repository.get_file(doc_id)

    async def list_chats(self, user_id: int) -> list[ChatEntity]:
        """Список диалогов пользователя, свежие первыми."""
        return await self.chat_repository.list_chats(user_id)

    async def create_chat(self, user_id: int, title: str) -> ChatEntity:
        """Создаёт пустой чат (клиент может создать диалог заранее)."""
        return await self.chat_repository.create_chat(user_id=user_id, title=title)

    async def get_messages(self, user_id: int, chat_id: int) -> list[MessageEntity]:
        """История сообщений чата в хронологическом порядке.

        Raises:
            ChatNotFoundError: чата нет или он принадлежит другому пользователю.
        """
        chat = await self.chat_repository.get_chat(chat_id, user_id)
        if chat is None:
            raise ChatNotFoundError(f"Чат {chat_id} не найден")
        return await self.chat_repository.list_messages(chat_id)

    @staticmethod
    def _chat_title(message: str) -> str:
        title = message.strip()[:CHAT_TITLE_MAX_CHARS]
        return title if title else "Новый чат"
