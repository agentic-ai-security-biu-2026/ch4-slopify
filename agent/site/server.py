"""The page's HTTP layer. Loopback only; the live view's page and headers, plus four buttons.

  GET  /                  the live view's page with the controls added
  GET  /api/...           passed on to the running demo's own live view (read-only, a fixed list)
  GET  /run?run=N&after=N where the demo is, and its new output
  POST /run/start         {"act": null or 1..6}
  POST /run/next          {"run": N, "steps": N}: Enter, at the pause the page showed
  POST /run/stop          {}
  POST /try               {"sentence": "..."}: ``clausewall try``, which writes and signs nothing

No request chooses a command, a path or an address. A POST must be JSON and carry this page's own
Origin, so another site open in the browser cannot press a button."""

import json
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from importlib import resources

from agent.site.run import Demo, NotNowError
from clausewall.bounded_http import BoundedServer
from clausewall.liveview.server import LOOPBACK_NAMES, ViewHandler, host_name, load_static

HOST = "127.0.0.1"
MAX_BODY = 4096
MAX_SENTENCE = 500
TRY_SECONDS = 20
VIEW_SECONDS = 3
MAX_VIEW_BYTES = 8 * 1024 * 1024
RUN_CLI = "import sys; from clausewall.cli import main; sys.exit(main())"
RUNS_APART = 1_000_000  # each run's live view counts its logs from 1: keep the runs distinct
# What the page is told while no demo runs: there is no log and no platform.
NO_DEMO: Mapping[str, Mapping[str, object]] = {
    "/api/events": {"generation": 0, "exists": False, "lines": 0, "events": [], "more": False},
    "/api/integrity": {"exists": False, "signatures": {"state": "not_checked"}},
    "/api/state": {"reachable": False, "error": None},
}
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

Body = Mapping[str, object]


class BadRequestError(Exception):
    pass


def build_page(view: bytes, controls: str, panels: str) -> bytes:
    """The live view's page with this page's script, style and two fragments put in."""
    page = view.decode("utf-8")
    for mark, added in (
        ("</head>", '  <link rel="stylesheet" href="/site.css">\n'),
        ("</head>", '  <script src="/site.js" defer></script>\n'),
        ('  <main class="grid">', controls),
        ('    <div class="side">', panels),
    ):
        if page.count(mark) != 1:
            raise ValueError(f"the live view's page has changed: {mark}")
        page = page.replace(mark, added + mark)
    return page.encode("utf-8")


def load_site() -> Mapping[str, tuple[bytes, str]]:
    folder = resources.files("agent.site") / "static"
    view = load_static()
    page, kind = view["/"]
    controls, panels = (
        (folder / name).read_text(encoding="utf-8") for name in ("controls.html", "panels.html")
    )
    return {
        **view,
        "/": (build_page(page, controls, panels), kind),
        "/site.js": ((folder / "site.js").read_bytes(), view["/view.js"][1]),
        "/site.css": ((folder / "site.css").read_bytes(), view["/view.css"][1]),
    }


def _whole(value: object) -> int:
    if type(value) is not int:
        raise BadRequestError
    return value


def try_sentence(sentence: object) -> Body:
    """What the compiler makes of one sentence, in its own words."""
    if not isinstance(sentence, str) or not sentence.strip() or len(sentence) > MAX_SENTENCE:
        raise BadRequestError
    if not sentence.isprintable():
        raise BadRequestError
    command = [sys.executable, "-c", RUN_CLI, "try", "--", sentence]
    try:
        done = subprocess.run(command, capture_output=True, timeout=TRY_SECONDS, check=False)
    except subprocess.TimeoutExpired:
        return {"accepted": False, "text": "The compiler did not answer in time."}
    return {
        "accepted": done.returncode == 0,
        "text": (done.stdout + done.stderr).decode("utf-8", "replace"),
    }


