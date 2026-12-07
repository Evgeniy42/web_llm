"""Статистика прогона: перцентили, метрики качества, сводные файлы результатов.

На каждом top_k пишем:
- results/details_topk{k}.csv — построчно: id, e2e_ms, expected, found, recall, hit
- results/summary.json — сводка по всем прогнанным top_k (читается и дополняется)
"""

import csv
import json
import logging
import math
import time
from pathlib import Path

logger = logging.getLogger(__name__)


def percentile(sorted_values: list[float], pct: float) -> float:
    """pct в процентах (50, 95); на входе — отсортированный список."""
    if not sorted_values:
        return 0.0
    index = math.ceil(len(sorted_values) * pct / 100.0) - 1
    return sorted_values[max(0, min(index, len(sorted_values) - 1))]


# Расширения, которые снимаются при нормализации имён документов:
# source чанка — имя файла целиком (с расширением), а в questions.csv
# документ указывают без него
_DOC_SUFFIXES = (".md", ".pdf", ".docx", ".doc", ".xlsx", ".xls", ".txt",
                 ".png", ".jpg", ".jpeg", ".webp", ".html")


def normalize_doc_name(name: str) -> str:
    """Имя документа к канонической форме: lower-case, без расширения и пробелов по краям."""
    normalized = name.strip().lower()
    for suffix in _DOC_SUFFIXES:
        if normalized.endswith(suffix):
            return normalized[: -len(suffix)]
    return normalized


def recall_at_k(found_sources: list[str], expected_names: list[str]) -> float:
    """Доля ожидаемых документов, чей source встретился в выдаче (по top_k чанкам)."""
    expected = {normalize_doc_name(n) for n in expected_names if n.strip()}
    if not expected:
        return 0.0
    found = {normalize_doc_name(s) for s in found_sources}
    return len(expected & found) / len(expected)


def hit_at_k(found_sources: list[str], expected_names: list[str]) -> bool:
    """1, если хотя бы один ожидаемый документ найден."""
    return recall_at_k(found_sources, expected_names) > 0.0


def write_details(results_dir: Path, top_k: int, rows: list[dict]) -> Path:
    path = results_dir / f"details_topk{top_k}.csv"
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["id", "e2e_ms", "expected_doc_ids", "found_sources", "recall", "hit"])
        for row in rows:
            writer.writerow([
                row["id"],
                f"{row['e2e_ms']:.1f}",
                ";".join(row["expected_doc_ids"]),
                ";".join(row["found_sources"]),
                f"{row['recall']:.3f}",
                int(row["hit"]),
            ])
    return path


def update_summary(results_dir: Path, top_k: int, summary: dict) -> Path:
    """Дополняет summary.json сводкой по очередному top_k (ключи — строки top_k)."""
    path = results_dir / "summary.json"
    data: dict = {}
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
    data[f"top_k={top_k}"] = summary
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def summarize(top_k: int, rows: list[dict], elapsed_s: float) -> dict:
    """Сводка по прогону одного top_k. rows — список {e2e_ms, recall, hit, ...}."""
    latencies = sorted(r["e2e_ms"] for r in rows)
    recalls = [r["recall"] for r in rows]
    hits = [r["hit"] for r in rows]
    return {
        "top_k": top_k,
        "questions": len(rows),
        "wall_time_s": round(elapsed_s, 2),
        "e2e_ms": {
            "mean": round(sum(latencies) / len(latencies), 1) if latencies else 0.0,
            "p50": round(percentile(latencies, 50), 1),
            "p95": round(percentile(latencies, 95), 1),
            "max": round(latencies[-1], 1) if latencies else 0.0,
        },
        "recall_mean": round(sum(recalls) / len(recalls), 4) if recalls else 0.0,
        "hit_rate": round(sum(1 for h in hits if h) / len(hits), 4) if hits else 0.0,
    }


def print_summary(summary: dict) -> None:
    lat = summary["e2e_ms"]
    print(f"\n=== top_k={summary['top_k']} | вопросов: {summary['questions']} "
          f"| стена: {summary['wall_time_s']}с ===")
    print(f"e2e: mean={lat['mean']}мс p50={lat['p50']}мс p95={lat['p95']}мс max={lat['max']}мс")
    print(f"recall_mean={summary['recall_mean']:.4f}  hit_rate={summary['hit_rate']:.4f}\n")


class Timer:
    """Контекстный менеджер: milliseconds в .elapsed_ms."""

    def __enter__(self) -> "Timer":
        self._start = time.perf_counter()
        return self

    def __exit__(self, *exc: object) -> None:
        self.elapsed_ms = (time.perf_counter() - self._start) * 1000.0
