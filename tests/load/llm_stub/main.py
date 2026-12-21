"""Заглушка OpenAI-совместимого chat API для нагрузочного теста RAG.

Не генерирует текст: возвращает системный промпт как «ответ» модели.
Это имитирует типичный размер ответа LLM (промпт с контекстом и историей)
без внешнего API и без шума латентности генерации — нагрузочный тест
измеряет RAG-стек (эмбеддинги + Qdrant + приложение), а не модель.
"""

import time

from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI()


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatCompletionRequest(BaseModel):
    model: str | None = None
    messages: list[ChatMessage]


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


@app.post("/v1/chat/completions")
async def chat_completions(request: ChatCompletionRequest) -> dict:
    system = next((m.content for m in request.messages if m.role == "system"), None)
    user = next((m.content for m in request.messages if m.role == "user"), "")
    # Эхо: ответ — системный промпт (RAG-контекст + история), иначе сам вопрос
    content = system if system is not None else user
    return {
        "id": "chatcmpl-stub",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": request.model or "stub-echo",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }
        ],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
