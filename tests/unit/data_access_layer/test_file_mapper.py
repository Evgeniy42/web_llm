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
    )

    entity = file_model_to_entity(model)

    assert entity.doc_id == "report"
    assert entity.filename == "report.pdf"
    assert entity.content_type == "application/pdf"
    assert entity.size_bytes == 4
    assert entity.content == b"%PDF"
    assert entity.created_at == model.created_at
