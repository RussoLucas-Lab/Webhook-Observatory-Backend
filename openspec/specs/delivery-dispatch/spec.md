# delivery-dispatch Specification

## Purpose
TBD - created by archiving change deliver-events. Update Purpose after archive.
## Requirements
### Requirement: The worker claims due deliveries exclusively
The worker SHALL repeatedly claim deliveries that are `pending` or `retry_scheduled` and due
(`next_attempt_at` not in the future), oldest due first, up to `WORKER_BATCH_SIZE` per claim.
Claiming a delivery MUST, in one atomic step, set its status to `processing`, increment
`attempt_count` by one, set `lease_expires_at` to `LEASE_SECONDS` after the claim, and record a new
attempt with `attempt_number` equal to the new `attempt_count` and outcome `in_progress`. The claim
MUST be durable before any request is sent to the destination. A delivery MUST NOT be claimed by
more than one claimer at the same time, whether the claimers are tasks of one worker or separate
worker processes, and concurrent claimers MUST NOT wait for each other's claimed rows.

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
- **GIVEN** 50 due deliveries to active destinations, half `pending` and half `retry_scheduled`
- **WHEN** 5 claimers, each with a batch size of 20, claim concurrently until nothing is left
- **THEN** every delivery is claimed exactly once across all claimers
- **AND** every delivery gains exactly one new attempt

#### Scenario: Batch size respected
- **GIVEN** `WORKER_BATCH_SIZE` is `2` and five `pending` deliveries are due
- **WHEN** one claim is made
- **THEN** exactly two deliveries are claimed, the two with the earliest `next_attempt_at`

#### Scenario: Deliveries not yet due are not claimed
- **GIVEN** a `pending` delivery whose `next_attempt_at` is in the future
- **WHEN** a claim is made
- **THEN** the delivery is not claimed and stays `pending`

#### Scenario: Due retry is claimed as the next attempt
- **GIVEN** a `retry_scheduled` delivery with `attempt_count` `1` whose `next_attempt_at` has passed
- **WHEN** a claim is made
- **THEN** the delivery is `processing` with `attempt_count` `2` and a new attempt with `attempt_number` `2` and outcome `in_progress`
- **AND** attempt `1` is unchanged

#### Scenario: Retry not yet due is not claimed
- **GIVEN** a `retry_scheduled` delivery whose `next_attempt_at` is 30 seconds in the future
- **WHEN** the worker runs several iterations within one second
- **THEN** the delivery stays `retry_scheduled`, no request is sent and no attempt is added

#### Scenario: Terminal deliveries are not claimed
- **GIVEN** a `succeeded` delivery, a `dead_letter` delivery and a `cancelled` delivery
- **WHEN** a claim is made
- **THEN** none is claimed and none changes

### Requirement: Deliveries of disabled destinations pause
The worker SHALL NOT claim deliveries whose destination is `disabled`. Such deliveries MUST keep
their status (`pending` or `retry_scheduled`) with no new attempt, and MUST become claimable again
when the destination is re-enabled.

#### Scenario: Disabled destination's delivery is not claimed
- **GIVEN** a `pending` delivery to destination `D`, and `D` is then disabled
- **WHEN** the worker runs an iteration
- **THEN** the delivery stays `pending` with `attempt_count` `0` and no attempts

#### Scenario: Scheduled retry pauses while the destination is disabled
- **GIVEN** a `retry_scheduled` delivery to destination `D` whose `next_attempt_at` has passed, and `D` is then disabled
- **WHEN** the worker runs an iteration
- **THEN** the delivery stays `retry_scheduled` with the same `attempt_count` and no new attempt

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
Before sending each attempt, the first one and every retry, the worker SHALL re-apply the
destination URL safety rules, including resolving the host and rejecting any non-public address
unless `ALLOW_PRIVATE_DESTINATIONS` is `true`. When the check does not pass the worker MUST NOT
send any request, and the attempt MUST be recorded with no `http_status` and no `duration_ms`.
When the URL is rejected by a rule (for example it resolves to a non-public address) the attempt
MUST have outcome `permanent_error`, `error_code` `url_rejected` and an `error_message` naming the
reason code only (never the URL or a resolved address), and the delivery MUST become `dead_letter`
with `dead_letter_reason` `destination_rejected`. When the host cannot be resolved at all (no
answer, or no answer in time) the attempt MUST have outcome `retryable_error` and `error_code`
`dns_error`, and the delivery MUST be handled like any other retryable failure.

