from datetime import datetime
from typing import Annotated, Literal

from fastapi import UploadFile
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

MessageStr = Annotated[str, StringConstraints(min_length=1, max_length=2000)]


# --- Контент сообщения (jsonb) ---

class TextContentDTO(BaseModel):
    """Текстовое сообщение."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["text"] = "text"
    text: str = Field(min_length=1, description="Текст сообщения")


class FileContentDTO(BaseModel):
    """Файл, прикреплённый к сообщению (план, п.5).

    file_id — идентификатор документа в векторной БД (doc_id: имя файла
    без расширения); по нему чанки файла можно найти повторной загрузкой
    или удалением. Содержимое файла в чате не хранится — только ссылка:
    контекст файла уходит в промпт сразу, а в векторной БД документ
    доступен после фоновой индексации.
    """

    model_config = ConfigDict(extra="forbid")

    type: Literal["file"] = "file"
    file_id: str = Field(description="Идентификатор документа в векторной БД (doc_id)")
    filename: str | None = Field(default=None, description="Исходное имя файла")


MessageContentDTO = Annotated[
    TextContentDTO | FileContentDTO, Field(discriminator="type")
]


# --- Запросы и ответы чата ---

class ChatRequestDTO(BaseModel):
    """Multipart-форма отправки сообщения в чат (план, п.5: файлы).

    Файлы объявлены полем модели — в FastAPI 0.115 смешение отдельных
    UploadFile-параметров и Form-модели не работает (см. IngestRequestDTO).
    Клиент передаёт повторяющееся поле формы `file` — FastAPI собирает его
    в список `files`. Отправка без файлов — обычная form-форма.

    RBAC (план, п.3+п.5): bind_to_roles включает привязку индексируемых
    файлов к ролям пользователя. Сами роли читаются только из
    валидированного JWT на сервере — клиент флагом лишь разрешает привязку.
    """

    model_config = ConfigDict(extra="forbid")

    message: MessageStr = Field(description="Текст сообщения, 1-2000 символов")
    chat_id: int | None = Field(
        default=None,
        description="ID существующего чата; null/отсутствует — создаётся новый чат",
    )
    file: list[UploadFile] | None = Field(
        default=None,
        description=(
            "Файлы, прикреплённые к сообщению: повторяющееся поле формы "
            "file собирается в список"
        ),
    )
    bind_to_roles: bool = Field(
        default=False,
        description=(
            "Привязать файлы к ролям пользователя из JWT: true — файлы в "
            "векторной БД доступны только пересечению ролей токена; "
            "false/не передано — любой роли"
        ),
    )


class ChatResponseDTO(BaseModel):
    """Ответ чата на сообщение пользователя."""

    model_config = ConfigDict(from_attributes=True)

    response: str = Field(description="Сгенерированный текст ответа")
    chat_id: int | None = Field(
        default=None,
        description="ID чата, в который записан диалог; null — отказ без подписки",
    )


class ChatUploadLimitsDTO(BaseModel):
    """Лимиты загрузки вложений чата (ревью MR-2, п.4).

    Публичные значения из настроек: фронтенд показывает причину отказа ДО
    отправки и не теряет черновик. Общий лимит запроса согласован с
    client_max_body_size nginx фронтенда — запрос больше этой границы
    получит 413 с понятным detail, а не обрыв соединения.
    """

    max_files_per_message: int = Field(description="Максимум файлов в одном сообщении")
    max_file_size_bytes: int = Field(description="Максимальный размер одного файла, байт")
    max_request_size_bytes: int = Field(
        description="Максимум суммарного размера вложений запроса, байт"
    )


# --- История диалогов ---

class ChatSummaryDTO(BaseModel):
    """Чат в списке диалогов пользователя."""

    model_config = ConfigDict(from_attributes=True)

    chat_id: int
    title: str = Field(description="Название чата")
    updated_at: datetime = Field(description="Время последнего сообщения")


class ChatCreateDTO(BaseModel):
    """Запрос на создание чата."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="Новый чат", max_length=255, description="Название чата")


class MessageDTO(BaseModel):
    """Сообщение диалога."""

    model_config = ConfigDict(from_attributes=True)

    message_id: int
    role: Literal["user", "assistant"] = Field(description="Автор: пользователь или модель")
    content: MessageContentDTO = Field(description="Содержимое: текст или файл")
    created_at: datetime


class ChatMessagesResponseDTO(BaseModel):
    """История сообщений чата."""

    chat_id: int
    messages: list[MessageDTO]
