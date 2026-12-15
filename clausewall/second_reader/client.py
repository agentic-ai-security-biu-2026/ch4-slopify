"""A thin OpenAI-compatible client for Nebius Token Factory, with a replay cache and a spend cap.

Credentials: ``TF_API_KEY`` and ``TF_BASE_URL`` from the environment or the git-ignored
``.env.live`` (``clausewall.llm.env``). The key only ever goes into the ``Authorization`` header; it
is never printed, logged or written to the cache.

Cache: one JSON file per model under ``eval/second_reader/cache/``, keyed by the SHA-256 of the
canonical request body (model, messages, temperature, output format). Every answer is stored,
failures included, so an evaluation replays offline exactly; ``retry_failed`` drops cached
failures. Spend: a ledger file accumulates the estimated USD of every live call across runs; a
call is refused when the ledger plus this run's spend plus the call's worst case (its prompt at
two characters a token, and ``max_tokens`` of output) would pass ``HARD_CAP_USD`` or the run's
``max_usd``.
"""

import json
import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TypeGuard

from clausewall.llm.model import ModelError
from clausewall.llm.openai_model import completions_url, urllib_post
from clausewall.second_reader.prompt import prompt_sha256

HARD_CAP_USD = 1.00  # every live call of this experiment, all models and runs together
KEY_ENV, BASE_ENV = "TF_API_KEY", "TF_BASE_URL"
RETRIES = 3
RETRY_STATUSES = frozenset({408, 409, 429, 500, 502, 503, 504})
CHARS_PER_TOKEN_WORST = 2

Post = Callable[[str, Mapping[str, object], Mapping[str, str]], tuple[int, object]]


@dataclass(frozen=True)
class Price:
    input: float  # USD per million tokens
    output: float


PRICES: Mapping[str, Price] = {
    "Qwen/Qwen3-30B-A3B-Instruct-2507": Price(0.10, 0.30),
    "openai/gpt-oss-120b": Price(0.15, 0.60),
    "nvidia/NVIDIA-Nemotron-3-Nano-30B-A3B": Price(0.06, 0.24),
}


@dataclass(frozen=True)
class Reply:
    """One answer: the message content, or the error that stopped it."""

    content: str | None
    input_tokens: int = 0
    output_tokens: int = 0
    latency_seconds: float = 0.0
    error: str | None = None

    def usd(self, price: Price) -> float:
        return (self.input_tokens * price.input + self.output_tokens * price.output) / 1e6

    @classmethod
    def from_cache(cls, raw: Mapping[str, object]) -> "Reply":
        """A cached answer, checked field by field: a cache file is data, never trusted."""
        content, error = raw.get("content"), raw.get("error")
        tokens_in, tokens_out = raw.get("input_tokens", 0), raw.get("output_tokens", 0)
        latency = raw.get("latency_seconds", 0.0)
        if (
            set(raw) <= _REPLY_FIELDS
            and _is_text_or_none(content)
            and _is_text_or_none(error)
            and _is_count(tokens_in)
            and _is_count(tokens_out)
            and _is_seconds(latency)
        ):
            return cls(content, tokens_in, tokens_out, float(latency), error)
        raise ValueError(f"malformed cached reply: {sorted(raw)}")


_REPLY_FIELDS = frozenset({"content", "input_tokens", "output_tokens", "latency_seconds", "error"})


def _is_text_or_none(value: object) -> TypeGuard[str | None]:
    return value is None or isinstance(value, str)


def _is_count(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_seconds(value: object) -> TypeGuard[int | float]:
    return _is_count(value) or (isinstance(value, float) and value >= 0)


class BudgetExceededError(RuntimeError):
    """The next call could pass the spend cap."""


class Ledger:
    """Cumulative estimated spend of live calls, persisted across runs; thread-safe."""

    def __init__(self, path: Path, max_usd: float) -> None:
        self.path = path
        self.limit = min(max_usd, HARD_CAP_USD)
        self.run_spent = 0.0
        self._lock = threading.Lock()
        self._reserved = 0.0

    def total(self) -> float:
        if not self.path.is_file():
            return 0.0
        return float(json.loads(self.path.read_text("utf-8"))["spent_usd"])

    def reserve(self, worst_usd: float) -> None:
        with self._lock:
            if self.total() + self._reserved + worst_usd > HARD_CAP_USD:
                raise BudgetExceededError(f"the next call could pass the ${HARD_CAP_USD:.2f} cap")
            if self.run_spent + self._reserved + worst_usd > self.limit:
                raise BudgetExceededError(f"the next call could pass this run's ${self.limit:.2f}")
            self._reserved += worst_usd

    def settle(self, worst_usd: float, actual_usd: float) -> None:
        with self._lock:
            self._reserved -= worst_usd
            self.run_spent += actual_usd
            data = {"spent_usd": 0.0, "calls": 0}
            if self.path.is_file():
                data = json.loads(self.path.read_text("utf-8"))
            data = {"spent_usd": data["spent_usd"] + actual_usd, "calls": data["calls"] + 1}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(data, indent=1) + "\n", "utf-8")


