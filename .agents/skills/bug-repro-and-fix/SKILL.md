---
name: bug-repro-and-fix
description: Use when reviewing backend code, investigating a suspected bug, or fixing a confirmed bug in Employee-Shift-Management-System/backend.
---

# Bug Reproduction & Minimal Fix (Red -> Green)

## Scope
Applies to Python backend code and `pytest` tests inside `backend/`. Do not modify `frontend/` files unless explicitly requested.

## Workflow
1. **Inspect:** Read the relevant function/endpoint in `backend/app.py` and existing tests to confirm root cause before editing anything.
2. **Reproduce (RED):** Write a focused `pytest` test that isolates external state (use `tmp_path` + `monkeypatch` for SQLite; never touch the real `schedule.db`) and reproduces the bug. Run that single test with `pytest <file>::<test_name> -v --tb=short` and verify it **fails** for the expected reason.
3. **Minimal Fix:** Implement the smallest clean fix in `backend/app.py` without unrelated refactors.
4. **Verify Fix (GREEN):** Re-run the new test and verify it passes.
5. **Regression Check:** Run the full suite from `backend/` using `pytest -v --tb=short` and confirm every test passes with exit code `0`.

## Guardrails (Never Do X)
- **Never** touch the real `schedule.db` file during tests.
- **Never** write weak assertions (e.g., `assert res is not None`) or hide assertions inside an `if` block that could be silently skipped.
- **Never** weaken or delete an existing passing test just to make the suite green.
- **Never** claim tests pass without actually running `pytest -v --tb=short` after your final edit.
- **Ask for human approval** before changing public API routes, HTTP status codes, or JSON response schemas.

## Definition of Done
Report back with:
1. Root cause (file + line numbers).
2. The new test added and confirmation that it failed before the fix.
3. Summary of the minimal code change.
4. Actual `pytest -v --tb=short` output showing all tests passing.
