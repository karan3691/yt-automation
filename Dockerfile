FROM node:22-bookworm-slim AS frontend
WORKDIR /src
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim-bookworm
WORKDIR /studio
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl espeak-ng ffmpeg fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/* && useradd -m -u 10001 studio
COPY pyproject.toml ./
COPY backend ./backend
COPY --from=frontend /src/dist ./frontend/dist
RUN pip install --no-cache-dir '.[voice]' && mkdir -p /studio/storage && chown studio:studio /studio/storage
USER studio
EXPOSE 8642
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8642", "--no-access-log"]
