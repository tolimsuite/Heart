# Code Style Rules

These rules apply to all source code in the repository. Also follow the root AGENTS.md.

## Structure

- Organize code by feature and follow the existing layers. Do not create empty modules, packages, or directories.
- Routers handle protocol binding, validation, dependency lookup, and service calls only. Business branches, persistence calls, and provider calls belong in capabilities services and infrastructure adapters.
- Respect the dependency direction in AGENTS.md. Do not introduce outer-layer dependencies into domain or capability types.
- Extract shared utilities only after a second real use, and place them in the appropriate existing module.
- Do not change formatting, naming, or implementation unrelated to the current task.

## Naming

- Use Heart as the service name and `heart` as the lowercase identifier where the context requires it.
- Use intention-revealing English identifiers: classes PascalCase, functions/variables/files snake_case, constants UPPER_SNAKE_CASE.
- Do not rename existing public APIs, database tables or columns, configuration keys, or HTTP paths for style alone. Those are contracts and need a migration note.

## Code

- Use Python type hints and `from __future__ import annotations`. Prefer immutable values and return empty collections only when empty is a valid answer.
- Use Pydantic v2 models for inbound request/response contracts and configuration. Do not use mutable default arguments.
- Do not leave dead code, unused parameters, or commented-out implementations.
- Catch the narrowest useful exception; do not swallow errors or discard their causes.
- Use the project logging facilities; do not use `print` as operational logging.
- Follow .agents/rules/comment.md for comments.

## Formatting

- Match the surrounding Python style and keep UTF-8 encoding. Do not reformat unrelated files.
- There is no configured repository-wide formatter; the full pytest suite remains the required verification.

## Dependencies

- Do not add a library unless the standard library, FastAPI, Pydantic or an approved dependency cannot meet a concrete requirement.
- Dependencies and extras belong in `pyproject.toml`; keep `requirements.txt` consistent for runtime packages. See .agents/rules/dependencies.md.
