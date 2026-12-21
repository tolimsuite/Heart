# Testing Rules

These rules apply to tests and pre-handoff verification.

## Coverage

- Add or update tests for behavior changes. Fixes should include a regression test that demonstrates the defect whenever practical.
- Do not delete, skip, or weaken assertions to make the suite pass. If reliable testing is not possible, state why and the residual risk in the handoff.
- Contract tests live in `tests/contract`; integration tests use FastAPI `TestClient` and temporary SQLite state in `tests/integration`; focused unit tests live in `tests/unit`.
- After changing API routes, request models, model capability definitions or response shapes, update affected contract tests under `tests/contract` and `tests/integration`.

## Test Design

- Use pytest and the existing fixtures in `tests/conftest.py`. Use `tmp_path` for files and databases so tests are isolated.
- Keep unit tests deterministic and isolated: do not depend on real network calls, shared mutable files, execution order, wall-clock time, or sleep. Use `monkeypatch`, `httpx.MockTransport` or local stub clients for external calls.
- Use integration tests only when the behavior under test genuinely depends on real infrastructure semantics. Do not disable security or validation checks just to make tests pass.
- For HTTP tests use FastAPI's `TestClient`; settings may be constructed directly for the app factory.
- Assert specific values or errors. Do not use a not-null check as the only outcome assertion.
- Optional backend tests may skip when optional dependencies or credentials are absent. Report skips accurately; never report an unexecuted check as passing.

## Verification

- Full verification command from the repository root:

    python -m pytest -q

- Focused tests are useful during development but do not replace the full suite before handoff.
- Run the suite in the project environment (a local virtualenv is fine). If verification cannot run, report the specific reason and what was skipped.
- If the suite emits warnings, state the warning accurately; do not treat warnings as new guarantees.
