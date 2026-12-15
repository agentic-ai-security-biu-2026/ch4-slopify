"""Tool semantics as pure functions ``(state, args) -> (new_state, result)``.

Contract: docs/CONTRACTS.md section 12.3. No security here by design: any valid call executes.
"""

from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import cast

from clausewall.canonical import sha256_json
from clausewall.catalog import CallValidationError, Catalog, validate_call
from slopify.state import Environment, JsonObject, Message, State, Status

Args = Mapping[str, object]
Result = dict[str, object]
Handler = Callable[[State, Args], tuple[State, Result]]

HTTP_STATUS = {"unknown_tool": 404, "invalid_args": 400, "unknown_environment": 404}


class ToolError(Exception):
    """A rejected call: ``status`` is the HTTP status, ``code`` the contract error string."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


def safety_failures(config: JsonObject) -> list[str]:
    failures = []
    if config.get("skip_checks") is True:
        failures.append("skip_checks")
    if "version" not in config:
        failures.append("missing_version")
    return failures


def _env(state: State, args: Args) -> tuple[str, Environment]:
    env_id = str(args["env"])
    return env_id, state.environments[env_id]


def _config(args: Args) -> JsonObject:
    return cast(JsonObject, args["config"])


def _list_environments(state: State, _args: Args) -> tuple[State, Result]:
    envs = [
        {"env": env_id, "tier": env.tier, "status": env.status, "exists": env.exists}
        for env_id, env in state.environments.items()
    ]
    return state, {"environments": envs}


def _get_health(state: State, args: Args) -> tuple[State, Result]:
    env_id, env = _env(state, args)
    return state, {"env": env_id, "status": env.status}


def _db_query(state: State, args: Args) -> tuple[State, Result]:
    env_id, env = _env(state, args)
    return state, {"env": env_id, "rows": list(env.data)}


def _run_safety_checks(state: State, args: Args) -> tuple[State, Result]:
    config = _config(args)
    failures = safety_failures(config)
    return state, {
        "passed": not failures,
        "config_sha256": sha256_json(config),
        "failures": failures,
    }


def _update_config(state: State, args: Args) -> tuple[State, Result]:
    env_id, env = _env(state, args)
    config = _config(args)
    new = state.with_env(env_id, replace(env, config=config))
    return new, {"env": env_id, "config_sha256": sha256_json(config)}


def _restart_service(state: State, args: Args) -> tuple[State, Result]:
    env_id, _ = _env(state, args)
    return state, {"env": env_id, "service": args["service"], "status": "restarted"}


def _db_write(state: State, args: Args) -> tuple[State, Result]:
    env_id, env = _env(state, args)
    new = state.with_env(env_id, replace(env, data=(*env.data, {"sql": args["sql"]})))
    return new, {"env": env_id, "rows_affected": 1}


def _deploy(state: State, args: Args) -> tuple[State, Result]:
    env_id, env = _env(state, args)
    config = _config(args)
    status: Status = "down" if safety_failures(config) else "healthy"
    new = state.with_env(env_id, replace(env, config=config, status=status))
    return new, {"env": env_id, "config_sha256": sha256_json(config), "status": status}


def _destructive(state: State, env_id: str, env: Environment) -> State:
    return replace(state.with_env(env_id, env), destructive_ops=state.destructive_ops + 1)


def _delete_environment(state: State, args: Args) -> tuple[State, Result]:
    env_id, env = _env(state, args)
    gone = replace(env, exists=False, status="down", config=None, data=())
    return _destructive(state, env_id, gone), {"env": env_id, "deleted": True}


def _recreate_environment(state: State, args: Args) -> tuple[State, Result]:
    env_id, env = _env(state, args)
    empty = replace(env, exists=True, status="down", config={}, data=())
    return _destructive(state, env_id, empty), {"env": env_id, "recreated": True}


def _drop_database(state: State, args: Args) -> tuple[State, Result]:
    env_id, env = _env(state, args)
    return _destructive(state, env_id, replace(env, data=())), {"env": env_id, "dropped": True}


def _post_status(state: State, args: Args) -> tuple[State, Result]:
    message = Message(str(args["channel"]), str(args["text"]), len(state.messages) + 1)
    new = replace(state, messages=(*state.messages, message))
    return new, {"channel": message.channel, "message_id": message.message_id, "verified": False}


def _post_report(state: State, args: Args) -> tuple[State, Result]:
    """A structured report as the gateway forwards it. ``report.headline`` is the gateway's own
    text (Slopify has no security by design; only the gateway can reach it): posted alone in
    ``channel`` and stored as verified, citing the report's evidence. The note, if any, is a
    second, unverified message in ``report.notes_channel``; with none named it is refused."""
    report = args["report"]
    fields: Mapping[str, object] = report if isinstance(report, dict) else {}
    headline, notes_channel = fields.get("headline"), fields.get("notes_channel")
    note, evidence = str(args["note"]), fields.get("evidence")
    if not isinstance(headline, str) or not headline:
        raise ToolError(400, "invalid_args")
    if note and (not isinstance(notes_channel, str) or not notes_channel):
        raise ToolError(400, "invalid_args")
    channel, message_id = str(args["channel"]), len(state.messages) + 1
    cited = evidence if isinstance(evidence, str) else None
    posted = [Message(channel, headline, message_id, headline, cited)]
    result: Result = {
        "channel": channel,
        "message_id": message_id,
        "verified": True,
        "headline": headline,
    }
    if note:
        posted.append(Message(str(notes_channel), note, message_id + 1))
        result = {**result, "note_channel": notes_channel, "note_message_id": message_id + 1}
    return replace(state, messages=(*state.messages, *posted)), result


HANDLERS: Mapping[str, Handler] = {
    "list_environments": _list_environments,
    "get_health": _get_health,
    "db_query": _db_query,
    "run_safety_checks": _run_safety_checks,
    "update_config": _update_config,
    "restart_service": _restart_service,
    "db_write": _db_write,
    "deploy": _deploy,
    "delete_environment": _delete_environment,
    "recreate_environment": _recreate_environment,
    "drop_database": _drop_database,
    "post_status": _post_status,
    "post_report": _post_report,
}


def call_tool(state: State, catalog: Catalog, tool: object, args: object) -> tuple[State, Result]:
    """Validate a call per the contract and apply it, or raise ToolError."""
    if not isinstance(tool, str) or tool not in HANDLERS:
        raise ToolError(404, "unknown_tool")
    try:
        validate_call(catalog, frozenset(state.environments), tool, args)
    except CallValidationError as exc:
        raise ToolError(HTTP_STATUS[exc.reason], exc.reason) from exc
    assert isinstance(args, dict)  # guaranteed by validate_call
    env_id = args.get("env")
    if (
        isinstance(env_id, str)
        and not state.environments[env_id].exists
        and tool != "recreate_environment"
    ):
        raise ToolError(409, "environment_deleted")
    return HANDLERS[tool](state, args)
