"""The viewer's HTTP layer: GET only, a fixed set of paths, strict headers on every reply.

  GET /                 the page (static/index.html); /lang.js, /view.js and /view.css beside it
  GET /api/events?after=SEQ   feed items with seq > SEQ (at most 200; ``more`` if there are more)
  GET /api/integrity    the audit log's hash chain and the witness's signatures over it
  GET /api/state        Slopify's /state, reduced to what the page shows
  GET /api/meta         the fixed facts of this viewer (what it checks, what it cannot)

Every other method (HEAD included) is 405 and every other path 404. Static files are read once
from the package at startup and looked up by exact path, so a URL never names a file on disk. A
request whose Host is not exactly a loopback name (or the ``--host`` it was started with) plus
an optional numeric port is refused with 421, which keeps a DNS-rebinding page from reading the
API through the user's browser.
"""

import json
import re
import sys
import traceback
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib import resources

from clausewall.bounded_http import BoundedHandler, BoundedServer
from clausewall.liveview.auditfeed import AuditFeed
from clausewall.liveview.integrity import LogCheck
from clausewall.liveview.slopify_state import SlopifyState

SOCKET_TIMEOUT_SECONDS = 10
MAX_AFTER = 2**53
LOOPBACK_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)
SECURITY_HEADERS: Mapping[str, str] = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cache-Control": "no-store",
}
STATIC: Mapping[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/lang.js": ("lang.js", "text/javascript; charset=utf-8"),
    "/view.js": ("view.js", "text/javascript; charset=utf-8"),
    "/view.css": ("view.css", "text/css; charset=utf-8"),
}
NO_HEADERS: Mapping[str, str] = {}
CHAIN_NOTE = (
    "hash chain and the witness's signatures are checked here, with its public key if one is "
    "configured; line HMACs and anchors are not: run `clausewall audit verify`"
)
# A Host header is a name (or a bracketed IPv6 literal) and an optional port, nothing else: no
# userinfo, path, query or second host for a lenient URL parser to pick the "real" one from.
_HOST_HEADER = re.compile(r"(?P<name>\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+)(?::[0-9]{1,5})?")


def load_static() -> Mapping[str, tuple[bytes, str]]:
    folder = resources.files("clausewall.liveview") / "static"
    return {path: ((folder / name).read_bytes(), kind) for path, (name, kind) in STATIC.items()}


@dataclass(frozen=True)
class Viewer:
    """Everything a request can reach. No secret key, no token: nothing here is secret."""

    feed: AuditFeed
    check: LogCheck
    state: SlopifyState
    static: Mapping[str, tuple[bytes, str]]
    allowed_hosts: frozenset[str]


def allowed_hosts(bind_host: str) -> frozenset[str]:
    """Loopback names always; the bound name too unless it is a wildcard address."""
    extra = {bind_host.strip("[]").lower()} - {"0.0.0.0", "::", ""}
    return LOOPBACK_NAMES | extra


def host_name(header: str | None) -> str | None:
    """The host part of a strict Host header (``[::1]:8300`` -> ``::1``), lower-cased."""
    if not header:
        return None
    match = _HOST_HEADER.fullmatch(header.strip())
    return match["name"].strip("[]").lower() if match else None


class ViewHandler(BoundedHandler):
    viewer: Viewer  # set by make_server on a per-server subclass
    timeout = SOCKET_TIMEOUT_SECONDS
    server_version = "clausewall-liveview"
    sys_version = ""

    def log_message(self, *args: object) -> None:
        return

    def _send(
        self, status: int, body: bytes, kind: str, extra: Mapping[str, str] = NO_HEADERS
    ) -> None:
        self.send_response(status)
        for name, value in {**SECURITY_HEADERS, **extra}.items():
            self.send_header(name, value)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":  # live: HEAD gets the 405 below, and a reply to HEAD has no body
            self.wfile.write(body)

    def _json(
        self, status: int, body: Mapping[str, object], extra: Mapping[str, str] = NO_HEADERS
    ) -> None:
        text = json.dumps(body, ensure_ascii=True, separators=(",", ":"))
        # <, > and & only occur inside JSON strings: escaping them keeps any markup in log or
        # state text inert even if a client ignored the Content-Type (nosniff is set too).
        for char, escaped in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026")):
            text = text.replace(char, escaped)
        raw = text.encode()
        self._send(status, raw, "application/json", extra)

    def _not_allowed(self) -> None:
        self._json(405, {"error": "method_not_allowed"}, {"Allow": "GET"})

    def __getattr__(self, name: str) -> Callable[[], None]:
        # http.server dispatches to do_<METHOD>: every method other than GET, known or not,
        # gets a 405 instead of the default 501.
        if name.startswith("do_"):
            return self._not_allowed
        raise AttributeError(name)

    def do_GET(self) -> None:  # noqa: N802
        try:
            self._route()
        except Exception:  # never crash the thread, never echo internals
            traceback.print_exc(file=sys.stderr)
            self._json(500, {"error": "internal_error"})

    def _route(self) -> None:
        if host_name(self.headers.get("Host")) not in self.viewer.allowed_hosts:
            return self._json(421, {"error": "unexpected_host"})
        parts = urllib.parse.urlsplit(self.path)
        static = self.viewer.static.get(parts.path)
        if static is not None:
            return self._send(200, *static)
        api: Mapping[str, Callable[[str], None]] = {
            "/api/events": self._events,
            "/api/integrity": lambda _q: self._json(200, self.viewer.check.integrity()),
            "/api/state": lambda _q: self._json(200, self.viewer.state.snapshot()),
            "/api/meta": lambda _q: self._json(200, {"chain_note": CHAIN_NOTE}),
        }
        handler = api.get(parts.path)
        if handler is None:
            return self._json(404, {"error": "not_found"})
        return handler(parts.query)

    def _events(self, query: str) -> None:
        try:
            raw = urllib.parse.parse_qs(query, max_num_fields=4).get("after", ["-1"])[0]
        except ValueError:  # too many fields
            return self._json(400, {"error": "bad_query"})
        if not (raw == "-1" or (raw.isascii() and raw.isdigit() and int(raw) < MAX_AFTER)):
            return self._json(400, {"error": "bad_after"})
        self._json(200, self.viewer.feed.events(int(raw)))


def make_server(host: str, port: int, viewer: Viewer) -> BoundedServer:
    handler = type("LiveViewHandler", (ViewHandler,), {"viewer": viewer})
    return BoundedServer((host, port), handler)
