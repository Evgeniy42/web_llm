FROM python:3.13-slim

WORKDIR /stub

RUN pip install --no-cache-dir "fastapi>=0.115,<0.116" "uvicorn>=0.30,<0.31" "pydantic>=2.9,<3"

COPY main.py .

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "9000"]
