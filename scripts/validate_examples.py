"""Validate every example payload in examples/ against its JSON Schema in schemas/.

Usage:
    pip install jsonschema referencing
    python scripts/validate_examples.py

The pipeline's orchestrator should run the same check on every live handoff.
"""
import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parent.parent
SCHEMAS = ROOT / "schemas"
EXAMPLES = ROOT / "examples"

PAIRS = {
    "01_game_data.json": "01_game_data.schema.json",
    "02_copy_brief.json": "02_copy_brief.schema.json",
    "02_visual_brief.json": "02_visual_brief.schema.json",
    "03_copy_variants.json": "03_copy_variants.schema.json",
    "04_content_variants.json": "04_content_variants.schema.json",
    "05_brox_request.json": "05_brox_request.schema.json",
    "05_brox_report.json": "05_brox_report.schema.json",
    "05_judgment.json": "05_judgment.schema.json",
}


def build_registry() -> Registry:
    resources = []
    for path in SCHEMAS.glob("*.schema.json"):
        schema = json.loads(path.read_text())
        resources.append((schema["$id"], Resource.from_contents(schema)))
    return Registry().with_resources(resources)


def main() -> int:
    registry = build_registry()
    failed = 0
    for example, schema_file in PAIRS.items():
        schema = json.loads((SCHEMAS / schema_file).read_text())
        payload = json.loads((EXAMPLES / example).read_text())
        validator = Draft202012Validator(schema, registry=registry, format_checker=FormatChecker())
        errors = sorted(validator.iter_errors(payload), key=lambda e: list(e.path))
        if errors:
            failed += 1
            print(f"FAIL {example}")
            for err in errors:
                print(f"  - {'/'.join(map(str, err.path)) or '<root>'}: {err.message}")
        else:
            print(f"ok   {example}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
