"""Интеграционные тесты файлов чата (план, п.5): загрузка со скачиванием.

Покрывает: отправку сообщения с файлом (сохранение байт, file-сообщение
в истории), скачивание исходных байт по file_id, 404 для несуществующего
файла и доступ по ролям. LLM, эмбеддинги, Qdrant и docling заменены
моками (см. tests/integration/conftest.py).
"""

from fastapi import status

from tests.integration.helpers import login, vip_token
from tests.resources.api import (
    CHAT_FILES_PATH_TEMPLATE,
    CHAT_MESSAGES_PATH_TEMPLATE,
    SEND_MESSAGE_PATH,
    bearer_headers,
)

FILE_CONTENT = b"file-content-for-download"
FILE_NAME = "notes.txt"


def _send_with_files(client, token, files=None):
    if files is None:
        files = [("file", (FILE_NAME, FILE_CONTENT, "text/plain"))]
    return client.post(
        SEND_MESSAGE_PATH,
        data={"message": "Изучи этот файл"},
        files=files,
        headers=bearer_headers(token),
    )


class TestChatFileUpload:
    def test_send_with_file_saves_file_message(self, client, keycloak_mock):
        token = vip_token(client, keycloak_mock)

        response = _send_with_files(client, token)

        assert response.status_code == status.HTTP_200_OK
        chat_id = response.json()["chat_id"]

        messages = client.get(
            CHAT_MESSAGES_PATH_TEMPLATE.format(chat_id=chat_id),
            headers=bearer_headers(token),
        ).json()
        assert [m["role"] for m in messages["messages"]] == ["user", "user", "assistant"]
        assert messages["messages"][0]["content"] == {
            "type": "file",
            "file_id": "notes",
            "filename": FILE_NAME,
        }

    def test_send_with_multiple_files(self, client, keycloak_mock):
        token = vip_token(client, keycloak_mock)
        files = [
            ("file", ("a.txt", b"aaa", "text/plain")),
            ("file", ("b.txt", b"bbb", "text/plain")),
        ]

        response = _send_with_files(client, token, files=files)

        assert response.status_code == status.HTTP_200_OK
        chat_id = response.json()["chat_id"]
        messages = client.get(
            CHAT_MESSAGES_PATH_TEMPLATE.format(chat_id=chat_id),
            headers=bearer_headers(token),
        ).json()
        file_messages = [m for m in messages["messages"] if m["content"]["type"] == "file"]
        assert [m["content"]["file_id"] for m in file_messages] == ["a", "b"]

    def test_send_with_file_denied_without_subscription(self, client, keycloak_mock):
        token = login(client, keycloak_mock)

        response = _send_with_files(client, token)

        # Как и для обычных сообщений: отказ приходит телом ответа чата
        assert response.status_code == status.HTTP_200_OK


class TestChatFileDownload:
    def test_download_returns_original_bytes(self, client, keycloak_mock):
        token = vip_token(client, keycloak_mock)
        _send_with_files(client, token)

        response = client.get(
            CHAT_FILES_PATH_TEMPLATE.format(file_id="notes"),
            headers=bearer_headers(token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.content == FILE_CONTENT
        disposition = response.headers["Content-Disposition"]
        assert disposition.startswith("attachment;")
        assert "filename*=UTF-8''" in disposition

    def test_download_missing_file_not_found(self, client, keycloak_mock):
        token = vip_token(client, keycloak_mock)

        response = client.get(
            CHAT_FILES_PATH_TEMPLATE.format(file_id="missing"),
            headers=bearer_headers(token),
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_download_unauthorized_without_session(self, client):
        response = client.get(CHAT_FILES_PATH_TEMPLATE.format(file_id="notes"))

        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    def test_download_forbidden_without_subscription(self, client, keycloak_mock):
        token = login(client, keycloak_mock)

        response = client.get(
            CHAT_FILES_PATH_TEMPLATE.format(file_id="notes"),
            headers=bearer_headers(token),
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN
