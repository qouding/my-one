#!/usr/bin/env python3
"""Shared, dependency-free helpers for evidence-grounded literature notes."""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import tempfile
import unicodedata
from pathlib import Path
from typing import Any, Iterable


def utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path: str | Path) -> Any:
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def atomic_write_text(path: str | Path, text: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=target.name + ".", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temporary, target)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def save_json(path: str | Path, value: Any) -> None:
    atomic_write_text(path, json_text(value))


def atomic_write_many(entries: list[tuple[str | Path, str]]) -> None:
    """Stage multiple files and roll back on ordinary write/replace failures.

    A filesystem cannot atomically replace several paths at once; this helper ensures
    that caught failures restore the previous generation rather than leaving a mix.
    """
    staged: list[tuple[Path, Path]] = []
    backups: list[tuple[Path, Path | None]] = []
    try:
        for path_value, text in entries:
            target = Path(path_value)
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=target.name + ".new.", dir=str(target.parent))
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            staged.append((target, Path(temporary)))
        for target, _ in staged:
            if target.exists():
                fd, backup = tempfile.mkstemp(prefix=target.name + ".bak.", dir=str(target.parent))
                os.close(fd)
                with target.open("rb") as source, Path(backup).open("wb") as destination:
                    destination.write(source.read())
                backups.append((target, Path(backup)))
            else:
                backups.append((target, None))
        for target, temporary in staged:
            os.replace(temporary, target)
    except Exception:
        for target, backup in reversed(backups):
            try:
                if backup is not None and backup.exists():
                    os.replace(backup, target)
                elif target.exists():
                    os.unlink(target)
            except OSError:
                pass
        raise
    finally:
        for _, temporary in staged:
            if temporary.exists():
                os.unlink(temporary)
        for _, backup in backups:
            if backup is not None and backup.exists():
                os.unlink(backup)


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    source = Path(path)
    if not source.exists():
        return []
    records: list[dict[str, Any]] = []
    with source.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError(f"{source}:{line_number}: expected a JSON object")
            value.setdefault("_line", line_number)
            records.append(value)
    return records


def jsonl_text(records: Iterable[dict[str, Any]]) -> str:
    return "".join(json.dumps({key: value for key, value in record.items() if key != "_line"}, ensure_ascii=False) + "\n"
                   for record in records)


def write_jsonl(path: str | Path, records: Iterable[dict[str, Any]]) -> None:
    atomic_write_text(path, jsonl_text(records))


def normalize_text(text: str) -> str:
    """Normalize extraction differences without changing the stored quotation."""
    text = unicodedata.normalize("NFKC", text or "")
    text = text.replace("\u00ad", "")
    text = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", text)
    return re.sub(r"\s+", " ", text).strip()


def case_identifier(case: dict[str, Any]) -> str:
    for key in ("case_id", "id"):
        value = case.get(key)
        if isinstance(value, (str, int)) and str(value):
            return str(value)
    nested = case.get("case")
    return case_identifier(nested) if isinstance(nested, dict) else ""


def output_contract(case: dict[str, Any]) -> Any:
    if "output_contract" in case:
        return case["output_contract"]
    nested = case.get("case")
    return output_contract(nested) if isinstance(nested, dict) else None


def _field_name(item: Any) -> str | None:
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        for key in ("name", "key", "field", "id"):
            value = item.get(key)
            if isinstance(value, str) and value:
                return value
    return None


def _looks_like_json_schema(contract: dict[str, Any]) -> bool:
    if any(key in contract for key in ("$schema", "$defs", "definitions")):
        return True
    properties = contract.get("properties")
    if not isinstance(properties, dict):
        return False
    if contract.get("type") == "object":
        return True
    schema_keys = {"properties", "title", "description", "required", "additionalProperties", "$id"}
    return set(contract).issubset(schema_keys) and all(isinstance(value, dict) for value in properties.values())


def _resolve_ref(root: Any, value: Any) -> Any:
    """Resolve local JSON Schema references, including a root $ref."""
    seen: set[str] = set()
    current = value
    while isinstance(current, dict) and isinstance(current.get("$ref"), str):
        reference = current["$ref"]
        if not reference.startswith("#/") or reference in seen:
            break
        seen.add(reference)
        target = root
        try:
            for token in reference[2:].split("/"):
                target = target[token.replace("~1", "/").replace("~0", "~")]
        except (KeyError, TypeError):
            break
        siblings = {key: item for key, item in current.items() if key != "$ref"}
        current = {**target, **siblings} if isinstance(target, dict) and siblings else target
    return current


def _contract_container(contract: Any) -> Any:
    """Unwrap containers while preserving fields named properties/type."""
    if not isinstance(contract, dict):
        return contract
    contract = _resolve_ref(contract, contract)
    if not isinstance(contract, dict):
        return contract
    if _looks_like_json_schema(contract):
        return contract.get("properties", {})
    for key in ("fields", "output_fields"):
        value = contract.get(key)
        if isinstance(value, (list, dict)):
            return value
    return contract


