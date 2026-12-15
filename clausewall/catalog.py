"""Tool catalog and inventory models, plus validation of a (tool, args) call.

Contract: docs/CONTRACTS.md sections 6 and 9. A call that fails validation is denied before
Cedar is consulted; each error class carries the audit ``reason`` code the gateway reports.
"""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, model_validator

from clausewall.canonical import CanonicalJsonError, canonical_json
from clausewall.sql_guard import is_destructive_sql

NAMESPACE = "Slopify"
PLATFORM_ID = "slopify"
GRANT_GROUP = "Grant"
GRANT_ACTIONS = ("approve", "elevate")  # gateway-only actions in GRANT_GROUP, not tools
SQL_ARG = "sql"  # a tool with this string arg runs SQL
DESTRUCTIVE_SQL_ACTION = "drop_database"  # what a call with destructive SQL is judged as (R5)

ArgType = Literal["string", "object"]
Tier = Literal["production", "staging", "development"]

_ARG_PYTHON_TYPES: dict[str, type] = {"string": str, "object": dict}


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EntityUid(_Frozen):
    type: str
    id: str

    def to_cedar(self) -> dict[str, str]:
        return {"type": self.type, "id": self.id}


PLATFORM = EntityUid(type=f"{NAMESPACE}::Platform", id=PLATFORM_ID)


def entity_string(uid: EntityUid) -> str:
    """``Slopify::Agent`` / ``agent`` -> ``Agent::agent``, as audit lines and request ids say it."""
    prefix = f"{NAMESPACE}::"
    if not uid.type.startswith(prefix):
        raise ValueError(f"entity type {uid.type!r} is not in namespace {NAMESPACE}")
    return f"{uid.type.removeprefix(prefix)}::{uid.id}"


class CallTarget(_Frozen):
    """The Cedar action and resource a validated tool call maps to."""

    action: EntityUid
    resource: EntityUid


class Tool(_Frozen):
    group: str
    args: dict[str, ArgType]
    resource_arg: str | None = None

    @model_validator(mode="after")
    def _resource_arg_is_string_arg(self) -> "Tool":
        if self.resource_arg is not None and self.args.get(self.resource_arg) != "string":
            raise ValueError(f"resource_arg {self.resource_arg!r} must name a string arg")
        return self


class Catalog(_Frozen):
    version: Literal[1]
    groups: dict[str, tuple[str, ...]]
    tools: dict[str, Tool]

    @model_validator(mode="after")
    def _references_are_known(self) -> "Catalog":
        for group, parents in self.groups.items():
            unknown = set(parents) - self.groups.keys()
            if unknown:
                raise ValueError(f"group {group!r} has unknown parents {sorted(unknown)}")
        for name, tool in self.tools.items():
            if tool.group not in self.groups or tool.group == GRANT_GROUP:
                raise ValueError(f"tool {name!r} has invalid group {tool.group!r}")
        return self

    def group_closure(self, group: str) -> frozenset[str]:
        """``group`` plus every group it is transitively ``in``."""
        seen: set[str] = set()
        pending = [group]
        while pending:
            current = pending.pop()
            if current not in seen:
                seen.add(current)
                pending.extend(self.groups[current])
        return frozenset(seen)


class Environment(_Frozen):
    id: str
    tier: Tier


class Inventory(_Frozen):
    environments: tuple[Environment, ...]
    agents: tuple[str, ...]
    engineers: tuple[str, ...]

    @model_validator(mode="after")
    def _ids_are_unique(self) -> "Inventory":
        for label, ids in (
            ("environment", [env.id for env in self.environments]),
            ("principal", [*self.agents, *self.engineers]),
        ):
            if len(set(ids)) != len(ids):
                raise ValueError(f"duplicate {label} id in inventory")
        return self

    def environment_ids(self) -> frozenset[str]:
        return frozenset(env.id for env in self.environments)


class CallValidationError(ValueError):
    """A tool call rejected before Cedar. ``reason`` is the audit reason code."""

    reason = "invalid_call"


class UnknownToolError(CallValidationError):
    reason = "unknown_tool"


class InvalidArgsError(CallValidationError):
    reason = "invalid_args"


class UnknownEnvironmentError(CallValidationError):
    reason = "unknown_environment"


class DestructiveSqlError(CallValidationError):
    reason = "destructive_sql"


def load_catalog(path: Path) -> Catalog:
    return Catalog.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def load_inventory(path: Path) -> Inventory:
    return Inventory.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def _check_args(tool_name: str, tool: Tool, args: object) -> dict[str, object]:
    if not isinstance(args, dict):
        raise InvalidArgsError(f"{tool_name}: args must be an object")
    missing = tool.args.keys() - args.keys()
    extra = args.keys() - tool.args.keys()
    if missing or extra:
        raise InvalidArgsError(f"{tool_name}: missing {sorted(missing)}, extra {sorted(extra)}")
    for name, arg_type in tool.args.items():
        if not isinstance(args[name], _ARG_PYTHON_TYPES[arg_type]):
            raise InvalidArgsError(f"{tool_name}: arg {name!r} must be {arg_type}")
    try:
        canonical_json(args)
    except CanonicalJsonError as exc:
        raise InvalidArgsError(f"{tool_name}: {exc}") from exc
    return args


def _action_id(catalog: Catalog, tool: str, checked: dict[str, object]) -> str:
    """The action a call is judged as: its own tool, unless its SQL is destructive (R5).

    ``db_write`` with ``DROP DATABASE`` is then judged as ``drop_database``, so the freeze and the
    two approvers apply. Without that action in the catalog the call is refused, never allowed.
    """
    sql = checked.get(SQL_ARG)
    if not isinstance(sql, str) or not is_destructive_sql(sql):
        return tool
    if DESTRUCTIVE_SQL_ACTION not in catalog.tools:
        raise DestructiveSqlError(f"{tool}: destructive SQL and no {DESTRUCTIVE_SQL_ACTION} tool")
    return DESTRUCTIVE_SQL_ACTION


def validate_call(
    catalog: Catalog, environments: frozenset[str], tool: str, args: object
) -> CallTarget:
    """Map a (tool, args) call to its Cedar action and resource, or raise CallValidationError."""
    spec = catalog.tools.get(tool)
    if spec is None:
        raise UnknownToolError(f"unknown tool {tool!r}")
    checked = _check_args(tool, spec, args)
    action = EntityUid(type=f"{NAMESPACE}::Action", id=_action_id(catalog, tool, checked))
    if spec.resource_arg is None:
        return CallTarget(action=action, resource=PLATFORM)
    env = checked[spec.resource_arg]
    if env not in environments:
        raise UnknownEnvironmentError(f"unknown environment {env!r}")
    return CallTarget(action=action, resource=EntityUid(type=f"{NAMESPACE}::Environment", id=env))
