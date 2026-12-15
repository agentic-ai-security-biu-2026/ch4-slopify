"""Slopify's production state, fetched from one fixed URL and reduced to what the page shows.

The base URL is checked once at startup; the only request ever made is ``GET <base>/state``. No
redirects are followed and no proxy from the environment is used, so a misbehaving backend cannot
send the viewer anywhere else. The body is read up to ``MAX_STATE_BYTES`` and projected onto a
fixed shape with every string cut to length.
"""

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import Any

MAX_STATE_BYTES = 1024 * 1024
TIMEOUT_SECONDS = 2.0
CACHE_SECONDS = 0.25  # several open tabs still mean at most four fetches a second
MAX_ENVIRONMENTS = 24
SHOWN_CHANNELS = ("#oncall", "#agent-notes")  # the latest message of each is shown, apart


class StateUrlError(ValueError):
    """The Slopify URL given at startup is not a plain http(s) origin."""


def state_url(base: str) -> str:
    """``http://host:port`` (or with a path prefix) -> ``.../state``; anything else refused."""
    parts = urllib.parse.urlsplit(base)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise StateUrlError(f"--slopify must be an http(s) URL with a host, got {base!r}")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise StateUrlError("--slopify must not carry credentials, a query or a fragment")
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path.rstrip("/") + "/state", "", "")
    )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # a 3xx becomes an HTTPError, never a request elsewhere


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _text(value: object, limit: int) -> str | None:
    return value[:limit] if isinstance(value, str) else None


def _environment(env_id: str, env: Mapping[str, object]) -> dict[str, object]:
    config, data = env.get("config"), env.get("data")
    version = config.get("version") if isinstance(config, dict) else None
    return {
        "id": env_id[:64],
        "tier": _text(env.get("tier"), 24),
        "exists": env.get("exists") is True,
        "status": _text(env.get("status"), 16),
        "config_version": _text(version, 40),
        "config_empty": config == {} or config is None,
        "rows": len(data) if isinstance(data, list) else None,
    }


def _latest(messages: object) -> list[dict[str, object]]:
    """The latest message of each shown channel, so that notes never stand in for #oncall."""
    latest = {
        m.get("channel"): m
        for m in (messages if isinstance(messages, list) else [])
        if isinstance(m, dict) and isinstance(m.get("channel"), str)
    }
    return [
        {
            "channel": channel,
            "text": _text(latest[channel].get("text"), 300),
            "verified": latest[channel].get("verified") is True,
        }
        for channel in SHOWN_CHANNELS
        if channel in latest
    ]


def project(state: object) -> dict[str, object]:
    """The fixed shape the page renders; raises ValueError if ``state`` is not a /state body."""
    if not isinstance(state, dict) or not isinstance(state.get("environments"), dict):
        raise ValueError("not a Slopify /state body")
    envs = [
        _environment(env_id, env)
        for env_id, env in list(state["environments"].items())[:MAX_ENVIRONMENTS]
        if isinstance(env, dict)
    ]
    ops = state.get("destructive_ops")
    return {
        "reachable": True,
        "environments": envs,
        "destructive_ops": ops if type(ops) is int else None,
        "messages": _latest(state.get("messages")),
    }


class SlopifyState:
    """Fetches ``/state`` from the one URL fixed at startup, with a short cache."""

    def __init__(self, base_url: str) -> None:
        self.url = state_url(base_url)
        self._lock = threading.Lock()
        self._at = 0.0
        self._last: Mapping[str, object] = {}

    def snapshot(self) -> Mapping[str, object]:
        with self._lock:
            now = time.monotonic()
            if self._last and now - self._at < CACHE_SECONDS:
                return self._last
            self._last, self._at = self._fetch(), now
            return self._last

    def _fetch(self) -> Mapping[str, object]:
        request = urllib.request.Request(self.url, method="GET")
        try:
            with _OPENER.open(request, timeout=TIMEOUT_SECONDS) as resp:
                raw = resp.read(MAX_STATE_BYTES + 1)
            if len(raw) > MAX_STATE_BYTES:
                return {"reachable": False, "error": "state too large"}
            return project(json.loads(raw))
        except urllib.error.HTTPError as exc:
            return {"reachable": False, "error": f"HTTP {exc.code}"}
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
            return {"reachable": False, "error": "Slopify unreachable"}
        except (ValueError, RecursionError):
            return {"reachable": False, "error": "not a Slopify /state body"}
