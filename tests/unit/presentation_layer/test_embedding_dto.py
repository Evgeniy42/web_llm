"""Юнит-тесты DTO загрузки документов: RBAC-поле allowed_roles (план, п.3)."""

import io

import pytest
from fastapi import UploadFile
from pydantic import ValidationError

from app.presentation_layer.dto.embedding_dto import IngestRequestDTO


def make_upload(filename: str = "doc.pdf") -> UploadFile:
    return UploadFile(file=io.BytesIO(b"fake"), filename=filename)


def make_dto(**kwargs) -> IngestRequestDTO:
    kwargs.setdefault("file", make_upload())
    return IngestRequestDTO(**kwargs)


class TestAllowedRolesValidation:
    def test_roles_absent_means_public_document(self):
        dto = make_dto()
        assert dto.allowed_roles is None

    def test_known_roles_accepted(self):
        dto = make_dto(allowed_roles=["accountant", "lawyer"])
        assert dto.allowed_roles == ["accountant", "lawyer"]

    def test_unknown_role_rejected(self):
        with pytest.raises(ValidationError, match="Неизвестные роли: director"):
            make_dto(allowed_roles=["director"])

    def test_empty_strings_dropped(self):
        # Пустое значение поля формы (allowed_roles=) — не роль, а «пустое поле»
        dto = make_dto(allowed_roles=["", "  ", "lawyer"])
        assert dto.allowed_roles == ["lawyer"]

    def test_only_empty_strings_means_public_document(self):
        dto = make_dto(allowed_roles=["", "  "])
        assert dto.allowed_roles == []