#### Scenario: Host now resolves to a private address
- **GIVEN** `ALLOW_PRIVATE_DESTINATIONS` is `false` and a destination `https://hooks.example.com/x` that was public when saved
- **AND** `hooks.example.com` now resolves to `10.0.0.5`
- **WHEN** the worker attempts a delivery to it
- **THEN** no request is sent
- **AND** the attempt has outcome `permanent_error`, `error_code` `url_rejected` and an `error_message` that contains neither `hooks.example.com` nor `10.0.0.5`
- **AND** the delivery is `dead_letter` with `dead_letter_reason` `destination_rejected` and `last_error_code` `url_rejected`

#### Scenario: Host no longer resolves
- **GIVEN** `ALLOW_PRIVATE_DESTINATIONS` is `false`, a destination `https://hooks.example.com/x` with `max_attempts` `3`, and `hooks.example.com` does not resolve
- **WHEN** the worker attempts a delivery to it
- **THEN** no request is sent
- **AND** the attempt has outcome `retryable_error`, `error_code` `dns_error` and an `error_message` that does not contain `hooks.example.com`
- **AND** the delivery is `retry_scheduled` with `last_error_code` `dns_error`

#### Scenario: Host turns private between attempts
- **GIVEN** `ALLOW_PRIVATE_DESTINATIONS` is `false` and a `retry_scheduled` delivery whose first attempt got `503` from a public address
- **AND** the destination host now resolves to `127.0.0.1`
- **WHEN** the retry is due and the worker attempts it
- **THEN** no request is sent for attempt `2`
- **AND** the delivery is `dead_letter` with `dead_letter_reason` `destination_rejected`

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
| other transport error (for example the connection is closed before a response arrives) | `request_error` | `retryable_error` |
| host cannot be resolved during the send-time URL check | `dns_error` | `retryable_error` |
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

#### Scenario: Connection closed before a response
- **GIVEN** a destination that accepts the request and closes the connection without answering
- **WHEN** the worker attempts a delivery to it
- **THEN** the attempt has outcome `retryable_error`, an `error_code` of `request_error` or `connect_error`, and no `http_status`

### Requirement: A worker that lost its claim cannot overwrite the delivery
The worker SHALL update a delivery with an attempt's result only if the delivery is still
`processing` with the same `attempt_count` as when it was claimed. If the delivery has changed in
the meantime (its lease expired and it was recovered, or claimed again), the worker MUST leave the
delivery as it is, including its status, `attempt_count`, `next_attempt_at` and
`dead_letter_reason`, and log the event without secrets. It MUST still record the result on its own
attempt, replacing an `abandoned` mark if recovery had set one; it MUST NOT change any other
attempt.

#### Scenario: Stale finish discarded
- **GIVEN** a worker claimed delivery `L` as attempt `1`
- **AND** before it finishes, `L`'s `attempt_count` becomes `2` (another claim took it over)
- **WHEN** the first worker finishes with a `200` response
- **THEN** `L`'s status and `attempt_count` are unchanged by that finish
- **AND** attempt `1` is recorded with outcome `success`

#### Scenario: Late result after the lease was recovered
- **GIVEN** a worker claimed delivery `L` as attempt `1` and stalled past its lease
- **AND** recovery marked attempt `1` `abandoned` and `L` was claimed again as attempt `2`, still in flight
- **WHEN** the first worker finishes with a `200` response
- **THEN** `L` is still `processing` with `attempt_count` `2` and the same `lease_expires_at`
- **AND** attempt `1` has outcome `success` and `http_status` `200`
- **AND** attempt `2` is still `in_progress`

#### Scenario: Late failure cannot reschedule or dead-letter
- **GIVEN** delivery `L` was recovered from an expired lease and then `succeeded` on attempt `2`
- **WHEN** the worker that held attempt `1` finishes late with a `500` response
- **THEN** `L` is still `succeeded` with `last_error_code` `null`

### Requirement: The worker never logs or stores secrets
Worker log records and stored attempts SHALL NOT contain the destination auth header value, the
destination URL, the event body or the request headers sent. Log records SHALL identify work by
delivery id, event id, attempt number and codes only.

