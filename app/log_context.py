"""Values added to every log record written by the current request or delivery attempt.

A `ContextVar` holds one value per asyncio task: a task starts with a copy of its creator's
context, and what it sets afterwards is invisible to the creator and to sibling tasks. That is
what keeps concurrent requests, and concurrent deliveries, from logging each other's ids.
"""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from types import MappingProxyType

_context: ContextVar[Mapping[str, object]] = ContextVar("log_context", default=MappingProxyType({}))


def current_context() -> Mapping[str, object]:
    return _context.get()


@contextmanager
def bind_context(**fields: object) -> Iterator[None]:
    """Add `fields` to the log context for the duration of the `with` block."""
    # A new mapping, never an update of the current one: a task's copy of the context is shallow,
    # so mutating a shared dict would show one task's ids in all of them.
    token = _context.set({**_context.get(), **fields})
    try:
        yield
    finally:
        # Required, not cosmetic: code that runs later in the same task must not inherit them.
        _context.reset(token)
