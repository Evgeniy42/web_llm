from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from tests.config import IntegrationTestSettings
from tests.integration.conftest import run_flyway


def _sync_engine(test_settings: IntegrationTestSettings):
    """Синхронный engine: драйвер psycopg_async заменяется на синхронный psycopg."""
    url = make_url(test_settings.database_url.get_secret_value())
    sync_url = url.set(drivername="postgresql+psycopg").render_as_string(hide_password=False)
    return create_engine(sync_url)


class TestMigrations:
    def test_flyway_creates_schema(self, test_settings):
        result = run_flyway(test_settings)
        assert result.returncode == 0, f"Flyway failed: {result.stderr or result.stdout}"

        engine = _sync_engine(test_settings)
        with engine.connect() as conn:
            result = conn.execute(text(
                "SELECT table_name FROM information_schema.tables WHERE table_schema='public'"
            ))
            tables = [row[0] for row in result]
            assert "user" in tables
            assert "flyway_schema_history" in tables
        engine.dispose()

    def test_flyway_idempotent(self, test_settings):
        """Повторный запуск flyway не должен падать."""
        result = run_flyway(test_settings)
        assert result.returncode == 0

    def test_user_table_columns(self, test_settings):
        engine = _sync_engine(test_settings)
        with engine.connect() as conn:
            result = conn.execute(text(
                "SELECT column_name, data_type, character_maximum_length, is_nullable "
                "FROM information_schema.columns "
                "WHERE table_name='user' ORDER BY ordinal_position"
            ))
            columns = {row[0]: row for row in result}

            assert "id" in columns
            assert "username" in columns
            assert "email" in columns
            # Пароли хранятся в Keycloak; в таблице — только ссылка на пользователя Keycloak
            assert "password" not in columns
            assert "keycloak_id" in columns

            assert columns["username"][2] == 50  # VARCHAR(50)
            assert columns["email"][2] == 255  # VARCHAR(255)
            assert columns["keycloak_id"][2] == 36  # VARCHAR(36)
            assert columns["username"][3] == "NO"  # NOT NULL
            assert columns["keycloak_id"][3] == "NO"  # NOT NULL
        engine.dispose()

    def test_user_table_unique_constraints(self, test_settings):
        engine = _sync_engine(test_settings)
        with engine.connect() as conn:
            result = conn.execute(text(
                "SELECT indexname FROM pg_indexes WHERE tablename='user'"
            ))
            indexes = [row[0] for row in result]
            assert "idx_user_email" in indexes
            assert "idx_user_keycloak_id" in indexes
            assert "idx_user_username" not in indexes
        engine.dispose()

    def test_chats_and_messages_tables_exist(self, test_settings):
        """Миграция V4: таблицы истории диалогов (план, п.1)."""
        engine = _sync_engine(test_settings)
        with engine.connect() as conn:
            tables = [row[0] for row in conn.execute(text(
                "SELECT table_name FROM information_schema.tables WHERE table_schema='public'"
            ))]
            assert "chats" in tables
            assert "messages" in tables
        engine.dispose()

    def test_chats_table_columns(self, test_settings):
        engine = _sync_engine(test_settings)
        with engine.connect() as conn:
            columns = {row[0]: row for row in conn.execute(text(
                "SELECT column_name, data_type, is_nullable "
                "FROM information_schema.columns "
                "WHERE table_name='chats' ORDER BY ordinal_position"
            ))}
            assert list(columns) == ["chat_id", "user_id", "title", "updated_at"]
            assert columns["title"][0] == "title"
            assert columns["user_id"][2] == "NO"  # NOT NULL
        engine.dispose()

    def test_messages_table_columns(self, test_settings):
        engine = _sync_engine(test_settings)
        with engine.connect() as conn:
            columns = {row[0]: row for row in conn.execute(text(
                "SELECT column_name, data_type, is_nullable "
                "FROM information_schema.columns "
                "WHERE table_name='messages' ORDER BY ordinal_position"
            ))}
            assert list(columns) == ["message_id", "chat_id", "role", "content", "created_at"]
            assert columns["content"][1] == "jsonb"
            assert columns["role"][2] == "NO"  # NOT NULL
        engine.dispose()
