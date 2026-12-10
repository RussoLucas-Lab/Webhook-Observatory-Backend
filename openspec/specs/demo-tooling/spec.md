# demo-tooling Specification

## Purpose
The repository's request collection for manual exploration and demos: a Bruno collection in `bruno/` that has a request for every operation in the OpenAPI document (and none for routes that do not exist) and holds no credentials, both enforced by automated tests.
## Requirements
### Requirement: The request collection covers every API operation
The repository SHALL contain a Bruno request collection in `bruno/`. For every operation (an HTTP
method on a path) in the OpenAPI document of the API, the collection SHALL contain at least one
request with the same method and a URL matching that path. In the comparison, a path parameter
such as `{project_id}` matches any single path segment, and a variable such as `{{projectId}}`
counts as one. The `{{baseUrl}}` prefix and any query string are ignored. Every request in the
collection SHALL also match an operation in the OpenAPI document, so that no request points at a
route that does not exist. An automated test SHALL enforce both directions, so that CI fails when
the API and the collection drift apart.

#### Scenario: Every operation has a request
- **GIVEN** the collection has a request for each method and path in the OpenAPI document
- **WHEN** the coverage test runs
- **THEN** it passes

#### Scenario: An operation without a request
- **GIVEN** the OpenAPI document has an operation, for example `POST /api/v1/events/{event_id}/replay`
- **AND** no request in the collection has method `POST` and a URL matching that path
- **WHEN** the coverage test runs
- **THEN** it fails and names the missing method and path

#### Scenario: A request for a route that does not exist
- **GIVEN** the collection has a request whose method and URL match no operation in the OpenAPI document, for example `DELETE {{baseUrl}}/api/v1/projects/{{projectId}}`
- **WHEN** the coverage test runs
- **THEN** it fails and names the request file together with its method and URL

### Requirement: The request collection contains no credentials
Committed collection files MUST NOT contain the value of the admin API key, of an ingest token or
of any other credential. The admin key SHALL reach requests only through the variable
`{{adminApiKey}}`, either as a bearer auth token or as an `Authorization: Bearer {{adminApiKey}}`
header. A request to the ingest route SHALL put the token in its URL as `{{ingestToken}}`. A
committed environment file SHALL declare `adminApiKey` and `ingestToken` as secret variables, so
that it never stores their values. An automated test SHALL fail when a bearer token or an
`Authorization` header in a committed collection file has a literal value instead of the variable,
or when an ingest URL has a literal token.

#### Scenario: Credentials only through variables
- **GIVEN** every bearer token and `Authorization` header in the collection uses `{{adminApiKey}}`
- **AND** every ingest URL uses `{{ingestToken}}`
- **AND** the environment file lists `adminApiKey` and `ingestToken` as secret variables
- **WHEN** the credential test runs
- **THEN** it passes

#### Scenario: A literal admin key in a request
- **GIVEN** a committed request file has the header `Authorization: Bearer some-literal-value`
- **WHEN** the credential test runs
- **THEN** it fails and names the file, without printing the header value

#### Scenario: A literal ingest token in a URL
- **GIVEN** a committed request file has the URL `{{baseUrl}}/ingest/AbCdEf0123456789literal`
- **WHEN** the credential test runs
- **THEN** it fails and names the file, without printing the token

#### Scenario: A secret value in the environment file
- **GIVEN** the committed environment file assigns a value to `adminApiKey` in a non-secret `vars` block
- **WHEN** the credential test runs
- **THEN** it fails and names the variable, without printing its value

