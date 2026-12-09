# Webhook Observatory — backend

Receives webhooks on unique URLs, stores them for inspection and forwards them to HTTP
destinations with retries, a dead-letter state and manual replay. This repository holds the REST
API and the worker.

Current state: projects, ingest endpoints, event capture and inspection, destinations, background
delivery with retries and dead letter, cancel and replay, optional HMAC signature verification and
optional deduplication by the provider's event id. See [docs/roadmap.md](docs/roadmap.md).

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

## Demo

With the stack running and migrated:

```powershell
Get-Content scripts/v1_demo.py | docker compose exec -T api python -
```

It plays the [demo scenario](docs/product.md#demo-scenario) against the `httpbin` container: the
delivery fails with `500`, is retried with growing delays, ends in `dead_letter`, and after the
destination URL is fixed a replay succeeds. It takes about 90 seconds with the retry settings of
`.env.example`, needs `ALLOW_PRIVATE_DESTINATIONS=true` (local only) and creates a new
`Demo Payments` project on each run. The script never prints the admin key or the ingest token.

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

## Logs

Both processes write JSON lines. Every API response has an `X-Request-ID`; worker records are found
by `event_id` / `delivery_id`.

```powershell
$logs = docker compose logs --no-log-prefix api worker |
    Where-Object { $_ -like '{*' } | ForEach-Object { $_ | ConvertFrom-Json } | Sort-Object timestamp
$logs | Where-Object event_id -eq '<event_id>' | Format-Table timestamp, service, message, attempt_number
```

More examples: [docs/dev-environment.md](docs/dev-environment.md#reading-the-logs).

## Metrics

The API serves `GET /metrics` (Prometheus format, admin key required) and the worker serves its own
on `127.0.0.1:9100`:

```powershell
curl.exe -s -H "Authorization: Bearer <ADMIN_API_KEY>" http://localhost:8000/metrics | Select-String '^webhook_'
(Invoke-WebRequest http://127.0.0.1:9100/metrics -UseBasicParsing).Content -split "`n" | Select-String '^webhook_'
```

Details: [docs/observability.md](docs/observability.md#metrics).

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