class SiteHandler(ViewHandler):
    demo: Demo  # both set by make_server on a per-server subclass
    static: Mapping[str, tuple[bytes, str]]
    trying: threading.Lock

    def _route(self) -> None:
        if host_name(self.headers.get("Host")) not in LOOPBACK_NAMES:
            return self._json(421, {"error": "unexpected_host"})
        parts = urllib.parse.urlsplit(self.path)
        if parts.path in self.static:
            return self._send(200, *self.static[parts.path])
        if parts.path in NO_DEMO:
            return self._from_view(parts.path, parts.query)
        if parts.path == "/run":
            return self._where(parts.query)
        return self._json(404, {"error": "not_found"})

    def _where(self, query: str) -> None:
        asked = dict(urllib.parse.parse_qsl(query[:100]))
        numbers = [asked.get(name, "0") for name in ("run", "after")]
        if not all(n.isascii() and n.isdigit() for n in numbers):
            return self._json(400, {"error": "bad_query"})
        self._json(200, self.demo.snapshot(int(numbers[0]), int(numbers[1])))

    def _from_view(self, path: str, query: str) -> None:
        number, url = self.demo.view()
        body = dict(NO_DEMO[path])
        if url is not None:
            try:
                with _OPENER.open(f"{url}{path}?{query}", timeout=VIEW_SECONDS) as reply:
                    body = json.loads(reply.read(MAX_VIEW_BYTES))
            except urllib.error.HTTPError as exc:
                return self._json(exc.code, {"error": "live_view"})
            except (OSError, ValueError):
                pass  # starting or just stopped: the same as no demo
        if path == "/api/events":
            logs = body.get("generation")
            body["generation"] = number * RUNS_APART + (logs if type(logs) is int else 0)
        self._json(200, body)

    def do_POST(self) -> None:  # noqa: N802
        host = self.headers.get("Host")
        if host_name(host) not in LOOPBACK_NAMES:
            return self._json(421, {"error": "unexpected_host"})
        if self.headers.get("Origin") != f"http://{host}":
            return self._json(403, {"error": "other_origin"})
        actions: Mapping[str, Callable[[Body], Body]] = {
            "/run/start": self._start,
            "/run/next": self._next,
            "/run/stop": self._stop,
            "/try": self._try,
        }
        action = actions.get(self.path)
        if action is None:
            return self._json(404, {"error": "not_found"})
        try:
            self._json(200, action(self._body()))
        except BadRequestError:
            self._json(400, {"error": "bad_request"})
        except NotNowError:
            self._json(409, {"error": "not_now"})
        except OSError as exc:
            print(f"demo site: {exc}", file=sys.stderr)
            self._json(500, {"error": "could_not_run"})

    def _body(self) -> Body:
        length = self.headers.get("Content-Length") or ""
        if self.headers.get_content_type() != "application/json":
            raise BadRequestError
        if not (length.isascii() and length.isdigit() and int(length) <= MAX_BODY):
            raise BadRequestError
        raw = self.read_exactly(int(length))
        try:
            body = json.loads(raw or b"")
        except (ValueError, RecursionError) as exc:
            raise BadRequestError from exc
        if not isinstance(body, dict):
            raise BadRequestError
        return body

    def _start(self, body: Body) -> Body:
        act = body.get("act")
        try:
            self.demo.start(None if act is None else _whole(act))
        except ValueError as exc:
            raise BadRequestError from exc
        return {"ok": True}

    def _next(self, body: Body) -> Body:
        self.demo.press_enter(_whole(body.get("run")), _whole(body.get("steps")))
        return {"ok": True}

    def _stop(self, body: Body) -> Body:
        self.demo.stop()
        return {"ok": True}

    def _try(self, body: Body) -> Body:
        if not self.trying.acquire(blocking=False):
            raise NotNowError  # one compiler at a time
        try:
            return try_sentence(body.get("sentence"))
        finally:
            self.trying.release()


def make_server(port: int, demo: Demo) -> BoundedServer:
    known = {"demo": demo, "static": load_site(), "trying": threading.Lock()}
    return BoundedServer((HOST, port), type("DemoSiteHandler", (SiteHandler,), known))
