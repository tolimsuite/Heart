# Data and Storage Rules

These rules apply to SQLite, PostgreSQL, migrations, caches, vector/object storage, and task persistence.

## Approved Stores

- Use the existing persistence layer under `app/infrastructure/persistence/` through `app/domain/ports` / `DatabasePort`. SQLite is the local default; PostgreSQL is the production implementation. Do not add a second ORM, database driver or cache client for the same purpose.
- Use parameterized SQL through the existing database facade. Never concatenate external input into SQL.
- Use the existing vector, object storage and cache adapters for those concerns; do not put alternate clients in business code.
- Do not store state only in cache. Set explicit TTLs for cache keys.

## Schema and Migrations

- Keep schema changes compatible with the default SQLite schema in `app/infrastructure/persistence/database.py` and the PostgreSQL migrations in `migrations/*.sql`.
- PostgreSQL migrations are applied through `scripts/migrate_postgres.py` (or the migration module); never silently assume migrations ran. State the deployment impact and rollback plan for schema changes.
- Use lower snake_case names. Add indexes for real query patterns, not speculatively.
- Use the existing time and serialization conventions. Do not store timezone-ambiguous datetimes or leak internal fields into API contracts.

## Transactions and Concurrency

- Protect multi-step writes with the existing transaction/connection facilities at the service layer, not in routers.
- Background jobs, queue consumers and recovery flows must be idempotent and use leases or idempotency keys where needed. Do not treat another instance's active task as a zombie.
- Persist task failure state and recovery information in the existing task model; do not silently continue.

## Review

Confirm no new store was introduced, SQL uses parameter binding, transaction and concurrency boundaries are correct, SQLite and PostgreSQL stay compatible, and naming matches existing contracts.
