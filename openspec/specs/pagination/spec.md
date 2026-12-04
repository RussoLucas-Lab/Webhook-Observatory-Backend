# pagination Specification

## Purpose
The cursor-based list contract shared by every admin list endpoint.
## Requirements
### Requirement: Cursor-paginated list responses
Admin list endpoints SHALL accept the query parameters `limit` and `cursor` and respond with a JSON
object `{"items": [...], "next_cursor": <string or null>}`. Items MUST be ordered newest first by
creation time, with ties broken by id in descending order, so the order is total. `limit` MUST
default to `50` and accept values from `1` to `200`. `next_cursor` MUST be `null` when there are no
more items after the returned page, and otherwise an opaque string that, passed back as `cursor`,
returns the items that follow. The projects list (`GET /api/v1/projects`) is the first endpoint
bound by this contract.

#### Scenario: Default limit
- **GIVEN** 51 projects exist
- **WHEN** a client sends `GET /api/v1/projects`
- **THEN** `items` has 50 elements and `next_cursor` is not `null`

#### Scenario: Last page has no cursor
- **GIVEN** 3 projects exist
- **WHEN** a client sends `GET /api/v1/projects?limit=3`
- **THEN** `items` has 3 elements and `next_cursor` is `null`

#### Scenario: Walking all pages
- **GIVEN** 5 projects exist
- **WHEN** a client sends `GET /api/v1/projects?limit=2` and then follows `next_cursor` until it is `null`
- **THEN** it receives pages of 2, 2 and 1 items
- **AND** the concatenated items are all 5 projects, newest first, each exactly once

#### Scenario: Maximum limit
- **GIVEN** 201 projects exist
- **WHEN** a client sends `GET /api/v1/projects?limit=200`
- **THEN** `items` has 200 elements and `next_cursor` is not `null`

### Requirement: Stable pagination when creation times are equal
Pagination SHALL return every item exactly once across pages even when several items share the
same creation timestamp (for example, rows inserted in the same database transaction).

#### Scenario: Equal created_at across a page boundary
- **GIVEN** 5 projects stored with identical `created_at` values
- **WHEN** a client walks `GET /api/v1/projects?limit=2` following `next_cursor` until it is `null`
- **THEN** the concatenated items contain all 5 projects with no duplicates and none missing
- **AND** they are ordered by `id` descending

#### Scenario: New items do not shift later pages
- **GIVEN** 4 projects exist and a client has fetched the first page with `limit=2`
- **WHEN** a new project is created and the client then requests the page for the returned `next_cursor`
- **THEN** the second page contains exactly the 2 oldest of the original projects
- **AND** the new project does not appear on it

### Requirement: Invalid pagination parameters are rejected
A `limit` that is not an integer between `1` and `200`, or a `cursor` that cannot be decoded, SHALL
be rejected with `422` problem+json whose `errors` identify the offending query parameter. The
response MUST NOT echo the submitted cursor value.

#### Scenario: Limit too large
- **WHEN** a client sends `GET /api/v1/projects?limit=201`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` ends with `"limit"`

#### Scenario: Limit zero
- **WHEN** a client sends `GET /api/v1/projects?limit=0`
- **THEN** the response status is `422` with an `errors` item whose `loc` ends with `"limit"`

#### Scenario: Limit not a number
- **WHEN** a client sends `GET /api/v1/projects?limit=abc`
- **THEN** the response status is `422` with an `errors` item whose `loc` ends with `"limit"`

#### Scenario: Malformed cursor
- **WHEN** a client sends `GET /api/v1/projects?cursor=not-a-real-cursor-xyz`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` ends with `"cursor"`
- **AND** the body does not contain `not-a-real-cursor-xyz`

#### Scenario: Well-encoded cursor with wrong content
- **WHEN** a client sends a `cursor` that is valid base64url but whose decoded content is not a timestamp and UUID pair
- **THEN** the response status is `422` with an `errors` item whose `loc` ends with `"cursor"`

