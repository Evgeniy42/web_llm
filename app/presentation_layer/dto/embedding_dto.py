from typing import Annotated

from fastapi import UploadFile
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.across_layers.roles import ALL_ROLES

DocIdStr = Annotated[str, StringConstraints(min_length=1, max_length=128)]
# Минимальная длина не задана намеренно: пустые значения поля формы
# (allowed_roles=) фильтрует валидатор модели как «пустое поле»
RoleStr = Annotated[str, StringConstraints(max_length=50)]


# Стандартные сообщения итога загрузки: источник истины для ответа и хэндлеров
INGEST_SUCCESS_MESSAGE = "Файл успешно загрузился на сервер"
INGEST_ERROR_MESSAGE = "Произошла ошибка. Файл не был загружен в базу данных"


class IngestRequestDTO(BaseModel):
    """Multipart-форма загрузки документа: файл + опциональные поля.

    Файл объявлен полем модели — в FastAPI 0.115 смешение отдельного
    UploadFile-параметра и Form-модели не работает, а модель с файлом
    внутри парсится корректно.

    RBAC (план, п.3): allowed_roles — повторяющееся поле формы с ролями,
    которым будет доступен документ. Не передано или пустое значение —
    документ доступен любой роли.
    """

    model_config = ConfigDict(extra="forbid")

    file: UploadFile = Field(description="Файл документа любого поддерживаемого формата")
    doc_id: DocIdStr | None = Field(
        default=None,
        description="Идентификатор документа; по умолчанию — имя файла без расширения",
    )
    allowed_roles: list[RoleStr] | None = Field(
        default=None,
        description=(
            "Роли, которым доступен документ (повторяющееся поле формы); "
            "не передано/пусто — доступен любой роли"
        ),
    )

    @field_validator("allowed_roles")
    @classmethod
    def _validate_roles(cls, value: list[str] | None) -> list[str] | None:
        """Отсекает пустые значения поля и проверяет роли по белому списку.

        Опечатка в имени роли иначе молча превратила бы документ в
        недоступный никому (allowed_roles не пересекается ни с чем).
        """
        if value is None:
            return None
        roles = [role.strip() for role in value if role.strip()]
        unknown = sorted(set(roles) - ALL_ROLES)
        if unknown:
            raise ValueError(f"Неизвестные роли: {', '.join(unknown)}")
        return roles


class IngestResponseDTO(BaseModel):
    """Результат загрузки документа в векторное хранилище.

    При ошибке обработки (сервис конвертации, эмбеддинги, Qdrant) тело
    ответа всё равно это DTO: success=False и стандартное сообщение,
    детали — в логах сервера. См. хэндлеры в http_exception_handlers.

    Этап 4: документ нарезается на чанки, поэтому вместо одиночного
    point_id в ответе число записанных чанков (chunks_count). Точки
    чанков имеют детерминированные id: uuid5(doc_id, chunk_index).
    """

    model_config = ConfigDict(from_attributes=True)

    success: bool = Field(description="Успешна ли загрузка документа в базу")
    message: str = Field(description="Человекочитаемый итог загрузки")
    doc_id: str | None = Field(default=None, description="Идентификатор документа")
    chunks_count: int | None = Field(default=None, description="Число записанных чанков документа")
    format: str | None = Field(default=None, description="Определённый docling формат файла")
