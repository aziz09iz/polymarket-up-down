PY := .venv/bin/python

.PHONY: test lint typecheck cov mock scan

test:
	$(PY) -m pytest -q

lint:
	.venv/bin/ruff check src tests

typecheck:
	.venv/bin/mypy src

cov:
	$(PY) -m pytest -q --cov=btc_updown --cov-report=term-missing

mock:
	$(PY) -m btc_updown --mock

# Scan konsistensi varian strategi lintas beberapa periode.
scan:
	$(PY) -m btc_updown.scan --hours 48 --periods 4
