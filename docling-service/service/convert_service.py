"""Сервис конвертации документов в Markdown: Docling + Surya OCR + Qwen2-VL.

Цель — вытащить из документа всю информацию в Markdown: текст (OCR, если
нужен) и текстовое описание картинок/страниц без текста. Роли распределены:
Surya отвечает за детерминированный OCR (кириллица), Qwen2-VL — только за
описание изображений без текста, Docling — за структурные форматы и
PDF с текстовым слоем.

Маршрутизация:
- DOCX/XLSX/HTML и др. -> Docling
- PDF: если большинство страниц имеет текстовый слой -> Docling
  (нативный парсинг: структура, таблицы)
- PDF-скан -> постранично через pypdfium2:
    страница с текстовым слоем -> текст слоя
    иначе рендер -> Surya OCR (нет текста -> Qwen2-VL описание)
- Изображения (PNG/JPG/...) -> сначала Qwen2-VL-классификация («Тут текст»
  или сразу описание); в Surya OCR уходит по триггерам: маркер «Тут текст»,
  эхо исходного промпта, пустой ответ или ошибка VLM; если и OCR пуст —
  запасной вызов VLM (извлечь текст либо описать)

На выходе всегда markdown с русским текстом.
"""

import asyncio
import base64
import io
import logging
import os
from pathlib import Path

import httpx
import pypdfium2 as pdfium
from docling.document_converter import ConversionResult, DocumentConverter

from service.ocr_service import OcrError, get_ocr_service

logger = logging.getLogger(__name__)

# --- Настройки (env-переопределяемые) -----------------------------------

# Базовый URL llama-server с Qwen2-VL (в compose: VISION_LLM_URL)
_VISION_BASE_URL = (
    os.environ.get("VISION_LLM_URL")
    or os.environ.get("VISION_SERVICE_URL")
    or "http://vision-service:8082/v1"
).rstrip("/")
VISION_CHAT_URL = f"{_VISION_BASE_URL}/chat/completions"
VISION_MODEL = os.environ.get("VISION_MODEL", "qwen2-vl-2b")

# Vision-маршрут (описание изображений без текста) можно отключить целиком
# (например, в load-окружении, где vision-service не поднят): страницы/картинки
# без OCR-текста тогда просто пропускаются
VISION_ENABLED = os.environ.get("VISION_ENABLED", "true").lower() in ("1", "true", "yes")

# Поддерживаемые форматы изображений
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif"}

# Мин. длина текстового слоя страницы, чтобы считать её «цифровой»
TEXT_LAYER_MIN_CHARS = int(os.environ.get("TEXT_LAYER_MIN_CHARS", "40"))
# Доля страниц с текстовым слоем: выше — весь PDF в Docling, ниже — постраничный OCR
PDF_TEXT_COVERAGE = float(os.environ.get("PDF_TEXT_COVERAGE", "0.7"))
# Мин. распознанного текста, чтобы считать, что OCR нашёл текст
# (иначе — картинка/страница без текста -> описание VLM)
OCR_MIN_TEXT_CHARS = int(os.environ.get("OCR_MIN_TEXT_CHARS", "20"))
# DPI рендера страниц PDF для OCR (300 — стандарт для OCR)
PDF_RENDER_DPI = int(os.environ.get("PDF_RENDER_DPI", "300"))


class ConversionError(Exception):
    """Файл не удалось обработать."""


# Маркер, которым VLM сигнализирует, что на картинке есть текст
TEXT_MARKER = "Тут текст"

_CLASSIFY_PROMPT = (
    "Посмотри на изображение. Если на нём есть текст (печатный, рукописный, "
    "любые надписи, номера, таблицы) — ответь строго одной фразой: "
    f'"{TEXT_MARKER}". Если текста на изображении нет — кратко опиши, '
    "что на нём изображено. Не пиши вступлений. Язык ответа — русский."
)


def _classify_prompt() -> str:
    """Промпт для Qwen2-VL: классификация картинки (текст vs описание)."""
    return _CLASSIFY_PROMPT


def _is_prompt_echo(answer: str) -> bool:
    """True, если VLM вместо ответа вернула сам исходный промпт.

    Типичный сбой маленьких моделей: повторить инструкцию. Такой ответ
    не считаем описанием — картинку отправляем в OCR.
    """
    norm_answer = " ".join(answer.lower().split())
    norm_prompt = " ".join(_CLASSIFY_PROMPT.lower().split())
    # Эхо определяем только по достаточно длинным ответам: модель
    # повторяет промпт с его начала
    return len(norm_answer) >= 40 and norm_prompt[:60] in norm_answer


def _fallback_prompt(page_hint: str = "") -> str:
    """Промпт для Qwen2-VL, когда OCR ничего не нашёл, но текст может быть.

    Последний шанс достать содержимое страницы до того, как описать её.
    """
    base = (
        "Если на изображении есть текст — извлеки ВЕСЬ текст и верни его "
        "в формате Markdown, сохрани структуру (заголовки, списки, таблицы). "
        "Если текста нет — кратко опиши, что на нём изображено. "
        "Не пиши вступлений. Язык ответа — русский."
    )
    if page_hint:
        return f"{base}\n\n{page_hint}"
    return base


