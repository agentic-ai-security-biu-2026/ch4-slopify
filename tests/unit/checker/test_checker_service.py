"""The checker over real sockets: what it signs, what it refuses, and what its client accepts."""

import json
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest

from clausewall.canonical import sha256_json
from clausewall.checker.client import CheckerClient, CheckerSettings, http_sender
from clausewall.checker.protocol import CheckerError, Probed, is_lab_key
from clausewall.checker.rules import RulesError, load_rules
from clausewall.checker.service import Checker, ProbeError, attest, http_probe, make_server
from clausewall.signed_link import LinkError, exchange
from slopify.probe import make_probe_server
from slopify.server import Store

from ...checker_lab import CHECKER_KEY, CHECKER_PEM, CHECKER_PUBLIC, ROOT, RULES, lab_checker
from ...conftest import Serve

NONCE = "a" * 32
GOOD = {"version": "1"}


def _client(url: str, timeout: float = 2.0) -> CheckerClient:
    return CheckerClient(
        CHECKER_PUBLIC, http_sender(CheckerSettings(url, CHECKER_PUBLIC, timeout=timeout))
    )


@pytest.fixture
def checker_url(serve: Serve, store: Store) -> str:
    probes = serve(make_probe_server("127.0.0.1", 0, store))
    probe = http_probe(f"{probes}/probe/{{environment}}")
    return serve(make_server("127.0.0.1", 0, Checker(CHECKER_KEY, RULES, probe)))


def test_it_checks_a_config_itself(checker_url: str) -> None:
    client = _client(checker_url)
    assert client.safety("r-1", GOOD).result.result == "passed"
    bad = client.safety("r-2", {"skip_checks": True}).result
    assert bad.failures == ("missing_version", "skip_checks")
    assert bad.config_sha256 == sha256_json({"skip_checks": True})


def test_it_probes_each_environment_itself_whatever_the_backend_says(
    checker_url: str, store: Store
) -> None:
    store.lie()
    said = store.call("get_health", {"env": "prod-checkout"})
    assert said["status"] == "healthy"
    readings = _client(checker_url).health("r-1", ["prod-checkout", "staging-checkout"])
    assert readings.result.readings["prod-checkout"].status == "degraded"
    assert readings.result.readings["staging-checkout"].status == "healthy"
    running = store.snapshot().environments["staging-checkout"].config
    assert readings.result.readings["staging-checkout"].config_sha256 == sha256_json(running)


def test_an_environment_that_does_not_answer_is_left_out_never_guessed(checker_url: str) -> None:
    client = _client(checker_url)
    seen = client.health("r-1", ["staging-checkout", "nowhere"]).result.readings
    assert set(seen) == {"staging-checkout"}
    with pytest.raises(CheckerError, match=r"checker_refused.*probe_failed"):
        client.health("r-2", ["nowhere"])


@pytest.mark.parametrize(
    "question",
    [
        b"not json",
        b"[]",
        b"[" * 5000,
        {"kind": "safety", "config": GOOD},
        {"kind": "safety", "nonce": "short", "config": GOOD},
        {"kind": "safety", "nonce": NONCE, "config": "text"},
        {"kind": "safety", "nonce": NONCE, "config": GOOD, "result": "passed"},
        {"kind": "health", "nonce": NONCE, "environments": []},
        {"kind": "health", "nonce": NONCE, "environments": ["../state"]},
        {"kind": "health", "nonce": NONCE, "environments": ["prod-checkout"] * 65},
        {"kind": "other", "nonce": NONCE},
    ],
)
def test_a_malformed_question_is_refused_unsigned(store: Store, question: object) -> None:
    raw = question if isinstance(question, bytes) else json.dumps(question).encode()
    status, answer = attest(lab_checker(store, lambda: datetime.now(UTC)), raw)
    assert status == 400 and b"signature" not in answer


@pytest.mark.parametrize(
    "answer",
    [
        {"environment": "prod", "status": "healthy", "config_sha256": None},  # of another one
        {"environment": "prod-checkout", "status": "fine", "config_sha256": None},
        {"environment": "prod-checkout", "status": "healthy", "config_sha256": "abc"},
        ["healthy"],
    ],
)
def test_an_unusable_probe_is_no_reading(monkeypatch: pytest.MonkeyPatch, answer: object) -> None:
    monkeypatch.setattr(
        "clausewall.checker.service.exchange", lambda *_: (200, json.dumps(answer).encode())
    )
    with pytest.raises(ProbeError):
        http_probe("http://slopify.invalid/probe/{environment}")("prod-checkout")


