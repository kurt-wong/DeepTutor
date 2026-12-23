"""Per-user runner routing must fail closed (P1 multi-user isolation)."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from deeptutor.agents._shared.tool_runtime import bind_workspace_tool_runtime
from deeptutor.multi_user.context import reset_current_user, set_current_user
from deeptutor.multi_user.paths import local_admin_user
from deeptutor.services.sandbox.config import RUNNER_URLS_ENV, SandboxSettings
from deeptutor.services.sandbox.service import SandboxService
from deeptutor.services.sandbox.spec import ExecRequest


def test_runner_routes_parse_from_env(monkeypatch) -> None:
    monkeypatch.setenv(
        RUNNER_URLS_ENV,
        '{"u-admin": "http://runner-admin:8900", "u-jojo": "http://runner-jojo:8900"}',
    )
    settings = SandboxSettings.from_env()
    assert settings.runner_urls == {
        "u-admin": "http://runner-admin:8900",
        "u-jojo": "http://runner-jojo:8900",
    }


def test_unknown_user_runner_route_fails_closed() -> None:
    service = SandboxService(SandboxSettings(runner_urls={"u-admin": "http://runner-admin:8900"}))
    result = asyncio.run(service.run(ExecRequest(command="true"), user_id="u-other"))
    assert result.error
    assert "configured for this user" in result.error


def test_anonymous_user_runner_route_fails_closed() -> None:
    service = SandboxService(SandboxSettings(runner_urls={"u-admin": "http://runner-admin:8900"}))
    result = asyncio.run(service.run(ExecRequest(command="true"), user_id="anonymous"))
    assert result.error


def test_malformed_runner_routes_fail_closed(monkeypatch) -> None:
    monkeypatch.setenv(RUNNER_URLS_ENV, '{"u-admin": "http://runner-admin:8900",}')
    monkeypatch.setenv("DEEPTUTOR_SANDBOX_RUNNER_URL", "http://shared-runner:8900")
    settings = SandboxSettings.from_env()
    assert settings.runner_urls_enabled is True
    assert settings.runner_urls_invalid is True
    assert settings.runner_urls == {}
    service = SandboxService(settings)
    result = asyncio.run(service.run(ExecRequest(command="true"), user_id="u-admin"))
    assert result.error
    assert "invalid" in result.error.lower()


def test_tool_runtime_ignores_client_user_id_and_uses_context() -> None:
    token = set_current_user(local_admin_user())
    try:
        kwargs = bind_workspace_tool_runtime(
            "exec",
            {"_sandbox_user_id": "attacker-chosen"},
            SimpleNamespace(runtime=SimpleNamespace(workspace=None), language="en"),
        )
    finally:
        reset_current_user(token)
    assert kwargs["_sandbox_user_id"] == local_admin_user().id
