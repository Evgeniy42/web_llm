"""CLI раннера нагрузочного теста (см. tests/load/README.md).

Субкоманды:
  seed    — подготовить Keycloak (direct grant, пользователи) и локальный профиль
  catalog — сгенерировать корпус и вывести его каталог (без загрузки в RAG)
  ingest  — сгенерировать корпус и загрузить документы через /api/v1/rag/embed
  run     — прогнать questions.csv, замерить e2e и посчитать recall/hit@k
"""

import argparse
import csv
import logging
import sys
import time
from pathlib import Path

import httpx

from runner.config import RunnerConfig
from runner.corpus import generate_corpus
from runner.keycloak_admin import KeycloakAdmin, seed_local_profile
from runner.qdrant_query import SearchProbe
from runner.stats import (
    Timer,
    hit_at_k,
    print_summary,
    recall_at_k,
    summarize,
    update_summary,
    write_details,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("runner")

# Роли: /api/v1/rag/embed — только admin, /api/v1/chat/send — vip_user/admin
ADMIN_ROLES = ["admin"]
USER_ROLES = ["vip_user"]


def cmd_seed(cfg: RunnerConfig) -> None:
    admin = KeycloakAdmin(cfg)
    try:
        admin.enable_direct_grant()
        admin_id, admin_login = admin.ensure_user(cfg.admin_username, cfg.admin_password, ADMIN_ROLES)
        user_id, user_login = admin.ensure_user(cfg.user_username, cfg.user_password, USER_ROLES)
        # Локальный профиль нужен /api/v1/chat/* (сопоставление sub -> user.id)
        token = admin.direct_token(user_login, cfg.user_password)
        seed_local_profile(
            cfg.app_db_dsn,
            username=cfg.user_username,
            email=user_login,
            keycloak_id=user_id,
        )
        logger.info(
            "seed готов: load_admin=%s (%s) load_user=%s (%s), локальный профиль сидирован",
            admin_id, admin_login, user_id, user_login,
        )
    finally:
        admin.close()


def cmd_catalog(cfg: RunnerConfig) -> None:
    catalog = generate_corpus(Path(cfg.corpus_dir))
    _write_catalog(cfg, catalog, chunks=None)
    logger.info("Корпус сгенерирован (%d документов) в %s; загрузка в RAG не выполнялась", len(catalog), cfg.corpus_dir)


def _write_catalog(cfg: RunnerConfig, catalog: list[dict], chunks: dict[str, int] | None) -> None:
    results = Path(cfg.results_dir)
    results.mkdir(parents=True, exist_ok=True)
    lines = []
    for entry in catalog:
        line = f"{entry['slug']}\t{entry['title']}"
        if chunks is not None:
            line += f"\tchunks={chunks.get(entry['slug'], '?')}"
        line += f"\t{entry['summary']}"
        lines.append(line)
    path = results / "corpus_catalog.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Каталог корпуса: {path}")


def _upload_file(client: httpx.Client, token: str, file_path: Path) -> int:
    """Загружает файл через /api/v1/rag/embed; возвращает chunks_count."""
    with file_path.open("rb") as f:
        response = client.post(
            "/api/v1/rag/embed",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": (file_path.name, f)},
        )
    response.raise_for_status()
    return response.json()["chunks_count"]


def _extra_doc_files(cfg: RunnerConfig) -> list[Path]:
    """Реальные документы из подмонтированной папки (пустая/отсутствующая — ок)."""
    directory = Path(cfg.extra_docs_dir)
    if not directory.is_dir():
        logger.info("Папка %s не смонтирована — дополнительные документы пропущены", directory)
        return []
    return sorted(p for p in directory.iterdir() if p.is_file())


