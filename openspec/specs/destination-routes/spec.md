# destination-routes Specification

## Purpose
How ingest endpoints are linked to destinations, unlinked from them and their routes listed.
## Requirements
### Requirement: Link a destination to an endpoint
`PUT /api/v1/endpoints/{endpoint_id}/destinations/{destination_id}` (no body) SHALL create a route
from the ingest endpoint to the destination and respond `204` with an empty body. Linking is
idempotent: linking an already linked pair MUST respond `204` and leave exactly one route. Errors
MUST be checked in this order: a malformed id → `422` problem+json; an unknown endpoint or
destination → `404` problem+json; a revoked endpoint → `409` problem+json; an endpoint and
destination of different projects → `422` problem+json. Disabled endpoints and disabled
destinations MUST be linkable. On any error no route is created.

#### Scenario: Link
- **GIVEN** endpoint `E` and destination `D` belong to project `P`
- **WHEN** a client sends `PUT /api/v1/endpoints/E/destinations/D`
- **THEN** the response status is `204` with an empty body
- **AND** `GET /api/v1/endpoints/E/destinations` lists `D`

#### Scenario: Link is idempotent
- **GIVEN** `D` is already linked to `E`
- **WHEN** a client sends `PUT /api/v1/endpoints/E/destinations/D` again
- **THEN** the response status is `204`
- **AND** `GET /api/v1/endpoints/E/destinations` lists `D` exactly once

#### Scenario: Concurrent links of the same pair
- **GIVEN** endpoint `E` and destination `D` of the same project, not linked
- **WHEN** two `PUT /api/v1/endpoints/E/destinations/D` requests are sent concurrently
- **THEN** both responses are `204` and exactly one route exists

#### Scenario: Cross-project link rejected
- **GIVEN** endpoint `E` belongs to project `P` and destination `X` belongs to project `Q`
- **WHEN** a client sends `PUT /api/v1/endpoints/E/destinations/X`
- **THEN** the response status is `422` problem+json
- **AND** `GET /api/v1/endpoints/E/destinations` does not list `X`

#### Scenario: Unknown endpoint or destination
- **WHEN** a client sends `PUT /api/v1/endpoints/E/destinations/6f1c3a7e-0000-4000-8000-000000000000` (no such destination) or `PUT /api/v1/endpoints/6f1c3a7e-0000-4000-8000-000000000000/destinations/D` (no such endpoint)
- **THEN** each response status is `404` problem+json

#### Scenario: Malformed ids
- **WHEN** a client sends `PUT /api/v1/endpoints/not-a-uuid/destinations/D` or `PUT /api/v1/endpoints/E/destinations/not-a-uuid`
- **THEN** each response status is `422` problem+json with an `errors` item whose `loc` ends with `"endpoint_id"` or `"destination_id"` respectively

#### Scenario: Revoked endpoint cannot be linked
- **GIVEN** endpoint `E` has been revoked and destination `D` belongs to the same project
- **WHEN** a client sends `PUT /api/v1/endpoints/E/destinations/D`
- **THEN** the response status is `409` problem+json and no route is created

#### Scenario: Disabled endpoint and destination can be linked
- **GIVEN** a disabled endpoint `E` and a disabled destination `D` of the same project
- **WHEN** a client sends `PUT /api/v1/endpoints/E/destinations/D`
- **THEN** the response status is `204`

### Requirement: Unlink a destination from an endpoint
`DELETE /api/v1/endpoints/{endpoint_id}/destinations/{destination_id}` SHALL remove the route if it
exists and respond `204` with an empty body. Unlinking is idempotent: if the pair is not linked
(including an endpoint and destination of different projects) the response MUST still be `204`.
A malformed id MUST return `422` problem+json, an unknown endpoint or destination `404`
problem+json, and a revoked endpoint `409` problem+json with its routes unchanged. Unlinking MUST
NOT change the endpoint, the destination or any captured event.

#### Scenario: Unlink
- **GIVEN** `D` is linked to `E`
- **WHEN** a client sends `DELETE /api/v1/endpoints/E/destinations/D`
- **THEN** the response status is `204` with an empty body
- **AND** `GET /api/v1/endpoints/E/destinations` does not list `D`
- **AND** `GET /api/v1/destinations/D` still returns the destination unchanged

