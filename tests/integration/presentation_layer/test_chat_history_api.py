"""Интеграционные тесты истории диалогов (план, п.1): чаты и сообщения на сервере.

Покрывает API: список чатов, создание чата, сообщения чата, отправку
с записью диалога. LLM, эмбеддинги и Qdrant заменены моками
(см. tests/integration/conftest.py), поэтому ответы — фиксированные,
а фокус — на API + PostgreSQL.
"""

from fastapi import status

from tests.integration.helpers import login, vip_token
from tests.resources.api import (
    CHAT_MESSAGES_PATH_TEMPLATE,
    CHATS_PATH,
    RESPONSE_KEY,
    SEND_MESSAGE_PATH,
    bearer_headers,
)
from tests.resources.users import TEST_USER_2


class TestChatHistoryAPI:
    def test_send_message_creates_chat_and_saves_dialog(self, client, keycloak_mock):
        token = vip_token(client, keycloak_mock)

        response = client.post(
            SEND_MESSAGE_PATH,
            data={"message": "Привет!"},
            headers=bearer_headers(token),
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        chat_id = data["chat_id"]
        assert chat_id > 0
        assert len(data[RESPONSE_KEY]) > 0

        messages = client.get(
            CHAT_MESSAGES_PATH_TEMPLATE.format(chat_id=chat_id),
            headers=bearer_headers(token),
        )
        assert messages.status_code == status.HTTP_200_OK
        dialog = messages.json()
        assert dialog["chat_id"] == chat_id
        assert [m["role"] for m in dialog["messages"]] == ["user", "assistant"]
        assert dialog["messages"][0]["content"] == {"type": "text", "text": "Привет!"}

    def test_send_message_continues_existing_chat(self, client, keycloak_mock):
        token = vip_token(client, keycloak_mock)
        first = client.post(
            SEND_MESSAGE_PATH,
            data={"message": "Первый вопрос"},
            headers=bearer_headers(token),
        )
        chat_id = first.json()["chat_id"]

        second = client.post(
            SEND_MESSAGE_PATH,
            data={"message": "Второй вопрос", "chat_id": chat_id},
            headers=bearer_headers(token),
        )

        assert second.status_code == status.HTTP_200_OK
        assert second.json()["chat_id"] == chat_id
        dialog = client.get(
            CHAT_MESSAGES_PATH_TEMPLATE.format(chat_id=chat_id),
            headers=bearer_headers(token),
        ).json()
        assert [m["role"] for m in dialog["messages"]] == ["user", "assistant", "user", "assistant"]
        texts = [m["content"]["text"] for m in dialog["messages"] if m["role"] == "user"]
        assert texts == ["Первый вопрос", "Второй вопрос"]

    def test_send_message_to_foreign_chat_not_found(self, client, keycloak_mock):
        token = vip_token(client, keycloak_mock)
        other_token = vip_token(client, keycloak_mock, user=TEST_USER_2)
        chat_id = client.post(
            SEND_MESSAGE_PATH,
            data={"message": "Привет!"},
            headers=bearer_headers(token),
        ).json()["chat_id"]

        response = client.post(
            SEND_MESSAGE_PATH,
            data={"message": "Чужой чат", "chat_id": chat_id},
            headers=bearer_headers(other_token),
        )

        # Чужой чат не раскрывается: тот же ответ, что и при отсутствии
        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_list_chats_returns_user_chats_newest_first(self, client, keycloak_mock):
        token = vip_token(client, keycloak_mock)
        client.post(SEND_MESSAGE_PATH, data={"message": "Первый чат"}, headers=bearer_headers(token))
        client.post(SEND_MESSAGE_PATH, data={"message": "Второй чат"}, headers=bearer_headers(token))

        response = client.get(CHATS_PATH, headers=bearer_headers(token))

        assert response.status_code == status.HTTP_200_OK
        chats = response.json()
        assert len(chats) == 2
        # Свежий чат первым, название — префикс первого сообщения
        assert chats[0]["title"] == "Второй чат"
        assert chats[1]["title"] == "Первый чат"
        assert "updated_at" in chats[0]

    def test_list_chats_hides_foreign_chats(self, client, keycloak_mock):
        token = vip_token(client, keycloak_mock)
        vip_token(client, keycloak_mock, user=TEST_USER_2)
        client.post(SEND_MESSAGE_PATH, data={"message": "Мой чат"}, headers=bearer_headers(token))

        response = client.get(CHATS_PATH, headers=bearer_headers(token))

        assert response.status_code == status.HTTP_200_OK
        chats = response.json()
        assert len(chats) == 1
        assert chats[0]["title"] == "Мой чат"

    def test_create_chat_empty_history(self, client, keycloak_mock):
        token = vip_token(client, keycloak_mock)

        created = client.post(CHATS_PATH, json={"title": "Пустой"}, headers=bearer_headers(token))

        assert created.status_code == status.HTTP_201_CREATED
        chat_id = created.json()["chat_id"]

        dialog = client.get(
            CHAT_MESSAGES_PATH_TEMPLATE.format(chat_id=chat_id),
            headers=bearer_headers(token),
        )
        assert dialog.status_code == status.HTTP_200_OK
        assert dialog.json()["messages"] == []

    def test_chats_not_accessible_without_subscription(self, client, keycloak_mock):
        token = login(client, keycloak_mock)

        response = client.get(CHATS_PATH, headers=bearer_headers(token))

        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_chat_messages_unauthorized_without_session(self, client):
        response = client.get(CHAT_MESSAGES_PATH_TEMPLATE.format(chat_id=1))

        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    def test_foreign_chat_messages_not_found(self, client, keycloak_mock):
        token = vip_token(client, keycloak_mock)
        other_token = vip_token(client, keycloak_mock, user=TEST_USER_2)
        chat_id = client.post(
            SEND_MESSAGE_PATH,
            data={"message": "Привет!"},
            headers=bearer_headers(token),
        ).json()["chat_id"]

        response = client.get(
            CHAT_MESSAGES_PATH_TEMPLATE.format(chat_id=chat_id),
            headers=bearer_headers(other_token),
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
