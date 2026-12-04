# delivery-dispatch Specification

## Purpose
TBD - created by archiving change deliver-events. Update Purpose after archive.
## Requirements
### Requirement: The worker claims due deliveries exclusively
The worker SHALL repeatedly claim deliveries that are `pending` and due (`next_attempt_at` not in
the future), oldest due first, up to `WORKER_BATCH_SIZE` per claim. Claiming a delivery MUST, in one
atomic step, set its status to `processing`, increment `attempt_count` by one, set
`lease_expires_at` to `LEASE_SECONDS` after the claim, and record a new attempt with
`attempt_number` equal to the new `attempt_count` and outcome `in_progress`. The claim MUST be
durable before any request is sent to the destination. A delivery MUST NOT be claimed by more than
one claimer at the same time, whether the claimers are tasks of one worker or separate worker
processes, and concurrent claimers MUST NOT wait for each other's claimed rows.

#### Scenario: Pending delivery is claimed and attempted
- **GIVEN** a `pending` delivery to an active destination that answers `200`
- **WHEN** the worker runs one iteration
- **THEN** the delivery has `attempt_count` `1` and exactly one attempt with `attempt_number` `1`

#### Scenario: Claimed state before sending
- **GIVEN** a `pending` delivery to an active destination
- **WHEN** a claim is made and committed but the request has not been sent yet
- **THEN** the delivery is `processing` with `attempt_count` `1` and a `lease_expires_at` about `LEASE_SECONDS` in the future
- **AND** it has one attempt with outcome `in_progress`, a `started_at` and no `finished_at`

#### Scenario: A held claim is skipped, not waited for
- **GIVEN** three `pending` deliveries to active destinations
- **AND** claimer A has claimed two of them in a transaction that is still open
- **WHEN** claimer B claims with a batch size of 10
- **THEN** B returns immediately with only the third delivery

#### Scenario: Concurrent claimers never share a delivery
- **GIVEN** 50 `pending` deliveries to active destinations
- **WHEN** 5 claimers, each with a batch size of 20, claim concurrently until nothing is left
- **THEN** every delivery is claimed exactly once across all claimers
- **AND** every delivery has exactly one attempt

#### Scenario: Batch size respected
- **GIVEN** `WORKER_BATCH_SIZE` is `2` and five `pending` deliveries are due
- **WHEN** one claim is made
- **THEN** exactly two deliveries are claimed, the two with the earliest `next_attempt_at`

#### Scenario: Deliveries not yet due are not claimed
- **GIVEN** a `pending` delivery whose `next_attempt_at` is in the future
- **WHEN** a claim is made
- **THEN** the delivery is not claimed and stays `pending`

#### Scenario: Terminal deliveries are not claimed
- **GIVEN** a `succeeded` delivery and a `dead_letter` delivery
- **WHEN** a claim is made
- **THEN** neither is claimed and neither changes

### Requirement: Deliveries of disabled destinations pause
The worker SHALL NOT claim deliveries whose destination is `disabled`. Such deliveries MUST stay
`pending` with no new attempt, and MUST become claimable again when the destination is re-enabled.

#### Scenario: Disabled destination's delivery is not claimed
- **GIVEN** a `pending` delivery to destination `D`, and `D` is then disabled
- **WHEN** the worker runs an iteration
- **THEN** the delivery stays `pending` with `attempt_count` `0` and no attempts

#### Scenario: Re-enabled destination resumes
- **GIVEN** a `pending` delivery to a `disabled` destination `D` that answers `200`
- **WHEN** `D` is re-enabled and the worker runs an iteration
- **THEN** the delivery becomes `succeeded`

### Requirement: Ingest never waits for destinations
Accepting a webhook SHALL NOT contact any destination; sending happens only in the worker, after
the ingest response. The ingest response time MUST NOT depend on how slow or unreachable the
destinations are.

#### Scenario: Slow destination does not slow ingest
- **GIVEN** an active endpoint linked to an active destination that takes 10 seconds to answer
- **WHEN** a sender posts a webhook to the endpoint
- **THEN** the `202` response is returned without any request having been made to the destination
- **AND** the delivery is `pending` until the worker processes it

