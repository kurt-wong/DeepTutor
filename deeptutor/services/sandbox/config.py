"""
Sandbox configuration and backend selection.

The active backend is chosen from environment so it tracks the deployment
shape without per-user config:

* ``DEEPTUTOR_SANDBOX_RUNNER_URL`` set ⇒ runner sidecar (Docker deployment);
* else on Linux with a functional ``bwrap`` ⇒ bwrap (bare-metal);
* else, only when ``DEEPTUTOR_SANDBOX_ALLOW_SUBPROCESS=1`` ⇒ restricted
  subprocess (admin-opt-in local dev — APPLICATION isolation only);
* else ⇒ no sandbox (exec disabled).

``exec`` is offered to ordinary users only when the active backend reaches
SYSTEM isolation; APPLICATION isolation is admin-opt-in (see
:mod:`deeptutor.tools.exec_tool`). Per-user quotas live in
:mod:`deeptutor.services.sandbox.quota`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import logging
import os

from deeptutor.services.sandbox.backends import (
    BwrapBackend,
    RestrictedSubprocessBackend,
    RunnerSidecarBackend,
    SandboxBackend,
)
from deeptutor.services.sandbox.spec import ResourceLimits

RUNNER_URL_ENV = "DEEPTUTOR_SANDBOX_RUNNER_URL"
RUNNER_URLS_ENV = "DEEPTUTOR_SANDBOX_RUNNER_URLS"
ALLOW_SUBPROCESS_ENV = "DEEPTUTOR_SANDBOX_ALLOW_SUBPROCESS"

logger = logging.getLogger(__name__)

# Per-user execution quotas (see quota.py). Conservative defaults; override
# via the matching env vars.
MAX_CONCURRENT_ENV = "DEEPTUTOR_SANDBOX_MAX_CONCURRENT"
MAX_PER_MINUTE_ENV = "DEEPTUTOR_SANDBOX_MAX_PER_MINUTE"


@dataclass(frozen=True)
class SandboxSettings:
    runner_url: str = ""
    # Per-user runner URLs: {user_id: http://runner-...}. Multi-user
    # deployments must set this (or another explicit per-user routing) so a
    # shared workspace runner can never be selected implicitly.
    runner_urls: dict[str, str] = field(default_factory=dict)
    # True whenever the deployment *intended* per-user runner routing.  A
    # malformed value must fail closed rather than silently falling back to a
    # shared runner or subprocess execution.
    runner_urls_enabled: bool = False
    runner_urls_invalid: bool = False
    allow_subprocess: bool = False
    default_limits: ResourceLimits = ResourceLimits()
    max_concurrent_per_user: int = 2
    max_runs_per_minute_per_user: int = 20

    @classmethod
    def from_env(cls) -> "SandboxSettings":
        def _int(name: str, default: int) -> int:
            try:
                return int(os.environ.get(name, "") or default)
            except ValueError:
                return default

        raw_routes = os.environ.get(RUNNER_URLS_ENV, "").strip()
        routes: dict[str, str] = {}
        routes_invalid = False
        if raw_routes:
            try:
                parsed = json.loads(raw_routes)
                if isinstance(parsed, dict):
                    routes = {
                        str(key).strip(): str(value).strip()
                        for key, value in parsed.items()
                        if str(key).strip() and str(value).strip()
                    }
                    # A mapping with an entry whose key/value is empty or
                    # malformed is a broken isolation configuration, not an
                    # instruction to skip routing.
                    if len(routes) != len(parsed):
                        routes_invalid = True
                else:
                    routes_invalid = True
                    logger.warning("%s must be a JSON object; failing closed", RUNNER_URLS_ENV)
            except (TypeError, ValueError):
                routes_invalid = True
                logger.warning("%s is not valid JSON; failing closed", RUNNER_URLS_ENV)

        return cls(
            runner_url=os.environ.get(RUNNER_URL_ENV, "").strip(),
            runner_urls=routes,
            runner_urls_enabled=bool(raw_routes),
            runner_urls_invalid=routes_invalid,
            allow_subprocess=os.environ.get(ALLOW_SUBPROCESS_ENV, "").strip()
            in {"1", "true", "yes"},
            max_concurrent_per_user=_int(MAX_CONCURRENT_ENV, 2),
            max_runs_per_minute_per_user=_int(MAX_PER_MINUTE_ENV, 20),
        )


def build_backend(settings: SandboxSettings) -> SandboxBackend | None:
    """Pick the backend implied by *settings*; ``None`` when none is usable.

    Note: returns the candidate by configuration shape. Liveness (e.g. can
    bwrap actually create namespaces here) is confirmed lazily via the
    backend's ``health()`` — see :mod:`deeptutor.services.sandbox.service`.
    """
    import sys

    if settings.runner_url:
        return RunnerSidecarBackend(settings.runner_url)
    if sys.platform.startswith("linux"):
        import shutil

        if shutil.which("bwrap"):
            return BwrapBackend()
    if settings.allow_subprocess:
        return RestrictedSubprocessBackend()
    return None


__all__ = [
    "ALLOW_SUBPROCESS_ENV",
    "RUNNER_URL_ENV",
    "RUNNER_URLS_ENV",
    "SandboxSettings",
    "build_backend",
]
