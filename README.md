# Webhook Observatory — backend

Receives webhooks on unique URLs, stores them for inspection and forwards them to HTTP
destinations with retries, a dead-letter state and manual replay. This repository holds the REST
API and the worker.

Current state: the foundation only (`GET /health`, database, migrations, worker placeholder). See
[docs/roadmap.md](docs/roadmap.md).

## Run locally

Requirements: Docker Desktop. [uv](https://docs.astral.sh/uv/) is optional, for editor support.

```powershell
copy .env.example .env
docker compose up -d --build
docker compose run --rm api alembic upgrade head
curl.exe localhost:8000/health        # {"status":"ok"}
```

- API docs: http://localhost:8000/docs
- Demo destination (go-httpbin): http://localhost:8080

## Everyday commands

```powershell
docker compose logs -f api worker
docker compose run --rm api pytest
docker compose run --rm api ruff check . --fix
docker compose run --rm api ruff format .
docker compose down        # keep data
docker compose down -v     # wipe the database
```

Only `app/`, `tests/`, `migrations/` and `alembic.ini` are mounted into the containers. After
changing anything else (dependencies, `pyproject.toml`, `.env.example`), rebuild with
`docker compose up -d --build`.

Without Docker, `uv run pytest` runs the unit tests and skips the ones that need PostgreSQL.

## Troubleshooting

**Port 5432 is not available.** A PostgreSQL installed on the host is probably using it. Set
`DB_HOST_PORT=5433` in `.env`. Containers still talk to each other on 5432.

**Database `webhook_observatory_test` does not exist.** The init script only runs on an empty data
volume. Create it by hand, or wipe the volume (this deletes all data):

```powershell
docker compose exec db createdb -U postgres webhook_observatory_test
# or: docker compose down -v
```

## Documentation

Why and how: [docs/](docs/README.md). Behavior: `openspec/specs/`. Work in progress:
`openspec/changes/`.
