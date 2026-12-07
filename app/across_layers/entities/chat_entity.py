from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

# Роли сообщений диалога: кто автор — пользователь или модель
MessageRole = Literal["user", "assistant"]


@dataclass(frozen=True, slots=True)
class MessageEntity:
    """Сообщение диалога. content — jsonb-объект (текст или файл, см. DTO)."""

    message_id: int
    chat_id: int = field(compare=False)
    role: MessageRole = field(compare=False)
    content: dict[str, Any] = field(compare=False)
    created_at: datetime = field(compare=False)


@dataclass(frozen=True, slots=True)
class ChatEntity:
    """Диалог пользователя (чат)."""

    chat_id: int
    user_id: int = field(compare=False)
    title: str = field(compare=False)
    updated_at: datetime = field(compare=False)
