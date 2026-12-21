"""Юнит-тесты маппера FileModel -> FileEntity (план, п.5)."""

from datetime import UTC, datetime

from app.data_access_layer.mappers.file_mapper import file_model_to_entity
from app.data_access_layer.models.file_model import FileModel


def test_file_model_mapped_to_entity():
    model = FileModel(
        doc_id="report",
        filename="report.pdf",
        content_type="application/pdf",
        size_bytes=4,
        content=b"%PDF",
        created_at=datetime(2026, 12, 3, tzinfo=UTC),
        allowed_roles=["accountant", "lawyer"],
    )

    entity = file_model_to_entity(model)

    assert entity.doc_id == "report"
    assert entity.filename == "report.pdf"
    assert entity.content_type == "application/pdf"
    assert entity.size_bytes == 4
    assert entity.content == b"%PDF"
    assert entity.created_at == model.created_at
    # RBAC-роли файла (ревью MR-2, п.1): список из БД -> frozenset
    assert entity.allowed_roles == frozenset({"accountant", "lawyer"})


def test_entity_defaults_to_public_access():
    """Поле allowed_roles появилось в миграции V6: значение по умолчанию —
    пустой массив, такие файлы публичны (скачиваются любой ролью с доступом к чату)."""
    model = FileModel(
        doc_id="report",
        filename="report.pdf",
        content_type="application/pdf",
        size_bytes=4,
        content=b"%PDF",
        created_at=datetime(2026, 12, 3, tzinfo=UTC),
    )

    entity = file_model_to_entity(model)

    assert entity.allowed_roles == frozenset()
    assert entity.is_accessible(frozenset({"vip_user"}))
    assert entity.is_accessible(frozenset())  # пустые роли у гостя — публичный файл доступен
