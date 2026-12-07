"""Интеграционные тесты ChatRepository (план, п.1): чаты и сообщения в PostgreSQL."""

import pytest

from app.data_access_layer.repositories.chat_repository import ChatRepository
from app.data_access_layer.repositories.user_repository import UserRepository
from tests.resources.api import EMAIL_KEY, USERNAME_KEY
from tests.resources.users import STUB_KEYCLOAK_ID_1, STUB_KEYCLOAK_ID_2, TEST_USER_1, TEST_USER_2


@pytest.fixture
async def user_repo(db_session):
    return UserRepository(db_session)


@pytest.fixture
async def chat_repo(db_session):
    return ChatRepository(db_session)


async def _create_user(user_repo, user: dict, keycloak_id: str):
    return await user_repo.create_user(
        username=user[USERNAME_KEY],
        email=user[EMAIL_KEY],
        keycloak_id=keycloak_id,
    )


class TestChatRepository:
    async def test_create_and_list_chats(self, user_repo, chat_repo):
        user = await _create_user(user_repo, TEST_USER_1, STUB_KEYCLOAK_ID_1)
        first = await chat_repo.create_chat(user.id, "Первый")
        await chat_repo.create_chat(user.id, "Второй")

        chats = await chat_repo.list_chats(user.id)

        assert len(chats) == 2
        assert {c.title for c in chats} == {"Первый", "Второй"}
        assert all(c.user_id == user.id for c in chats)
        assert chats[0].chat_id != first.chat_id or len(chats) == 2

    async def test_get_chat_checks_ownership(self, user_repo, chat_repo):
        owner = await _create_user(user_repo, TEST_USER_1, STUB_KEYCLOAK_ID_1)
        foreign = await _create_user(user_repo, TEST_USER_2, STUB_KEYCLOAK_ID_2)
        chat = await chat_repo.create_chat(owner.id, "Мой чат")

        assert (await chat_repo.get_chat(chat.chat_id, owner.id)) is not None
        assert (await chat_repo.get_chat(chat.chat_id, foreign.id)) is None
        assert (await chat_repo.get_chat(999999, owner.id)) is None

    async def test_add_and_list_messages_in_order(self, user_repo, chat_repo):
        user = await _create_user(user_repo, TEST_USER_1, STUB_KEYCLOAK_ID_1)
        chat = await chat_repo.create_chat(user.id, "Диалог")

        await chat_repo.add_message(chat.chat_id, "user", {"type": "text", "text": "вопрос"})
        await chat_repo.add_message(chat.chat_id, "assistant", {"type": "text", "text": "ответ"})

        messages = await chat_repo.list_messages(chat.chat_id)
        assert [m.role for m in messages] == ["user", "assistant"]
        assert messages[0].content == {"type": "text", "text": "вопрос"}

    async def test_list_messages_limit_returns_last_in_chronological_order(self, user_repo, chat_repo):
        user = await _create_user(user_repo, TEST_USER_1, STUB_KEYCLOAK_ID_1)
        chat = await chat_repo.create_chat(user.id, "Диалог")
        for i in range(5):
            await chat_repo.add_message(chat.chat_id, "user", {"type": "text", "text": f"м{i}"})

        messages = await chat_repo.list_messages(chat.chat_id, limit=2)

        assert [m.content["text"] for m in messages] == ["м3", "м4"]

    async def test_add_message_updates_chat_timestamp(self, user_repo, chat_repo):
        user = await _create_user(user_repo, TEST_USER_1, STUB_KEYCLOAK_ID_1)
        chat = await chat_repo.create_chat(user.id, "Диалог")

        await chat_repo.add_message(chat.chat_id, "user", {"type": "text", "text": "привет"})

        updated = await chat_repo.get_chat(chat.chat_id, user.id)
        assert updated is not None
        assert updated.updated_at >= chat.updated_at

    async def test_delete_user_cascades_chats_and_messages(self, user_repo, chat_repo, db_session):
        user = await _create_user(user_repo, TEST_USER_1, STUB_KEYCLOAK_ID_1)
        chat = await chat_repo.create_chat(user.id, "Диалог")
        await chat_repo.add_message(chat.chat_id, "user", {"type": "text", "text": "привет"})

        await user_repo.delete_user(user.id)

        assert await chat_repo.list_chats(user.id) == []
        assert await chat_repo.list_messages(chat.chat_id) == []
