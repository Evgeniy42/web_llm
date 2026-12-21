import logging
from collections.abc import Collection

from app.across_layers.entities.chunk_entity import ChunkEntity
from app.across_layers.entities.scored_chunk import ScoredChunk
from app.application_layer.contracts.client_contracts.embedding_protocol import EmbeddingClientProtocol, EmbeddingError
from app.application_layer.contracts.client_contracts.qdrant_protocol import QdrantError, QdrantProtocol

logger = logging.getLogger(__name__)


class RetrievalError(Exception):
    """Поиск контекста недоступен: упал эмбеддинг-сервис или Qdrant."""


# Текст, которым заменяется содержимое чанка, недоступного роли
# пользователя (план, п.3): в промпт уходит только название документа
# и эта строка, модель передаёт её пользователю.
ACCESS_DENIED_CONTENT = "Роль пользователя не позволяет получить доступ к этому ресурсу."


class RetrievalService:
    """Сценарий поиска релевантных чанков для насыщения контекста (этап 5).

    Сквозной путь запроса: текст вопроса -> один эмбеддинг запроса
    (embed_one, тот же сервис и та же модель, что векторизуют чанки, —
    поэтому запрос и чанки лежат в одном векторном пространстве) ->
    векторный поиск top-k в Qdrant (опционально с фильтром по doc_id).

    Сервис не знает про LLM и промпт: он возвращает найденные чанки
    с оценками, а сборка системного промпта из них — этап 7.
    """

    def __init__(
        self,
        client: EmbeddingClientProtocol,
        store: QdrantProtocol,
        default_top_k: int,
    ) -> None:
        self._client = client
        self._store = store
        self._default_top_k = default_top_k

    async def search(
        self,
        query: str,
        top_k: int | None = None,
        doc_ids: Collection[str] | None = None,
        roles: frozenset[str] = frozenset(),
    ) -> list[ScoredChunk]:
        """Ищет чанки, релевантные текстовому запросу.

        Args:
            query: текстовый вопрос пользователя.
            top_k: сколько чанков вернуть; None — настройка по умолчанию
                (Settings.rag_search_top_k).
            doc_ids: искать только внутри этих документов; None или
                пустая коллекция — по всей коллекции (план, п.5: сообщение
                чата с файлами ищет только по вложениям).
            roles: роли текущего пользователя (RBAC, план п.3). Чанки
                документов, закрытых другими ролями, возвращаются с
                заменённым содержимым: вместо текста — ACCESS_DENIED_CONTENT
                (название документа сохраняется). Повторные чанки того же
                закрытого документа схлопываются в одну запись.

        Returns:
            Найденные чанки с оценкой близости, отсортированные по
            убыванию релевантности. Может быть пустым списком, если
            коллекция пуста.

        Raises:
            ValueError: пустой запрос или top_k < 1.
            RetrievalError: эмбеддинг-сервис или Qdrant недоступны
                (причина сохранена в цепочке исключений и логе).
        """
        if not query.strip():
            raise ValueError("Поисковый запрос не должен быть пустым")
        k = top_k if top_k is not None else self._default_top_k
        if k < 1:
            raise ValueError(f"top_k должен быть >= 1, получен {k}")

        try:
            vector = await self._client.embed_one(query)
            found = await self._store.search(vector, k, doc_ids=list(doc_ids) if doc_ids else None)
        except (EmbeddingError, QdrantError) as e:
            # Единая ошибка сценария для HTTP-слоя: клиент чата не должен
            # различать, какой именно внешний сервис упал. rag_error_handler
            # остаётся контрактом эндпоинта загрузки документа.
            raise RetrievalError(f"Поиск контекста недоступен: {e}") from e
        found = self._apply_rbac(found, roles)
        logger.info(
            "Поиск чанков: query=%r top_k=%d doc_ids=%s -> найдено %d чанков (лучший score=%.4f)",
            query[:80],
            k,
            sorted(doc_ids) if doc_ids else None,
            len(found),
            found[0].score if found else float("nan"),
        )
        return found

    @staticmethod
    def _apply_rbac(found: list[ScoredChunk], roles: frozenset[str]) -> list[ScoredChunk]:
        """Заменяет содержимое недоступных чанков строкой отказа.

        Содержимое закрытого документа в промпт не попадает; пользователь
        видит только название документа и ACCESS_DENIED_CONTENT. Несколько
        найденных чанков одного закрытого документа схлопываются в одну
        запись, чтобы не дублировать отказ в промпте.
        """
        masked: list[ScoredChunk] = []
        denied_docs: set[str] = set()
        for scored in found:
            chunk = scored.chunk
            if chunk.is_accessible(roles):
                masked.append(scored)
                continue
            if chunk.doc_id in denied_docs:
                continue
            denied_docs.add(chunk.doc_id)
            masked.append(
                ScoredChunk(
                    chunk=ChunkEntity(
                        doc_id=chunk.doc_id,
                        chunk_index=chunk.chunk_index,
                        source=chunk.source,
                        content=ACCESS_DENIED_CONTENT,
                        allowed_roles=chunk.allowed_roles,
                        chat_id=chunk.chat_id,
                    ),
                    score=scored.score,
                )
            )
        return masked
