# GNU Make 4.4+ on the Windows lab computer. Recipes are POSIX sh; on Windows
# they use Git for Windows' sh, so `make` works from PowerShell, cmd, the VS
# Code terminal or Git Bash alike.
SHELL := sh
ifeq ($(OS),Windows_NT)
GIT_SH := $(firstword $(wildcard C:/Progra~1/Git/bin/sh.exe C:/Progra~1/Git/usr/bin/sh.exe))
ifneq ($(GIT_SH),)
SHELL := $(GIT_SH)
# Make runs simple commands without the shell, so put Git's POSIX tools
# (mkdir, touch, curl, sha256sum, ...) on PATH for this make process only.
export PATH := $(dir $(GIT_SH))../usr/bin;$(PATH)
endif
endif
.DEFAULT_GOAL := help

-include .env
export

PYTHON_LAUNCHER ?= py -3.14
VENV := .venv
PY := $(VENV)/Scripts/python.exe
INSTALLED := $(VENV)/.installed
UV_VERSION := 0.9.15
PLOTLY_VERSION := 2.35.2
PLOTLY_SHA256 := 6d21266ce1bd7d9e5ab4e115989c70c20de0382fd973a8f26ab58619eba4d603
PLOTLY_URL := https://cdn.plot.ly/plotly-$(PLOTLY_VERSION).min.js
VENDOR := src/web/vendor/plotly.min.js
FMR_PORT ?= 8766
TEST_PATHS ?= tests
FORMAT_PATHS ?= src tests
SMOKE := tests/2026-11-04/smoke_check.py
SMOKE_VNA := tests/2026-12-01/vna_smoke_check.py

# Keep every tool cache inside the repository.
export PIP_CACHE_DIR := $(CURDIR)/.cache/pip
export UV_CACHE_DIR := $(CURDIR)/.cache/uv
export PIP_DISABLE_PIP_VERSION_CHECK := 1
export PYTHONDONTWRITEBYTECODE := 1

.PHONY: help install lock vendor run run-sim test lint fmt smoke verify hardware-check vna-check vna-hardware-run rename-vna-fields review fresh-verify clean

help:
	@printf '%s\n' \
	'Everyday:' \
	'  install         Create .venv and install the locked dependencies' \
	'  run             Start the app at http://127.0.0.1:$(FMR_PORT) (Ctrl+C stops it)' \
	'  run-sim         Same, but always with simulated instruments (ignores .env mode)' \
	'  verify          Lint, tests and API smoke check (simulated instruments)' \
	'  clean           Remove .venv, caches and generated files (keeps data/ and .env)' \
	'' \
	'Developing:' \
	'  test            Run pytest (TEST_PATHS=... selects files)' \
	'  lint            Ruff checks and format check, changing nothing' \
	'  fmt             Format Python in place (FORMAT_PATHS=... selects files)' \
	'  smoke           Start the app, run short simulated lock-in and VNA runs over HTTP' \
	'  vendor          Fetch the pinned Plotly file and check its hash' \
	'  hardware-check  Identify the real instruments (*IDN?) without changing outputs' \
	'  vna-check       Identify the SR830 and the VNA one at a time (*IDN? only)' \
	'  vna-hardware-run  Short real VNA run (100/200 Oe, -10 dBm) via a running app' \
	'  rename-vna-fields  DIR=<folder> [APPLY=1]: old VNA field names to the new ones' \
	'  review          Check patch whitespace and show git status' \
	'  fresh-verify    Clone the committed branch into .cache/ and run verify' \
	'' \
	'Dependencies:' \
	'  lock            Regenerate requirements.lock after editing pyproject.toml'

$(PY):
	$(PYTHON_LAUNCHER) -m venv $(VENV)

$(INSTALLED): requirements.lock | $(PY)
	$(PY) -m pip install --require-hashes --no-deps -r requirements.lock
	@touch $(INSTALLED)

install: $(INSTALLED)

lock: | $(PY)
	$(PY) -m pip install uv==$(UV_VERSION)
	$(PY) -m uv pip compile pyproject.toml --extra dev --generate-hashes \
		--python-version 3.14 --python-platform x86_64-pc-windows-msvc \
		--output-file requirements.lock

$(VENDOR):
	@mkdir -p src/web/vendor .cache
	curl --fail --silent --show-error --location $(PLOTLY_URL) --output .cache/plotly.download
	@actual=$$(sha256sum .cache/plotly.download | cut -d ' ' -f 1); \
	if [ "$$actual" != "$(PLOTLY_SHA256)" ]; then \
		echo "Plotly hash mismatch: expected $(PLOTLY_SHA256), got $$actual"; exit 1; \
	fi
	mv .cache/plotly.download $(VENDOR)

vendor: $(VENDOR)

run: install vendor
	FMR_STATE_DIR=.state $(PY) -m uvicorn app.api:app --app-dir src --host 127.0.0.1 --port $(FMR_PORT)

run-sim: install vendor
	FMR_INSTRUMENTS=simulated FMR_STATE_DIR=.state $(PY) -m uvicorn app.api:app --app-dir src --host 127.0.0.1 --port $(FMR_PORT)

test: install
	FMR_INSTRUMENTS=simulated $(PY) -m pytest $(TEST_PATHS)

lint: install
	$(PY) -m ruff check src tests
	$(PY) -m ruff format --check src tests

fmt: install
	$(PY) -m ruff format $(FORMAT_PATHS)

smoke: install vendor
	FMR_INSTRUMENTS=simulated PYTHONPATH=src $(PY) $(SMOKE)
	FMR_INSTRUMENTS=simulated PYTHONPATH=src $(PY) $(SMOKE_VNA)

verify: lint test smoke

hardware-check: install
	FMR_INSTRUMENTS=hardware PYTHONPATH=src $(PY) -m app.hardware_check

vna-check: install
	FMR_INSTRUMENTS=hardware PYTHONPATH=src $(PY) -m app.hardware_check vna

# Needs `make run` (hardware mode) already running in another terminal.
vna-hardware-run: install
	$(PY) tests/2026-12-02/vna_hardware_run.py

# Lists the renames; APPLY=1 makes them. Only the file name and header change.
rename-vna-fields: install
	@test -n "$(DIR)" || { echo "Usage: make rename-vna-fields DIR=<folder> [APPLY=1]"; exit 2; }
	PYTHONPATH=src $(PY) -m app.rename_vna_fields "$(DIR)" $(if $(APPLY),--apply)

review:
	git diff --check
	git status --short --branch
	git diff --stat

fresh-verify:
	@mkdir -p .cache
	@set -eu; \
	checkout=$$(mktemp -d "$(CURDIR)/.cache/fresh-verify.XXXXXX"); \
	git clone --quiet --no-hardlinks . "$$checkout"; \
	$(MAKE) -C "$$checkout" verify

clean:
	rm -rf .venv .cache .pytest_cache .ruff_cache src/web/vendor artifacts
	find src tests -type d -name __pycache__ -prune -exec rm -rf {} +