#### Scenario: Nothing sensitive in logs
- **GIVEN** log capture at `DEBUG` level and a destination `https://hooks.example.com/t/url-token-777` with auth header value `dest-secret-123`
- **AND** an event with body `body-marker-555`
- **WHEN** the worker attempts deliveries to it that succeed, fail with `500`, and time out
- **THEN** no captured log record contains `dest-secret-123`, `url-token-777` or `body-marker-555`

#### Scenario: Records identify work by ids and codes
- **GIVEN** log capture at `DEBUG` level and a destination that answers `500`
- **WHEN** the worker attempts a delivery to it
- **THEN** every record about that attempt names it only through `delivery_id`, `event_id`, `attempt_number`, `http_status`, `duration_ms`, `error_code`, `reason`, `status`, `delay_seconds` and `error_type` members

### Requirement: Deliveries finish as succeeded, retry-scheduled or dead-lettered
After an attempt is recorded the worker SHALL update the delivery, clearing `lease_expires_at` in
every case:

- a `success` outcome MUST make it `succeeded`, with `completed_at` set and `last_error_code` and
  `dead_letter_reason` `null`;
- a `retryable_error` outcome while `attempt_count` is lower than the delivery's `max_attempts`
  MUST make it `retry_scheduled`, with `completed_at` `null`, `dead_letter_reason` `null`,
  `last_error_code` equal to the attempt's `error_code` and a `next_attempt_at` in the future;
- a `retryable_error` outcome when `attempt_count` equals `max_attempts` MUST make it `dead_letter`
  with `dead_letter_reason` `max_attempts_exhausted`;
- a `permanent_error` outcome MUST make it `dead_letter` at once, whatever attempts are left, with
  `dead_letter_reason` `non_retryable_response` when there is an HTTP status and
  `destination_rejected` for `url_rejected` and `auth_header_unreadable`.

A `dead_letter` delivery MUST have `completed_at` set and `last_error_code` equal to the last
attempt's `error_code`, and MUST NOT be attempted again. The limit is the delivery's own
`max_attempts` (the value snapshotted when it was created), not the destination's current value.
The reason `retries_not_enabled` MUST NOT be given to any delivery any more; deliveries that
already have it keep it.

#### Scenario: Succeeded
- **GIVEN** a destination that answers `204`
- **WHEN** the worker attempts a delivery to it
- **THEN** the delivery is `succeeded` with `completed_at` set, `lease_expires_at` `null`, `last_error_code` `null` and `dead_letter_reason` `null`

#### Scenario: Permanent failure dead-lettered
- **GIVEN** a destination with `max_attempts` `5` that answers `400`
- **WHEN** the worker attempts a delivery to it
- **THEN** the delivery is `dead_letter` with `attempt_count` `1`, `dead_letter_reason` `non_retryable_response`, `last_error_code` `http_400`, `completed_at` set and `lease_expires_at` `null`
- **AND** later worker iterations make no further attempt

#### Scenario: Retryable failure is scheduled for retry
- **GIVEN** a destination with `max_attempts` `5` that answers `500`
- **WHEN** the worker attempts a delivery to it
- **THEN** the delivery is `retry_scheduled` with `attempt_count` `1`, `last_error_code` `http_500`, `dead_letter_reason` `null`, `completed_at` `null`, `lease_expires_at` `null` and a `next_attempt_at` in the future
- **AND** its attempt `1` has outcome `retryable_error`

#### Scenario: Timeout is scheduled for retry
- **GIVEN** a destination with `timeout_ms` `1000` and `max_attempts` `3` that takes 3 seconds to answer
- **WHEN** the worker attempts a delivery to it
- **THEN** the attempt has outcome `retryable_error` and `error_code` `timeout`
- **AND** the delivery is `retry_scheduled` with `last_error_code` `timeout`

#### Scenario: Retry succeeds
- **GIVEN** a destination that answers `503` to the first request and `200` to the second
- **WHEN** the worker attempts a delivery to it, and attempts it again when the retry is due
- **THEN** the delivery is `succeeded` with `attempt_count` `2`, `last_error_code` `null` and `completed_at` set
- **AND** its attempts are `1` with outcome `retryable_error` and `2` with outcome `success`

