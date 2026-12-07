from typing import Any, Protocol

from app.across_layers.entities.chat_entity import ChatEntity, MessageEntity, MessageRole


class ChatRepositoryProtocol(Protocol):
    """Хранилище диалогов пользователя (чатов и их сообщений)."""

    async def list_chats(self, user_id: int) -> list[ChatEntity]: ...

    async def get_chat(self, chat_id: int, user_id: int) -> ChatEntity | None:
        """Возвращает чат, только если он принадлежит пользователю (иначе None)."""
        ...

    async def create_chat(self, user_id: int, title: str) -> ChatEntity: ...

    async def add_message(
        self, chat_id: int, role: MessageRole, content: dict[str, Any]
    ) -> MessageEntity: ...

    async def list_messages(self, chat_id: int, limit: int | None = None) -> list[MessageEntity]:
        """Сообщения чата в хронологическом порядке; limit — только последние N."""
        ...
