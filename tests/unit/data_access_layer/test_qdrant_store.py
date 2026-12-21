"""Юнит-тесты QdrantStore.search (этап 5): маппинг ответа Qdrant и фильтры.

HTTP-слой подменяется фейком AsyncQdrantClient: query_points записывает
аргументы и отдаёт точки с payload/score, как в реальном ответе.
"""

from types import SimpleNamespace

import pytest

from app.data_access_layer.clients.qdrant_store import QdrantStore


class FakeQdrantClient:
    def __init__(self, points=None, error: Exception | None = None) -> None:
        self._points = points or []
        self._error = error
        self.calls: list[dict] = []

    async def query_points(self, **kwargs):
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        return SimpleNamespace(points=self._points)

    async def close(self) -> None:
        pass


def make_point(doc_id: str, index: int, score: float) -> SimpleNamespace:
    payload = {
        "doc_id": doc_id,
        "chunk_index": index,
        "source": f"{doc_id}.md",
        "content": f"содержимое {doc_id}:{index}",
    }
    return SimpleNamespace(payload=payload, score=score)


@pytest.fixture
def store_factory():
    def make(points=None, error=None) -> tuple[QdrantStore, FakeQdrantClient]:
        fake = FakeQdrantClient(points=points, error=error)
        store = QdrantStore.__new__(QdrantStore)
        store._collection = "rag_chunks"
        store._client = fake
        return store, fake

    return make


class TestSearch:
    async def test_points_mapped_to_scored_chunks(self, store_factory):
        store, fake = store_factory(
            points=[make_point("doc-a", 0, 0.95), make_point("doc-b", 3, 0.81)]
        )
        result = await store.search([0.1] * 1024, top_k=2)

        assert [s.score for s in result] == [0.95, 0.81]
        assert result[0].chunk.doc_id == "doc-a"
        assert result[0].chunk.chunk_index == 0
        assert result[0].chunk.source == "doc-a.md"
        assert result[0].chunk.content == "содержимое doc-a:0"
        assert result[1].chunk.doc_id == "doc-b"
        assert result[1].chunk.chunk_index == 3

        call = fake.calls[0]
        assert call["collection_name"] == "rag_chunks"
        assert call["limit"] == 2
        assert call["query"] == [0.1] * 1024
        assert call["with_payload"] is True

    async def test_no_doc_ids_means_no_filter(self, store_factory):
        store, fake = store_factory(points=[])
        await store.search([0.0] * 4, top_k=5)

        assert fake.calls[0]["query_filter"] is None

    async def test_empty_doc_ids_means_no_filter(self, store_factory):
        store, fake = store_factory(points=[])
        await store.search([0.0] * 4, top_k=5, doc_ids=[])

        assert fake.calls[0]["query_filter"] is None

    async def test_single_doc_id_builds_match_value_filter(self, store_factory):
        store, fake = store_factory(points=[])
        await store.search([0.0] * 4, top_k=5, doc_ids=["report"])

        query_filter = fake.calls[0]["query_filter"]
        condition = query_filter.must[0]
        assert condition.key == "doc_id"
        assert condition.match.value == "report"

    async def test_multiple_doc_ids_build_match_any_filter(self, store_factory):
        store, fake = store_factory(points=[])
        await store.search([0.0] * 4, top_k=5, doc_ids=["report", "notes"])

        query_filter = fake.calls[0]["query_filter"]
        condition = query_filter.must[0]
        assert condition.key == "doc_id"
        assert sorted(condition.match.any) == ["notes", "report"]

    async def test_empty_response_gives_empty_list(self, store_factory):
        store, _ = store_factory(points=[])
        assert await store.search([0.0] * 4, top_k=5) == []

    async def test_qdrant_error_wrapped(self, store_factory):
        from app.application_layer.contracts.client_contracts.qdrant_protocol import QdrantError

        store, _ = store_factory(error=ConnectionError("qdrant is down"))
        with pytest.raises(QdrantError, match="поиск"):
            await store.search([0.0] * 4, top_k=5)

    async def test_zero_top_k_rejected_before_request(self, store_factory):
        store, fake = store_factory(points=[])
        with pytest.raises(ValueError, match="top_k"):
            await store.search([0.0] * 4, top_k=0)
        assert fake.calls == []


