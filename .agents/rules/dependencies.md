# Dependency and Library Rules

These rules apply whenever dependencies or third-party libraries are added, replaced, upgraded, or removed.

## Approved Sources

- Declare runtime dependencies in `pyproject.toml` under `project.dependencies`; optional features belong in `project.optional-dependencies` (`v2_3`, `v2_4`, `media`). Keep the minimal `requirements.txt` consistent for runtime packages.
- Prefer the standard library, FastAPI, Pydantic and libraries already present. Do not add a second library for a capability already covered.
- Do not expose vendor SDK JSON, HTTP, logging, or utility classes as project public API. Use them through existing adapters.

## Adding or Changing a Dependency

- First confirm that existing dependencies do not provide the capability. State the concrete need and use in the change description.
- Do not add a new module or service just to carry dependencies. The layout in AGENTS.md is fixed unless the user approves a change.
- Test dependencies follow the same rules; pytest is already a dependency.
- When upgrading a cross-cutting library, run the full pytest suite and update any affected adapter, contract, and configuration code together.
- Do not commit virtual environments, wheels, local repository paths, or dependency caches.