# Скрипты генерации синтетических xlsx (лежат в образе раннера, /work/rand_docs).
# Каждый запускается RAND_VARIANTS раз — файлы отличаются случайными данными.
RAND_SCRIPTS = {
    "gen_deals.py": "deals_report",
    "gen_payments.py": "client_payments",
    "gen_expenses.py": "company_expenses",
}
RAND_VARIANTS = 3
RAND_ROWS = 1000
RAND_DIR = Path("/work/rand_docs")


def _generate_rand_docs() -> list[Path]:
    """Запускает каждый генератор RAND_VARIANTS раз -> всего 9 xlsx во временной папке.

    Имена вида rand_deals_report_1.xlsx … rand_company_expenses_3.xlsx.
    """
    import subprocess
    import tempfile

    gen_dir = Path(tempfile.mkdtemp(prefix="rand_docs_"))
    files: list[Path] = []
    for script, stem in RAND_SCRIPTS.items():
        script_path = RAND_DIR / script
        if not script_path.exists():
            logger.warning("Генератор %s не найден — пропущен", script_path)
            continue
        for variant in range(1, RAND_VARIANTS + 1):
            out_path = gen_dir / f"rand_{stem}_{variant}.xlsx"
            subprocess.run(
                [sys.executable, str(script_path), str(RAND_ROWS), str(out_path)],
                check=True,
            )
            files.append(out_path)
    logger.info("Сгенерировано %d синтетических xlsx в %s", len(files), gen_dir)
    return files


def cmd_ingest(cfg: RunnerConfig) -> None:
    catalog = generate_corpus(Path(cfg.corpus_dir))
    extra_files = _extra_doc_files(cfg)
    rand_files = _generate_rand_docs()
    admin = KeycloakAdmin(cfg)
    chunks: dict[str, int] = {}
    try:
        # Реальный username = email (registrationEmailAsUsername в realm'е);
        # у seed-юзера он тот же, что у админа ingest'а — load_admin@load.test
        _, admin_login = admin.ensure_user(cfg.admin_username, cfg.admin_password, ADMIN_ROLES)
        token = admin.direct_token(admin_login, cfg.admin_password)
        # Таймаут с запасом: первый docling-запрос качает модели (~сотни МБ)
        client = httpx.Client(base_url=cfg.app_url, timeout=1800.0)
        try:
            # Порядок: реальные документы -> синтетические xlsx -> мок-корпус
            for file_path in extra_files:
                chunks_count = _upload_file(client, token, file_path)
                chunks[file_path.stem] = chunks_count
                logger.info("Загружен %s: chunks=%s", file_path.name, chunks_count)
            for file_path in rand_files:
                chunks_count = _upload_file(client, token, file_path)
                chunks[file_path.stem] = chunks_count
                logger.info("Загружен %s: chunks=%s", file_path.name, chunks_count)
            for entry in catalog:
                slug = entry["slug"]
                file_path = Path(cfg.corpus_dir) / f"{slug}.md"
                chunks_count = _upload_file(client, token, file_path)
                chunks[slug] = chunks_count
                logger.info("Загружен %s: chunks=%s", slug, chunks_count)
        finally:
            client.close()
    finally:
        admin.close()
    # Каталог: реальные документы, затем синтетика, затем мок-корпус
    catalog = (
        [{"slug": p.stem, "title": p.name, "summary": "(реальный документ из test_docs/prodazhka)"} for p in extra_files]
        + [{"slug": p.stem, "title": p.name, "summary": "(синтетический xlsx, сгенерирован раннером)"} for p in rand_files]
        + catalog
    )
    _write_catalog(cfg, catalog, chunks=chunks)
    logger.info(
        "Ingest завершён: %d документов (%d реальных + %d синтетических + %d мок)",
        len(catalog), len(extra_files), len(rand_files), len(catalog) - len(extra_files) - len(rand_files),
    )


