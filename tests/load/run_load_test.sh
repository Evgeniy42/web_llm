#!/usr/bin/env bash
# Нагрузочный прогон RAG (план, п.2): подъём окружения -> seed -> ingest -> цикл по top_k.
#
# ВАЖНО: volumes (Qdrant, корпус) НЕ удаляются между запусками — повторный
# прогон не перезагружает корпус и не теряет индекс. Для чистого старта:
#   docker compose ... down -v
#
# Переменные:
#   TOP_KS="5 10 20 30" — список top_k для прогона (по умолчанию все четыре)
#   SKIP_INGEST=1       — не выполнять seed/ingest (окружение уже готово)
set -euo pipefail

cd "$(dirname "$0")"

COMPOSE="docker compose --env-file ../../.env -f docker-compose.load.yml -p web-llm-load"
TOP_KS="${TOP_KS:-5 10 20 30}"
SKIP_INGEST="${SKIP_INGEST:-1}"

echo "== Подъём инфраструктуры load-окружения =="
$COMPOSE up -d --build --wait \
  load-db load-keycloak-db load-keycloak qdrant embeddings docling-service llm-stub

if [ "$SKIP_INGEST" != "1" ]; then
  echo "== Подъём app (миграции Flyway: без них нет таблиц user/chats/messages) =="
  $COMPOSE up -d --build --wait app

  echo "== Seed (Keycloak: direct grant + пользователи + локальный профиль) =="
  $COMPOSE run --rm runner seed

  echo "== Ingest корпуса (реальные документы + 36 мок-файлов через /api/v1/rag/embed) =="
  $COMPOSE run --rm runner ingest
else
  echo "== SKIP_INGEST=1: seed и ingest пропущены =="
  $COMPOSE up -d --wait app
fi

for k in $TOP_KS; do
  echo "== Фаза top_k=$k: пересоздание app =="
  RAG_SEARCH_TOP_K=$k $COMPOSE up -d --force-recreate --wait app
  echo "== Фаза top_k=$k: прогон questions.csv =="
  $COMPOSE run --rm runner run --top-k "$k"
done

echo "== Готово. Результаты: tests/load/results/ =="