#### Scenario: Attempts exhausted
- **GIVEN** a destination with `max_attempts` `3` that always answers `503`
- **WHEN** the worker attempts a delivery to it every time it is due
- **THEN** exactly three requests are sent
- **AND** the delivery is `dead_letter` with `attempt_count` `3`, `dead_letter_reason` `max_attempts_exhausted`, `last_error_code` `http_503` and `completed_at` set
- **AND** later worker iterations make no further attempt

#### Scenario: Single allowed attempt
- **GIVEN** a destination with `max_attempts` `1` that answers `500`
- **WHEN** the worker attempts a delivery to it
- **THEN** the delivery is `dead_letter` with `attempt_count` `1` and `dead_letter_reason` `max_attempts_exhausted`

#### Scenario: Permanent failure during a retry
- **GIVEN** a destination with `max_attempts` `5` that answers `503` to the first request and `410` to the second
- **WHEN** the worker attempts a delivery to it, and attempts it again when the retry is due
- **THEN** the delivery is `dead_letter` with `attempt_count` `2`, `dead_letter_reason` `non_retryable_response` and `last_error_code` `http_410`

#### Scenario: Snapshot of max attempts decides
- **GIVEN** a delivery created while its destination had `max_attempts` `2`, and the destination is then updated to `max_attempts` `10` and always answers `500`
- **WHEN** the worker attempts the delivery every time it is due
- **THEN** exactly two requests are sent and the delivery is `dead_letter` with `dead_letter_reason` `max_attempts_exhausted`

#### Scenario: Unreadable auth header
- **GIVEN** a destination whose stored auth header was encrypted with a different `SECRETS_ENCRYPTION_KEY`
- **WHEN** the worker attempts a delivery to it
- **THEN** no request is sent
- **AND** the attempt has outcome `permanent_error` and `error_code` `auth_header_unreadable`
- **AND** the delivery is `dead_letter` with `dead_letter_reason` `destination_rejected`

### Requirement: Retryable failures are retried with exponential backoff
When a delivery becomes `retry_scheduled` the worker SHALL set `next_attempt_at` to the time the
result was recorded plus a delay. With `n` the number of the attempt that just failed, the base
delay is `min(RETRY_MAX_DELAY_SECONDS, RETRY_BASE_DELAY_SECONDS × 2^(n−1))` and the delay MUST be
at least the base delay and at most 1.2 times the base delay (random jitter, so that deliveries
that failed together do not all retry at the same instant). The delivery MUST NOT be attempted
before `next_attempt_at`. A retry MUST be sent like a first attempt (same body, same
`Idempotency-Key`) with `X-Webhook-Observatory-Attempt` equal to the new attempt number.

#### Scenario: First retry delay
- **GIVEN** `RETRY_BASE_DELAY_SECONDS` is `5`, `RETRY_MAX_DELAY_SECONDS` is `900` and a destination with `max_attempts` `5` that answers `503`
- **WHEN** the worker attempts a delivery to it for the first time
- **THEN** the delivery's `next_attempt_at` is between 5 and 6 seconds after the attempt's `finished_at`

#### Scenario: Delay doubles with each failed attempt
- **GIVEN** `RETRY_BASE_DELAY_SECONDS` is `5` and a delivery with `max_attempts` `5` whose attempts `1` and `2` failed with `503`
- **WHEN** attempt `3` also fails with `503`
- **THEN** the delivery's `next_attempt_at` is between 20 and 24 seconds after attempt `3`'s `finished_at`

#### Scenario: Delay is capped
- **GIVEN** `RETRY_BASE_DELAY_SECONDS` is `5`, `RETRY_MAX_DELAY_SECONDS` is `30` and a delivery with `max_attempts` `10`
- **WHEN** attempt `6` fails with `503`
- **THEN** the delivery's `next_attempt_at` is between 30 and 36 seconds after attempt `6`'s `finished_at`

#### Scenario: Retries are spread out
- **GIVEN** `RETRY_BASE_DELAY_SECONDS` is `5`
- **WHEN** the retry delay is computed 1000 times for a failed attempt `1`
- **THEN** every delay is between 5 and 6 seconds and they are not all equal