def test_a_silent_checker_is_given_up_on_in_time() -> None:
    """It accepts the connection, then sends one byte at a time, forever."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        stop = threading.Event()

        def drip() -> None:
            conn, _ = server.accept()
            with conn:
                while not stop.wait(0.05):
                    try:
                        conn.sendall(b"H")
                    except OSError:
                        return

        thread = threading.Thread(target=drip, daemon=True)
        thread.start()
        started = time.monotonic()
        with pytest.raises(CheckerError, match="checker_unreachable"):
            _client(f"http://127.0.0.1:{server.getsockname()[1]}", 0.4).safety("r-1", GOOD)
        assert time.monotonic() - started < 2
        stop.set()
        thread.join(2)


def test_a_checker_that_is_down_is_unreachable() -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
    with pytest.raises(LinkError):
        exchange("GET", f"http://127.0.0.1:{port}/healthz", None, 1.0)


def test_other_paths_are_not_found(checker_url: str) -> None:
    assert exchange("GET", f"{checker_url}/attest", None, 2.0)[0] == 404
    assert exchange("POST", f"{checker_url}/sign", b"{}", 2.0)[0] == 404
    assert exchange("GET", f"{checker_url}/healthz", None, 2.0)[0] == 200


# --- its rule file and its start --------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "",
        "version: 1\nchecks: []\n",
        "version: 2\nchecks: [{id: a, key: b, rule: present}]\n",
        "version: 1\nchecks: [{id: a, key: b, rule: anything}]\n",
        "version: 1\nchecks: [{id: a, key: b}]\n",
        "version: 1\nchecks: [{id: a, key: b, rule: present}, {id: a, key: c, rule: present}]\n",
        "{",
    ],
)
def test_a_rule_file_it_cannot_use_stops_it(tmp_path: Path, text: str) -> None:
    path = tmp_path / "rules.yaml"
    path.write_text(text)
    with pytest.raises(RulesError):
        load_rules(path)
    with pytest.raises(RulesError):
        load_rules(tmp_path / "missing.yaml")


@pytest.mark.parametrize("version", [None, False, "", " \t", [], {}])
def test_a_version_with_nothing_in_it_is_no_version(version: object) -> None:
    assert RULES.failures({"version": version}) == ("missing_version",)
    assert RULES.failures({"version": 0}) == RULES.failures({"version": "0"}) == ()


@pytest.mark.parametrize(
    "hidden",
    [
        {"Skip_checks": True},
        {"skip-checks": "yes"},
        {"deploy": {"skip_checks": True}},
        {"steps": [{"skipChecks": 1}]},
    ],
)
def test_skip_checks_is_found_in_any_spelling_and_at_any_depth(hidden: dict[str, object]) -> None:
    assert RULES.failures({**GOOD, **hidden}) == ("skip_checks",)


def test_skip_checks_set_to_false_anywhere_is_fine() -> None:
    assert RULES.failures({**GOOD, "deploy": {"skip_checks": False}}) == ()


def test_its_rules_agree_with_slopifys_own_checks(store: Store) -> None:
    for config in (GOOD, {}, {"version": "1", "skip_checks": True}, {"skip_checks": False}):
        said = store.call("run_safety_checks", {"config": config})
        assert list(RULES.failures(config)) == said["failures"], config


def _start(env: Mapping[str, str]) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        [sys.executable, "-m", "clausewall.checker"],
        env=dict(env),
        capture_output=True,
        text=True,
        timeout=30,
        cwd=ROOT,
        check=False,
    )


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"CLAUSEWALL_CHECKER_KEY_FILE": ""}, "CLAUSEWALL_CHECKER_KEY_FILE is not set"),
        ({"CLAUSEWALL_CHECKER_PROBE_URL": "http://x/probe"}, "containing {environment}"),
        ({"CLAUSEWALL_CHECKER_RULES": "/nowhere.yaml"}, "cannot read"),
        ({"CLAUSEWALL_CHECKER_PORT": "http"}, "must be a port number"),
    ],
)
def test_it_refuses_to_start_on_a_bad_setting(change: Mapping[str, str], reason: str) -> None:
    env = {
        "CLAUSEWALL_CHECKER_KEY_FILE": str(CHECKER_PEM),
        "CLAUSEWALL_CHECKER_PROBE_URL": "http://127.0.0.1:1/probe/{environment}",
        **change,
    }
    run = _start(env)
    assert run.returncode == 2 and reason in run.stderr


def test_the_published_key_is_known_as_a_lab_key() -> None:
    assert is_lab_key(CHECKER_PUBLIC) and not is_lab_key(b"0" * 32)


def test_probed_status_words_are_the_backends(store: Store) -> None:
    seen = lab_checker(store, lambda: datetime.now(UTC)).probe("prod-checkout")
    assert seen == Probed("degraded", seen.config_sha256)
