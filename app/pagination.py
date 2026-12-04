"""Keyset (cursor) pagination shared by every admin list endpoint. See ADR-0007.

Rows are ordered by `(created_at DESC, id DESC)`. A cursor holds that pair for the last row of a
page, and the next page is "everything strictly after it".
"""

import base64
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, Query
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel
from sqlalchemy import Select, tuple_
from sqlalchemy.orm import InstrumentedAttribute

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


@dataclass(frozen=True)
class Cursor:
    created_at: datetime
    id: UUID


def encode_cursor(cursor: Cursor) -> str:
    payload = {"t": cursor.created_at.isoformat(), "i": str(cursor.id)}
    raw = json.dumps(payload, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(value: str) -> Cursor:
    """Raise `ValueError` for anything `encode_cursor` could not have produced."""
    try:
        raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        payload = json.loads(raw)
        cursor = Cursor(datetime.fromisoformat(payload["t"]), UUID(payload["i"]))
    # TypeError / AttributeError: valid JSON of the wrong shape, e.g. a list or a number.
    # RecursionError: absurdly nested JSON.
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise ValueError("invalid cursor") from None
    # A naive timestamp would be compared with `timestamptz` using an assumed time zone.
    if cursor.created_at.tzinfo is None:
        raise ValueError("invalid cursor")
    return cursor


@dataclass(frozen=True)
class PageParams:
    limit: int = DEFAULT_LIMIT
    cursor: Cursor | None = None


def _page_params(
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> PageParams:
    if cursor is None:
        return PageParams(limit)
    try:
        return PageParams(limit, decode_cursor(cursor))
    except ValueError:
        # Fixed message: the submitted value is never echoed.
        error = {"type": "value_error", "loc": ("query", "cursor"), "msg": "Invalid cursor."}
        raise RequestValidationError([error]) from None


PageQuery = Annotated[PageParams, Depends(_page_params)]


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None


def paginate[S: Select[Any]](
    statement: S,
    created_at: InstrumentedAttribute[datetime],
    id_: InstrumentedAttribute[UUID],
    params: PageParams,
) -> S:
    if params.cursor is not None:
        # Row comparison. `id` breaks ties: rows of one transaction share `created_at`.
        statement = statement.where(
            tuple_(created_at, id_) < (params.cursor.created_at, params.cursor.id)
        )
    # One extra row tells whether another page exists, without a COUNT.
    return statement.order_by(created_at.desc(), id_.desc()).limit(params.limit + 1)


def build_page[R, T](
    rows: Sequence[R],
    params: PageParams,
    to_item: Callable[[R], T],
    to_cursor: Callable[[R], Cursor],
) -> Page[T]:
    page = rows[: params.limit]
    has_more = len(rows) > params.limit
    return Page(
        items=[to_item(row) for row in page],
        next_cursor=encode_cursor(to_cursor(page[-1])) if has_more else None,
    )
