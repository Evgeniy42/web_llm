"""Тонкий канал поиска: embeddings -> Qdrant, минуя приложение.

Нужен, чтобы считать recall@k/hit@k по чанкам, которые реально вернул бы
поисковый стек: e2e-ответ llm-stub содержит промпт, но удобнее матчить
payload чанков напрямую. Идентично app: тот же сервер эмбеддингов, та же
коллекция, тот же top_k (передаётся явно, а не через app).
"""

import logging

import httpx

from runner.config import RunnerConfig

logger = logging.getLogger(__name__)


class SearchProbe:
    def __init__(self, config: RunnerConfig) -> None:
        self._config = config
        self._client = httpx.Client(timeout=120.0)

    def close(self) -> None:
        self._client.close()

    def embed(self, text: str) -> list[float]:
        """Вектор вопроса через llama-server (OpenAI-совместимый /v1/embeddings)."""
        response = self._client.post(
            f"{self._config.embedding_url}/v1/embeddings",
            json={"model": self._config.embedding_model, "input": text},
        )
        response.raise_for_status()
        return response.json()["data"][0]["embedding"]

    def search_sources(self, question: str, top_k: int) -> list[str]:
        """source (имя файла) из payload найденных чанков, без дубликатов, в порядке выдачи."""
        vector = self.embed(question)
        response = self._client.post(
            f"{self._config.qdrant_url}/collections/{self._config.qdrant_collection}/points/query",
            json={
                "query": vector,
                "limit": top_k,
                "with_payload": ["doc_id", "source"],
                "with_vector": False,
            },
        )
        response.raise_for_status()
        points = response.json().get("result", {}).get("points", [])
        sources: list[str] = []
        for point in points:
            source = (point.get("payload") or {}).get("source")
            if source and source not in sources:
                sources.append(source)
        return sources
