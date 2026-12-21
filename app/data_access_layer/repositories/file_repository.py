from advanced_alchemy.repository import SQLAlchemyAsyncRepository
from sqlalchemy.ext.asyncio import AsyncSession

from app.across_layers.entities.file_entity import FileEntity
from app.application_layer.contracts.service_contracts.file_repository_protocol import (
    FileRepositoryProtocol,
)
from app.data_access_layer.mappers.file_mapper import file_model_to_entity
from app.data_access_layer.models.file_model import FileModel


class FileRepository(SQLAlchemyAsyncRepository[FileModel], FileRepositoryProtocol):
    model_type = FileModel
    count_with_window_function = False

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session=session, auto_commit=False, wrap_exceptions=False)

    async def save_file(self, file: FileEntity) -> FileEntity:
        """Upsert по doc_id: повторная загрузка файла с тем же именем
        перезаписывает и байты, и метаданные (договорённость по п.5)."""
        model = await self.session.get(FileModel, file.doc_id)
        roles = sorted(file.allowed_roles)
        if model is None:
            model = FileModel(
                doc_id=file.doc_id,
                filename=file.filename,
                content_type=file.content_type,
                size_bytes=file.size_bytes,
                content=file.content,
                allowed_roles=roles,
            )
            self.session.add(model)
        else:
            model.filename = file.filename
            model.content_type = file.content_type
            model.size_bytes = file.size_bytes
            model.content = file.content
            model.allowed_roles = roles
        await self.session.flush()
        await self.session.refresh(model)
        return file_model_to_entity(model)

    async def get_file(self, doc_id: str) -> FileEntity | None:
        model = await self.session.get(FileModel, doc_id)
        return file_model_to_entity(model) if model else None
