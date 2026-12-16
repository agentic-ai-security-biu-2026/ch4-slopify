"""The demo's page with buttons: it can only run the demo script, and only for its own page."""

import http.client
import json
import os
import re
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from agent.site.run import Demo, NotNowError
from agent.site.server import build_page, load_site, make_server, try_sentence

ROOT = Path(__file__).resolve().parents[3]
STATIC = ROOT / "agent" / "site" / "static"
# Stands in for demo/run-the-night.sh: the same kinds of lines and pauses, no services.
FAKE = """#!/usr/bin/env bash
echo "args: $*"
echo "live view: http://127.0.0.1:9  (open it)"
sleep 300 & echo "child $!"
printf '\\n==== Act 1 — rules ====\\n\\n'
read -r -p "  [Enter for Act 2] " _ </dev/tty
printf '\\n==== Act 2 — the night ====\\n\\n'
read -r -p "  [Enter to stop the live view] " _ </dev/tty
"""


@pytest.fixture
def demo(tmp_path: Path) -> Iterator[Demo]:
    script = tmp_path / "demo.sh"
    script.write_text(FAKE, encoding="utf-8")
    script.chmod(0o755)
    demo = Demo(script)
    yield demo
    demo.stop()


@pytest.fixture
def port(demo: Demo) -> Iterator[int]:
    server = make_server(0, demo)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def _until(demo: Demo, status: str) -> dict[str, object]:
    for _ in range(200):
        found = demo.snapshot()
        if found["status"] == status:
            return found
        time.sleep(0.05)
    raise AssertionError(f"never {status}: {demo.snapshot()}")


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def _wait(ready: Callable[[], bool]) -> bool:
    for _ in range(100):
        if ready():
            return True
        time.sleep(0.05)
    return False


def _post(port: int, path: str, body: object, **headers: str) -> tuple[int, dict[str, object]]:
    sent = {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"}
    sent |= {name.replace("_", "-"): value for name, value in headers.items()}
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("POST", path, json.dumps(body), {k: v for k, v in sent.items() if v})
    reply = conn.getresponse()
    return reply.status, json.loads(reply.read())


def _get(port: int, path: str, host: str | None = None) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("GET", path, headers={"Host": host} if host else {})
    reply = conn.getresponse()
    return reply.status, reply.read()


# --------------------------------------------------------------- a run


def test_the_demo_waits_at_each_pause_and_goes_on_when_told(demo: Demo) -> None:
    demo.start()
    first = _until(demo, "waiting")
    assert (first["act"], first["next"], first["steps"]) == ("1", "Act 2", 0)
    assert "args: --local --view\n" in str(first["text"])
    assert "Enter" not in str(first["text"]) and "live view:" not in str(first["text"])
    demo.press_enter(1, 0)
    assert _until(demo, "done")["act"] == "2"


def test_a_second_press_of_the_same_button_does_not_skip_an_act(demo: Demo) -> None:
    demo.start()
    _until(demo, "waiting")
    demo.press_enter(1, 0)
    _until(demo, "done")
    with pytest.raises(NotNowError):
        demo.press_enter(1, 0)


def test_stop_ends_every_process_of_the_demo(demo: Demo) -> None:
    demo.start()
    child = re.search(r"child (\d+)", str(_until(demo, "waiting")["text"]))
    assert child is not None and not _gone(int(child[1]))
    demo.stop()
    assert demo.snapshot()["status"] == "ended"
    assert _wait(lambda: _gone(int(child[1])))


def test_a_new_start_replaces_the_run_and_its_output(demo: Demo) -> None:
    demo.start()
    old = _until(demo, "waiting")
    demo.start(5)
    new = _until(demo, "waiting")
    assert new["run"] == 2 and "--act 5" in str(new["text"])
    size = old["size"]
    assert isinstance(size, int)
    assert demo.snapshot(1, size)["text"] == new["text"]  # a page that saw run 1 gets all of run 2


def test_the_script_prints_the_lines_the_page_reads() -> None:
    script = (ROOT / "demo" / "run-the-night.sh").read_text(encoding="utf-8")
    assert 'read -r -p "  [Enter for $1] "' in script
    assert 'read -r -p "  [Enter to stop the live view] "' in script
    assert 'pause "Act $n"' in script
    assert 'echo "live view: http://127.0.0.1:$VP ' in script


# --------------------------------------------------------------- who may press a button


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"Origin": "http://evil.test"}, 403),
        ({"Origin": "null"}, 403),
        ({"Origin": ""}, 403),
        ({"Origin": "http://127.0.0.1:1"}, 403),
        ({"Host": "evil.test", "Origin": "http://evil.test"}, 421),
        ({"Content_Type": "text/plain"}, 400),
    ],
)
def test_another_site_cannot_press_a_button(
    demo: Demo, port: int, headers: dict[str, str], status: int
) -> None:
    for path in ("/run/start", "/run/stop", "/try"):
        assert _post(port, path, {"sentence": "x"}, **headers)[0] == status
    assert demo.snapshot()["status"] == "idle"


