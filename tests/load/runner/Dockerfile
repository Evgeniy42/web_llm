FROM python:3.13-slim

WORKDIR /work

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY runner ./runner
# Скрипты генерации синтетических xlsx: ingest запускает их в контейнере
COPY rand_docs ./rand_docs

ENTRYPOINT ["python", "-m", "runner"]