### Requirement: The request sent to the destination
For each attempt the worker SHALL send an HTTP `POST` to the destination's current URL whose body is
exactly the stored event body bytes. It MUST send `Content-Type` equal to the event's stored content
type (and no `Content-Type` when the event had none), `User-Agent: WebhookObservatory/<version>`,
`Idempotency-Key` and `X-Webhook-Observatory-Delivery-Id` equal to the delivery id,
`X-Webhook-Observatory-Event-Id` equal to the event id and `X-Webhook-Observatory-Attempt` equal to
the attempt number. When the destination has an auth header configured, the worker MUST send it
with its decrypted value. The sender's original headers and query string MUST NOT be forwarded.
Proxy settings from the environment MUST NOT be used.

#### Scenario: Body and headers
- **GIVEN** an event with `Content-Type: application/json` and body `{ "b":1,  "a" :2 }` and a `pending` delivery `L` to an active destination
- **WHEN** the worker attempts `L`
- **THEN** the destination receives `POST` with body byte-for-byte `{ "b":1,  "a" :2 }` and `Content-Type: application/json`
- **AND** headers `Idempotency-Key` and `X-Webhook-Observatory-Delivery-Id` equal to `L`'s id, `X-Webhook-Observatory-Event-Id` equal to the event id, `X-Webhook-Observatory-Attempt: 1` and a `User-Agent` starting with `WebhookObservatory/`

#### Scenario: Event without content type
- **GIVEN** an event received with no `Content-Type` and an empty body
- **WHEN** the worker attempts its delivery
- **THEN** the destination receives a `POST` with an empty body and no `Content-Type` header

#### Scenario: Binary body
- **GIVEN** an event whose body is the bytes `00 FF FE 80 0A`
- **WHEN** the worker attempts its delivery
- **THEN** the destination receives exactly those 5 bytes

#### Scenario: Auth header sent decrypted
- **GIVEN** a destination with auth header `X-Hook-Key: dest-secret-123`
- **WHEN** the worker attempts a delivery to it
- **THEN** the destination receives `X-Hook-Key: dest-secret-123`

#### Scenario: Sender headers not forwarded
- **GIVEN** an event received with headers `X-Request-Id: req_42` and `Authorization: Bearer abc123`
- **WHEN** the worker attempts its delivery
- **THEN** the destination request contains neither `X-Request-Id` nor `Authorization`

#### Scenario: Current destination URL used
- **GIVEN** a `pending` delivery to destination `D`, and `D`'s URL is then changed from `https://old.example.com/hook` to `https://new.example.com/hook`
- **WHEN** the worker attempts the delivery
- **THEN** the request is sent to `https://new.example.com/hook`

### Requirement: Destination URL is validated before every attempt
Before sending each attempt the worker SHALL re-apply the destination URL safety rules, including
resolving the host and rejecting any non-public address unless `ALLOW_PRIVATE_DESTINATIONS` is
`true`. When the URL is rejected the worker MUST NOT send any request; the attempt MUST be recorded
with outcome `permanent_error`, `error_code` `url_rejected`, an `error_message` naming the reason
code only (never the URL or a resolved address), no `http_status` and no `duration_ms`, and the
delivery MUST become `dead_letter` with `dead_letter_reason` `destination_rejected`.

#### Scenario: Host now resolves to a private address
- **GIVEN** `ALLOW_PRIVATE_DESTINATIONS` is `false` and a destination `https://hooks.example.com/x` that was public when saved
- **AND** `hooks.example.com` now resolves to `10.0.0.5`
- **WHEN** the worker attempts a delivery to it
- **THEN** no request is sent
- **AND** the attempt has outcome `permanent_error`, `error_code` `url_rejected` and an `error_message` that contains neither `hooks.example.com` nor `10.0.0.5`
- **AND** the delivery is `dead_letter` with `dead_letter_reason` `destination_rejected` and `last_error_code` `url_rejected`

#### Scenario: Host no longer resolves
- **GIVEN** `ALLOW_PRIVATE_DESTINATIONS` is `false` and the destination's host does not resolve
- **WHEN** the worker attempts a delivery to it
- **THEN** no request is sent and the delivery is `dead_letter` with `dead_letter_reason` `destination_rejected`