#### Scenario: Retry carries the same idempotency key
- **GIVEN** a delivery `L` whose first attempt failed with `503` and whose retry is due
- **WHEN** the worker attempts it again
- **THEN** the destination receives the same body as in the first attempt, `Idempotency-Key` equal to `L`'s id and `X-Webhook-Observatory-Attempt: 2`

#### Scenario: Retry log lines carry no secrets
- **GIVEN** log capture at `DEBUG` level and a destination `https://hooks.example.com/t/url-token-777` with auth header value `dest-secret-123` that always answers `503`
- **AND** an event with body `body-marker-555`
- **WHEN** the worker attempts its delivery until it is dead-lettered
- **THEN** no captured log record contains `dest-secret-123`, `url-token-777` or `body-marker-555`

### Requirement: Retry-After postpones the next attempt
The worker SHALL honour a valid `Retry-After` header on a response classified as `retryable_error`,
given either as a non-negative integer number of seconds or as an HTTP-date: the larger of the
requested wait and the exponential base delay MUST be used as the base delay, so that the next
attempt is never earlier than the destination asked. The requested wait MUST be capped at
`RETRY_MAX_DELAY_SECONDS`, so a destination cannot postpone a delivery indefinitely. An invalid
value, or an HTTP-date in the past, MUST be ignored. `Retry-After` MUST NOT change the outcome of
an attempt: it never makes a permanent failure retryable and never adds attempts beyond
`max_attempts`.

#### Scenario: Rate limited with Retry-After in seconds
- **GIVEN** `RETRY_BASE_DELAY_SECONDS` is `5`, `RETRY_MAX_DELAY_SECONDS` is `900` and a destination with `max_attempts` `5` that answers `429` with `Retry-After: 120`
- **WHEN** the worker attempts a delivery to it
- **THEN** the delivery is `retry_scheduled` with `next_attempt_at` between 120 and 144 seconds after the attempt's `finished_at`
- **AND** no request is sent for it during the following 120 seconds

#### Scenario: Retry-After as an HTTP-date
- **GIVEN** a destination that answers `503` with a `Retry-After` HTTP-date 60 seconds in the future
- **WHEN** the worker attempts a delivery to it
- **THEN** the delivery's `next_attempt_at` is not earlier than about 60 seconds after the attempt's `finished_at`

#### Scenario: Retry-After shorter than the backoff
- **GIVEN** `RETRY_BASE_DELAY_SECONDS` is `5` and a delivery whose attempt `3` fails with `429` and `Retry-After: 2`
- **WHEN** the result is recorded
- **THEN** the delivery's `next_attempt_at` is between 20 and 24 seconds after attempt `3`'s `finished_at`

#### Scenario: Retry-After beyond the cap
- **GIVEN** `RETRY_MAX_DELAY_SECONDS` is `900` and a destination that answers `429` with `Retry-After: 86400`
- **WHEN** the worker attempts a delivery to it
- **THEN** the delivery's `next_attempt_at` is between 900 and 1080 seconds after the attempt's `finished_at`

#### Scenario: Invalid Retry-After ignored
- **GIVEN** `RETRY_BASE_DELAY_SECONDS` is `5` and a destination that answers `503` with `Retry-After` equal to `soon`, `-5`, `1.5` or a date in the past
- **WHEN** the worker attempts a delivery to it for the first time
- **THEN** the delivery's `next_attempt_at` is between 5 and 6 seconds after the attempt's `finished_at`

#### Scenario: Retry-After on a permanent failure
- **GIVEN** a destination with `max_attempts` `5` that answers `400` with `Retry-After: 10`
- **WHEN** the worker attempts a delivery to it
- **THEN** the delivery is `dead_letter` with `dead_letter_reason` `non_retryable_response`

#### Scenario: Retry-After on the last attempt
- **GIVEN** a destination with `max_attempts` `1` that answers `429` with `Retry-After: 10`
- **WHEN** the worker attempts a delivery to it
- **THEN** the delivery is `dead_letter` with `dead_letter_reason` `max_attempts_exhausted`

