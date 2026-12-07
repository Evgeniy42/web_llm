from app.across_layers.entities.chat_entity import ChatEntity, MessageEntity
from app.data_access_layer.models.chat_model import ChatModel, MessageModel


def chat_model_to_entity(model: ChatModel) -> ChatEntity:
    return ChatEntity(
        chat_id=model.chat_id,
        user_id=model.user_id,
        title=model.title,
        updated_at=model.updated_at,
    )


def message_model_to_entity(model: MessageModel) -> MessageEntity:
    return MessageEntity(
        message_id=model.message_id,
        chat_id=model.chat_id,
        role=model.role,  # type: ignore[arg-type]  # значение ограничено CHECK-ом в БД
        content=model.content,
        created_at=model.created_at,
    )
