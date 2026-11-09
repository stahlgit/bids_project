# Shortcuts for the bids-project ETL. `make` alone lists the targets.
#
# Options are make variables (make cannot pass --flags through to a command):
#   make run YEARS=2016-2025            only these years
#   make run FORCE=1                    reload even if nothing changed
#   make run ONLY="accidents report"    only these steps (accidents, registry, report)
#   make run OFFLINE=1                  no downloads, local files and cache only
#   make inspect FILE=data/policie/2025/Inehody.xls

RUN := uv run bids-project

YEARS   ?=
ONLY    ?=
FORCE   ?=
OFFLINE ?=
FILE    ?=

OPTS = $(if $(YEARS),--years $(YEARS)) $(if $(ONLY),--only $(ONLY)) $(if $(OFFLINE),--offline)

.DEFAULT_GOAL := help
.PHONY: help install migrate run check status report inspect test lint

help: ## list the targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  make %-9s %s\n", $$1, $$2}'
	@echo "  options: YEARS=2016-2025  ONLY=\"accidents report\"  FORCE=1  OFFLINE=1  FILE=path"

install: ## install Python and the dependencies (uv sync)
	uv sync

migrate: ## create / upgrade the warehouse schema
	$(RUN) migrate

run: ## load everything that changed, then the report  [YEARS ONLY FORCE OFFLINE]
	$(RUN) run $(OPTS) $(if $(FORCE),--force)

check: ## read + validate + transform without a database  [YEARS ONLY OFFLINE]
	$(RUN) check $(OPTS)

status: ## what is loaded, last runs
	$(RUN) status

report: ## regenerate the geo report from the warehouse (report/)
	$(RUN) run --only report --force

inspect: ## columns and first rows of a source file  [FILE=path]
	$(if $(FILE),,$(error FILE is required, e.g. make inspect FILE=data/policie/2025/Inehody.xls))
	$(RUN) inspect $(FILE)

test: ## run the tests
	uv run pytest

lint: ## lint the code (ruff)
	uvx ruff check src tests
