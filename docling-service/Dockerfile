FROM python:3.12-slim

WORKDIR /service

# LibreOffice — для Docling (конвертация .doc/.rtf -> .docx)
# fonts-dejavu / fonts-liberation — чтобы LibreOffice корректно рендерил кириллицу
# libgl1 / libglib2.0-0 — runtime-зависимости OpenCV (транзитивно от Surya)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libreoffice-writer \
    libreoffice-core \
    fonts-dejavu \
    fonts-liberation \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Веса ML-моделей (Docling + Surya/HF) кешируются в volume /models
ENV HF_HOME=/models/hf

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8082"]
