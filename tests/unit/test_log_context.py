import asyncio

import pytest

from app.log_context import bind_context, current_context


def test_empty_by_default() -> None:
    assert dict(current_context()) == {}


def test_bound_inside_the_block_only() -> None:
    with bind_context(request_id="req_1"):
        assert dict(current_context()) == {"request_id": "req_1"}

    assert dict(current_context()) == {}


def test_nested_binds_merge_and_unwind() -> None:
    with bind_context(delivery_id="d", attempt_number=1):
        with bind_context(event_id="e", attempt_number=2):
            assert dict(current_context()) == {
                "delivery_id": "d",
                "event_id": "e",
                "attempt_number": 2,
            }
        assert dict(current_context()) == {"delivery_id": "d", "attempt_number": 1}

    assert dict(current_context()) == {}


def test_reset_when_the_body_raises() -> None:
    with pytest.raises(RuntimeError), bind_context(request_id="req_1"):
        raise RuntimeError

    assert dict(current_context()) == {}


async def test_concurrent_tasks_see_only_their_own_values() -> None:
    both_bound = asyncio.Barrier(2)

    async def worker(value: str) -> object:
        with bind_context(delivery_id=value):
            # The other task binds its value while this one is suspended here.
            await both_bound.wait()
            return current_context()["delivery_id"]

    assert await asyncio.gather(worker("a"), worker("b")) == ["a", "b"]
    assert dict(current_context()) == {}


async def test_a_task_inherits_a_copy_of_its_creators_context() -> None:
    async def child() -> dict[str, object]:
        with bind_context(event_id="child"):
            return dict(current_context())

    async def child_without_reset() -> None:
        # Never exited: what a task sets dies with the task.
        bind_context(delivery_id="left behind").__enter__()

    with bind_context(request_id="parent"):
        assert await asyncio.create_task(child()) == {"request_id": "parent", "event_id": "child"}
        await asyncio.create_task(child_without_reset())
        assert dict(current_context()) == {"request_id": "parent"}