class ResponseCache:
    """``{prompt sha256: reply}`` for one model, as a sorted JSON file."""

    def __init__(self, path: Path, model: str) -> None:
        self.path, self.model = path, model
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, object]] = {}
        if path.is_file():
            data = json.loads(path.read_text("utf-8"))
            if data["model"] != model:
                raise ValueError(f"{path} caches {data['model']}, not {model}")
            self._entries = data["entries"]

    def get(self, key: str) -> Reply | None:
        raw = self._entries.get(key)
        return None if raw is None else Reply.from_cache(raw)

    def put(self, key: str, reply: Reply) -> None:
        with self._lock:
            self._entries[key] = asdict(reply)

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            body = {"model": self.model, "entries": dict(sorted(self._entries.items()))}
            text = json.dumps(body, indent=1, ensure_ascii=False, sort_keys=True)
            self.path.write_text(text + "\n", "utf-8")


def cache_file(root: Path, model: str) -> Path:
    return root / f"{model_slug(model)}.json"


def model_slug(model: str) -> str:
    return model.replace("/", "--")


def _reply_from(data: object, latency: float) -> Reply:
    body = data if isinstance(data, dict) else {}
    raw_usage = body.get("usage")
    usage = raw_usage if isinstance(raw_usage, dict) else {}
    tokens_in, tokens_out = (
        int(usage.get("prompt_tokens") or 0),
        int(usage.get("completion_tokens") or 0),
    )
    choices = body.get("choices")
    message = choices[0].get("message") if isinstance(choices, list) and choices else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str):
        finish = choices[0].get("finish_reason") if isinstance(choices, list) and choices else None
        return Reply(None, tokens_in, tokens_out, latency, f"no message content (finish {finish})")
    return Reply(content, tokens_in, tokens_out, latency)


class Reader:
    """Sends one request per post, through the cache and under the ledger."""

    def __init__(
        self,
        model: str,
        cache: ResponseCache,
        ledger: Ledger | None,
        post: Post = urllib_post,
        retry_failed: bool = False,
    ) -> None:
        self.model, self.cache, self.ledger, self.post = model, cache, ledger, post
        self.retry_failed = retry_failed
        self.price = PRICES.get(model)

    def read(self, body: dict[str, object]) -> tuple[Reply, bool]:
        """The reply for ``body`` and whether it came from the cache. With no ledger (offline),
        a cache miss is a failed reply."""
        key = prompt_sha256(body)
        cached = self.cache.get(key)
        if cached is not None and not (self.retry_failed and cached.error):
            return cached, True
        if self.ledger is None:
            return Reply(None, error="not in the cache (offline)"), True
        if self.price is None:
            raise BudgetExceededError(f"no price for {self.model}: refusing to spend unpriced")
        worst = self._worst_usd(body)
        self.ledger.reserve(worst)
        reply = self._call(body)
        self.ledger.settle(worst, reply.usd(self.price))
        self.cache.put(key, reply)
        return reply, False

    def _worst_usd(self, body: Mapping[str, object]) -> float:
        price = self.price
        if price is None:  # ``read`` refuses an unpriced model before it gets here
            raise BudgetExceededError(f"no price for {self.model}: refusing to spend unpriced")
        tokens_in = len(json.dumps(body["messages"])) / CHARS_PER_TOKEN_WORST
        tokens_out = int(str(body["max_tokens"]))
        return (tokens_in * price.input + tokens_out * price.output) / 1e6

    def _call(self, body: Mapping[str, object]) -> Reply:
        key, base = os.environ.get(KEY_ENV), os.environ.get(BASE_ENV)
        if not key or not base:
            return Reply(None, error=f"missing {KEY_ENV} or {BASE_ENV}")
        headers = {"Authorization": f"Bearer {key}"}
        error = "no attempt"
        for attempt in range(RETRIES):
            start = time.monotonic()
            try:
                status, data = self.post(completions_url(base), body, headers)
            except ModelError as exc:
                error = f"connection: {exc}"[:300]
            else:
                latency = round(time.monotonic() - start, 3)
                if status == 200:
                    return _reply_from(data, latency)
                error = f"http {status}"
                if status not in RETRY_STATUSES:
                    break
            time.sleep(2**attempt)
        return Reply(None, error=error)
