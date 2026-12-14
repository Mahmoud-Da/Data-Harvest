.DEFAULT_GOAL := help

PIPENV ?= pipenv
JOB ?= examples/text-job.yaml
OUTPUT ?= runs
LOG_LEVEL ?= INFO

export JOB OUTPUT LOG_LEVEL

.PHONY: help install install-dev validate run verify test lint format check lock

help:
	@printf '%s\n' 'make install       Install locked runtime dependencies' \
		'make install-dev   Install runtime and development dependencies' \
		'make validate      Validate JOB without crawling' \
		'make run           Crawl JOB and write results to OUTPUT' \
		'make check         Verify the lockfile, check lint and format, and run tests' \
		'make verify        Verify Pipfile.lock is up to date' \
		'make test          Run the test suite' \
		'make lint          Check lint and formatting' \
		'make format        Format Python files' \
		'make lock          Regenerate Pipfile.lock' \
		'' 'Example: make run JOB=examples/text-job.yaml OUTPUT=runs LOG_LEVEL=WARNING'

install:
	$(PIPENV) sync

install-dev:
	$(PIPENV) sync --dev

validate:
	$(PIPENV) run data-harvest validate "$$JOB"

run:
	$(PIPENV) run data-harvest run "$$JOB" --output "$$OUTPUT" --log-level "$$LOG_LEVEL"

verify:
	$(PIPENV) verify

test:
	$(PIPENV) run pytest

lint:
	$(PIPENV) run ruff check .
	$(PIPENV) run ruff format --check .

format:
	$(PIPENV) run ruff format .

check: verify lint test

lock:
	$(PIPENV) lock
