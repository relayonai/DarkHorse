"""JSON Schema validation for every handoff payload (schemas/*.schema.json)."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

SCHEMA_DIR = Path(__file__).resolve().parent.parent / "schemas"


class ContractError(ValueError):
    """Raised when a payload does not satisfy its schema."""

    def __init__(self, schema: str, errors: list[str]):
        self.schema = schema
        self.errors = errors
        super().__init__(f"{schema}: " + "; ".join(errors[:5]))


@lru_cache(maxsize=1)
def _registry() -> Registry:
    resources = []
    for path in SCHEMA_DIR.glob("*.schema.json"):
        schema = json.loads(path.read_text())
        resources.append((schema["$id"], Resource.from_contents(schema)))
    return Registry().with_resources(resources)


@lru_cache(maxsize=None)
def _validator(schema_name: str) -> Draft202012Validator:
    schema = json.loads((SCHEMA_DIR / f"{schema_name}.schema.json").read_text())
    return Draft202012Validator(schema, registry=_registry(), format_checker=FormatChecker())


def errors_for(schema_name: str, payload: Any) -> list[str]:
    """Return human-readable validation errors (empty list when valid)."""
    errs = sorted(_validator(schema_name).iter_errors(payload), key=lambda e: list(e.path))
    return [f"{'/'.join(map(str, e.path)) or '<root>'}: {e.message}" for e in errs]


def validate(schema_name: str, payload: Any) -> None:
    """Raise ContractError if payload does not validate against schemas/<schema_name>.schema.json."""
    errs = errors_for(schema_name, payload)
    if errs:
        raise ContractError(schema_name, errs)


# --- agent output schemas --------------------------------------------------------------------
# Agents return *content only*. Code adds the envelope (run_id, timestamps, producer, ...) and then
# validates the full contract. The schema sent to the model is self-contained (no external $ref) and
# stripped of keywords structured output may not enforce; full validation still runs in code.

ENVELOPE_FIELDS = {"schema_version", "run_id", "game_id", "timestamp", "status", "producer",
                   "revision_cycle", "variant_ids", "errors"}
_STRIP = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minLength", "maxLength",
          "pattern", "format", "minItems", "maxItems", "uniqueItems", "$schema", "$id"}


def _load(name: str) -> dict:
    return json.loads((SCHEMA_DIR / f"{name}.schema.json").read_text())


def _inline(node: Any, common_defs: dict, local_defs: dict) -> Any:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str):
            if ref.startswith("common.schema.json#/$defs/"):
                return _inline(common_defs[ref.rsplit("/", 1)[1]], common_defs, common_defs)
            if ref.startswith("#/$defs/"):
                return _inline(local_defs[ref.rsplit("/", 1)[1]], common_defs, local_defs)
        return {k: _inline(v, common_defs, local_defs) for k, v in node.items()
                if k not in _STRIP and k != "$defs"}
    if isinstance(node, list):
        return [_inline(v, common_defs, local_defs) for v in node]
    return node


def content_schema(name: str) -> dict:
    """Self-contained schema of a contract's content (envelope removed)."""
    schema = _load(name)
    common = _load("common")["$defs"]
    schema.pop("allOf", None)
    out = _inline(schema, common, schema.get("$defs", {}))
    out["required"] = [r for r in out.get("required", []) if r not in ENVELOPE_FIELDS]
    out["properties"] = {k: v for k, v in out.get("properties", {}).items() if k not in ENVELOPE_FIELDS}
    out.pop("title", None)
    return out


def output_schema(name: str) -> dict:
    """Self-contained, structured-output-friendly schema for an agent-only schema file."""
    schema = _load(name)
    return _inline(schema, _load("common")["$defs"], schema.get("$defs", {}))


def property_schema(name: str, *path: str) -> dict:
    """A nested property of a contract, inlined (e.g. property_schema('05_brox_report', 'findings'))."""
    node = _load(name)
    for p in path:
        node = node["properties"][p] if p != "items" else node["items"]
    return _inline(node, _load("common")["$defs"], {})