### Requirement: Expired leases are recovered
On every iteration the worker SHALL recover each delivery that is `processing` with a
`lease_expires_at` in the past, whatever the status of its destination. Recovery MUST mark the
delivery's `in_progress` attempt `abandoned` with a `finished_at`, `error_code` `lease_expired`, a
fixed `error_message`, and no `http_status`, `response_excerpt` or `duration_ms`. The abandoned
attempt counts towards `max_attempts`, because the destination may have received the request. If
the delivery's `attempt_count` is lower than its `max_attempts` it MUST become `retry_scheduled`,
due immediately, with `lease_expires_at` `null` and `last_error_code` `lease_expired`, so that it
is attempted again; otherwise it MUST become `dead_letter` with `dead_letter_reason`
`max_attempts_exhausted`, `last_error_code` `lease_expired` and `completed_at` set, and no further
request is sent. A delivery whose lease has not expired MUST NOT be touched. A delivery MUST be
recovered once, even when several workers run at the same time.

#### Scenario: Worker killed during the HTTP call
- **GIVEN** a delivery `L` with `max_attempts` `5` that was claimed as attempt `1` by a worker that was killed before recording a result
- **AND** `L`'s `lease_expires_at` has passed
- **WHEN** another worker runs an iteration against a destination that answers `200`
- **THEN** attempt `1` has outcome `abandoned`, `error_code` `lease_expired`, a `finished_at` and no `http_status`
- **AND** the destination receives a request with `X-Webhook-Observatory-Attempt: 2` and `Idempotency-Key` equal to `L`'s id
- **AND** `L` is `succeeded` with `attempt_count` `2`

#### Scenario: Lease not yet expired
- **GIVEN** a `processing` delivery whose `lease_expires_at` is 30 seconds in the future
- **WHEN** a worker runs an iteration
- **THEN** the delivery is still `processing` with the same `attempt_count` and its attempt is still `in_progress`

#### Scenario: Lease expired on the last allowed attempt
- **GIVEN** a `processing` delivery with `attempt_count` `3` and `max_attempts` `3` whose `lease_expires_at` has passed
- **WHEN** a worker runs an iteration
- **THEN** no request is sent
- **AND** attempt `3` has outcome `abandoned`
- **AND** the delivery is `dead_letter` with `dead_letter_reason` `max_attempts_exhausted`, `last_error_code` `lease_expired`, `completed_at` set and `lease_expires_at` `null`

#### Scenario: Expired lease of a disabled destination
- **GIVEN** a `processing` delivery with `attempt_count` `1` and `max_attempts` `5` whose `lease_expires_at` has passed, and its destination is `disabled`
- **WHEN** a worker runs an iteration
- **THEN** attempt `1` has outcome `abandoned` and no request is sent
- **AND** the delivery is `retry_scheduled` with `attempt_count` `1` and `lease_expires_at` `null`

#### Scenario: Two workers recover at once
- **GIVEN** 10 `processing` deliveries with `max_attempts` `5` whose leases have expired
- **WHEN** 3 workers run an iteration concurrently against a destination that answers `200`
- **THEN** every delivery has exactly two attempts, the first `abandoned` and the second `success`
- **AND** the destination receives exactly 10 requests

### Requirement: Delivery log records carry the delivery context
The worker SHALL put the delivery context on every log record it writes while it processes a
claimed delivery attempt (from the claim until the result is recorded): the members `delivery_id`, `event_id` and
`attempt_number` of that attempt, in the format of the `structured-logging` capability, whichever
part of the worker emits the record. Deliveries processed concurrently in one batch MUST NOT see
each other's values. Records written outside an attempt (`worker.started`, `worker.stopping`,
`worker.claim_failed`) MUST NOT have these members.

The worker SHALL write these records:

| When | `message` | `level` | Members besides the context |
|---|---|---|---|
| a delivery was claimed and its attempt starts | `delivery.claimed` | `INFO` | — |
| the attempt succeeded | `delivery.succeeded` | `INFO` | `http_status`, `duration_ms` |
| the attempt failed and a retry was scheduled | `delivery.retry_scheduled` | `INFO` | `error_code` (for example `http_503`, `timeout`), `delay_seconds`, `http_status` when a response was received |
| the attempt failed and the delivery was dead-lettered | `delivery.dead_lettered` | `INFO` | `reason` (the dead-letter reason), `error_code` when there is one, `http_status` when a response was received |
| the result could not be applied because the claim was lost | `delivery.lease_lost` | `WARNING` | — |
| the result could not be recorded (database failure) | `worker.finish_failed` | `WARNING` | — |
| an expired lease was recovered (written by the recovering worker) | `delivery.lease_expired` | `WARNING` | `delivery_id`, `event_id`, `attempt_number` of the abandoned attempt, `status` (`retry_scheduled` or `dead_letter`) |

