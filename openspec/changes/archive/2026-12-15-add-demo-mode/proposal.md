## Why

A public instance that is empty, or that visitors can only look at, does not show what this project is
about: retries, recovery and dead letters. Giving visitors an ingest token would show it, but with side
effects:

- they could fill the database (at 1 MiB per event, about a thousand requests per gigabyte);
- whatever one visitor sends (text, headers, IP address) would be visible to all the others;
- each event would be forwarded to a third-party service.

This change adds a demo mode where visitors **choose a scenario and the server writes the webhook**. It
is the last of the three changes before the portfolio deployment and needs `limit-request-body` and
`add-read-only-access`.

## What Changes

- `DEMO_MODE` (default `false`). Off: no new route and no new behavior.
- **Seed**: a "Demo Store" project with three endpoints, three destinations and seven days of
  synthetic history, so the dashboard is never empty. Running it again adds only what is missing.
- **`POST /demo/webhooks`** with `{"scenario": ...}` creates one real event that goes through the real
  queue and worker:

  | `scenario` | Endpoint → destination | What the visitor sees (measured) |
  |---|---|---|
  | `success` | Orders → Orders service | Delivered at once |
  | `recovers` | Payments → Billing service | Fails twice, succeeds on attempt 3 after ~16 s |
  | `dead_letter` | Inventory → Legacy ERP | Fails 3 times, dead letter after ~17 s |

- **Demo receivers** (`POST /demo/receivers/{scenario}`): the destinations live in this same API, so the
  demo depends on no third party.
- **Rate limits**, only in demo mode: per client address, plus a cap of 60 demo webhooks per hour for
  everybody together.
- **`CLIENT_IP_HEADER`**: which header holds the visitor's address behind the hosting proxy.
- **`python -m app.demo`**: one command that migrates, seeds and runs API and worker in one container,
  because the free hosting plan has no background workers.
- New `docs/deployment.md`, with a checklist of attacks to try before sharing the link, and ADR-0016.

### Non-goals

- No visitor-written content of any kind, and no published ingest token.
- No replay or cancel for visitors. The seeded history includes one event that failed and was replayed
  successfully, so that story can be seen too.
- No general rate limiting outside demo mode (`add-rate-limiting` stays in the roadmap), no Redis.
- No CAPTCHA. No protection against someone determined to use up the free monthly quotas: the worst
  case is the demo being down until the quotas reset.
- The frontend work (demo button, read-only state) is a separate change in its repository.

## Capabilities

### New Capabilities
- `demo-mode`: activation, seeded data, scenario webhooks, receivers, limits and the single-container
  launcher.

### Modified Capabilities
- `app-configuration`: the three new settings.

## Impact

- Code: new `app/demo/` (`__main__`, `seed`, `router`, `schemas`, `service`, `limits`),
  `app/client_ip.py`; `app/config.py`, `app/main.py`, `app/openapi.py`.
- Database: no migration. The demo uses the existing tables.
- API: two new routes that exist only in demo mode. They are not in the default OpenAPI document, so
  the Bruno collection does not change; the frontend generates its types from a demo instance.
- Dependencies: none.
- Docs: `docs/deployment.md` (new), `docs/security.md`, `docs/dev-environment.md`, `docs/roadmap.md`,
  `README.md`, `.env.example`, ADR-0016 and the ADR index.

## Decisions for Lucas

1. **How much can a visitor trigger?**
   - A. 10 demo webhooks per minute per address, 60 per hour in total.
   - B. Lower or higher numbers.
   - **Recommendation: A.** Enough to play with. The worst case is bounded: 60 per hour for 7 days is
     about 10,000 events, some 20 MB at the 2 KB per event measured in the prototype.

2. **Where do demo deliveries go?**
   - A. To receivers inside this API.
   - B. To httpbin.org.
   - **Recommendation: A.** "Fails twice, then works" is impossible with httpbin, and the demo would
     break whenever httpbin does. It also avoids sending traffic to someone else's service.

3. **How does the seed build its history?**
   - A. Insert finished events, deliveries and attempts directly, with past dates.
   - B. Send real webhooks at startup and let the worker deliver them.
   - **Recommendation: A.** B cannot produce seven days of history. Live scenarios do use the real path.

4. **One container for API and worker?**
   - A. Only for the demo, through `python -m app.demo`. `compose.yaml` keeps two services.
   - B. Run the worker inside the API process everywhere.
   - **Recommendation: A.** The architecture stays as it is, and the compromise stays in one file.
