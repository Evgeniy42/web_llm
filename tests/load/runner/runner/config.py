"""Настройки раннера нагрузочного теста: всё через переменные окружения compose."""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class RunnerConfig:
    app_url: str
    keycloak_url: str
    keycloak_realm: str
    keycloak_client_id: str
    keycloak_client_secret: str
    keycloak_admin: str
    keycloak_admin_password: str
    embedding_url: str
    embedding_model: str
    qdrant_url: str
    qdrant_collection: str
    app_db_dsn: str
    questions_path: str = "/work/questions.csv"
    corpus_dir: str = "/work/corpus"
    results_dir: str = "/work/results"
    # Реальные документы, которые грузятся в RAG перед мок-корпусом
    extra_docs_dir: str = "/work/extra_docs"
    # Пользователи, создаваемые seed-командой в load-окружении Keycloak
    admin_username: str = "load_admin"
    admin_password: str = "load-admin-pass"
    user_username: str = "load_user"
    user_password: str = "load-user-pass"

    @classmethod
    def from_env(cls) -> "RunnerConfig":
        def required(name: str) -> str:
            value = os.environ.get(name)
            if not value:
                raise RuntimeError(f"Переменная окружения {name} не задана")
            return value

        return cls(
            app_url=required("APP_URL"),
            keycloak_url=required("KEYCLOAK_URL"),
            keycloak_realm=os.environ.get("KEYCLOAK_REALM", "web-llm"),
            keycloak_client_id=os.environ.get("KEYCLOAK_CLIENT_ID", "web-llm-backend"),
            keycloak_client_secret=required("KEYCLOAK_CLIENT_SECRET"),
            keycloak_admin=os.environ.get("KEYCLOAK_ADMIN", "admin"),
            keycloak_admin_password=os.environ.get("KEYCLOAK_ADMIN_PASSWORD", "admin"),
            embedding_url=required("EMBEDDING_URL"),
            embedding_model=os.environ.get("EMBEDDING_MODEL", "qwen3-embedding-0.6b"),
            qdrant_url=required("QDRANT_URL"),
            qdrant_collection=os.environ.get("QDRANT_COLLECTION", "rag_chunks"),
            app_db_dsn=required("APP_DB_DSN"),
        )