@pytest.mark.parametrize("act", [0, 7, "1", True, 1.0, "5; id", ["1"]])
def test_only_a_known_act_can_be_started(demo: Demo, port: int, act: object) -> None:
    assert _post(port, "/run/start", {"act": act})[0] == 400
    assert demo.snapshot()["status"] == "idle"


def test_the_buttons_work_over_http(demo: Demo, port: int) -> None:
    assert _post(port, "/run/next", {"run": 0, "steps": 0})[0] == 409
    assert _post(port, "/run/start", {"act": None}) == (200, {"ok": True})
    _until(demo, "waiting")
    assert _post(port, "/run/next", {"run": 1, "steps": 0})[0] == 200
    _until(demo, "done")
    assert _post(port, "/run/stop", {})[0] == 200
    assert json.loads(_get(port, "/run")[1])["status"] == "ended"


def test_the_rest_of_the_site_is_a_fixed_list(port: int) -> None:
    for path in ("/", "/site.js", "/site.css", "/lang.js", "/view.js", "/run", "/api/state"):
        assert _get(port, path)[0] == 200, path
    for path in ("/site.html", "/controls.html", "/../run.py", "/api/nope", "/run/start"):
        assert _get(port, path)[0] == 404, path
    assert _get(port, "/", host="evil.test")[0] == 421
    assert _get(port, "/run?after=-1")[0] == 400
    assert _post(port, "/nope", {})[0] == 404


def test_each_run_has_its_own_log_generation(demo: Demo, port: int) -> None:
    """Every live view counts from 1: without this the page would skip the new run's events."""
    seen = []
    for _ in range(2):
        demo.start()
        _until(demo, "waiting")
        seen.append(json.loads(_get(port, "/api/events")[1])["generation"])
    assert seen[0] < seen[1]


# --------------------------------------------------------------- trying a rule


def test_a_sentence_is_read_by_the_real_compiler() -> None:
    read = try_sentence("Agents may not delete a production database.")
    assert read["accepted"] is True and "drop_database" in str(read["text"])
    refused = try_sentence("Big changes need approval.")
    assert refused["accepted"] is False and "Refused" in str(refused["text"])


def test_a_sentence_that_looks_like_a_flag_is_a_sentence() -> None:
    assert "Refused" in str(try_sentence("--help")["text"])


@pytest.mark.parametrize("sentence", [None, 5, "", "  ", "a\nb", "a\x00b", "x" * 501])
def test_a_bad_sentence_never_reaches_the_compiler(port: int, sentence: object) -> None:
    assert _post(port, "/try", {"sentence": sentence})[0] == 400


# --------------------------------------------------------------- the page


def test_the_page_is_the_live_view_with_the_controls_added() -> None:
    page = load_site()["/"][0].decode("utf-8")
    assert re.findall(r'<script src="([^"]+)" defer></script>', page) == [
        "/lang.js",
        "/view.js",
        "/site.js",
    ]
    assert 'id="go"' in page and 'id="output"' in page and 'id="feed"' in page
    with pytest.raises(ValueError, match="has changed"):
        build_page(b"<html></html>", "", "")


def test_the_page_writes_no_markup_and_loads_nothing_external() -> None:
    for name in ("site.js", "site.css", "controls.html", "panels.html"):
        text = (STATIC / name).read_text(encoding="utf-8")
        for word in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            assert word not in text, (name, word)
        assert "http://" not in text and "https://" not in text and "@import" not in text, name
        assert "<script" not in text and " style=" not in text, name


def test_every_text_of_the_page_has_both_languages() -> None:
    script = (STATIC / "site.js").read_text(encoding="utf-8")
    block = script.partition("const TEXT = {")[2].partition("\n  };")[0]
    texts = re.findall(r'^    (\w+): \["([^"]+)",\s+"([^"]+)"\],$', block, re.MULTILINE)
    assert len(texts) == len(re.findall(r"^    \w+: \[", block, re.MULTILINE)) > 25
    keys = {key for key, _, _ in texts}
    assert set(re.findall(r'\bt\("(\w+)"[,)]', script)) <= keys
    assert {f"hint{act}" for act in (*range(1, 7), "scoreboard")} <= keys
