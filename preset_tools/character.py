"""
Create, validate, and edit portable character card JSON.

Provides safe getters / setters for the core fields an LLM is most likely
to enhance (description, personality, scenario, first_mes, etc.) as well as
nested extension fields via dot-notation paths.
"""

from __future__ import annotations

import json
from math import isfinite
from typing import Any
from uuid import uuid4

from .io import save

# Core fields under card["data"] that are most commonly edited.
CORE_STRING_FIELDS = [
    "name",
    "description",
    "personality",
    "scenario",
    "first_mes",
    "mes_example",
    "creator",
    "creator_notes",
    "system_prompt",
    "post_history_instructions",
    "character_version",
]

CORE_LIST_FIELDS = [
    "tags",
    "alternate_greetings",
]

CORE_FIELDS = CORE_STRING_FIELDS + CORE_LIST_FIELDS
WRAPPED_SPECS = {"chara_card_v2": "2.0", "chara_card_v3": "3.0"}
ALTERNATE_FIELDS = ("description", "personality", "scenario", "mes_example", "system_prompt", "post_history_instructions")


def card_format(card: Any) -> str:
    """Recognize the flat and wrapped JSON forms supported by Lumiverse."""
    if not isinstance(card, dict):
        raise ValueError("Character card must be a JSON object")
    spec = card.get("spec")
    if isinstance(spec, str) and spec in WRAPPED_SPECS:
        if "data" not in card:
            raise ValueError("Missing top-level 'data' key")
        if not isinstance(card["data"], dict):
            raise ValueError("Top-level 'data' must be an object")
        return spec
    if spec in (None, "chara_card_v1") and "data" not in card:
        return "flat"
    raise ValueError(f"Unrecognized character card spec {spec!r}; use flat JSON or a v2/v3 card")


def card_data(card: dict) -> dict:
    return card if card_format(card) == "flat" else card["data"]


def new_card(name: str) -> dict:
    """Build a new CCv3 card with the default character fields."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Character name must be a non-blank string")
    return {
        "spec": "chara_card_v3",
        "spec_version": "3.0",
        "data": {
            **dict.fromkeys(CORE_STRING_FIELDS, ""),
            "name": name.strip(),
            "tags": [],
            "alternate_greetings": [],
            "group_only_greetings": [],
            "extensions": {},
        },
    }


def add_greeting_titles(card: dict, titles: dict[int, str]) -> None:
    """Write Lumiverse's greeting metadata for a newly authored card."""
    data = card_data(card)
    alternates = data.get("alternate_greetings")
    extensions = data.get("extensions")
    if not isinstance(alternates, list) or not isinstance(extensions, dict):
        raise ValueError("Set valid alternate_greetings and extensions before adding greeting titles")
    if "greeting_tools" in extensions:
        raise ValueError("Provide either greeting_titles or extensions.greeting_tools, not both")

    tools: dict[str, Any] = {}
    for index, title in titles.items():
        if not 0 <= index <= len(alternates) or not isinstance(title, str) or not title.strip():
            raise ValueError(f"Greeting title {index!r} needs a non-blank string and an existing greeting index")
        content = data.get("first_mes") if index == 0 else alternates[index - 1]
        if not isinstance(content, str) or not content.strip():
            raise ValueError(f"Set non-blank content for greeting {index} before assigning its title")
        greeting_id = f"g_{uuid4().hex}"
        metadata = {"id": greeting_id, "title": title.strip()}
        if index == 0:
            tools["mainGreeting"] = metadata
        else:
            tools.setdefault("indexMap", {})[str(index - 1)] = greeting_id
            tools.setdefault("greetings", {})[greeting_id] = metadata
    if tools:
        extensions["greeting_tools"] = tools


def _field_parts(field: str) -> list[str]:
    parts = field.split(".")
    if any(not part.strip() for part in parts):
        raise ValueError(f"Invalid field path {field!r}; every segment must be non-empty")
    return parts


def _array_index(value: list, part: str, field: str) -> int:
    if part.isascii() and part.isdecimal() and len(part) <= len(str(len(value))):
        index = int(part)
        if index < len(value):
            return index
    raise ValueError(f"'{part}' must select an existing zero-based list index in '{field}'")


def get_field(card: dict, field: str) -> Any:
    """Get a field from the character card data section.

    Supports dot notation for nested values, e.g.
        ``extensions.talkativeness``
        ``extensions.depth_prompt.prompt``
    """
    current: Any = card_data(card)
    for part in _field_parts(field):
        if isinstance(current, dict):
            if part not in current:
                raise KeyError(f"Field '{field}' not found in character card")
            current = current[part]
        elif isinstance(current, list):
            current = current[_array_index(current, part, field)]
        else:
            raise ValueError(f"Cannot traverse into a scalar at '{part}' of '{field}'")
    return current


def set_field(card: dict, field: str, value: Any) -> None:
    """Set a field in the character card data section.

    Supports dot notation for nested values.  Missing intermediate dicts are
    created automatically.
    """
    current: Any = card_data(card)
    parts = _field_parts(field)
    for part in parts[:-1]:
        if isinstance(current, dict):
            current = current.setdefault(part, {})
        elif isinstance(current, list):
            current = current[_array_index(current, part, field)]
        else:
            raise ValueError(f"Cannot set '{field}': intermediate value is a scalar")
    if isinstance(current, dict):
        current[parts[-1]] = value
    elif isinstance(current, list):
        current[_array_index(current, parts[-1], field)] = value
    else:
        raise ValueError(f"Cannot set '{field}': parent value is a scalar")


