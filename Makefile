.PHONY: install verify test lint fmt smoke

install:
	uv sync --frozen

# Every gate CI runs, in CI's order. Run this before pushing; CI runs exactly this.
# The coverage floor is part of the gate, not decoration: without it here, this
# target passes while CI fails.
verify:
	uv run pre-commit run --all-files --show-diff-on-failure
	uv run ruff check .
	uv run ruff format --check .
	uv run pyright
	uv run pytest --cov --cov-fail-under=90
	$(MAKE) smoke

test:
	uv run pytest

lint:
	uv run ruff check .

fmt:
	uv run ruff format .

# Runs the real Apify entry point on local storage with a canned catalogue.
smoke:
	uv run python scripts/smoke_local.py > /dev/null
