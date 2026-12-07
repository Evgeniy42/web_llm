# Нагрузочное тестирование RAG (план, п.2)

Изолированный docker-compose стек: приложение собирается, загружается детерминированный
корпус документов, прогоняется `questions.csv` (100 вопросов) по значениям
`top_k` ∈ {5, 10, 20, 30}. Генеративная модель заменена заглушкой **llm-stub**,
которая эхом возвращает системный промпт — так нагружается RAG-поиск, а не генерация.

По каждому `top_k` считается:

- **e2e-латентность** `POST /api/v1/chat/send` (приложение целиком: история чата в Postgres,
  поиск, сборка промпта, запись в БД): mean / p50 / p95 / max
- **recall@k** — доля ожидаемых документов, чей `source` встретился в топ-k чанках
  (тонкий канал: тот же вопрос напрямую в embeddings → Qdrant, без app)
- **hit@k** — доля вопросов, где найден хотя бы один ожидаемый документ

## Запуск

```bash
cd tests/load

# 1. Подготовить questions.csv (см. ниже) — файл уже есть как заглушка с 1 строкой

# 2. Полный прогон (подъём, seed, ingest, цикл по top_k):
./run_load_test.sh

# Только часть top_k:
TOP_KS="5 10" ./run_load_test.sh

# Окружение уже поднято и корпус загружен — только прогон:
SKIP_INGEST=1 TOP_KS="20" ./run_load_test.sh

# Ручной режим (эквивалент шагов скрипта):
docker compose --env-file ../../.env -f docker-compose.load.yml -p web-llm-load \
  up -d --build --wait load-db load-keycloak-db load-keycloak qdrant embeddings docling-service llm-stub
docker compose --env-file ../../.env -f docker-compose.load.yml -p web-llm-load run --rm runner seed
docker compose --env-file ../../.env -f docker-compose.load.yml -p web-llm-load up -d --wait app
docker compose --env-file ../../.env -f docker-compose.load.yml -p web-llm-load run --rm runner ingest
RAG_SEARCH_TOP_K=5 docker compose ... up -d --force-recreate --wait app
docker compose ... run --rm runner run --top-k 5
```

Секреты (`KEYCLOAK_CLIENT_SECRET` и др.) берутся из корневого `.env` (`--env-file ../../.env`).

## Подготовка questions.csv

Формат (`tests/load/questions.csv`, UTF-8, разделитель — запятая):

```csv
id,question,expected_doc_ids
1,Сколько составляют суточные при однодневной командировке?,polozhenie_o_komandirovkah__v1
2,Кто отвечает за пожарную безопасность офиса и где искать первичные средства пожаротушения?,instrukciya_po_okhrane_truda__v2;instrukciya_po_okhrane_truda__v3
```

- `expected_doc_ids` — **названия документов** (slug из каталога корпуса без `.md`;
  для реальных файлов — имя файла без расширения, например `prodazhka_sales_report_q3_2026`);
  несколько документов разделяются `;`.
- В индекс кроме мок-корпуса грузятся все файлы из `test_docs/prodazhka` (9 реальных
  документов: pdf/docx/xlsx/txt) — **первыми**; следом 9 синтетических xlsx: каждый из
  трёх генераторов `tests/load/runner/rand_docs/*.py` запускается 3 раза (файлы
  `rand_deals_report_{1..3}.xlsx`, `rand_client_payments_{1..3}.xlsx`,
  `rand_company_expenses_{1..3}.xlsx`, по 1000 случайных строк каждый); замыкают
  36 мок-файлов. Каталог корпуса (`results/corpus_catalog.txt`, пишется командой
  `ingest`) содержит все три группы.
- Список документов корпуса получают так: `./run_load_test.sh` выполняет `ingest` и пишет
  `results/corpus_catalog.txt`, либо вручную: `... run --rm runner catalog` (генерация корпуса
  без загрузки в RAG). Корпус детерминирован: 12 шаблонов × 3 варианта = 36 файлов,
  содержимое стабильно между перегенерациями.

## Результаты

`tests/load/results/` (в `.gitignore`):

- `corpus_catalog.txt` — каталог корпуса (slug, заголовок, число чанков, начало текста)
- `details_topk{N}.csv` — построчно: id, e2e_ms, expected, found, recall, hit
- `summary.json` — сводка по каждому прогнанному top_k: латентность (mean/p50/p95/max),
  recall_mean, hit_rate, wall time

## Важные детали

- **Volumes сохраняются между запусками**: Qdrant-индекс и корпус живут между фазами
  top_k и между перезапусками скрипта. Полный сброс: `docker compose ... down -v`.
- `app` пересоздаётся на каждую фазу с новым `RAG_SEARCH_TOP_K` (переменная окружения
  читается приложением при старте).
- LLM-заглушка: `llm_stub/` (FastAPI, OpenAI-совместимый `POST /v1/chat/completions`,
  возвращает системный промпт как «ответ»).
- Авторизация: раннер сам включает direct grant у клиента Keycloak, создаёт `load_admin`
  (роль `admin`, для `/api/v1/rag/embed`) и `load_user` (роль `vip_user`, для чата),
  сидирует локальный профиль в Postgres (иначе `/api/v1/chat/send` отвечает 401).
- Порты наружу не публикуются — всё внутри compose-сети.
- `docling-service` в load-окружении стартует с `VISION_ENABLED=false`: vision-маршрут
  (Qwen2-VL для изображений и PDF) требует отдельного сервиса, который в стеке не
  поднят — изображения и PDF конвертируются через Docling. URL vision-сервиса и флаг
  переопределяются env (`VISION_SERVICE_URL`, `VISION_ENABLED`), дефолтное поведение
  основного стека не меняется.
