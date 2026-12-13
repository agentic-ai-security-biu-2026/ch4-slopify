"""Tiny shared helpers for the cedarpy spike scripts."""
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).parent
SCHEMA = (HERE / "slopify.cedarschema").read_text()
ENTITIES = json.loads((HERE / "entities.json").read_text())
_failures = []


def check(name, cond, detail=""):
    tag = "PASS" if cond else "FAIL"
    if not cond:
        _failures.append(name)
    print(f"[{tag}] {name}" + (f"  -- {detail}" if detail else ""))


def req(action, context, principal='Slopify::Agent::"ops-agent"', resource='Slopify::Environment::"prod"'):
    return {"principal": principal, "action": f'Slopify::Action::"{action}"',
            "resource": resource, "context": context}


def done():
    print(f"\n{'ALL PASS' if not _failures else 'FAILURES: ' + ', '.join(_failures)}")
    sys.exit(1 if _failures else 0)
