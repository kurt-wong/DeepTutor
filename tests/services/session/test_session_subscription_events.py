from __future__ import annotations

import asyncio

import pytest

from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import TurnRuntimeManager


@pytest.mark.asyncio
async def test_idle_session_subscription_stays_open_and_receives_event(tmp_path) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    session = await store.ensure_session(None)
    sid = session["id"]
    events: list[dict] = []

    async def collect() -> None:
        async for event in runtime.subscribe_session(sid):
            events.append(event)

    task = asyncio.create_task(collect())
    await asyncio.sleep(0.05)
    assert not task.done()

    await runtime.publish_session_event(sid, "user_message_persisted", turn_id="t1")
    for _ in range(100):
        if events:
            break
        await asyncio.sleep(0.01)

    assert events
    assert events[0]["type"] == "session"
    assert events[0]["session_id"] == sid
    assert events[0]["metadata"]["reason"] == "user_message_persisted"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not runtime._session_subscribers.get(sid)


@pytest.mark.asyncio
async def test_session_event_fans_out_to_all_subscribers(tmp_path) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    session = await store.ensure_session(None)
    sid = session["id"]
    received: list[list[dict]] = [[], []]

    async def collect(index: int) -> None:
        async for event in runtime.subscribe_session(sid):
            received[index].append(event)

    tasks = [asyncio.create_task(collect(i)) for i in range(2)]
    await asyncio.sleep(0.05)
    assert not any(task.done() for task in tasks)

    await runtime.publish_session_event(sid, "assistant_message_persisted")
    for _ in range(100):
        if all(bucket for bucket in received):
            break
        await asyncio.sleep(0.01)

    assert all(bucket and bucket[0]["metadata"]["reason"] == "assistant_message_persisted"
               for bucket in received)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    assert not runtime._session_subscribers.get(sid)


@pytest.mark.asyncio
async def test_publish_without_subscribers_is_a_noop(tmp_path) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    session = await store.ensure_session(None)
    await runtime.publish_session_event(session["id"], "user_message_persisted")
    assert runtime._session_subscribers == {}


@pytest.mark.asyncio
async def test_subscribe_session_requires_session_id(tmp_path) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    events = [event async for event in runtime.subscribe_session("")]
    assert events == []
