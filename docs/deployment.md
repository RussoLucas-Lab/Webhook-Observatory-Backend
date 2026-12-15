# Deploying the public demo

One container and one PostgreSQL database, both on free plans. The container runs
`python -m app.demo`: it migrates, seeds, and runs the API and the worker
([ADR-0016](decisions/0016-demo-mode.md)).

> The steps below have been checked against the `runtime` image on a local machine, not yet against
> a hosting provider. Fix this document with whatever the first real deployment teaches.

## Services

| Service | What | Notes |
|---|---|---|
| Web service (Render) | This repository's `Dockerfile` (its last stage, `runtime`) | Command: `python -m app.demo`. Health check path: `/health` |
| PostgreSQL 17 | Any free managed database | Same region as the web service: every poll of the worker is a round trip |

**Do not add a payment method to either free account.** Without one, the worst an abuser can do is
exhaust the monthly quotas, and the demo stays down until they reset. With one, they can run up a
bill.

## Environment variables

| Variable | Value |
|---|---|
| `APP_ENV` | `production` |
| `DEMO_MODE` | `true` |
| `DATABASE_URL` | See below |
| `ADMIN_API_KEY` | A new random key. **Never shared** |
| `READONLY_API_KEY` | Another random key. This one is public |
| `SECRETS_ENCRYPTION_KEY` | A new Fernet key |
| `PUBLIC_BASE_URL` | The service's own public URL, e.g. `https://<name>.onrender.com`. The demo deliveries go there |
| `CORS_ORIGINS` | The frontend's origin, e.g. `https://<frontend-host>` (no trailing slash) |
| `CLIENT_IP_HEADER` | `CF-Connecting-IP` on Render. Check it with the checklist below |
| `WORKER_METRICS_PORT` | `0`: the port has no authentication and nothing scrapes it |
| `RETENTION_DAYS` | `7` |

`PORT` is set by the platform and read by the launcher. Leave `ALLOW_PRIVATE_DESTINATIONS` unset.

### Database URL

The driver is part of the URL:

```
postgresql+asyncpg://USER:PASSWORD@HOST:5432/DATABASE?ssl=require
```

Providers usually show `postgresql://…?sslmode=require`. Change the scheme, write `ssl=` instead of
`sslmode=`, and drop any other parameter (such as `channel_binding`): `asyncpg` rejects them.
Percent-encode special characters in the password.

### Keys

```powershell
# Run twice: one for ADMIN_API_KEY, one for READONLY_API_KEY.
docker compose run --rm --no-deps api python -c "import secrets; print(secrets.token_urlsafe(32))"
# SECRETS_ENCRYPTION_KEY
docker compose run --rm --no-deps api python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Do not reuse the keys of your local `.env`.

## What to expect

- The first request after the service has slept waits for migrations and the seed.
- The demo allows 10 webhooks per minute per address and 60 per hour in total. Other requests are
  limited to 240 per minute per address. These are constants in `app/demo/`.
- One instance only: the per-address counters live in memory.
- In a local run the container used about 160 MiB.

## Checklist before sharing the link

Run these against the deployed URL, from PowerShell. Every one must pass.

```powershell
$base = "https://<name>.onrender.com"
$read = "<READONLY_API_KEY>"
$zero = "00000000-0000-0000-0000-000000000000"
'{"scenario":"success"}' | Set-Content scenario.json -Encoding ascii
```

**1. A 30 MB body without a key is refused** (expect `413`):

```powershell
[IO.File]::WriteAllBytes("$PWD\big.bin", [byte[]]::new(30MB))
curl.exe -s -o NUL -w "%{http_code}`n" -X POST "$base/api/v1/projects" -H "Content-Type: application/json" --data-binary "@big.bin"
```

**2. The read-only key cannot write** (expect `403` on every line):

```powershell
$writes = "POST projects", "PATCH projects/$zero", "POST projects/$zero/endpoints",
  "PATCH endpoints/$zero", "POST endpoints/$zero/revoke", "POST projects/$zero/destinations",
  "PATCH destinations/$zero", "PUT endpoints/$zero/destinations/$zero",
  "DELETE endpoints/$zero/destinations/$zero", "POST events/$zero/replay",
  "POST deliveries/$zero/cancel"
foreach ($w in $writes) {
  $method, $path = $w -split " "
  $code = curl.exe -s -o NUL -w "%{http_code}" -X $method "$base/api/v1/$path" -H "Authorization: Bearer $read"
  "$code $w"
}
```

`$base/openapi.json` lists every operation: check that no write is missing here.

**3. The 11th demo webhook in a minute is refused** (expect ten `202`, then `429`):

```powershell
1..11 | ForEach-Object {
  curl.exe -s -o NUL -w "%{http_code}`n" -X POST "$base/demo/webhooks" -H "Content-Type: application/json" --data-binary "@scenario.json"
}
```

**4. A forged address does not reset the limit.** Wait a minute, then repeat step 3 sending a
different fake address each time. The 11th must still be refused. A rejection by the provider's edge
is also fine; eleven `202` is not.

```powershell
1..11 | ForEach-Object {
  curl.exe -s -o NUL -w "%{http_code}`n" -X POST "$base/demo/webhooks" -H "Content-Type: application/json" -H "CF-Connecting-IP: 198.51.100.$_" -H "X-Forwarded-For: 198.51.100.$_" --data-binary "@scenario.json"
}
```

If it fails, the per-address limit can be bypassed. The hourly cap still holds, but find the right
header before sharing.

**5. Metrics stay private** (expect `403`):

```powershell
curl.exe -s -o NUL -w "%{http_code}`n" "$base/metrics" -H "Authorization: Bearer $read"
```

**6. A foreign origin gets no CORS permission** (expect no `access-control-allow-origin` line):

```powershell
curl.exe -s -D - -o NUL "$base/api/v1/access" -H "Authorization: Bearer $read" -H "Origin: https://evil.example"
```

Then delete `scenario.json` and `big.bin`, and open the dashboard: the history should be there and
the webhooks of steps 3 and 4 should have been delivered.