Each claimed attempt MUST produce exactly one `delivery.claimed` record and at most one of
`delivery.succeeded`, `delivery.retry_scheduled`, `delivery.dead_lettered`, `delivery.lease_lost`
and `worker.finish_failed`. An outcome record MUST be written only after the result has been
recorded in the database.

#### Scenario: Successful attempt
- **GIVEN** a `pending` delivery `L` of event `V` to a destination that answers `200`
- **WHEN** the worker processes it
- **THEN** one record has `message` `delivery.claimed`, `delivery_id` `L`, `event_id` `V` and `attempt_number` `1`
- **AND** one later record has `message` `delivery.succeeded`, the same three members, `http_status` `200` and a numeric `duration_ms`
- **AND** `L` is `succeeded`

#### Scenario: Retry scheduled
- **GIVEN** a `pending` delivery `L` (`max_attempts` `5`) to a destination that answers `503`
- **WHEN** the worker processes it
- **THEN** one record has `message` `delivery.retry_scheduled`, `delivery_id` `L`, `attempt_number` `1`, `http_status` `503`, `error_code` `http_503` and a numeric `delay_seconds`

#### Scenario: Retry scheduled without a response
- **GIVEN** a `pending` delivery `L` (`max_attempts` `5`) to a destination that times out
- **WHEN** the worker processes it
- **THEN** the `delivery.retry_scheduled` record has `error_code` `timeout` and no `http_status` member

#### Scenario: Dead-lettered after the last attempt
- **GIVEN** a delivery `L` with `max_attempts` `2` whose first attempt failed, to a destination that answers `503`
- **WHEN** the worker processes its second attempt
- **THEN** one record has `message` `delivery.dead_lettered`, `delivery_id` `L`, `attempt_number` `2` and `reason` `max_attempts_exhausted`

#### Scenario: Later attempts carry their own number
- **GIVEN** a delivery `L` whose first attempt was answered `503` and whose retry is due, to a destination that now answers `200`
- **WHEN** the worker processes it again
- **THEN** the `delivery.claimed` and `delivery.succeeded` records of that attempt have `attempt_number` `2`

#### Scenario: Concurrent deliveries do not mix context
- **GIVEN** `WORKER_BATCH_SIZE` is `10` and ten due deliveries of ten different events, to destinations that answer `200` after different delays
- **WHEN** the worker processes them in one batch
- **THEN** there are ten `delivery.succeeded` records, one per delivery
- **AND** in every record the `event_id` is the event of that record's `delivery_id`

#### Scenario: Records outside an attempt have no delivery context
- **GIVEN** the worker processed a delivery and is idling again
- **WHEN** it is stopped
- **THEN** the `worker.stopping` record has no `delivery_id`, `event_id` or `attempt_number` member

#### Scenario: Lost claim
- **GIVEN** a worker claimed delivery `L` as attempt `1`
- **AND** before it finishes, `L`'s `attempt_count` becomes `2` (another claim took it over)
- **WHEN** the first worker finishes with a `200` response
- **THEN** one record has `message` `delivery.lease_lost`, `level` `WARNING`, `delivery_id` `L` and `attempt_number` `1`
- **AND** no `delivery.succeeded` record is written for that attempt

#### Scenario: Result could not be recorded
- **GIVEN** the worker sent attempt `1` of delivery `L` and the database is unreachable when the result is recorded
- **WHEN** the attempt is processed
- **THEN** one record has `message` `worker.finish_failed`, `level` `WARNING`, `delivery_id` `L` and `attempt_number` `1`
- **AND** no `delivery.succeeded` record is written for that attempt

#### Scenario: Expired lease recovered
- **GIVEN** delivery `L` of event `V` is `processing` as attempt `1` with an expired lease
- **WHEN** a worker runs its next claim
- **THEN** one record has `message` `delivery.lease_expired`, `level` `WARNING`, `delivery_id` `L`, `event_id` `V`, `attempt_number` `1` and `status` `retry_scheduled`

