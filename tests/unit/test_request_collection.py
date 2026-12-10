"""The Bruno collection in `bruno/` covers the API and holds no credentials (spec: demo-tooling).

The `.bru` format we rely on is small: a top-level block named after the HTTP method with a `url:`
key, `auth:bearer`/`headers`/`body:json` blocks, and `vars`/`vars:secret` in environment files.
Regular expressions are enough for that, so no parser library is added. A request file without a
recognizable method block is an error, never a skip: a Bruno format change must not silently turn
the coverage check off.

Failure messages name files, variables and rules, never the offending value: a test report is
output that can leak, like a log line.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from app.main import app

ROOT = Path(__file__).resolve().parents[2]
COLLECTION = ROOT / "bruno"

HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")
# Files that are not requests: collection and folder settings, environments.
NON_REQUEST_FILES = {"collection.bru", "folder.bru"}
SECRET_VARIABLES = ("adminApiKey", "ingestToken")
ADMIN_KEY_REF = "{{adminApiKey}}"
INGEST_TOKEN_REF = "{{ingestToken}}"  # noqa: S105 - a variable reference, not a value

_METHOD_BLOCK = re.compile(
    rf"^({'|'.join(HTTP_METHODS)})\s*\{{\s*$(.*?)^\}}", re.MULTILINE | re.DOTALL
)
_URL_LINE = re.compile(r"^\s*url:\s*(\S.*?)\s*$", re.MULTILINE)
_VARIABLE_SEGMENT = re.compile(r"^\{\{\w+\}\}$")
_PATH_PARAM_SEGMENT = re.compile(r"^\{\w+\}$")
_VARIABLE = re.compile(r"^\{\{\w+\}\}$")


def _block(text: str, name: str) -> list[str]:
    """Bodies of every top-level `name { ... }` block (closing brace at column 0)."""
    pattern = re.compile(rf"^{re.escape(name)}\s*\{{\s*$(.*?)^\}}", re.MULTILINE | re.DOTALL)
    return pattern.findall(text)


@dataclass(frozen=True)
class Request:
    file: str
    method: str
    url: str


class CollectionFormatError(Exception):
    """A request file the reader does not understand."""


def request_files(root: Path) -> list[Path]:
    if not root.is_dir():
        raise CollectionFormatError(f"collection directory {root} does not exist")
    return sorted(
        path
        for path in root.rglob("*.bru")
        if path.name not in NON_REQUEST_FILES and "environments" not in path.relative_to(root).parts
    )


def environment_files(root: Path) -> list[Path]:
    return sorted((root / "environments").glob("*.bru"))


def read_requests(root: Path) -> list[Request]:
    requests = []
    for path in request_files(root):
        name = path.relative_to(root).as_posix()
        blocks = _METHOD_BLOCK.findall(path.read_text(encoding="utf-8"))
        if len(blocks) != 1:
            raise CollectionFormatError(
                f"{name}: expected one HTTP method block, found {len(blocks)}"
            )
        method, body = blocks[0]
        url = _URL_LINE.search(body)
        if url is None:
            raise CollectionFormatError(f"{name}: the {method} block has no url")
        requests.append(Request(file=name, method=method.upper(), url=url.group(1)))
    return requests


def request_shape(url: str) -> str | None:
    """`{{baseUrl}}/api/v1/projects/{{projectId}}?limit=5` -> `/api/v1/projects/*`."""
    if not url.startswith("{{baseUrl}}"):
        return None
    path = url.removeprefix("{{baseUrl}}").split("?", 1)[0] or "/"
    return "/".join("*" if _VARIABLE_SEGMENT.match(s) else s for s in path.split("/"))


def operation_shapes(openapi: dict[str, Any]) -> set[tuple[str, str]]:
    return {
        (
            method.upper(),
            "/".join("*" if _PATH_PARAM_SEGMENT.match(s) else s for s in path.split("/")),
        )
        for path, operations in openapi["paths"].items()
        for method in operations
        if method in HTTP_METHODS
    }


def coverage_problems(operations: set[tuple[str, str]], requests: list[Request]) -> list[str]:
    covered = {(r.method, request_shape(r.url)) for r in requests}
    problems = [
        f"no request for operation {method} {shape}"
        for method, shape in sorted(operations - covered)
    ]
    problems += [
        f"{r.file}: {r.method} {r.url} matches no API operation"
        for r in requests
        if (r.method, request_shape(r.url)) not in operations
    ]
    return problems


def _key_values(block: str) -> list[tuple[str, str]]:
    pairs = []
    for line in block.splitlines():
        key, sep, value = line.strip().partition(":")
        if sep:
            pairs.append((key.strip().lstrip("~"), value.strip()))
    return pairs


def credential_problems(root: Path) -> list[str]:
    problems = []
    for path in request_files(root):
        name = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        for block in _block(text, "auth:bearer"):
            for key, value in _key_values(block):
                if key == "token" and value != ADMIN_KEY_REF:
                    problems.append(f"{name}: bearer token is not {ADMIN_KEY_REF}")
        for block in _block(text, "headers"):
            for key, value in _key_values(block):
                if (
                    key.lower() == "authorization"
                    and value.removeprefix("Bearer ") != ADMIN_KEY_REF
                ):
                    problems.append(f"{name}: Authorization header is not Bearer {ADMIN_KEY_REF}")
        for block in _METHOD_BLOCK.findall(text):
            for url in _URL_LINE.findall(block[1]):
                segments = url.split("?", 1)[0].split("/")
                for i, segment in enumerate(segments[:-1]):
                    if segment == "ingest" and segments[i + 1] != INGEST_TOKEN_REF:
                        problems.append(f"{name}: ingest URL does not use {INGEST_TOKEN_REF}")
        for block in _block(text, "body:json"):
            for key in ("signature_secret", "value"):
                for value in re.findall(rf'"{key}"\s*:\s*"([^"]*)"', block):
                    if not _VARIABLE.match(value):
                        problems.append(f"{name}: body field {key!r} is not a {{{{variable}}}}")
    for path in environment_files(root):
        name = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        plain = {key for block in _block(text, "vars") for key, _ in _key_values(block)}
        secret_lists = re.findall(r"^vars:secret\s*\[(.*?)\]", text, re.MULTILINE | re.DOTALL)
        secret = {item.strip() for items in secret_lists for item in items.split(",")}
        for variable in SECRET_VARIABLES:
            if variable in plain:
                problems.append(f"{name}: {variable} is in a plain vars block")
            if variable not in secret:
                problems.append(f"{name}: {variable} is not declared in vars:secret")
    return problems


# --- The real collection -------------------------------------------------------------------------


def test_every_operation_has_a_request_and_every_request_an_operation() -> None:
    problems = coverage_problems(operation_shapes(app.openapi()), read_requests(COLLECTION))
    assert not problems, "\n".join(problems)


def test_collection_contains_no_credentials() -> None:
    assert environment_files(COLLECTION), "bruno/environments has no environment file"
    problems = credential_problems(COLLECTION)
    assert not problems, "\n".join(problems)


# --- The checks themselves, on small fixtures ----------------------------------------------------

ENV_OK = """vars {
  baseUrl: http://localhost:8000
}
vars:secret [
  adminApiKey,
  ingestToken
]
"""


def _request(method: str, url: str, extra: str = "") -> str:
    meta = "meta {\n  name: r\n  type: http\n  seq: 1\n}\n\n"
    return f"{meta}{method} {{\n  url: {url}\n  auth: inherit\n}}\n{extra}"


def _collection(tmp_path: Path, files: dict[str, str], env: str = ENV_OK) -> Path:
    root = tmp_path / "bruno"
    (root / "environments").mkdir(parents=True)
    (root / "environments" / "local.bru").write_text(env, encoding="utf-8")
    (root / "collection.bru").write_text("auth {\n  mode: bearer\n}\n", encoding="utf-8")
    for name, content in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(content, encoding="utf-8")
    return root


OPERATIONS = {
    ("GET", "/api/v1/projects/*"),
    ("POST", "/api/v1/events/*/replay"),
}


def test_variables_and_path_parameters_match_ignoring_base_url_and_query(tmp_path: Path) -> None:
    root = _collection(
        tmp_path,
        {
            "projects/get.bru": _request(
                "get", "{{baseUrl}}/api/v1/projects/{{projectId}}?limit=5"
            ),
            "events/replay.bru": _request("post", "{{baseUrl}}/api/v1/events/{{eventId}}/replay"),
        },
    )
    assert coverage_problems(OPERATIONS, read_requests(root)) == []


def test_operation_without_request_is_reported(tmp_path: Path) -> None:
    root = _collection(
        tmp_path, {"projects/get.bru": _request("get", "{{baseUrl}}/api/v1/projects/{{projectId}}")}
    )
    assert coverage_problems(OPERATIONS, read_requests(root)) == [
        "no request for operation POST /api/v1/events/*/replay"
    ]


def test_request_for_unknown_route_is_reported(tmp_path: Path) -> None:
    root = _collection(
        tmp_path,
        {
            "projects/get.bru": _request("get", "{{baseUrl}}/api/v1/projects/{{projectId}}"),
            "events/replay.bru": _request("post", "{{baseUrl}}/api/v1/events/{{eventId}}/replay"),
            "projects/delete.bru": _request("delete", "{{baseUrl}}/api/v1/projects/{{projectId}}"),
        },
    )
    assert coverage_problems(OPERATIONS, read_requests(root)) == [
        "projects/delete.bru: DELETE {{baseUrl}}/api/v1/projects/{{projectId}}"
        " matches no API operation"
    ]


def test_url_without_base_url_matches_nothing(tmp_path: Path) -> None:
    root = _collection(
        tmp_path, {"p.bru": _request("get", "http://localhost:8000/api/v1/projects/{{projectId}}")}
    )
    problems = coverage_problems({("GET", "/api/v1/projects/*")}, read_requests(root))
    assert problems[0] == "no request for operation GET /api/v1/projects/*"


def test_openapi_path_parameters_become_wildcards() -> None:
    openapi = {
        "paths": {
            "/api/v1/endpoints/{endpoint_id}/destinations/{destination_id}": {
                "put": {},
                "delete": {},
                "parameters": [],
            }
        }
    }
    assert operation_shapes(openapi) == {
        ("PUT", "/api/v1/endpoints/*/destinations/*"),
        ("DELETE", "/api/v1/endpoints/*/destinations/*"),
    }


def test_unparsable_request_file_raises(tmp_path: Path) -> None:
    root = _collection(tmp_path, {"broken.bru": "meta {\n  name: broken\n}\n"})
    with pytest.raises(CollectionFormatError, match=r"broken\.bru"):
        read_requests(root)


def test_missing_collection_directory_raises(tmp_path: Path) -> None:
    with pytest.raises(CollectionFormatError, match="does not exist"):
        read_requests(tmp_path / "bruno")


def test_credentials_through_variables_pass(tmp_path: Path) -> None:
    root = _collection(
        tmp_path,
        {
            "a.bru": _request(
                "get",
                "{{baseUrl}}/api/v1/projects",
                "\nheaders {\n  Authorization: Bearer {{adminApiKey}}\n}\n",
            ),
            "b.bru": _request(
                "post",
                "{{baseUrl}}/api/v1/projects",
                "\nauth:bearer {\n  token: {{adminApiKey}}\n}\n",
            ),
            "c.bru": _request("post", "{{baseUrl}}/ingest/{{ingestToken}}"),
            "d.bru": _request(
                "post",
                "{{baseUrl}}/api/v1/projects/{{projectId}}/destinations",
                '\nbody:json {\n  {"auth_header": {"name": "X-Key", "value": "{{destinationKey}}"}}'
                "\n}\n",
            ),
        },
    )
    assert credential_problems(root) == []


LITERAL = "AbCdEf0123456789literal"


@pytest.mark.parametrize(
    ("extra", "url", "rule"),
    [
        (
            f"\nheaders {{\n  Authorization: Bearer {LITERAL}\n}}\n",
            "{{baseUrl}}/x",
            "Authorization header",
        ),
        (f"\nauth:bearer {{\n  token: {LITERAL}\n}}\n", "{{baseUrl}}/x", "bearer token"),
        ("", f"{{{{baseUrl}}}}/ingest/{LITERAL}", "ingest URL"),
        (
            f'\nbody:json {{\n  {{"signature_secret": "{LITERAL}"}}\n}}\n',
            "{{baseUrl}}/x",
            "signature_secret",
        ),
    ],
)
def test_literal_credential_in_request_fails_without_printing_it(
    tmp_path: Path, extra: str, url: str, rule: str
) -> None:
    root = _collection(tmp_path, {"leaky.bru": _request("post", url, extra)})
    problems = credential_problems(root)
    assert len(problems) == 1
    assert problems[0].startswith("leaky.bru:") and rule in problems[0]
    assert LITERAL not in problems[0]


def test_secret_value_in_plain_environment_vars_fails_without_printing_it(tmp_path: Path) -> None:
    env = f"vars {{\n  adminApiKey: {LITERAL}\n}}\nvars:secret [\n  ingestToken\n]\n"
    problems = credential_problems(_collection(tmp_path, {}, env=env))
    assert problems == [
        "environments/local.bru: adminApiKey is in a plain vars block",
        "environments/local.bru: adminApiKey is not declared in vars:secret",
    ]
    assert all(LITERAL not in p for p in problems)
