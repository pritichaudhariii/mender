.PHONY: install check test report

install:
	pip install -e ".[dev,bench]"

check:
	ruff check .
	ruff format --check .
	mypy mender tests

test:
	pytest -q

report:
	mender report