#### Scenario: Unlink is idempotent
- **GIVEN** `D` is not linked to `E`
- **WHEN** a client sends `DELETE /api/v1/endpoints/E/destinations/D`
- **THEN** the response status is `204`

#### Scenario: Unlink keeps events
- **GIVEN** `D` is linked to `E` and `E` has captured events
- **WHEN** a client unlinks `D` from `E`
- **THEN** `GET /api/v1/events?endpoint_id=E` lists the same events as before

#### Scenario: Unlink unknown endpoint or destination
- **WHEN** a client sends `DELETE /api/v1/endpoints/6f1c3a7e-0000-4000-8000-000000000000/destinations/D` and no such endpoint exists
- **THEN** the response status is `404` problem+json

#### Scenario: Revoked endpoint routes are frozen
- **GIVEN** `D` was linked to `E` and then `E` was revoked
- **WHEN** a client sends `DELETE /api/v1/endpoints/E/destinations/D`
- **THEN** the response status is `409` problem+json
- **AND** `GET /api/v1/endpoints/E/destinations` still lists `D`

### Requirement: List the destinations linked to an endpoint
`GET /api/v1/endpoints/{endpoint_id}/destinations` SHALL return the destinations linked to that
endpoint, in every status, using the destination representation and following the pagination
contract (see the `pagination` capability), most recently linked first. The endpoint MAY be in any
status, revoked included. An unknown endpoint MUST return `404` problem+json; a malformed id MUST
return `422` problem+json.

#### Scenario: Linked destinations only, most recent link first
- **GIVEN** project `P` has destinations `A`, `B`, `C` and endpoint `E`, and a client links `B` then `A` to `E`
- **WHEN** a client sends `GET /api/v1/endpoints/E/destinations`
- **THEN** `items` lists `A`, `B` in that order and `next_cursor` is `null`
- **AND** `C` is not listed

#### Scenario: Representation hides the auth header value
- **GIVEN** destination `D` has an auth header with value `Bearer s3cr3t-value` and is linked to `E`
- **WHEN** a client sends `GET /api/v1/endpoints/E/destinations`
- **THEN** the item for `D` has `has_auth_header` `true` and the body does not contain `s3cr3t-value`

#### Scenario: No links
- **GIVEN** endpoint `E` exists and has no linked destinations
- **WHEN** a client sends `GET /api/v1/endpoints/E/destinations`
- **THEN** the response status is `200` with `{"items": [], "next_cursor": null}`

#### Scenario: Walking pages
- **GIVEN** endpoint `E` has 5 linked destinations
- **WHEN** a client sends `GET /api/v1/endpoints/E/destinations?limit=2` and follows `next_cursor` until it is `null`
- **THEN** it receives pages of 2, 2 and 1 items, all 5 destinations exactly once

#### Scenario: Revoked endpoint is still listable
- **GIVEN** `D` was linked to `E` and then `E` was revoked
- **WHEN** a client sends `GET /api/v1/endpoints/E/destinations`
- **THEN** the response status is `200` and `items` lists `D`

#### Scenario: Unknown endpoint
- **WHEN** a client sends `GET /api/v1/endpoints/6f1c3a7e-0000-4000-8000-000000000000/destinations` and no such endpoint exists
- **THEN** the response status is `404` problem+json

### Requirement: Route management is admin-only
Every route-management operation SHALL live under `/api/v1` and therefore require the admin API key
(see the `admin-auth` capability). A request without valid credentials MUST NOT create, remove or
reveal any route.

#### Scenario: Unauthenticated link has no effect
- **GIVEN** endpoint `E` and destination `D` of the same project, not linked
- **WHEN** a client sends `PUT /api/v1/endpoints/E/destinations/D` with a wrong key
- **THEN** the response status is `401`
- **AND** a subsequent authenticated `GET /api/v1/endpoints/E/destinations` returns no items

#### Scenario: Unauthenticated unlink has no effect
- **GIVEN** `D` is linked to `E`
- **WHEN** a client sends `DELETE /api/v1/endpoints/E/destinations/D` without an `Authorization` header
- **THEN** the response status is `401` and `D` is still linked to `E`