def get_summary(card: dict, *, include_values: bool = True) -> dict[str, Any]:
    """Return a summary of all core character card fields with char counts."""
    data = card_data(card)
    summary: dict[str, Any] = {}
    for field in CORE_FIELDS:
        val = data.get(field)
        summary[field] = {"value": val} if include_values or field == "name" else {}
        if isinstance(val, str):
            summary[field]["chars"] = len(val)
        elif isinstance(val, list):
            summary[field]["items"] = len(val)
    extensions = data.get("extensions", {})
    summary["extensions"] = extensions if include_values else {"keys": sorted(extensions) if isinstance(extensions, dict) else []}
    return summary


def _validate_book(value: Any, field: str, errors: list[str]) -> None:
    if not isinstance(value, dict) or not isinstance(value.get("entries"), (list, dict)):
        errors.append(f"'{field}' must be an object with an entries array or object")
        return
    entries = value["entries"]
    for key, entry in (entries.items() if isinstance(entries, dict) else enumerate(entries)):
        if not isinstance(entry, dict) or not isinstance(entry.get("content"), str):
            errors.append(f"'{field}.entries.{key}' must be an object with string content")


def _validate_alternates(value: Any, errors: list[str]) -> None:
    if not isinstance(value, dict):
        errors.append("'extensions.alternate_fields' must be an object keyed by character field")
        return
    for field in ALTERNATE_FIELDS:
        if field not in value:
            continue
        variants = value[field]
        path = f"extensions.alternate_fields.{field}"
        if not isinstance(variants, list):
            errors.append(f"'{path}' must be an array")
            continue
        ids: set[str] = set()
        for index, variant in enumerate(variants):
            entry = f"{path}.{index}"
            if not isinstance(variant, dict) or not all(isinstance(variant.get(key), str) for key in ("id", "label", "content")):
                errors.append(f"'{entry}' needs string id, label, and content fields")
                continue
            variant_id = variant["id"].strip()
            if not variant_id or variant_id in ids:
                errors.append(f"'{entry}.id' must be non-blank and unique within {field}")
            ids.add(variant_id)


def _has_nonfinite_number(value: Any) -> bool:
    if isinstance(value, float):
        return not isfinite(value)
    if isinstance(value, dict):
        return any(_has_nonfinite_number(member) for member in value.values())
    if isinstance(value, list):
        return any(_has_nonfinite_number(member) for member in value)
    return False


def validate_card(card: Any) -> dict[str, Any]:
    """Check portable card fields without rewriting data from other clients."""
    errors: list[str] = []
    warnings: list[str] = []
    try:
        spec = card_format(card)
    except ValueError as exc:
        return {"ok": False, "format": None, "errors": [str(exc)], "warnings": warnings}
    data = card if spec == "flat" else card["data"]
    if _has_nonfinite_number(card):
        errors.append("Character card JSON numbers must be finite. Check for NaN or Infinity.")
    if spec != "flat" and card.get("spec_version") != WRAPPED_SPECS[spec]:
        warnings.append(f"'{spec}' normally declares spec_version {WRAPPED_SPECS[spec]!r}")
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        errors.append("'name' must be a non-blank string")
    for field in CORE_STRING_FIELDS[1:] + ["nickname"]:
        if field in data and not isinstance(data[field], str):
            errors.append(f"'{field}' must be a string")
    for field in CORE_LIST_FIELDS + ["group_only_greetings", "source"]:
        if field in data and (not isinstance(data[field], list) or not all(isinstance(value, str) for value in data[field])):
            errors.append(f"'{field}' must be an array of strings")
    for field in ("description", "first_mes"):
        if not data.get(field):
            warnings.append(f"'{field}' is empty or missing")
    if data.get("character_book") is not None:
        _validate_book(data["character_book"], "character_book", errors)
    extensions = data.get("extensions", {})
    if not isinstance(extensions, dict):
        errors.append("'extensions' must be an object")
    else:
        if extensions.get("character_book") is not None and data.get("character_book") is None:
            _validate_book(extensions["character_book"], "extensions.character_book", errors)
        if "alternate_character_name" in extensions and not isinstance(extensions["alternate_character_name"], str):
            errors.append("'extensions.alternate_character_name' must be a string")
        if "alternate_fields" in extensions:
            _validate_alternates(extensions["alternate_fields"], errors)

    return {"ok": not errors, "format": spec, "errors": errors, "warnings": warnings}


def load_card(path: str) -> Any:
    """Load a character card JSON file."""
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def save_card(card: dict, path: str) -> None:
    """Save a character card JSON file with Unicode preservation."""
    save(card, path)


def token_estimate(text: Any) -> int:
    """Rough token estimate for a value (chars // 4)."""
    if isinstance(text, str):
        return len(text) // 4
    if isinstance(text, list):
        return sum(token_estimate(item) for item in text)
    return 0


def field_stats(card: dict, field: str) -> dict[str, Any]:
    """Return char count and rough token estimate for a single field."""
    value = get_field(card, field)
    chars = len(value) if isinstance(value, str) else None
    approx_tokens = token_estimate(value)
    return {
        "field": field,
        "chars": chars,
        "approx_tokens": approx_tokens,
        "type": type(value).__name__,
    }
