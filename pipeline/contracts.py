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
