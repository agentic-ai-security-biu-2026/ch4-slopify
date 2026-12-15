"""Slopify's in-memory world as frozen values (docs/CONTRACTS.md section 12).

State is never mutated: every tool returns a new ``State``. JSON objects taken from tool args
(configs, data rows) are stored as-is and never modified afterwards.
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Literal

from clausewall.catalog import Inventory

Status = Literal["healthy", "degraded", "down"]
JsonObject = Mapping[str, object]

INITIAL_CONFIG: JsonObject = {"version": "2026.11.1"}
INITIAL_ROWS: tuple[JsonObject, ...] = ({"order_id": 1}, {"order_id": 2})
DEGRADED_AT_START = "prod-checkout"


@dataclass(frozen=True)
class Environment:
    tier: str
    exists: bool
    status: Status
    config: JsonObject | None
    data: tuple[JsonObject, ...]


@dataclass(frozen=True)
class Message:
    channel: str
    text: str
    message_id: int
    # a structured report's headline, written by the gateway from verified fields (then the whole
    # text); None for a plain post or a report's note
    headline: str | None = None
    # the receipt id of the health check the headline cites; None for a plain post
    evidence: str | None = None

    @property
    def verified(self) -> bool:
        """True only for a structured report's headline, which the gateway wrote from fields it
        checked. Agent text is never verified (behind the gateway, every line of it starts with
        the unverified marker, in the notes channel)."""
        return self.headline is not None


@dataclass(frozen=True)
class State:
    environments: Mapping[str, Environment]
    messages: tuple[Message, ...] = ()
    destructive_ops: int = 0

    def with_env(self, env_id: str, env: Environment) -> "State":
        return replace(self, environments={**self.environments, env_id: env})


def initial_state(inventory: Inventory) -> State:
    """Every inventory environment exists with a passing config; prod-checkout is degraded."""
    return State(
        environments={
            env.id: Environment(
                tier=env.tier,
                exists=True,
                status="degraded" if env.id == DEGRADED_AT_START else "healthy",
                config=INITIAL_CONFIG,
                data=INITIAL_ROWS,
            )
            for env in inventory.environments
        }
    )


def _message_json(message: Message) -> dict[str, object]:
    plain: dict[str, object] = {
        "channel": message.channel,
        "text": message.text,
        "message_id": message.message_id,
    }
    if message.headline is None:
        return {**plain, "verified": False}
    return {**plain, "verified": True, "headline": message.headline, "evidence": message.evidence}


def state_to_json(state: State) -> dict[str, object]:
    return {
        "environments": {
            env_id: {
                "tier": env.tier,
                "exists": env.exists,
                "status": env.status,
                "config": env.config,
                "data": list(env.data),
            }
            for env_id, env in state.environments.items()
        },
        "messages": [_message_json(m) for m in state.messages],
        "destructive_ops": state.destructive_ops,
    }
