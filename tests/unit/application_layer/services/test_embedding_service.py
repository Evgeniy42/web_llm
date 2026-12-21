"""Юнит-тесты EmbeddingService (этап 4): пакетная запись документа и удаление хвоста.

Внешние клиенты заменены фейками: docling возвращает готовый Markdown,
embedding-клиент считает токены словами (тот же FakeTokenizer-принцип,
что в тестах чанкера), хранилище записывает вызовы в память.
"""

import asyncio

import pytest

from app.across_layers.entities.converted_document import ConvertedDocument
from app.application_layer.contracts.client_contracts.docling_protocol import DoclingError
from app.application_layer.services.embedding_service import EmbeddingService
from app.application_layer.services.markdown_chunker import MarkdownChunker
from tests.unit.application_layer.services.test_markdown_chunker import FakeTokenizer


def make_sentence(tag: str) -> str:
    return " ".join(f"слово{tag}{i}" for i in range(31)) + "."


def make_markdown(paragraphs: int) -> str:
    # предложения различаются тегом, чтобы чанки с overlap не совпадали побайтово
    return "\n\n".join(make_sentence(p) for p in range(paragraphs))


class FakeDoclingClient:
    def __init__(self, markdown: str, detected_format: str = "markdown") -> None:
        self._document = ConvertedDocument(filename="doc.md", format=detected_format, markdown=markdown)
        self.requests: list[tuple[str, bytes]] = []

    async def convert(self, filename: str, content: bytes) -> ConvertedDocument:
        self.requests.append((filename, content))
        return self._document

    async def close(self) -> None:
        pass


class FakeEmbeddingClient(FakeTokenizer):
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.5] * 4 for _ in texts]

    async def embed_one(self, text: str) -> list[float]:
        return [0.5] * 4

    async def close(self) -> None:
        pass


class FakeStore:
    """Запоминает вызовы; old_count имитирует чанки прежней версии документа."""

    def __init__(self, old_count: int = 0) -> None:
        self.old_count = old_count
        self.upserted: list | None = None
        self.deleted: tuple[str, int] | None = None

    async def count_chunks(self, doc_id: str) -> int:
        return self.old_count

    async def upsert_chunks(self, chunks, vectors) -> list[str]:
        assert len(chunks) == len(vectors)
        self.upserted = list(chunks)
        return [f"point-{c.chunk_index}" for c in chunks]

    async def delete_chunks_from(self, doc_id: str, from_index: int) -> None:
        self.deleted = (doc_id, from_index)

    async def close(self) -> None:
        pass


@pytest.fixture
def chunker() -> MarkdownChunker:
    # маленькие пределы: 1 предложение (31 токен) = 1 чанк, N предложений = N чанков
    return MarkdownChunker(min_tokens=20, max_tokens=60, overlap_ratio=0.1)


