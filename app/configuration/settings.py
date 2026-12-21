from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    db_user: str = "web_llm"
    db_password: str = "web_llm"
    db_name: str = "web_llm"
    db_host: str = "localhost"
    db_port: int = 5432
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    # Origin'ы, которым разрешены cross-origin запросы:
    # 5173 — dev-сервер Vite, 8090 — фронтенд в Docker
    allowed_origins: list[str] = ["http://localhost:5173", "http://localhost:8090"]
    # Адрес фронтенда: callback входа редиректит браузер сюда после создания сессии
    frontend_url: str = "http://localhost:5173"
    # Keycloak: хранит пароли и роли, доступен только серверной части
    keycloak_url: str = "http://localhost:8080"
    keycloak_realm: str = "web-llm"
    keycloak_client_id: str = "web-llm-backend"
    # Секрет клиента Keycloak: обязателен, дефолта нет — задаётся через окружение/.env
    keycloak_client_secret: str
    # Аудитория Web LLM API: backend принимает только JWT с этим значением в claim aud
    # (добавляется client scope'ом web-llm-api в realm, см. keycloak/realm-web-llm.json)
    keycloak_api_audience: str = "web-llm-api"
    # Публичный адрес Keycloak, доступный браузеру (редирект на страницу входа).
    # Отличается от keycloak_url: backend ходит в Keycloak по внутренней docker-сети
    keycloak_public_url: str = "http://localhost:8080"
    # Единый callback backend'а, куда Keycloak возвращает браузер после входа
    # (форма Keycloak и Google); должен быть в Valid Redirect URIs клиента Keycloak
    keycloak_redirect_uri: str = "http://localhost:8000/api/v1/user/login/callback"
    # Alias identity provider'а Google в Keycloak (kc_idp_hint)
    google_idp_alias: str = "google"
    # Embedding-сервис (llama.cpp): OpenAI-совместимый /v1/embeddings.
    # Для app в docker-compose переопределяется на http://embeddings:8080
    embedding_url: str = "http://localhost:8081"
    # Имя модели в alias llama-server (поле model в запросе /v1/embeddings)
    embedding_model: str = "qwen3-embedding-0.6b"
    # Размерность вектора Qwen3-Embedding-0.6B: используется при создании
    # коллекции в Qdrant (этап 2) и для самопроверки ответа сервиса
    embedding_dim: int = 1024
    # Таймаут HTTP-клиента эмбеддингов: пакетная обработка всех чанков
    # документа (первый запрос после старта llama-server — с прогревом)
    # может занять больше минуты. Поднимается через EMBEDDING_TIMEOUT.
    embedding_timeout: float = Field(default=60.0, ge=10.0, le=3600.0)
    # Qdrant (REST API). Для app в docker-compose переопределяется на http://qdrant:6333
    qdrant_url: str = "http://localhost:6333"
    # Ключ доступа к API Qdrant. Пустой — без ключа (локальный Qdrant
    # без авторизации); в docker-compose пробрасывается QDRANT_API_KEY,
    # совпадающий с ключом контейнера qdrant
    qdrant_api_key: str = ""
    # Имя коллекции чанков документов
    qdrant_collection: str = "rag_chunks"
    # Внутренний микросервис конвертации документов (docling-service).
    # Порт не публикуется наружу; в docker-compose переопределяется на
    # http://docling-service:8082
    docling_service_url: str = "http://localhost:8082"
    # Таймаут ожидания конвертации: обработка большого скана на CPU
    # (десятки страниц, OCR) занимает минуты — HTTP-клиент ждёт столько же.
    # Поднимается через DOCLING_SERVICE_TIMEOUT, если документы ещё крупнее.
    docling_service_timeout: float = Field(default=300.0, ge=10.0, le=3600.0)
    # Чанкинг Markdown (этап 4). Токены считает настоящий токенайзер модели
    # (/tokenize llama-server), поэтому min/max — в токенах модели.
    # min_tokens — цель (короткий раздел не растягивается чужим текстом),
    # max_tokens — жёсткий предел. overlap_ratio — перекрытие соседних
    # чанков, доля от длины предыдущего чанка (плановые 10–15%).
    rag_chunk_min_tokens: int = Field(default=300, ge=50)
    rag_chunk_max_tokens: int = Field(default=800, ge=100)
    rag_chunk_overlap_ratio: float = Field(default=0.12, gt=0.0, le=0.5)
    # Векторный поиск чанков (этап 5): сколько ближайших чанков берётся
    # в контекст по умолчанию (можно переопределить per-request).
    rag_search_top_k: int = Field(default=5, ge=1, le=50)
    # Генеративная модель (этап 6): OpenAI-совместимый API через туннель AItunnel.
    # Токен берётся из .env (LLM_API_KEY); без него клиент не создаётся —
    # впишите свой токен с https://aitunnel.ru.
    llm_api_key: str = ""
    llm_base_url: str = "https://api.aitunnel.ru/v1/"
    llm_model: str = "~z-ai/glm-latest"
    # История диалога (план, п.1): сколько последних сообщений чата попадает
    # в контекст LLM полностью; более ранние — в сжатом виде
    chat_history_recent_messages: int = Field(default=10, ge=1, le=100)
    # Сжатая история (MR-2): потолок количества старых сообщений в промпте.
    # Суммарный размер истории ограничивает токенный бюджет (ниже)
    chat_history_max_old_messages: int = Field(default=30, ge=0, le=200)
    # Общий токенный бюджет системного промпта (MR-2): системные правила +
    # история диалога + чанки + текущее сообщение должны влезать в окно
    # контекста LLM — сборка ведётся от новых сообщений к старым
    llm_prompt_token_budget: int = Field(default=32768, ge=4096)
    # Резерв под ответ модели: вычитается из бюджета промпта
    llm_answer_reserve_tokens: int = Field(default=4096, ge=512)
    # Файлы в сообщении чата (план, п.5): ограничения пачки — защита от
    # случайной загрузки гигантских объёмов (байты лежат в PostgreSQL BYTEA)
    chat_max_files_per_message: int = Field(default=10, ge=1, le=50)
    chat_max_file_size_bytes: int = Field(default=20 * 1024 * 1024, ge=1)
    # Общий лимит суммарного размера вложений одного запроса (ревью MR-2,
    # п.4): nginx фронтенда режет весь запрос по client_max_body_size — бэкенд
    # проверяет ту же границу до чтения файлов, чтобы отказ был с понятной
    # причиной (413 + detail), а не обрывом соединения. Значение должно быть
    # не больше client_max_body_size фронта (рекомендация: ~max_files ×
    # max_file_size + запас под multipart-оверхед)
    chat_max_request_size_bytes: int = Field(default=220 * 1024 * 1024, ge=1)

    @model_validator(mode="after")
    def _check_chunk_bounds(self) -> "Settings":
        if self.rag_chunk_min_tokens >= self.rag_chunk_max_tokens:
            raise ValueError("rag_chunk_min_tokens должно быть меньше rag_chunk_max_tokens")
        return self
