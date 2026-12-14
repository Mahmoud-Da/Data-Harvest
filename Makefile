.DEFAULT_GOAL := help

PIPENV ?= pipenv
JOB ?= examples/text-job.yaml
OUTPUT ?= runs
LOG_LEVEL ?= INFO
APPLE_WORK ?= runs/apple-work
APPLE_OUTPUT ?= runs/apple-tree-export
APPLE_LIMIT ?= 1300
APPLE_TARGET ?= 1000
APPLE_VIEW ?= both
APPLE_WORKERS ?= 4

export JOB OUTPUT LOG_LEVEL
export APPLE_WORK APPLE_OUTPUT APPLE_LIMIT APPLE_TARGET APPLE_VIEW APPLE_WORKERS

.PHONY: help install install-dev validate run verify test lint format check lock
.PHONY: apple-collect apple-review apple-publish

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
		'make apple-collect Download licensed apple-tree image candidates' \
		'make apple-review  Prepare contact sheets and review.csv' \
		'make apple-publish Package manually approved images and credits' \
		'' 'Example: make run JOB=examples/text-job.yaml OUTPUT=runs LOG_LEVEL=WARNING'

install:
	$(PIPENV) sync

install-dev:
	$(PIPENV) sync --dev

validate:
	$(PIPENV) run data-harvest validate "$$JOB"

run:
	$(PIPENV) run data-harvest run "$$JOB" --output "$$OUTPUT" --log-level "$$LOG_LEVEL"

apple-collect:
	$(PIPENV) run data-harvest-apples --work "$$APPLE_WORK" collect \
		--limit "$$APPLE_LIMIT" --view "$$APPLE_VIEW" --workers "$$APPLE_WORKERS"

apple-review:
	$(PIPENV) run data-harvest-apples --work "$$APPLE_WORK" review

apple-publish:
	$(PIPENV) run data-harvest-apples --work "$$APPLE_WORK" publish \
		--target "$$APPLE_TARGET" --output "$$APPLE_OUTPUT"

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