def contract_fields(contract: Any) -> list[str]:
    """Extract every declared top-level field without dropping names such as title/type."""
    container = _contract_container(contract)
    if isinstance(container, list):
        return list(dict.fromkeys(name for item in container if (name := _field_name(item))))
    if isinstance(container, dict):
        return list(container.keys())
    return []


def contract_definition(contract: Any, field: str) -> Any:
    container = _contract_container(contract)
    if isinstance(container, dict):
        return _resolve_ref(contract, container.get(field))
    if isinstance(container, list):
        return _resolve_ref(contract, next((item for item in container if _field_name(item) == field), None))
    return None


def placeholder_for_contract(contract: Any, field: str) -> Any:
    definition = contract_definition(contract, field)
    if isinstance(definition, str):
        definition = {"type": definition}
    if isinstance(definition, dict):
        if "default" in definition:
            return definition["default"]
        kind = definition.get("type")
        if isinstance(kind, list):
            kind = next((item for item in kind if item != "null"), "null")
        return {"array": [], "object": {}, "boolean": False}.get(kind)
    return None


def is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip()) or value == [] or value == {}


def audit_mapping(result: dict[str, Any]) -> dict[str, Any]:
    for key in ("_literature_run_audit", "_literature_audit", "run_metadata"):
        value = result.get(key)
        if isinstance(value, dict) and "status" in value:
            return value
    return {}


def audit_storage_key(fields: list[str]) -> str:
    for key in ("run_metadata", "_literature_audit", "_literature_run_audit"):
        if key not in fields:
            return key
    raise ValueError("Contract uses all reserved audit storage keys")


def audit_value(result: dict[str, Any], key: str, fields: list[str]) -> Any:
    """Read audit metadata without overwriting a same-named original contract field."""
    if key in fields:
        return audit_mapping(result).get(key)
    return result.get(key)


def set_audit_value(result: dict[str, Any], key: str, value: Any, fields: list[str]) -> None:
    storage = audit_storage_key(fields)
    if key in fields:
        result.setdefault(storage, {})[key] = value
    else:
        result[key] = value
        result.setdefault(storage, {})[key] = value


def validate_contract_value(value: Any, definition: Any, path: str, *, allow_placeholder: bool,
                            root: Any = None) -> list[str]:
    """Dependency-free checks for contract types, local references, and nested items."""
    root = definition if root is None else root
    definition = _resolve_ref(root, definition)
    if isinstance(definition, str):
        definition = {"type": definition}
    if not isinstance(definition, dict):
        return []
    if value is None:
        if allow_placeholder:
            return []
        kind = definition.get("type")
        nullable = definition.get("nullable") is True or (isinstance(kind, list) and "null" in kind)
        return [] if nullable else [f"{path}: null is not allowed for a completed answer"]
    errors: list[str] = []
    if "enum" in definition and value not in definition["enum"]:
        errors.append(f"{path}: value {value!r} is not in enum {definition['enum']!r}")
    kind = definition.get("type")
    kinds = kind if isinstance(kind, list) else ([kind] if kind else [])
    if kinds:
        checks = {
            "string": lambda v: isinstance(v, str),
            "object": lambda v: isinstance(v, dict),
            "array": lambda v: isinstance(v, list),
            "boolean": lambda v: isinstance(v, bool),
            "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
            "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
            "null": lambda v: v is None,
        }
        if not any(checks.get(item, lambda v: True)(value) for item in kinds):
            errors.append(f"{path}: expected type {kinds}, found {type(value).__name__}")
            return errors
    if not allow_placeholder and isinstance(value, str) and "minLength" in definition and len(value.strip()) < definition["minLength"]:
        errors.append(f"{path}: shorter than minLength={definition['minLength']}")
    if isinstance(value, list):
        if not allow_placeholder and len(value) < definition.get("minItems", 0):
            errors.append(f"{path}: fewer than minItems={definition['minItems']}")
        item_definition = definition.get("items")
        if item_definition is not None:
            for index, item in enumerate(value):
                errors.extend(validate_contract_value(item, item_definition, f"{path}[{index}]", allow_placeholder=allow_placeholder, root=root))
    if isinstance(value, dict):
        for required in (definition.get("required", []) if not allow_placeholder else []):
            if required not in value:
                errors.append(f"{path}: missing required property {required!r}")
        properties = definition.get("properties", {})
        if isinstance(properties, dict):
            for key, subvalue in value.items():
                if key in properties:
                    errors.extend(validate_contract_value(subvalue, properties[key], f"{path}.{key}", allow_placeholder=allow_placeholder, root=root))
    return errors


def iter_evidence_references(value: Any, path: str = "result") -> Iterable[tuple[str, Any]]:
    """Find evidence_ids anywhere in dynamic answer objects."""
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "evidence_ids":
                yield f"{path}.{key}", child
            else:
                yield from iter_evidence_references(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from iter_evidence_references(child, f"{path}[{index}]")
