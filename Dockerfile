FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ ./backend/
COPY frontend/dist/ ./frontend/dist/
COPY .env.example ./.env.example

RUN mkdir -p /app/zsk /app/backend/knowledge/vectors

EXPOSE 5001

CMD ["uvicorn", "backend.app:app", "--host", "0.0.0.0", "--port", "5001"]
