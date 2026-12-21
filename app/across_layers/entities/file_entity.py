from dataclasses import dataclass, field
from datetime import datetime

from app.across_layers.roles import roles_grant_access


@dataclass(frozen=True, slots=True)
class FileEntity:
    """Файл, загруженный через чат (план, п.5): исходные байты для скачивания.

    doc_id — единый идентификатор файла на всех слоях: первичный ключ
    таблицы files, doc_id чанков в Qdrant и file_id в jsonb сообщений
    истории чата. Каждому вложению назначается уникальный doc_id
    (chat_id-имя-uuid, см. ChatService._ingest_attachments): совпадение имён
    у разных чатов не перезаписывает чужие файлы и чанки (ревью MR-2, п.2).

    allowed_roles — роли, которым доступен файл; пусто — любой роли с доступом
    к чату. Дублирует allowed_roles чанков Qdrant, чтобы скачивание применяло
    тот же RBAC-предикат, что и поиск (ревью MR-2, п.1).
    """

    doc_id: str
    filename: str
    content_type: str
    size_bytes: int
    content: bytes
    created_at: datetime = field(compare=False)
    allowed_roles: frozenset[str] = field(default_factory=frozenset, compare=False)

    def is_accessible(self, roles: frozenset[str]) -> bool:
        """Проверяет RBAC-доступ: публичный файл открыт всем, остальные —
        только пересечению ролей (тот же предикат, что у чанков в поиске)."""
        return roles_grant_access(self.allowed_roles, roles)
