-- Файлы, загруженные через чат (план, п.5): исходные байты для скачивания.
-- doc_id — единый идентификатор: первичный ключ здесь, doc_id чанков в Qdrant
-- и file_id в jsonb сообщений истории чата. Намеренно НЕ уникален по владельцу:
-- два пользователя с report.pdf получают один doc_id, второй перезаписывает
-- и строку здесь, и чанки в векторной БД (договорённость по п.5).
CREATE TABLE files (
    doc_id VARCHAR(255) PRIMARY KEY,
    filename VARCHAR(512) NOT NULL,
    content_type VARCHAR(255) NOT NULL,
    size_bytes BIGINT NOT NULL,
    content BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
