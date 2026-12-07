from typing import Any

from advanced_alchemy.repository import SQLAlchemyAsyncRepository
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.across_layers.entities.chat_entity import ChatEntity, MessageEntity, MessageRole
from app.application_layer.contracts import ChatRepositoryProtocol
from app.data_access_layer.mappers.chat_mapper import chat_model_to_entity, message_model_to_entity
from app.data_access_layer.models.chat_model import ChatModel, MessageModel


class ChatRepository(
    SQLAlchemyAsyncRepository[ChatModel], ChatRepositoryProtocol
):
    model_type = ChatModel
    count_with_window_function = False

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session=session, auto_commit=False, wrap_exceptions=False)

    async def list_chats(self, user_id: int) -> list[ChatEntity]:
        # Свежие чаты первыми — как в списке диалогов мессенджера
        statement = (
            select(ChatModel)
            .where(ChatModel.user_id == user_id)
            .order_by(ChatModel.updated_at.desc())
        )
        models = list(await self.session.scalars(statement))
        return [chat_model_to_entity(model) for model in models]

    async def get_chat(self, chat_id: int, user_id: int) -> ChatEntity | None:
        model = await self.get_one_or_none(chat_id=chat_id, user_id=user_id)
        return chat_model_to_entity(model) if model else None

    async def create_chat(self, user_id: int, title: str) -> ChatEntity:
        model = ChatModel(user_id=user_id, title=title)
        self.session.add(model)
        await self.session.flush()
        await self.session.refresh(model)
        return chat_model_to_entity(model)

    async def add_message(
        self, chat_id: int, role: MessageRole, content: dict[str, Any]
    ) -> MessageEntity:
        model = MessageModel(chat_id=chat_id, role=role, content=content)
        self.session.add(model)
        # Поднимаем updated_at чата: чат в списке уходит наверх
        await self.session.execute(
            update(ChatModel)
            .where(ChatModel.chat_id == chat_id)
            .values(updated_at=func.now())
        )
        await self.session.flush()
        await self.session.refresh(model)
        return message_model_to_entity(model)

    async def list_messages(self, chat_id: int, limit: int | None = None) -> list[MessageEntity]:
        if limit is None:
            statement = (
                select(MessageModel)
                .where(MessageModel.chat_id == chat_id)
                .order_by(MessageModel.created_at, MessageModel.message_id)
            )
            models = list(await self.session.scalars(statement))
        else:
            # Последние N в хронологическом порядке: отбираем N свежих
            # (сортировка в обратную сторону) и разворачиваем список
            statement = (
                select(MessageModel)
                .where(MessageModel.chat_id == chat_id)
                .order_by(MessageModel.created_at.desc(), MessageModel.message_id.desc())
                .limit(limit)
            )
            models = list(await self.session.scalars(statement))
            models.reverse()
        return [message_model_to_entity(model) for model in models]
