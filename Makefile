.PHONY: up down logs check backend-check sandbox-check frontend-check eval eval-models dashboards

up:
	docker compose up --build -d

down:
	docker compose down

logs:
	docker compose logs -f api worker sync

check: backend-check sandbox-check frontend-check

backend-check:
	cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy app && uv run pytest -q

sandbox-check:
	cd sandbox && uv run ruff check . && uv run mypy sandbox && uv run pytest -q

frontend-check:
	cd frontend && npm run lint && npm run typecheck && npm test

eval:
	docker compose --profile evals run --rm evals

eval-models:
	docker compose --profile evals run --rm evals python -m app.cli eval-models \
		--models qwen3.5:9b,qwen3.5:4b,gemma4:e4b-it-qat --output /app/reports/models.md

dashboards:
	python infra/grafana/build_dashboards.py
