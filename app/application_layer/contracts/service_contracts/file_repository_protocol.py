from typing import Protocol

from app.across_layers.entities.file_entity import FileEntity


class FileRepositoryProtocol(Protocol):
    """Хранилище исходных байтов файлов, загруженных через чат (план, п.5).

    doc_id — единый идентификатор файла (см. FileEntity): повторная
    запись с тем же doc_id перезаписывает файл.
    """

    async def save_file(self, file: FileEntity) -> FileEntity:
        """Сохраняет файл; при совпадении doc_id перезаписывает существующий."""
        ...

    async def get_file(self, doc_id: str) -> FileEntity | None:
        """Возвращает файл по doc_id или None, если его нет."""
        ...
