import asyncio
import logging
import uuid
from pathlib import Path

from app.across_layers.entities.chunk_entity import ChunkEntity
from app.across_layers.entities.converted_document import ConvertedDocument
from app.application_layer.contracts.client_contracts.docling_protocol import DoclingClientProtocol, DoclingError
from app.application_layer.contracts.client_contracts.embedding_protocol import EmbeddingClientProtocol
from app.application_layer.contracts.client_contracts.qdrant_protocol import QdrantProtocol
from app.application_layer.contracts.service_contracts.tokenizer_protocol import TokenizerProtocol
from app.application_layer.services.markdown_chunker import MarkdownChunker

logger = logging.getLogger(__name__)


class EmbeddingService:
    """Сценарии приложения: конвертация документов, эмбеддинги, запись чанков.

    Этап 4: документ проходит четыре шага — конвертация в Markdown
    микросервисом docling-service, нарезка на чанки по структуре
    Markdown (MarkdownChunker, счёт токенов — настоящим токенайзером
    модели), пакетная векторизация чанков одним вызовом /v1/embeddings
    и пакетная запись в Qdrant. Повторная загрузка того же doc_id
    перезаписывает чанки и удаляет «хвост» прежней версии.

    План, п.5: конвейер разделён на convert_document (конвертация, вызывается
    один раз) и ingest_markdown (чанкинг + запись, работает с готовым
    Markdown) — чат подставляет файл в промпт мгновенно, а в векторную
    БД документ пишет фоновая задача, не замедляя ответ LLM.
    """

    def __init__(
        self,
        chunker: MarkdownChunker,
        docling: DoclingClientProtocol,
        client: EmbeddingClientProtocol,
        store: QdrantProtocol,
    ) -> None:
        self._chunker = chunker
        self._docling = docling
        self._client = client
        self._store = store
        # Сериализация обновлений одного документа: count -> upsert ->
        # delete_chunks_from — три отдельные операции, и две параллельные
        # загрузки одного doc_id без лока перезаписали бы друг друга
        # (один запрос удалил бы чанки другого как «хвост»)
        self._doc_locks: dict[str, asyncio.Lock] = {}
        self._locks_guard = asyncio.Lock()

    async def _doc_lock(self, doc_id: str) -> asyncio.Lock:
        """Возвращает (создавая при необходимости) лок записи документа."""
        async with self._locks_guard:
            return self._doc_locks.setdefault(doc_id, asyncio.Lock())

    async def embed(self, text: str) -> list[float]:
        """Возвращает L2-нормализованный вектор текста."""
        return await self._client.embed_one(text)

    @property
    def tokenizer(self) -> TokenizerProtocol:
        """Токенайзер модели (тот же клиент эмбеддингов).

        Бюджет промпта чата (план: защита окна контекста LLM) считается
        в том же токенном пространстве, что читает модель эмбеддингов.
        """
        return self._client

    async def convert_document(self, filename: str, content: bytes) -> ConvertedDocument:
        """Конвертирует файл в Markdown микросервисом docling-service.

        План, п.5: метод выделен из ingest_document, чтобы чат мог
        сконвертировать файл ОДИН раз и параллельно (а) подставить Markdown
        в системный промпт мгновенного ответа и (б) записать документ в
        Qdrant фоновой задачей (ingest_markdown повторно в docling не ходит).

        Raises:
            DoclingError: микросервис недоступен, файл не обработался
                или документ не содержит извлекаемого текста.
        """
        converted = await self._docling.convert(filename, content)
        if not converted.markdown.strip():
            raise DoclingError(f"Документ '{filename}' не содержит извлекаемого текста")
        return converted

    async def ingest_markdown(
        self,
        markdown: str,
        filename: str,
        doc_id: str | None = None,
        allowed_roles: frozenset[str] = frozenset(),
        chat_id: str | None = None,
    ) -> tuple[str, int]:
        """Нарезает готовый Markdown на чанки и записывает документ в Qdrant.

        Конвейер без конвертации (план, п.5): чанкинг -> пакетная
        векторизация одним вызовом /v1/embeddings -> upsert -> удаление
        «хвоста» прежней версии. Повторная загрузка с тем же doc_id
        заменяет документ (см. описание класса).

        Args:
            markdown: конвертированный текст документа (см. convert_document).
            filename: исходное имя файла — становится источником (source)
                чанков для цитирования в ответах.
            doc_id: идентификатор документа; если не задан, берётся имя
                файла без расширения. Вложениям чата назначает ChatService
                уникальный id (chat_id-stem-uuid) — коллизий имён между чатами
                и базой знаний нет.
            allowed_roles: роли, которым доступен документ (RBAC, план п.3);
                пустое множество — документ доступен любой роли.
            chat_id: чат-владелец вложения (план, п.5); None — документ
                базы знаний, попадает в payload чанков.

        Returns:
            Пара (doc_id, chunks_count): идентификатор документа и число
            записанных чанков.
        """
        doc_id = doc_id or Path(filename).stem
        texts = await self._chunker.split(markdown, self._client)
        vectors = await self._client.embed(texts)

        # Под локом документа: чтение старого числа чанков, запись новых
        # и удаление хвоста — атомарно относительно других загрузок того же doc_id
        async with await self._doc_lock(doc_id):
            old_count = await self._store.count_chunks(doc_id)
            chunks = [
                ChunkEntity(
                    doc_id=doc_id,
                    chunk_index=index,
                    source=filename,
                    content=text,
                    allowed_roles=allowed_roles,
                    chat_id=chat_id,
                )
                for index, text in enumerate(texts)
            ]
            await self._store.upsert_chunks(chunks, vectors)

            if old_count > len(chunks):
                await self._store.delete_chunks_from(doc_id, len(chunks))
                logger.info(
                    "Документ '%s': удалено %d чанков(а) прежней версии (хвост с индекса %d)",
                    doc_id,
                    old_count - len(chunks),
                    len(chunks),
                )
            return doc_id, len(chunks)

    async def delete_document(self, doc_id: str) -> None:
        """Удаляет все чанки документа из векторного хранилища.

        Компенсирующий откат при сбое запроса, группирующего несколько
        индексаций (ревью MR-2, п.3): документ, чьи файл и сообщения
        откатила транзакция PostgreSQL, не должен оставаться в индексе.
        Под локом документа — параллельная загрузка того же doc_id не
        должна потерять свои чанки между чужим count/upsert.
        """
        async with await self._doc_lock(doc_id):
            await self._store.delete_chunks_from(doc_id, 0)

    async def ingest_document(
        self,
        filename: str,
        content: bytes,
        doc_id: str | None = None,
        allowed_roles: frozenset[str] = frozenset(),
    ) -> tuple[str, int, str]:
        """Загружает документ в векторное хранилище (конвертация + чанкинг + запись).

        Композиция convert_document + ingest_markdown — контракт эндпоинта
        POST /api/v1/rag/embed (admin) с этапа 3-4 не меняется.

        Args:
            filename: имя файла с расширением (определяет формат конвертации).
            content: сырые байты файла.
            doc_id: идентификатор документа; если не задан, берётся имя
                файла без расширения. Повторная загрузка с тем же doc_id
                заменяет документ: совпавшие chunk_index перезаписываются
                upsert'ом, чанки старой версии за пределами нового числа
                чанков удаляются.
            allowed_roles: роли, которым доступен документ (RBAC, план п.3);
                пустое множество — документ доступен любой роли.

        Returns:
            Тройка (doc_id, chunks_count, format): идентификатор документа,
            число записанных чанков и определённый docling формат.

        Raises:
            DoclingError: документ не содержит извлекаемого текста.
        """
        converted = await self.convert_document(filename, content)
        doc_id, chunks_count = await self.ingest_markdown(
            converted.markdown,
            filename,
            doc_id=doc_id,
            allowed_roles=allowed_roles,
        )
        return doc_id, chunks_count, converted.format

    async def embed_and_store(
        self,
        text: str,
        doc_id: str | None = None,
        chunk_index: int = 0,
        source: str = "manual",
        allowed_roles: frozenset[str] = frozenset(),
    ) -> str:
        """Векторизует текст и записывает его в Qdrant как один чанк.

        Ручной путь записи одиночного чанка (тестовый эндпоинт этапа 1).
        Повторная запись с тем же doc_id и chunk_index перезаписывает
        чанк (идемпотентность).

        Returns:
            Идентификатор записанной точки в Qdrant.
        """
        doc_id = doc_id or str(uuid.uuid4())
        chunk = ChunkEntity(
            doc_id=doc_id,
            chunk_index=chunk_index,
            source=source,
            content=text,
            allowed_roles=allowed_roles,
        )
        vector = await self._client.embed_one(text)
        point_ids = await self._store.upsert_chunks([chunk], [vector])
        return point_ids[0]
