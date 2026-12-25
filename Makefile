.PHONY: help install dev-server dev-worker dev-ui build-ui cli-wheel test test-all update-mocks score lint clean

help:
	@echo "Unpack Development Tasks:"
	@echo "  install      Install python and frontend dependencies"
	@echo "  dev-server   Start FastAPI development server"
	@echo "  dev-worker   Start the background worker"
	@echo "  dev-ui       Start web frontend development server"
	@echo "  cli-wheel    Build the program for laptops into dist/cli"
	@echo "  score        Score the checks: make score LABELS=/private/folder"
	@echo "  build-ui     Build production frontend bundle"
	@echo "  test         Run the tests of the program, the server and the website"
	@echo "  test-all     The same, and stories through the whole product, also in a browser"
	@echo "  update-mocks Write the expected files again. Read every change in git diff before you commit it"
	@echo "  lint         Run ruff checks"
	@echo "  clean        Remove build artifacts and caches"

install:
	pip install -e ".[dev]"
	cd web && npm install

test:
	pytest tests/ -n auto --ignore tests/e2e
	cd web && npm test

test-all: build-ui
	pytest tests/ -n auto --cov
	cd web && npm test

update-mocks:
	UPDATE_MOCKS=1 pytest -q tests/test_mock_sessions.py tests/server/test_website_data.py
	git status --short tests/mocks

lint:
	ruff check .

score:
	python scripts/score.py $(LABELS)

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