def _read_questions(path: Path) -> list[dict]:
    """CSV: id,question,expected_doc_ids (';' — разделитель названий документов)."""
    rows: list[dict] = []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        required = {"id", "question", "expected_doc_ids"}
        if not required.issubset(reader.fieldnames or set()):
            raise RuntimeError(f"В {path} должны быть колонки {sorted(required)}")
        for row in reader:
            if not (row.get("question") or "").strip():
                continue
            rows.append({
                "id": (row.get("id") or "").strip(),
                "question": row["question"].strip(),
                "expected_doc_ids": [s for s in (row.get("expected_doc_ids") or "").split(";") if s.strip()],
            })
    if not rows:
        raise RuntimeError(f"Файл {path} пуст или не содержит вопросов")
    return rows


def cmd_run(cfg: RunnerConfig, top_k: int) -> None:
    questions = _read_questions(Path(cfg.questions_path))
    admin = KeycloakAdmin(cfg)
    probe = SearchProbe(cfg)
    app = httpx.Client(base_url=cfg.app_url, timeout=600.0)
    rows: list[dict] = []
    # Username для логина = email (registrationEmailAsUsername в realm'е)
    _, user_login = admin.ensure_user(cfg.user_username, cfg.user_password, USER_ROLES)
    token = admin.direct_token(user_login, cfg.user_password)
    try:
        started = time.perf_counter()
        for index, item in enumerate(questions, start=1):
            with Timer() as timer:
                response = app.post(
                    "/api/v1/chat/send",
                    headers={"Authorization": f"Bearer {token}"},
                    data={"message": item["question"]},
                )
            if response.status_code == 401:
                # Токен протух между вопросами — перевыпускаем и повторяем один раз
                token = admin.direct_token(user_login, cfg.user_password)
                with Timer() as timer:
                    response = app.post(
                        "/api/v1/chat/send",
                        headers={"Authorization": f"Bearer {token}"},
                        data={"message": item["question"]},
                    )
            if response.status_code != 200:
                logger.error("Вопрос %s: HTTP %s: %s", item["id"], response.status_code, response.text[:300])
                continue
            found_sources = probe.search_sources(item["question"], top_k=top_k)
            recall = recall_at_k(found_sources, item["expected_doc_ids"])
            hit = hit_at_k(found_sources, item["expected_doc_ids"])
            rows.append({
                "id": item["id"],
                "e2e_ms": timer.elapsed_ms,
                "expected_doc_ids": item["expected_doc_ids"],
                "found_sources": found_sources,
                "recall": recall,
                "hit": hit,
            })
            if index % 10 == 0 or index == len(questions):
                logger.info("Прогресс: %d/%d вопросов", index, len(questions))
        elapsed = time.perf_counter() - started
    finally:
        app.close()
        probe.close()
        admin.close()

    summary = summarize(top_k, rows, elapsed)
    results = Path(cfg.results_dir)
    results.mkdir(parents=True, exist_ok=True)
    details_path = write_details(results, top_k, rows)
    summary_path = update_summary(results, top_k, summary)
    print_summary(summary)
    print(f"Детали: {details_path}")
    print(f"Сводка: {summary_path}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="runner", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("seed", help="подготовить Keycloak и локальный профиль")
    sub.add_parser("catalog", help="сгенерировать корпус без загрузки в RAG")
    sub.add_parser("ingest", help="сгенерировать корпус и загрузить в RAG")
    run_parser = sub.add_parser("run", help="прогнать questions.csv")
    run_parser.add_argument("--top-k", type=int, required=True, help="top_k поиска (5/10/20/30)")
    args = parser.parse_args()

    cfg = RunnerConfig.from_env()
    if args.command == "seed":
        cmd_seed(cfg)
    elif args.command == "catalog":
        cmd_catalog(cfg)
    elif args.command == "ingest":
        cmd_ingest(cfg)
    elif args.command == "run":
        cmd_run(cfg, top_k=args.top_k)
    else:  # pragma: no cover - argparse не допускает
        parser.error(f"Неизвестная команда: {args.command}")
        sys.exit(2)


if __name__ == "__main__":
    main()
