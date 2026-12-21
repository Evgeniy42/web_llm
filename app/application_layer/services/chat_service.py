import asyncio
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.across_layers.entities.chat_entity import ChatEntity, MessageEntity
from app.across_layers.entities.file_entity import FileEntity
from app.across_layers.roles import significant_roles
from app.application_layer.contracts.client_contracts.llm_protocol import LLMProtocol
from app.application_layer.contracts.service_contracts.chat_repository_protocol import (
    ChatRepositoryProtocol,
)
from app.application_layer.contracts.service_contracts.file_repository_protocol import (
    FileRepositoryProtocol,
)
from app.application_layer.prompts.rag_prompt import assemble_system_prompt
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
    # Токенный бюджет системного промпта (MR-2): системные правила + история
    # + чанки + текущее сообщение укладываются в окно контекста LLM
    prompt_token_budget: int = 32768
    # Резерв под ответ модели: вычитается из бюджета промпта
    answer_reserve_tokens: int = 4096
    # Потолок количества сжатых старых сообщений в промпте (бюджет токенов
    # ограничивает суммарный размер, это — количество)
    max_old_messages: int = 30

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
            doc_ids = await self._ingest_attachments(
                chat.chat_id, attachments, bind_to_roles=bind_to_roles, roles=roles
            )

        for attachment, doc_id in zip(attachments, doc_ids, strict=True):
            await self.chat_repository.add_message(
                chat.chat_id,
                "user",
                {
                    "type": "file",
                    "file_id": doc_id,
                    "filename": attachment.filename,
                },
            )
        await self.chat_repository.add_message(
            chat.chat_id, "user", {"type": "text", "text": message}
        )

        chunks = await self.retrieval.search(message, roles=roles, doc_ids=doc_ids or None)
        system = await assemble_system_prompt(
            chunks,
            messages=history,
            current_message=message,
            recent_limit=self.recent_messages_limit,
            max_old_messages=self.max_old_messages,
            tokenizer=self.embedding.tokenizer,
            token_budget=self.prompt_token_budget,
            answer_reserve=self.answer_reserve_tokens,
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
    ) -> list[str]:
        """Сохраняет, конвертирует и индексирует все вложения до ответа.

        Конвертация файлов идёт параллельно (asyncio.gather), индексация —
        по очереди, файл за файлом. Ошибка любого файла прерывает весь
        запрос: строки files и сообщения чата откатит транзакция сессии,
        а успевшие записаться в Qdrant чанки этого запроса удаляются
        компенсирующе (ревью MR-2, п.3) — сиротский документ не остаётся
        в индексе без файла и сообщения. Ошибка самого удаления
        логируется и не маскирует исходный сбой.

        Каждому вложению назначается уникальный doc_id
        "{chat_id}-{имя без расширения}-{короткий uuid}": коллизий имён
        между чатами и базой знаний нет, старое file-сообщение никогда не
        начинает ссылаться на новый файл (замечание ревью MR-2).

        Args:
            chat_id: чат, в который позже запишутся file-сообщения.
            attachments: файлы сообщения.
            bind_to_roles: привязать все файлы к ролям JWT.
            roles: роли текущего пользователя (используются только
                при включённой привязке).

        Returns:
            Список doc_id вложений в порядке attachments — тот же список
            ограничивает поиск контекста и идёт в file-сообщения истории.
        """
        # Привязка к значимым ролям документа: базовая роль user исключена —
        # она есть в каждом JWT и превращала бы ограничение в иллюзию
        # (ревью MR-2, п.1). Пустое множество — публичный файл.
        allowed_roles = significant_roles(roles) if bind_to_roles else frozenset()
        converted = await asyncio.gather(
            *(self.embedding.convert_document(a.filename, a.content) for a in attachments)
        )
        doc_ids: list[str] = []
        try:
            for attachment, document in zip(attachments, converted, strict=True):
                # Уникальный id вложения: стем имени читаем, суффикс uuid
                # страхует от совпадений внутри одного чата
                doc_id = f"{chat_id}-{Path(attachment.filename).stem}-{uuid.uuid4().hex[:8]}"
                doc_ids.append(doc_id)
                await self.file_repository.save_file(
                    FileEntity(
                        doc_id=doc_id,
                        filename=attachment.filename,
                        content_type=attachment.content_type,
                        size_bytes=len(attachment.content),
                        content=attachment.content,
                        created_at=datetime.now(UTC),
                        allowed_roles=allowed_roles,
                    )
                )
                _, chunks_count = await self.embedding.ingest_markdown(
                    document.markdown,
                    attachment.filename,
                    doc_id=doc_id,
                    allowed_roles=allowed_roles,
                    chat_id=str(chat_id),
                )
                logger.info(
                    "Файл '%s' из чата %d проиндексирован: doc_id=%s, чанков: %d",
                    attachment.filename,
                    chat_id,
                    doc_id,
                    chunks_count,
                )
        except Exception:
            # Ревью MR-2, п.3: транзакция сессии откатит файлы и сообщения,
            # чанки в Qdrant остались бы сиротами — удаляем компенсирующе
            await self._rollback_indexed_chunks(doc_ids)
            raise
        return doc_ids

    async def _rollback_indexed_chunks(self, doc_ids: list[str]) -> None:
        """Best-effort удаление чанков всех вложений запроса после сбоя.

        К моменту отката транзакции PostgreSQL часть файлов могла уже быть
        проиндексирована; без удаления их чанки остались бы в поиске без
        файла и file-сообщения. Ошибка удаления логируется: исходное
        исключение запроса важнее, чем неполный откат внешнего хранилища.
        """
        for doc_id in doc_ids:
            try:
                await self.embedding.delete_document(doc_id)
            except Exception:
                logger.exception("Не удалось откатить чанки %s после сбоя запроса", doc_id)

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