class TestRbacPayload:
    """RBAC (план, п.3): allowed_roles в payload точек и обратный маппинг."""

    async def test_search_maps_allowed_roles(self, store_factory):
        point = make_point("doc-a", 0, 0.95)
        point.payload["allowed_roles"] = ["accountant", "lawyer"]
        store, _ = store_factory(points=[point])

        result = await store.search([0.1] * 1024, top_k=1)

        assert result[0].chunk.allowed_roles == frozenset({"accountant", "lawyer"})

    async def test_point_without_roles_field_is_public(self, store_factory):
        # Точки, записанные до п.3 плана, поля не имеют: доступ любой роли
        store, _ = store_factory(points=[make_point("doc-a", 0, 0.95)])

        result = await store.search([0.1] * 1024, top_k=1)

        assert result[0].chunk.allowed_roles == frozenset()

    async def test_upsert_writes_allowed_roles_payload(self, store_factory):
        from app.across_layers.entities.chunk_entity import ChunkEntity

        store, fake = store_factory(points=[])

        class FakeUpsertClient(FakeQdrantClient):
            async def upsert(self, **kwargs):
                self.calls.append(kwargs)

        store._client = FakeUpsertClient()
        await store.upsert_chunks(
            [
                ChunkEntity(
                    doc_id="doc",
                    chunk_index=0,
                    source="doc.md",
                    content="текст",
                    allowed_roles=frozenset({"lawyer", "accountant"}),
                )
            ],
            [[0.5] * 4],
        )

        point = store._client.calls[0]["points"][0]
        assert point.payload["allowed_roles"] == ["accountant", "lawyer"]  # детерминированный порядок

    async def test_upsert_public_document_writes_empty_roles(self, store_factory):
        from app.across_layers.entities.chunk_entity import ChunkEntity

        store, fake = store_factory(points=[])

        class FakeUpsertClient(FakeQdrantClient):
            async def upsert(self, **kwargs):
                self.calls.append(kwargs)

        store._client = FakeUpsertClient()
        await store.upsert_chunks(
            [ChunkEntity(doc_id="doc", chunk_index=0, source="doc.md", content="текст")],
            [[0.5] * 4],
        )

        point = store._client.calls[0]["points"][0]
        assert point.payload["allowed_roles"] == []


class TestChatIdPayload:
    """План, п.5 (MR-2): chat_id в payload точек и обратный маппинг."""

    async def test_search_maps_chat_id(self, store_factory):
        point = make_point("doc-a", 0, 0.95)
        point.payload["chat_id"] = "42"
        store, _ = store_factory(points=[point])

        result = await store.search([0.1] * 1024, top_k=1)

        assert result[0].chunk.chat_id == "42"

    async def test_point_without_chat_id_is_knowledge_base(self, store_factory):
        # Точки, записанные до п.5 плана, поля не имеют: база знаний
        store, _ = store_factory(points=[make_point("doc-a", 0, 0.95)])

        result = await store.search([0.1] * 1024, top_k=1)

        assert result[0].chunk.chat_id is None

    async def test_upsert_writes_chat_id_payload(self, store_factory):
        from app.across_layers.entities.chunk_entity import ChunkEntity

        store, fake = store_factory(points=[])

        class FakeUpsertClient(FakeQdrantClient):
            async def upsert(self, **kwargs):
                self.calls.append(kwargs)

        store._client = FakeUpsertClient()
        await store.upsert_chunks(
            [
                ChunkEntity(
                    doc_id="7-report-abc12345",
                    chunk_index=0,
                    source="report.pdf",
                    content="текст",
                    chat_id="7",
                )
            ],
            [[0.5] * 4],
        )

        point = store._client.calls[0]["points"][0]
        assert point.payload["chat_id"] == "7"

    async def test_upsert_knowledge_base_writes_null_chat_id(self, store_factory):
        from app.across_layers.entities.chunk_entity import ChunkEntity

        store, fake = store_factory(points=[])

        class FakeUpsertClient(FakeQdrantClient):
            async def upsert(self, **kwargs):
                self.calls.append(kwargs)

        store._client = FakeUpsertClient()
        await store.upsert_chunks(
            [ChunkEntity(doc_id="kb-doc", chunk_index=0, source="kb.md", content="текст")],
            [[0.5] * 4],
        )

        point = store._client.calls[0]["points"][0]
        assert point.payload["chat_id"] is None
