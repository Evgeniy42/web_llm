"""Юнит-тесты multipart-формы отправки сообщения чата (план, п.5).

Проверяет парсинг ChatRequestDTO как Form-модели FastAPI: отправка без
файлов (обычная form-форма), с одним файлом и с несколькими файлами
(повторяющееся поле формы file собирается в список). Файлы объявлены
полем модели — в FastAPI 0.115 смешение отдельных UploadFile-параметров
и Form-модели не работает (см. IngestRequestDTO), поэтому регрессия
парсинга закреплена тестом.
"""

from typing import Annotated

import pytest
from fastapi import FastAPI, Form
from fastapi.testclient import TestClient

from app.presentation_layer.dto.chat_dto import ChatRequestDTO

app = FastAPI()


@app.post("/send")
async def send(form: Annotated[ChatRequestDTO, Form()]) -> dict:
    return {
        "message": form.message,
        "chat_id": form.chat_id,
        "files": [f.filename for f in form.file] if form.file else [],
        "bind_to_roles": form.bind_to_roles,
    }


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


class TestChatRequestForm:
    def test_form_without_files(self, client: TestClient):
        response = client.post("/send", data={"message": "Привет!", "chat_id": "5"})

        assert response.status_code == 200
        assert response.json() == {
            "message": "Привет!",
            "chat_id": 5,
            "files": [],
            "bind_to_roles": False,
        }

    def test_form_with_single_file(self, client: TestClient):
        response = client.post(
            "/send",
            data={"message": "Изучи этот файл"},
            files={"file": ("notes.txt", b"file-content", "text/plain")},
        )

        assert response.status_code == 200
        payload = response.json()
        assert payload["files"] == ["notes.txt"]
        assert payload["bind_to_roles"] is False

    def test_form_with_multiple_files(self, client: TestClient):
        response = client.post(
            "/send",
            data={"message": "Сравни файлы"},
            files=[
                ("file", ("a.txt", b"aaa", "text/plain")),
                ("file", ("b.txt", b"bbb", "text/plain")),
            ],
        )

        assert response.status_code == 200
        assert response.json()["files"] == ["a.txt", "b.txt"]

    def test_form_with_files_and_bind_to_roles(self, client: TestClient):
        response = client.post(
            "/send",
            data={"message": "Изучи", "bind_to_roles": "true"},
            files={"file": ("report.pdf", b"%PDF", "application/pdf")},
        )

        assert response.status_code == 200
        assert response.json()["bind_to_roles"] is True

    def test_form_empty_message_rejected(self, client: TestClient):
        response = client.post("/send", data={"message": ""})

        assert response.status_code == 422