#### Scenario: Private destinations allowed in local development
- **GIVEN** `ALLOW_PRIVATE_DESTINATIONS` is `true` and a destination `http://httpbin:8080/status/200` that resolves to a private address
- **WHEN** the worker attempts a delivery to it
- **THEN** the request is sent and the delivery becomes `succeeded`

### Requirement: Redirects are not followed
The worker SHALL NOT follow redirects. A `3xx` response MUST be recorded as the attempt's result
(outcome `permanent_error`, `http_status` the response status, `error_code` `http_<status>`) and the
delivery MUST become `dead_letter` with `dead_letter_reason` `non_retryable_response`. No request
MUST be sent to the redirect target.

#### Scenario: Destination redirects
- **GIVEN** a destination that answers `302` with `Location: http://169.254.169.254/latest/meta-data/`
- **WHEN** the worker attempts a delivery to it
- **THEN** no request is sent to `169.254.169.254`
- **AND** the attempt has `http_status` `302`, outcome `permanent_error` and `error_code` `http_302`
- **AND** the delivery is `dead_letter` with `dead_letter_reason` `non_retryable_response`

### Requirement: Attempts are time-limited
Each attempt SHALL be limited to the destination's `timeout_ms` for the whole HTTP exchange,
including a response that arrives slowly; the connect phase MUST be limited to at most 5 seconds.
An attempt that exceeds its limit MUST be recorded with outcome `retryable_error` and `error_code`
`timeout`.

#### Scenario: Destination does not answer in time
- **GIVEN** a destination with `timeout_ms` `1000` that takes 3 seconds to answer
- **WHEN** the worker attempts a delivery to it
- **THEN** the attempt finishes after about 1 second with outcome `retryable_error`, `error_code` `timeout` and no `http_status`

#### Scenario: Destination drips its response
- **GIVEN** a destination with `timeout_ms` `1000` that sends response headers at once and then one body byte every 500 ms for 10 seconds
- **WHEN** the worker attempts a delivery to it
- **THEN** the attempt finishes within about 1 second of being sent

### Requirement: Attempt results are recorded
When an attempt finishes the worker SHALL record on the attempt its `outcome`, `finished_at`,
`duration_ms` (elapsed time of the HTTP exchange, `null` when no request was sent), `http_status`
(when a response was received), a normalized `error_code` and a short fixed `error_message` for
failures, and a `response_excerpt` for every received response: the first 2048 bytes of the
response body decoded as UTF-8 with invalid bytes and NUL characters replaced by U+FFFD, at most
2048 characters. The worker MUST NOT read more of the response body than needed for the excerpt.
`error_message` MUST NOT contain the destination URL or any library exception text. Errors are
classified as follows:

| Result | `error_code` | `outcome` |
|---|---|---|
| 2xx | `null` | `success` |
| 408, 425, 429 or 5xx | `http_<status>` | `retryable_error` |
| any other status | `http_<status>` | `permanent_error` |
| timeout | `timeout` | `retryable_error` |
| connection could not be established (refused, reset, DNS or TLS failure) | `connect_error` | `retryable_error` |
| other transport error | `request_error` | `retryable_error` |
| URL rejected at send time | `url_rejected` | `permanent_error` |
| auth header cannot be decrypted | `auth_header_unreadable` | `permanent_error` |

#### Scenario: Successful attempt recorded
- **GIVEN** a destination that answers `200` with body `{"ok":true}`
- **WHEN** the worker attempts a delivery to it
- **THEN** the attempt has outcome `success`, `http_status` `200`, `response_excerpt` `{"ok":true}`, `error_code` `null`, a `finished_at` and a non-negative `duration_ms`

#### Scenario: Large response body is cut
- **GIVEN** a destination that answers `200` with a 5 MB body
- **WHEN** the worker attempts a delivery to it
- **THEN** the attempt's `response_excerpt` is the first 2048 characters of the body

#### Scenario: Non-UTF-8 response body
- **GIVEN** a destination that answers `500` with the body bytes `6F 6B 00 FF`
- **WHEN** the worker attempts a delivery to it
- **THEN** the attempt's `response_excerpt` is `ok` followed by two U+FFFD characters

#### Scenario: Server error classified as retryable
- **GIVEN** a destination that answers `503`
- **WHEN** the worker attempts a delivery to it
- **THEN** the attempt has outcome `retryable_error`, `http_status` `503` and `error_code` `http_503`

