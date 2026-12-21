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
from tests.resources.users import TEST_USER_2

FILE_CONTENT = b"file-content-for-download"
FILE_NAME = "notes.txt"


def _file_id_for(messages, chat_id, stem):
    """file_id вложения: f"{chat_id}-{stem}-{uuid8}" (см. ChatService._ingest_attachments)."""
    for message in messages:
        content = message["content"]
        if content["type"] == "file" and content["file_id"].startswith(f"{chat_id}-{stem}-"):
            return content["file_id"]
    raise AssertionError(f"file-сообщение для {stem!r} не найдено")


def _send_with_files(client, token, files=None, bind_to_roles=False):
    if files is None:
        files = [("file", (FILE_NAME, FILE_CONTENT, "text/plain"))]
    data = {"message": "Изучи этот файл"}
    if bind_to_roles:
        data["bind_to_roles"] = "true"
    return client.post(
        SEND_MESSAGE_PATH,
        data=data,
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
            "file_id": _file_id_for(messages["messages"], chat_id, "notes"),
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
        assert [_file_id_for(messages["messages"], chat_id, "a"), _file_id_for(messages["messages"], chat_id, "b")] == [
            m["content"]["file_id"] for m in file_messages
        ]
        assert len({m["content"]["file_id"] for m in file_messages}) == 2

    def test_send_with_file_denied_without_subscription(self, client, keycloak_mock):
        token = login(client, keycloak_mock)

        response = _send_with_files(client, token)

        # Как и для обычных сообщений: отказ приходит телом ответа чата
        assert response.status_code == status.HTTP_200_OK


def _upload_and_get_file_id(client, token):
    """Отправляет сообщение с файлом и возвращает (chat_id, реальный file_id)."""
    response = _send_with_files(client, token)
    chat_id = response.json()["chat_id"]
    messages = client.get(
        CHAT_MESSAGES_PATH_TEMPLATE.format(chat_id=chat_id),
        headers=bearer_headers(token),
    ).json()["messages"]
    return chat_id, _file_id_for(messages, chat_id, "notes")


class TestChatFileDownload:
    def test_download_returns_original_bytes(self, client, keycloak_mock):
        token = vip_token(client, keycloak_mock)
        _, file_id = _upload_and_get_file_id(client, token)

        response = client.get(
            CHAT_FILES_PATH_TEMPLATE.format(file_id=file_id),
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
        response = client.get(CHAT_FILES_PATH_TEMPLATE.format(file_id="missing"))

        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    def test_download_forbidden_without_subscription(self, client, keycloak_mock):
        token = login(client, keycloak_mock)
        _, file_id = _upload_and_get_file_id(client, vip_token(client, keycloak_mock))

        response = client.get(
            CHAT_FILES_PATH_TEMPLATE.format(file_id=file_id),
            headers=bearer_headers(token),
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN


class TestChatFileDownloadRbac:
    """Ревью MR-2, п.1: скачивание привязанного к ролям файла — тот же
    RBAC-предикат, что и в поиске: пересечение ролей, иначе 403."""

    def _admin_token(self, client, keycloak_mock):
        """Токен второго пользователя с ролью admin (и без vip_user)."""
        keycloak_id = keycloak_mock.register_user(
            TEST_USER_2["email"], full_name=TEST_USER_2["username"]
        )
        keycloak_mock.assign_role(keycloak_id, "admin")
        return login(client, keycloak_mock, TEST_USER_2)

    def test_bound_file_downloadable_by_matching_roles(self, client, keycloak_mock):
        token = vip_token(client, keycloak_mock)
        response = _send_with_files(client, token, bind_to_roles=True)
        chat_id = response.json()["chat_id"]
        messages = client.get(
            CHAT_MESSAGES_PATH_TEMPLATE.format(chat_id=chat_id),
            headers=bearer_headers(token),
        ).json()["messages"]
        file_id = _file_id_for(messages, chat_id, "notes")

        download = client.get(
            CHAT_FILES_PATH_TEMPLATE.format(file_id=file_id),
            headers=bearer_headers(token),
        )

        assert download.status_code == status.HTTP_200_OK
        assert download.content == FILE_CONTENT

    def test_bound_file_forbidden_for_foreign_roles(self, client, keycloak_mock):
        """Файл, привязанный к vip_user, недоступен даже admin — роли не пересекаются."""
        uploader = vip_token(client, keycloak_mock)
        response = _send_with_files(client, uploader, bind_to_roles=True)
        chat_id = response.json()["chat_id"]
        messages = client.get(
            CHAT_MESSAGES_PATH_TEMPLATE.format(chat_id=chat_id),
            headers=bearer_headers(uploader),
        ).json()["messages"]
        file_id = _file_id_for(messages, chat_id, "notes")

        admin = self._admin_token(client, keycloak_mock)
        download = client.get(
            CHAT_FILES_PATH_TEMPLATE.format(file_id=file_id),
            headers=bearer_headers(admin),
        )

        assert download.status_code == status.HTTP_403_FORBIDDEN

    def test_public_file_downloadable_by_any_chat_role(self, client, keycloak_mock):
        """Без bind_to_roles файл публичен: скачивает любая роль с доступом к чату."""
        uploader = vip_token(client, keycloak_mock)
        response = _send_with_files(client, uploader)
        chat_id = response.json()["chat_id"]
        messages = client.get(
            CHAT_MESSAGES_PATH_TEMPLATE.format(chat_id=chat_id),
            headers=bearer_headers(uploader),
        ).json()["messages"]
        file_id = _file_id_for(messages, chat_id, "notes")

        admin = self._admin_token(client, keycloak_mock)
        download = client.get(
            CHAT_FILES_PATH_TEMPLATE.format(file_id=file_id),
            headers=bearer_headers(admin),
        )

        assert download.status_code == status.HTTP_200_OK


class TestChatUploadLimits:
    """Ревью MR-2, п.4: лимиты публикуются для фронтенда, превышение
    отвечает 413 с понятной причиной (а не обрывом соединения)."""

    LIMITS_PATH = "/api/v1/chat/limits"

    def test_limits_available_to_any_authenticated_user(self, client, keycloak_mock):
        """Подписка не нужна: лимиты фронт показывает до отправки сообщения."""
        token = login(client, keycloak_mock)

        response = client.get(self.LIMITS_PATH, headers=bearer_headers(token))

        assert response.status_code == status.HTTP_200_OK
        body = response.json()
        assert body["max_files_per_message"] == 10
        assert body["max_file_size_bytes"] == 20 * 1024 * 1024
        assert body["max_request_size_bytes"] == 220 * 1024 * 1024

    def test_limits_require_authentication(self, client):
        response = client.get(self.LIMITS_PATH)

        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    def test_too_many_files_rejected_with_reason(self, client, keycloak_mock):
        token = vip_token(client, keycloak_mock)
        files = [("file", (f"f{i}.txt", b"x", "text/plain")) for i in range(11)]

        response = _send_with_files(client, token, files=files)

        assert response.status_code == status.HTTP_413_REQUEST_ENTITY_TOO_LARGE
        assert "максимум 10" in response.json()["detail"]
