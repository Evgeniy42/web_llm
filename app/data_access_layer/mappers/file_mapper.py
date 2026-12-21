from app.across_layers.entities.file_entity import FileEntity
from app.data_access_layer.models.file_model import FileModel


def file_model_to_entity(model: FileModel) -> FileEntity:
    return FileEntity(
        doc_id=model.doc_id,
        filename=model.filename,
        content_type=model.content_type,
        size_bytes=model.size_bytes,
        content=model.content,
        created_at=model.created_at,
        allowed_roles=frozenset(model.allowed_roles or ()),
    )
