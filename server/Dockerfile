# The website
FROM node:22-alpine AS web-builder
WORKDIR /web
COPY web/package*.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# The program for laptops, which the server hands out
FROM python:3.12-slim AS cli-builder
WORKDIR /src
COPY cli/ ./cli/
COPY unpack_core/ ./unpack_core/
COPY packaging/ ./packaging/
RUN pip install --no-cache-dir build && python -m build --wheel --outdir /out packaging/cli

# API and worker
FROM python:3.12-slim AS runner
WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DEBIAN_FRONTEND=noninteractive

COPY pyproject.toml README.md ./
COPY server/ ./server/
COPY cli/ ./cli/
COPY unpack_core/ ./unpack_core/
COPY packaging/install.sh ./packaging/install.sh

RUN pip install --no-cache-dir -e .

COPY --from=web-builder /web/dist ./web/dist
COPY --from=cli-builder /out ./dist/cli

EXPOSE 8000

CMD ["uvicorn", "server.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
