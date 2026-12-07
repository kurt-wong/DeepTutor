from __future__ import annotations

import asyncio
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.routers import auth, unified_ws


class _SessionTurns:
    async def subscribe_session(self, session_id: str, after_seq: int = 0):
        await asyncio.sleep(0.05)
        yield {
            "type": "session",
            "source": "session_events",
            "session_id": session_id,
            "turn_id": "",
            "seq": 0,
            "metadata": {"session_id": session_id, "reason": "user_message_persisted"},
        }

    async def check_active_turn(self, _session_id: str):
        return None


@pytest.fixture
def session_ws_client(monkeypatch):
    turns = _SessionTurns()

    async def allow(_ws):
        return None

    monkeypatch.setattr(auth, "ws_require_auth", allow)
    app = FastAPI()
    app.state.application_container = SimpleNamespace(turns=turns)
    app.include_router(unified_ws.router)
    return TestClient(app)


def test_idle_session_subscription_receives_session_event(session_ws_client):
    with session_ws_client.websocket_connect("/ws") as socket:
        socket.send_json({
            "type": "subscribe_session",
            "session_id": "session-idle",
            "after_seq": 0,
            "protocol_version": "2.0",
        })
        frame = socket.receive_json()
        assert frame["type"] == "session"
        assert frame["session_id"] == "session-idle"
        assert frame["metadata"]["reason"] == "user_message_persisted"
