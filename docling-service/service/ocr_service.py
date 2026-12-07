"""Обёртка над Surya OCR: ленивая загрузка моделей + сборка Markdown.

Surya — детерминированный OCR-движок (мультиязычный, включая кириллицу),
который на странице находит строки текста с координатами (bbox). Из строк
здесь же собирается Markdown: сортировка в порядке чтения + склейка
строк в абзацы по вертикальным интервалам. Layout-модели Surya
(колонки, порядок чтения сложной вёрстки) намеренно не используются:
для RAG достаточно линейного текста, а CPU-время экономится.

Модели кешируются HF в HF_HOME (в образе = /models/hf, тот же volume,
что и у docling).
"""

import asyncio
import logging
import os
from statistics import median
from typing import Any

from PIL import Image

logger = logging.getLogger(__name__)

# Языки распознавания (env-переопределяемо): кириллица + латиница
OCR_LANGS = [s.strip() for s in os.environ.get("OCR_LANGS", "ru,en").split(",") if s.strip()]

# Строки с уверенностью ниже порога отбрасываются (если модель её отдаёт)
MIN_LINE_CONFIDENCE = float(os.environ.get("OCR_MIN_CONFIDENCE", "0.3"))


class OcrError(Exception):
    """OCR не удалось выполнить."""


def _bbox4(bbox: Any) -> tuple[float, float, float, float]:
    """Приводит bbox строки Surya к (x1, y1, x2, y2) float.

    В разных версиях Surya bbox — список, numpy-массив или объект с .bbox.
    """
    inner = getattr(bbox, "bbox", bbox)
    if hasattr(inner, "tolist"):
        inner = inner.tolist()
    x1, y1, x2, y2 = (float(v) for v in list(inner)[:4])
    return x1, y1, x2, y2


def _lines_to_markdown(lines: list[tuple[str, tuple[float, float, float, float]]]) -> str:
    """Собирает Markdown из OCR-строк: порядок чтения + абзацы.

    Строки сортируются сверху вниз (с допуском на погрешность y) и слева
    направо. Соседние строки склеиваются в абзац, пока вертикальный зазор
    не превышает высоту строки — тогда начинается новый абзац.
    """
    if not lines:
        return ""

    heights = [max(1.0, y2 - y1) for _, (_, y1, _, y2) in lines]
    med_h = median(heights)
    # Допуск по вертикали при сортировке: строки одной линии могут
    # немного «плавать» по y из-за наклона/качества скана
    y_tol = max(4.0, med_h * 0.6)
    ordered = sorted(lines, key=lambda l: (round(l[1][1] / y_tol), l[1][0]))

    paragraphs: list[list[str]] = [[ordered[0][0]]]
    prev_bbox = ordered[0][1]
    for text, bbox in ordered[1:]:
        gap = bbox[1] - prev_bbox[3]
        if gap <= med_h * 1.0:
            paragraphs[-1].append(text)
        else:
            paragraphs.append([text])
        prev_bbox = bbox

    return "\n\n".join(" ".join(p) for p in paragraphs)


class SuryaOcr:
    """Ленивая загрузка моделей Surya и OCR изображения с блокировкой.

    Инференс синхронный и жадный к CPU — сериализуем его через asyncio.Lock,
    чтобы конкурентные запросы не делили ядра torch между собой.
    """

    def __init__(self) -> None:
        self._det_model = None
        self._det_processor = None
        self._rec_model = None
        self._rec_processor = None
        self._lock = asyncio.Lock()

    @staticmethod
    def _patch_surya_configs() -> None:
        """Обход несовместимости surya 0.6.x с новыми transformers.

        transformers при логировании конфига (repr -> to_json_string ->
        to_diff_dict) инстанцирует класс конфига без аргументов.
        SuryaOCRConfig требует обязательный 'encoder' и падает с KeyError.
        Флаг has_no_defaults_at_init пропускает этот шаг — он влияет
        только на сравнение с дефолтами при сериализации/логах.
        """
        from surya.model.recognition.config import (
            SuryaOCRConfig,
            SuryaOCRDecoderConfig,
            SuryaOCRTextEncoderConfig,
        )

        for cls in (SuryaOCRConfig, SuryaOCRDecoderConfig, SuryaOCRTextEncoderConfig):
            cls.has_no_defaults_at_init = True

    def _ensure_models(self) -> None:
        if self._rec_model is not None:
            return
        try:
            # Импорт внутри: чтобы сервис стартовал, даже если пакет
            # вдруг недоступен (docling-маршруты продолжат работать)
            from surya.model.detection.model import (
                load_model as load_det_model,
            )
            from surya.model.detection.model import (
                load_processor as load_det_processor,
            )
            from surya.model.recognition.model import (
                load_model as load_rec_model,
            )
            from surya.model.recognition.processor import (
                load_processor as load_rec_processor,
            )

            self._patch_surya_configs()
            logger.info("Загрузка моделей Surya (первая конвертация займёт время)")
            self._det_processor = load_det_processor()
            self._det_model = load_det_model()
            self._rec_model = load_rec_model()
            self._rec_processor = load_rec_processor()
            logger.info("Модели Surya загружены")
        except Exception as e:
            logger.exception("Не удалось загрузить модели Surya")
            raise OcrError(f"Surya OCR недоступен: {e}") from e

    def _ocr_sync(self, image: Image.Image) -> str:
        from surya.ocr import run_ocr

        self._ensure_models()
        results = run_ocr(
            [image],
            [OCR_LANGS],
            self._det_model,
            self._det_processor,
            self._rec_model,
            self._rec_processor,
        )
        result = results[0]

        lines: list[tuple[str, tuple[float, float, float, float]]] = []
        for line in result.text_lines:
            confidence = getattr(line, "confidence", None)
            if confidence is not None and confidence < MIN_LINE_CONFIDENCE:
                continue
            text = line.text.strip()
            if text:
                lines.append((text, _bbox4(line.bbox)))

        return _lines_to_markdown(lines)

    async def image_to_markdown(self, image: Image.Image) -> str:
        """Распознаёт текст на изображении и возвращает Markdown (может быть пустым)."""
        async with self._lock:
            try:
                return await asyncio.to_thread(self._ocr_sync, image)
            except OcrError:
                raise
            except Exception as e:
                logger.exception("Surya OCR завершился ошибкой")
                raise OcrError(f"Ошибка OCR: {e}") from e


# --- Синглтон -----------------------------------------------------------

_ocr: SuryaOcr | None = None


def get_ocr_service() -> SuryaOcr:
    """Возвращает единственный экземпляр OCR-сервиса (лениво)."""
    global _ocr
    if _ocr is None:
        _ocr = SuryaOcr()
    return _ocr
