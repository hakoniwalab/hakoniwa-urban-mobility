#!/usr/bin/env python3
"""The shared RPC service table for a managed Urban Composition."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile


TABLE_PATH = Path("config/services.json")
PDU_METADATA_SIZE = 24


class ServiceTableError(ValueError):
    pass


def _write(path: Path, table: dict) -> None:
    contents = json.dumps(table, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=f".{path.name}.",
                                         encoding="utf-8", newline="\n", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(contents)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def reset(work: Path) -> None:
    """Start a new extension pass with an empty table."""
    path = Path(work) / TABLE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    _write(path, {"pduMetaDataSize": PDU_METADATA_SIZE, "services": []})


def _read(path: Path) -> dict:
    try:
        table = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ServiceTableError(f"{path}: {exc}") from exc
    if not isinstance(table, dict) or not isinstance(table.get("services"), list):
        raise ServiceTableError(f"{path}: expected an object with a services list")
    size = table.get("pduMetaDataSize")
    if type(size) is not int or size != PDU_METADATA_SIZE:
        raise ServiceTableError(f"{path}: pduMetaDataSize must be {PDU_METADATA_SIZE}")
    return table


def _name(entry: dict, index: int) -> str:
    name = entry.get("name") if isinstance(entry, dict) else None
    if not isinstance(name, str) or not name.strip():
        raise ServiceTableError(f"services[{index}].name must be a non-empty string")
    return name


def _index(table: dict, path: Path) -> dict[str, dict]:
    by_name = {}
    for index, entry in enumerate(table["services"]):
        name = _name(entry, index)
        if name in by_name:
            raise ServiceTableError(f"{path}: duplicate service name {name!r}")
        by_name[name] = entry
    return by_name


def validate(work: Path) -> None:
    """Check the generated table after the extensions have run."""
    path = Path(work) / TABLE_PATH
    _index(_read(path), path)


def _same(left: object, right: object) -> bool:
    # Compare JSON values regardless of object key order, distinguishing true from 1.
    return (json.dumps(left, sort_keys=True, allow_nan=False)
            == json.dumps(right, sort_keys=True, allow_nan=False))


def add_services(work: Path, entries: list[dict], *, table_fields: dict | None = None) -> Path:
    """Merge JSON entries and table-wide fields and return the table's absolute path.

    Call from the sequential extension pass after Urban has initialized the table.
    """
    path = (Path(work) / TABLE_PATH).absolute()
    table = _read(path)
    by_name = _index(table, path)
    if not isinstance(entries, list):
        raise ServiceTableError("services must be a list")
    if table_fields is not None and (not isinstance(table_fields, dict) or "services" in table_fields):
        raise ServiceTableError("table_fields must be an object with fields other than services")

    changed = False
    for field, value in (table_fields or {}).items():
        if field not in table:
            table[field] = value
            changed = True
        elif not _same(table[field], value):
            raise ServiceTableError(f"{path}: conflicting table field {field!r}")

    for index, entry in enumerate(entries):
        name = _name(entry, index)
        if name not in by_name:
            table["services"].append(entry)
            by_name[name] = entry
            changed = True
            continue
        existing = by_name[name]
        differences = [field for field in sorted(existing.keys() | entry.keys())
                       if field not in existing or field not in entry or not _same(existing[field], entry[field])]
        if differences:
            fields = ", ".join(repr(field) for field in differences)
            raise ServiceTableError(f"{path}: service {name!r} differs in {fields}")

    if changed:
        _write(path, table)
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="Add a JSON object from stdin to the Urban RPC service table.")
    parser.add_argument("--work", type=Path, required=True, help="Urban run directory (${runtime.work})")
    args = parser.parse_args()
    try:
        data = json.load(sys.stdin.buffer)
        if not isinstance(data, dict) or "services" not in data:
            raise ServiceTableError("expected a JSON object with a services list")
        entries = data.pop("services")
        print(add_services(args.work, entries, table_fields=data))
    except (OSError, TypeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
