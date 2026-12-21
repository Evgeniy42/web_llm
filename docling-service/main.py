"""Внутренний микросервис конвертации документов в Markdown.

Принимает файл любого поддерживаемого формата, сам определяет формат
и отдаёт Markdown + метаданные. Работает только во внутренней docker-сети:
app ходит сюда по имени сервиса, снаружи порт не опубликован.

Маршрутизация (service/convert_service.py):
- DOCX/XLSX/HTML и др. -> Docling
- PDF с текстовым слоем -> Docling
- PDF-скан -> pypdfium2: постранично текстовый слой / Surya OCR /
  Qwen2-VL (описание страниц без текста)
- Изображения -> Surya OCR -> при отсутствии текста Qwen2-VL

Слои (намеренно без DI-фреймворков):
- controllers/ — тонкий HTTP-слой (UploadFile, коды ответов);
- service/ — вся логика; единые экземпляры DoclingService и SuryaOcr
  через ленивые синглтоны.

Веса моделей кешируются в смонтированный volume: docling — через
DOCLING_ARTIFACTS_PATH=/models, Surya — через HF_HOME=/models/hf,
чтобы не скачивать их при каждом пересоздании контейнера.
"""

import logging

from fastapi import FastAPI

from controllers import convert_router, health_router

logging.basicConfig(level=logging.INFO)

app = FastAPI(title="docling-service", docs_url=None, redoc_url=None, openapi_url=None)

app.include_router(health_router)
app.include_router(convert_router)
