# Remove Legacy Code Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Remove obsolete implementations and root compatibility shims while preserving every supported workflow through the installed `ashare_quant` CLI.

**Architecture:** Keep `src/ashare_quant/` as the only Python implementation tree. Replace root-script execution with package commands, retain research tools only when they still document an active decision, and make the clean root layout an automated architecture invariant.

**Tech Stack:** Python 3.9, setuptools `src` layout, `unittest`, PowerShell/Windows batch, Flask.

---

### Task 1: Lock the clean-root and CLI contracts

**Files:**
- Modify: `tests/test_cli.py`
- Modify: `tests/test_architecture_boundaries.py`
- Delete: `tests/test_compat_imports.py`

**Steps:**
1. Add assertions for the supported CLI commands that replace useful root scripts.
2. Add a repository-boundary test that rejects root-level Python files.
3. Run the focused tests and confirm the clean-root assertion fails before deletion.

### Task 2: Complete the unified CLI

**Files:**
- Modify: `src/ashare_quant/__main__.py`

**Steps:**
1. Register the maintained momentum, theme, P5 research and P6 research commands.
2. Run `python -m ashare_quant --help` with `PYTHONPATH=src`.
3. Run `tests/test_cli.py` and confirm all command modules expose `main()`.

### Task 3: Remove obsolete source and compatibility files

**Files:**
- Delete: all root-level `*.py` compatibility shims and `_bootstrap.py`
- Delete: `legacy/*.py`
- Delete: `src/ashare_quant/strategies/p7.py`
- Delete: `src/ashare_quant/research/p5_opt_experiment.py`
- Delete: `src/ashare_quant/research/p5_opt_round2.py`

**Steps:**
1. Delete only files confirmed to have no production imports.
2. Search the repository for deleted module names and remove live references.
3. Run compile and focused architecture tests.

### Task 4: Migrate launchers and documentation

**Files:**
- Modify: `start.bat`
- Modify: `setup.bat`
- Modify: `README.md`
- Modify: `AGENTS.md`
- Modify: `docs/user-guide.md`
- Modify: `docs/development.md`
- Modify: `docs/architecture/overview.md`
- Create: `docs/adr/0003-remove-compatible-entrypoints.md`
- Modify: `docs/adr/README.md`
- Modify: `docs/adr/0002-preserve-compatible-entrypoints.md`

**Steps:**
1. Make setup install the project in editable mode.
2. Make the Windows launcher run `python -m ashare_quant web` and keep batch content ASCII-safe.
3. Replace current operational documentation with package commands; leave historical plans unchanged.
4. Mark ADR-0002 superseded and document the clean-root decision in ADR-0003.

### Task 5: Remove generated caches and verify the migration

**Files:**
- Delete generated: `**/__pycache__/`, `.ruff_cache/`

**Steps:**
1. Resolve every cache path and verify it is inside `D:/gupiao` before recursive removal.
2. Install the local package with the required Python 3.9 using `pip install -e . --no-deps`.
3. Run `scripts/check.ps1` and all CLI `--help` smoke checks.
4. Stop the verified old Web PID, restart through the package entry point in a hidden window, and verify `/` and `/api/status`.
5. Re-run the clean-root and stale-reference searches and report exact removals.

No commits are created because the worktree already contains user-owned and refactor changes that must not be mixed into an unsolicited commit.
