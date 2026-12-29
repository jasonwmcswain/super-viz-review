.PHONY: lint typecheck check-deps test test-contract check

VIZREVIEW_BIN ?= $(if $(wildcard .venv/bin/vizreview),.venv/bin/vizreview,vizreview)

lint:
	ruff check src tests scripts
	ruff format --check src tests scripts

typecheck:
	@if command -v ty >/dev/null 2>&1; then \
		ty check src tests; \
	else \
		mypy --strict src tests scripts; \
	fi

check-deps:
	python3 scripts/check_stdlib_only.py src/vizreview

test:
	pytest tests/unit -q

test-contract:
	VIZREVIEW_BIN=$(VIZREVIEW_BIN) pytest tests/contract -q

check: lint typecheck check-deps test test-contract