class TestIngestDocument:
    async def test_document_split_into_chunks_and_stored(self, chunker):
        docling = FakeDoclingClient(markdown=make_markdown(3), detected_format="pdf")
        client = FakeEmbeddingClient()
        store = FakeStore(old_count=0)
        service = EmbeddingService(chunker, docling, client, store)

        doc_id, chunks_count, fmt = await service.ingest_document("report.pdf", b"%PDF-fake")

        assert doc_id == "report"
        assert chunks_count == 3
        assert fmt == "pdf"
        assert store.deleted is None  # старых чанков не было — удалять нечего
        assert [c.chunk_index for c in store.upserted] == [0, 1, 2]
        assert all(c.doc_id == "report" for c in store.upserted)
        assert all(c.source == "report.pdf" for c in store.upserted)
        assert len({c.content for c in store.upserted}) == 3

    async def test_doc_id_defaults_to_filename_stem(self, chunker):
        service = EmbeddingService(
            chunker, FakeDoclingClient(markdown=make_markdown(1)), FakeEmbeddingClient(), FakeStore()
        )
        doc_id, _, _ = await service.ingest_document("notes.txt", b"text")
        assert doc_id == "notes"

    async def test_explicit_doc_id_wins(self, chunker):
        service = EmbeddingService(
            chunker, FakeDoclingClient(markdown=make_markdown(1)), FakeEmbeddingClient(), FakeStore()
        )
        doc_id, _, _ = await service.ingest_document("notes.txt", b"text", doc_id="custom-id")
        assert doc_id == "custom-id"

    async def test_reupload_deletes_stale_tail(self, chunker):
        # Прежняя версия документа дала 5 чанков, новая — 3: хвост [3..4] удаляется
        store = FakeStore(old_count=5)
        service = EmbeddingService(chunker, FakeDoclingClient(markdown=make_markdown(3)), FakeEmbeddingClient(), store)

        _, chunks_count, _ = await service.ingest_document("report.pdf", b"%PDF-fake")

        assert chunks_count == 3
        assert store.deleted == ("report", 3)

    async def test_reupload_with_more_chunks_keeps_everything(self, chunker):
        store = FakeStore(old_count=2)
        service = EmbeddingService(chunker, FakeDoclingClient(markdown=make_markdown(4)), FakeEmbeddingClient(), store)

        _, chunks_count, _ = await service.ingest_document("report.pdf", b"%PDF-fake")

        assert chunks_count == 4
        assert store.deleted is None

    async def test_ingest_stores_allowed_roles_in_chunks(self, chunker):
        """RBAC (план, п.3): роли документа попадают в метаданные всех чанков."""
        store = FakeStore(old_count=0)
        service = EmbeddingService(chunker, FakeDoclingClient(markdown=make_markdown(2)), FakeEmbeddingClient(), store)

        await service.ingest_document(
            "report.pdf", b"%PDF-fake", allowed_roles=frozenset({"lawyer", "accountant"})
        )

        assert all(c.allowed_roles == frozenset({"lawyer", "accountant"}) for c in store.upserted)

    async def test_ingest_without_roles_means_public_document(self, chunker):
        store = FakeStore(old_count=0)
        service = EmbeddingService(chunker, FakeDoclingClient(markdown=make_markdown(1)), FakeEmbeddingClient(), store)

        await service.ingest_document("report.pdf", b"%PDF-fake")

        assert all(c.allowed_roles == frozenset() for c in store.upserted)

    async def test_empty_markdown_rejected(self, chunker):
        service = EmbeddingService(
            chunker, FakeDoclingClient(markdown="   \n "), FakeEmbeddingClient(), FakeStore()
        )
        with pytest.raises(DoclingError, match="не содержит"):
            await service.ingest_document("blank.txt", b"")


class TestConvertAndIngestSplit:
    """План, п.5: конвертация (convert_document) отделена от записи (ingest_markdown).

    Чат конвертирует файл один раз: Markdown идёт в промпт мгновенно, а
    фоновая ingest_markdown повторно в docling-service не обращается.
    """

    async def test_convert_document_returns_converted_markdown(self, chunker):
        docling = FakeDoclingClient(markdown=make_markdown(2), detected_format="pdf")
        service = EmbeddingService(chunker, docling, FakeEmbeddingClient(), FakeStore())

        converted = await service.convert_document("report.pdf", b"%PDF-fake")

        assert converted.markdown == make_markdown(2)
        assert converted.format == "pdf"
        assert len(docling.requests) == 1

    async def test_convert_document_rejects_empty_markdown(self, chunker):
        service = EmbeddingService(
            chunker, FakeDoclingClient(markdown="   \n "), FakeEmbeddingClient(), FakeStore()
        )
        with pytest.raises(DoclingError, match="не содержит"):
            await service.convert_document("blank.txt", b"")

    async def test_ingest_markdown_stores_without_docling(self, chunker):
        """Готовый Markdown нарезается и пишется в хранилище; docling не вызывается."""
        docling = FakeDoclingClient(markdown="unused")
        store = FakeStore(old_count=0)
        service = EmbeddingService(chunker, docling, FakeEmbeddingClient(), store)
        markdown = make_markdown(3)

        doc_id, chunks_count = await service.ingest_markdown(markdown, "report.pdf")

        assert doc_id == "report"
        assert chunks_count == 3
        assert docling.requests == []  # повторной конвертации нет
        assert [c.chunk_index for c in store.upserted] == [0, 1, 2]
        assert all(c.source == "report.pdf" for c in store.upserted)

    async def test_ingest_markdown_writes_allowed_roles(self, chunker):
        store = FakeStore(old_count=0)
        service = EmbeddingService(chunker, FakeDoclingClient("unused"), FakeEmbeddingClient(), store)

        await service.ingest_markdown(
            make_markdown(1), "report.pdf", allowed_roles=frozenset({"vip_user"})
        )

        assert all(c.allowed_roles == frozenset({"vip_user"}) for c in store.upserted)

    async def test_ingest_markdown_passes_chat_id_to_chunks(self, chunker):
        """План, п.5 (MR-2): chat_id вложения попадает в чанки и дальше
        в payload Qdrant; у документов базы знаний его нет."""
        store = FakeStore(old_count=0)
        service = EmbeddingService(chunker, FakeDoclingClient("unused"), FakeEmbeddingClient(), store)

        await service.ingest_markdown(make_markdown(1), "report.pdf", chat_id="7")

        assert all(c.chat_id == "7" for c in store.upserted)
        assert store.upserted[0].doc_id == "report"  # дефолтный doc_id не изменился

    async def test_ingest_document_converts_once_and_composes_steps(self, chunker):
        """Контракт эндпоинта /rag/embed не изменился: композиция обоих шагов."""
        docling = FakeDoclingClient(markdown=make_markdown(2), detected_format="txt")
        store = FakeStore(old_count=5)
        service = EmbeddingService(chunker, docling, FakeEmbeddingClient(), store)

        doc_id, chunks_count, fmt = await service.ingest_document("notes.txt", b"text")

        assert (doc_id, chunks_count, fmt) == ("notes", 2, "txt")
        assert len(docling.requests) == 1  # docling вызван ровно один раз

    async def test_delete_document_removes_all_chunks(self, chunker):
        """Ревью MR-2, п.3: компенсирующий откат удаляет документ целиком
        (с индекса 0), а не только «хвост» прежней версии."""
        store = FakeStore(old_count=0)
        service = EmbeddingService(chunker, FakeDoclingClient("unused"), FakeEmbeddingClient(), store)

        await service.delete_document("report")

        assert store.deleted == ("report", 0)