class DoclingService:
    """Обёртка над DocumentConverter с маршрутизацией по формату."""

    def __init__(self) -> None:
        try:
            self._converter = DocumentConverter()
        except Exception as e:
            raise ConversionError(f"Конвертер не инициализирован: {e}") from e

        self._http_client = httpx.AsyncClient(timeout=300.0)
        # DocumentConverter и Surya не потокобезопасны при конкурентных
        # вызовах: сериализуем, чтобы конвертации шли по очереди,
        # но вне event loop
        self._convert_lock = asyncio.Lock()

    # --- Публичный вход --------------------------------------------------

    async def convert(self, filename: str | None, content: bytes) -> dict:
        """Конвертирует файл в Markdown с учётом маршрутизации."""
        suffix = Path(filename or "document.bin").suffix.lower() or ".bin"

        if suffix in IMAGE_SUFFIXES:
            markdown = await self._convert_image(content)
            return {"filename": filename, "format": suffix.lstrip("."), "markdown": markdown}

        if suffix == ".pdf":
            markdown, fmt = await self._convert_pdf(content)
            return {"filename": filename, "format": fmt, "markdown": markdown}

        return await self._convert_via_docling(filename, content, suffix)

    # --- Маршрут: изображения ---------------------------------------------

    async def _convert_image(self, image_bytes: bytes) -> str:
        """Картинка: сначала Qwen2-VL-классификация, при триггерах — Surya OCR.

        VLM отвечает на классификационный промпт: видит текст — говорит
        «Тут текст», нет текста — сразу описывает картинку. В OCR картинка
        уходит, если ответ VLM: содержит «Тут текст», является эхом промпта,
        пуст или VLM недоступна (ошибка/таймаут). Если и OCR ничего не
        нашёл — запасной вызов VLM с комбинированным промптом
        (извлечь текст либо описать).
        """
        if VISION_ENABLED:
            try:
                answer = await self._describe_image(
                    image_bytes, prompt=_classify_prompt()
                )
            except ConversionError:
                # VLM недоступна — считаем, что это сигнал идти в OCR
                answer = None

            if answer and TEXT_MARKER not in answer and not _is_prompt_echo(answer):
                # VLM уверена: текста нет — её описание и есть результат
                return answer.strip()

        # OCR-маршрут: маркер «Тут текст», эхо промпта, пустой ответ или ошибка VLM
        image = await asyncio.to_thread(self._load_image, image_bytes)
        markdown = await self._ocr_image(image)
        if len(markdown.strip()) >= OCR_MIN_TEXT_CHARS:
            return markdown

        # OCR ничего не нашёл — последний шанс: VLM извлекает текст или описывает
        if VISION_ENABLED:
            return await self._describe_image(image_bytes, prompt=_fallback_prompt())
        return ""

    # --- Маршрут: PDF ------------------------------------------------------

    async def _convert_pdf(self, pdf_bytes: bytes) -> tuple[str, str]:
        """PDF: текстовый слой -> Docling; скан -> постраничный OCR/VLM.

        Возвращает (markdown, format): format 'pdf' при нативном парсинге
        Docling и 'pdf-scan' при постраничной обработке.
        """
        try:
            pdf = await asyncio.to_thread(pdfium.PdfDocument, pdf_bytes)
        except Exception as e:
            logger.exception("PDF не открывается")
            raise ConversionError(f"PDF не открывается: {e}") from e

        page_count = len(pdf)
        if page_count == 0:
            pdf.close()
            raise ConversionError("PDF не содержит страниц")

        try:
            # Проба текстового слоя по всем страницам (рендер не нужен)
            with_text = 0
            for i in range(page_count):
                page = pdf[i]
                try:
                    textpage = page.get_textpage()
                    try:
                        if len(textpage.get_text_range().strip()) >= TEXT_LAYER_MIN_CHARS:
                            with_text += 1
                    finally:
                        textpage.close()
                finally:
                    page.close()

            coverage = with_text / page_count
            if coverage >= PDF_TEXT_COVERAGE:
                logger.info(
                    "PDF имеет текстовый слой (%s/%s страниц) -> Docling",
                    with_text, page_count,
                )
                result = await self._convert_via_docling_bytes(pdf_bytes, ".pdf")
                return result["markdown"], "pdf"

            logger.info(
                "PDF — скан (%s/%s страниц с текстом) -> постраничный OCR",
                with_text, page_count,
            )
            parts: list[str] = []
            for i in range(page_count):
                page_md = await self._convert_pdf_page(pdf, i)
                if page_md:
                    parts.append(page_md)
            return "\n\n---\n\n".join(parts), "pdf-scan"
        finally:
            pdf.close()

    async def _convert_pdf_page(self, pdf: pdfium.PdfDocument, index: int) -> str:
        """Одна страница скана: текстовый слой -> Surya -> Qwen2-VL."""
        page = pdf[index]
        try:
            textpage = page.get_textpage()
            try:
                text = textpage.get_text_range().strip()
            finally:
                textpage.close()

            if len(text) >= TEXT_LAYER_MIN_CHARS:
                return text

            image = await asyncio.to_thread(self._render_page, page)
            image_bytes = await asyncio.to_thread(self._pil_to_jpeg, image)

            markdown = await self._ocr_image(image)
            if len(markdown.strip()) >= OCR_MIN_TEXT_CHARS:
                return markdown

            return await self._describe_image(
                image_bytes, prompt=_fallback_prompt(f"Это страница {index + 1} сканированного документа.")
            )
        finally:
            page.close()

    # --- Общие шаги ---------------------------------------------------------

    @staticmethod
    def _load_image(image_bytes: bytes):
        from PIL import Image

        try:
            return Image.open(io.BytesIO(image_bytes))
        except Exception as e:
            raise ConversionError(f"Изображение не читается: {e}") from e

    @staticmethod
    def _render_page(page) -> "object":
        """Рендерит страницу PDF в PIL-изображение (в памяти, без файлов)."""
        scale = PDF_RENDER_DPI / 72.0
        bitmap = page.render(scale=scale)
        try:
            return bitmap.to_pil()
        finally:
            bitmap.close()

    @staticmethod
    def _pil_to_jpeg(image) -> bytes:
        buf = io.BytesIO()
        if image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        image.save(buf, format="JPEG", quality=95)
        return buf.getvalue()

    async def _ocr_image(self, image) -> str:
        """Surya OCR изображения -> Markdown (пустая строка, если текста нет)."""
        try:
            return await get_ocr_service().image_to_markdown(image)
        except OcrError as e:
            logger.warning("OCR пропущен: %s", e)
            return ""

    async def _describe_image(self, image_bytes: bytes, prompt: str | None = None) -> str:
        """Отправляет изображение в Qwen2-VL (описание или запасной OCR).

        Если vision-маршрут выключен — возвращает пустую строку: страница
        просто пропускается в выходном Markdown.
        """
        if not VISION_ENABLED:
            return ""

        b64 = base64.b64encode(image_bytes).decode("utf-8")
        payload = {
            "model": VISION_MODEL,
            "temperature": 0.5,
            "max_tokens": 2048,
            "repeat_penalty": 1.15,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt or _describe_prompt()},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
                        },
                    ],
                }
            ],
        }

        try:
            resp = await self._http_client.post(VISION_CHAT_URL, json=payload)
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"].strip()
        except Exception as e:
            logger.exception("Qwen2-VL не смог обработать изображение")
            raise ConversionError(f"Vision-модель недоступна: {e}") from e

    # --- Маршрут: Docling ----------------------------------------------------

    async def _convert_via_docling_bytes(self, content: bytes, suffix: str) -> dict:
        with tempfile_named(content, suffix) as tmp_path:
            return await self._run_docling(tmp_path)

    async def _convert_via_docling(
        self, filename: str | None, content: bytes, suffix: str
    ) -> dict:
        """Стандартная конвертация через Docling (DOCX, XLSX, цифровые PDF)."""
        with tempfile_named(content, suffix) as tmp_path:
            data = await self._run_docling(tmp_path)
        data["filename"] = filename
        return data

    async def _run_docling(self, tmp_path: Path) -> dict:
        # convert() — синхронный и тяжёлый (секунды-минуты на документ):
        # уводим в пул потоков, иначе event loop занят и не отвечает
        # на /health и другие запросы, пока идёт конвертация
        try:
            async with self._convert_lock:
                result: ConversionResult = await asyncio.to_thread(
                    self._converter.convert, tmp_path
                )
        except Exception as e:
            logger.exception("Конвертация Docling не удалась: %s", tmp_path.name)
            raise ConversionError(str(e)) from e

        document = result.document
        return {
            "filename": None,
            "format": result.input.format.value,
            "markdown": document.export_to_markdown(),
        }


class tempfile_named:
    """Контекстный менеджер: пишет content во временный файл с суффиксом."""

    def __init__(self, content: bytes, suffix: str) -> None:
        self._content = content
        self._suffix = suffix
        self.path: Path | None = None

    def __enter__(self) -> Path:
        import tempfile

        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=self._suffix)
        try:
            tmp.write(self._content)
        finally:
            tmp.close()
        self.path = Path(tmp.name)
        return self.path

    def __exit__(self, *exc_info) -> None:
        if self.path is not None:
            self.path.unlink(missing_ok=True)


# --- Синглтон -----------------------------------------------------------

_service: DoclingService | None = None


def get_conversion_service() -> DoclingService:
    """Возвращает единственный экземпляр сервиса конвертации (лениво)."""
    global _service
    if _service is None:
        _service = DoclingService()
    return _service
