.PHONY: install lint format typecheck test check migrate

install:
	uv sync

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff check --fix .
	uv run ruff format .

typecheck:
	uv run mypy app

test:
	uv run pytest --cov=app --cov-report=term-missing:skip-covered

check: lint typecheck test

migrate:
	uv run alembic upgrade head
