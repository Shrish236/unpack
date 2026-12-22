.PHONY: help install dev-server dev-worker dev-ui build-ui cli-wheel test lint clean

help:
	@echo "Unpack Development Tasks:"
	@echo "  install      Install python and frontend dependencies"
	@echo "  dev-server   Start FastAPI development server"
	@echo "  dev-worker   Start background 3-tier session analysis worker"
	@echo "  dev-ui       Start web frontend development server"
	@echo "  build-ui     Build production frontend bundle"
	@echo "  test         Run all tests with pytest"
	@echo "  lint         Run ruff checks"
	@echo "  clean        Remove build artifacts and caches"

install:
	pip install -e ".[dev]"
	cd web && npm install

test:
	pytest tests/ -n auto

lint:
	ruff check .

dev-server:
	uvicorn server.app.main:app --reload --port 8000

dev-worker:
	python -m server.app.jobs.worker

dev-ui:
	cd web && npm run dev

build-ui:
	cd web && npm run build

cli-wheel:
	rm -rf dist/cli
	uv build --wheel --out-dir dist/cli packaging/cli
	cd dist/cli && sha256sum *.whl > SHA256SUMS

clean:
	find . -type d -name "__pycache__" -exec rm -rf {} +
	find . -type d -name ".pytest_cache" -exec rm -rf {} +
	rm -rf build dist *.egg-info web/dist
