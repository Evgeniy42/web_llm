from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True, slots=True)
class FileEntity:
    """Файл, загруженный через чат (план, п.5): исходные байты для скачивания.

    doc_id — единый идентификатор файла на всех слоях: первичный ключ
    таблицы files, doc_id чанков в Qdrant и file_id в jsonb сообщений
    истории чата. Совпадение имён у разных пользователей намеренно даёт
    один doc_id: повторная загрузка перезаписывает и байты, и чанки
    (договорённость по п.5, изоляция по владельцу не требуется).
    """

    doc_id: str
    filename: str
    content_type: str
    size_bytes: int
    content: bytes
    created_at: datetime = field(compare=False)