#### Scenario: Client error classified as permanent
- **GIVEN** a destination that answers `404`
- **WHEN** the worker attempts a delivery to it
- **THEN** the attempt has outcome `permanent_error`, `http_status` `404` and `error_code` `http_404`

#### Scenario: Rate limited classified as retryable
- **GIVEN** a destination that answers `429`
- **WHEN** the worker attempts a delivery to it
- **THEN** the attempt has outcome `retryable_error` and `error_code` `http_429`

#### Scenario: Connection refused
- **GIVEN** a destination whose host refuses connections
- **WHEN** the worker attempts a delivery to it
- **THEN** the attempt has outcome `retryable_error`, `error_code` `connect_error`, no `http_status` and no `response_excerpt`
- **AND** its `error_message` does not contain the destination URL

### Requirement: Deliveries finish as succeeded or dead-lettered
After an attempt is recorded the worker SHALL finish the delivery: a `success` outcome MUST make it
`succeeded`; any other outcome MUST make it `dead_letter` (this change does not retry). In both
cases `lease_expires_at` MUST be cleared and `completed_at` set. A `dead_letter` delivery MUST have
`last_error_code` equal to the attempt's `error_code` and `dead_letter_reason`:
`non_retryable_response` for a `permanent_error` with an HTTP status, `destination_rejected` for
`url_rejected` and `auth_header_unreadable`, and `retries_not_enabled` for a `retryable_error`.

#### Scenario: Succeeded
- **GIVEN** a destination that answers `204`
- **WHEN** the worker attempts a delivery to it
- **THEN** the delivery is `succeeded` with `completed_at` set, `lease_expires_at` `null`, `last_error_code` `null` and `dead_letter_reason` `null`

#### Scenario: Permanent failure dead-lettered
- **GIVEN** a destination that answers `400`
- **WHEN** the worker attempts a delivery to it
- **THEN** the delivery is `dead_letter` with `dead_letter_reason` `non_retryable_response`, `last_error_code` `http_400`, `completed_at` set and `lease_expires_at` `null`

#### Scenario: Retryable failure dead-lettered without retry
- **GIVEN** a destination with `max_attempts` `5` that answers `500`
- **WHEN** the worker attempts a delivery to it
- **THEN** the delivery is `dead_letter` with `attempt_count` `1`, `dead_letter_reason` `retries_not_enabled` and `last_error_code` `http_500`
- **AND** later worker iterations make no further attempt

#### Scenario: Unreadable auth header
- **GIVEN** a destination whose stored auth header was encrypted with a different `SECRETS_ENCRYPTION_KEY`
- **WHEN** the worker attempts a delivery to it
- **THEN** no request is sent
- **AND** the attempt has outcome `permanent_error` and `error_code` `auth_header_unreadable`
- **AND** the delivery is `dead_letter` with `dead_letter_reason` `destination_rejected`

### Requirement: A worker that lost its claim cannot overwrite the delivery
The worker SHALL finish a delivery only if it is still `processing` with the same `attempt_count`
as when it was claimed. If the delivery has changed in the meantime, the worker MUST leave the
delivery as it is (recording only its own attempt's result) and log the event without secrets.

#### Scenario: Stale finish discarded
- **GIVEN** a worker claimed delivery `L` as attempt `1`
- **AND** before it finishes, `L`'s `attempt_count` becomes `2` (another claim took it over)
- **WHEN** the first worker finishes with a `200` response
- **THEN** `L`'s status and `attempt_count` are unchanged by that finish
- **AND** attempt `1` is recorded with outcome `success`

### Requirement: The worker never logs or stores secrets
Worker log records and stored attempts SHALL NOT contain the destination auth header value, the
destination URL, the event body or the request headers sent. Log records SHALL identify work by
delivery id, attempt number and codes only.

#### Scenario: Nothing sensitive in logs
- **GIVEN** log capture at `DEBUG` level and a destination `https://hooks.example.com/t/url-token-777` with auth header value `dest-secret-123`
- **AND** an event with body `body-marker-555`
- **WHEN** the worker attempts deliveries to it that succeed, fail with `500`, and time out
- **THEN** no captured log record contains `dest-secret-123`, `url-token-777` or `body-marker-555`

