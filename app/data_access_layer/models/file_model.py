from datetime import datetime

from sqlalchemy import BigInteger, DateTime, LargeBinary, String, func, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.data_access_layer.models.base import BaseORMModel


class FileModel(BaseORMModel):
    """ORM-модель таблицы files: исходные байты файлов из чата.

    doc_id — первичный ключ (= file_id истории чата и doc_id чанков
    Qdrant, см. миграцию V5). Повторная загрузка файла с тем же именем
    перезаписывает строку (upsert в FileRepository).
    """

    __tablename__ = "files"

    doc_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    content_type: Mapped[str] = mapped_column(String(255), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # Роли, которым доступен файл (ревью MR-2, п.1): дублирует allowed_roles
    # чанков Qdrant, чтобы скачивание применяло тот же RBAC-предикат, что
    # и поиск. Пустой массив — публичный файл (миграция V6).
    allowed_roles: Mapped[list[str]] = mapped_column(
        ARRAY(String(64)), nullable=False, server_default=text("'{}'")
    )