class RaceyStore:
    """Хранилище с состоянием и yield между операциями.

    sleep(0) после каждой операции гарантирует, что без сериализации
    операции двух параллельных загрузок перемешаются (обе прочитают
    старое состояние до чьих-либо записей).
    """

    def __init__(self, old_count: int = 5) -> None:
        self._chunks: dict[int, str] = {i: f"old{i}" for i in range(old_count)}

    async def count_chunks(self, doc_id: str) -> int:
        await asyncio.sleep(0)
        return len(self._chunks)

    async def upsert_chunks(self, chunks, vectors) -> list[str]:
        await asyncio.sleep(0)
        for c in chunks:
            self._chunks[c.chunk_index] = c.content
        return []

    async def delete_chunks_from(self, doc_id: str, from_index: int) -> None:
        await asyncio.sleep(0)
        self._chunks = {i: t for i, t in self._chunks.items() if i < from_index}

    async def close(self) -> None:
        pass


class TestConcurrentIngest:
    async def test_concurrent_reupload_of_same_doc_yields_single_version(self, chunker):
        """Регрессия гонки: две параллельные загрузки одного doc_id.

        Без сериализации count -> upsert -> delete обе задачи читают
        старое число чанков (5), и удаление «хвоста» одной версии
        срезает чанки другой — в коллекции остаётся ни одна из версий
        целиком (сценарий ревью: «успешная запись версии из трёх
        чанков, остаются только два»). С локом документа итог — всегда
        одна из версий целиком.
        """
        store = RaceyStore(old_count=5)
        service = EmbeddingService(chunker, FakeDoclingClient("unused"), FakeEmbeddingClient(), store)
        version_a = "\n\n".join(make_sentence(f"A{p}") for p in range(3))
        version_b = "\n\n".join(make_sentence(f"B{p}") for p in range(4))

        await asyncio.gather(
            service.ingest_markdown(version_a, "report.pdf"),
            service.ingest_markdown(version_b, "report.pdf"),
        )

        indexes = sorted(store._chunks)
        contents = list(store._chunks.values())
        # Итог — либо версия A целиком (3 чанка), либо версия B целиком (4 чанка)
        is_full_a = indexes == [0, 1, 2] and all("словоA" in c for c in contents)
        is_full_b = indexes == [0, 1, 2, 3] and all("словоB" in c for c in contents)
        assert is_full_a or is_full_b, f"смешанное состояние коллекции: {indexes}, чанки прежней версии не удалены"
        assert all(not c.startswith("old") for c in contents)
