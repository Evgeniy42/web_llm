from dataclasses import dataclass, field


@dataclass(frozen=True)
class ChunkEntity:
    """Фрагмент документа, готовый к записи в векторное хранилище.

    Контракт метаданных чанка (payload в Qdrant). План, п.3: добавлено
    поле allowed_roles — RBAC-доступ к документу. Пустое множество =
    документ доступен любой роли. Точки, записанные до п.3, не имеют
    поля в payload — хранилище читает его как пустое (публичный доступ),
    поэтому миграция коллекции не требуется.
    """

    doc_id: str
    # Порядковый номер чанка внутри документа; начинается с 0.
    # На этапе 2 документ = одна строка = один чанк с индексом 0;
    # чанкер на этапе 3-4 будет нарезать документы на много чанков.
    chunk_index: int
    # Источник: имя файла/заголовок, откуда взят чанк (для цитирования в ответе)
    source: str
    content: str
    # Роли, которым доступен документ; пусто — доступен любой роли.
    allowed_roles: frozenset[str] = field(default_factory=frozenset)

    def is_accessible(self, roles: frozenset[str]) -> bool:
        """Проверяет RBAC-доступ: публичный документ открыт всем,
        остальные — только пересечению ролей."""
        return not self.allowed_roles or bool(self.allowed_roles & roles)
