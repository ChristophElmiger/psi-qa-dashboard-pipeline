# Makefile — cross-platform for GNU Make (Linux/macOS + Windows w/ Git Bash/MSYS2)
#
# Usage:
#   make venv
#   make dev
#   make lint
#
# Override Python 3.12 command if needed:
#   make PY312=python3.12 dev
#   make PY312="C:\Path\to\python.exe" dev

VENV_DIR ?= .venv

ifeq ($(OS),Windows_NT)
  PY312 ?= py -3.12
  VENV_PY  := $(VENV_DIR)/Scripts/python.exe
  VENV_PIP := $(VENV_DIR)/Scripts/pip.exe
else
  PY312 ?= python3.12
  VENV_PY  := $(VENV_DIR)/bin/python
  VENV_PIP := $(VENV_DIR)/bin/pip
endif

# Extras (no spaces inside the brackets for pip extras)
EXTRAS_DEV    ?= dev,viz,dashboard
EXTRAS_DEPLOY ?= dashboard

.PHONY: help
help:
	@echo "Targets:"
	@echo "  make venv         Create $(VENV_DIR) using Python 3.12 (prefers uv if available)"
	@echo "  make install      Install package into venv"
	@echo "  make dev          Install editable + dev extras into venv"
	@echo "  make deploy       Install editable + deploy extras into venv"
	@echo "  make lint         Run ruff check"
	@echo "  make format       Run ruff format"
	@echo "  make test         Run pytest -q"
	@echo "  make build        Build wheel/sdist"
	@echo "  make freeze       Write requirements-lock.txt"
	@echo "  make clean        Remove build/test caches"
	@echo "  make clean-all    Also remove $(VENV_DIR)"
	@echo "  make shell        Open a subshell with venv activated (best effort)"

.PHONY: _check_py312
_check_py312:
	@$(PY312) -c "import sys; assert sys.version_info[:2]==(3,12), sys.version"

.PHONY: _check_venv_py
_check_venv_py:
	@"$(VENV_PY)" -c "import sys; assert sys.version_info[:2]==(3,12), sys.version"

.PHONY: venv
venv: _check_py312
	@echo "Creating $(VENV_DIR) with Python 3.12"
	@# Prefer uv if present; otherwise fall back to python -m venv
	@$(PY312) -c "import shutil,sys; sys.exit(0 if shutil.which('uv') else 1)" >/dev/null 2>&1 && \
		uv venv -p 3.12 "$(VENV_DIR)" || \
		( echo "uv not available; falling back to $(PY312) -m venv" && $(PY312) -m venv "$(VENV_DIR)" )
	@echo "Verifying venv Python is 3.12"
	@$(MAKE) _check_venv_py
	@"$(VENV_PY)" -m pip install -U pip setuptools wheel
	@echo "venv ready: $(VENV_DIR)"

.PHONY: install
install: venv
	@"$(VENV_PY)" -m pip install .

.PHONY: dev
dev: venv
	@"$(VENV_PY)" -m pip install -e ".[${EXTRAS_DEV}]"
	@echo "dev environment ready"

.PHONY: deploy
deploy: venv
	@"$(VENV_PY)" -m pip install -e ".[${EXTRAS_DEPLOY}]"
	@echo "deploy environment ready"

.PHONY: lint
lint: venv
	@"$(VENV_PY)" -m ruff check .

.PHONY: format
format: venv
	@"$(VENV_PY)" -m ruff format .

.PHONY: test
test: venv
	@"$(VENV_PY)" -m pytest -q

.PHONY: build
build: venv
	@"$(VENV_PY)" -m pip install -U build
	@"$(VENV_PY)" -m build

.PHONY: freeze
freeze: venv
	@"$(VENV_PY)" -m pip freeze > requirements-lock.txt
	@echo "wrote requirements-lock.txt"

.PHONY: clean
clean:
	@$(PY312) -c "import shutil; from pathlib import Path; root=Path('.'); \
targets=['build','dist','.pytest_cache','.mypy_cache','.ruff_cache']; \
[shutil.rmtree(root/t, ignore_errors=True) for t in targets if (root/t).exists()]; \
[shutil.rmtree(p, ignore_errors=True) for p in root.rglob('__pycache__') if p.is_dir()]; \
print('cleaned (except .venv)')"

.PHONY: clean-all
clean-all: clean
	@$(PY312) -c "import shutil; from pathlib import Path; p=Path('$(VENV_DIR)'); \
shutil.rmtree(p, ignore_errors=True) if p.exists() else None; \
print('removed $(VENV_DIR)')"

.PHONY: shell
shell: venv
ifeq ($(OS),Windows_NT)
	@bash -lc "source '$(VENV_DIR)/Scripts/activate' && exec bash -i"
else
	@bash -lc "source '$(VENV_DIR)/bin/activate' && exec bash -i"
endif
