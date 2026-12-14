"""Helpers for editing Lumiverse regex scripts.

Regex scripts can live in either of the JSON shapes used by Lumiverse:

* Preset: ``document["extensions"]["regex_scripts"]``
* Standalone export: ``{"type": "lumiverse_regex_scripts", "scripts": [...]}``

The helpers in this module deliberately do not compile ``find_regex`` with
Python's regex engine.  Lumiverse patterns use JavaScript syntax (including
named captures such as ``(?<name>...)``), which Python does not accept.
"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any, Literal, Optional, get_args


RegexContainer = Literal["auto", "preset", "standalone"]
RegexPlacement = Literal["user_input", "ai_output", "world_info", "reasoning", "memory"]
RegexTarget = Literal["prompt", "response", "display"]
RegexScope = Literal["global", "character", "chat"]
RegexMacroMode = Literal["none", "find", "raw", "escaped", "after"]
RegexMatchAction = Literal["move_top", "move_bottom", "repeat_back"]
RegexRepeatPosition = Literal["start", "end", "start_nl", "end_nl"]
STANDALONE_TYPE = "lumiverse_regex_scripts"
REQUIRED_FIELDS = ("name", "script_id", "find_regex", "replace_string")
MAX_REGEX_PATTERN_LENGTH = 50_000
ACTION_TEMPLATE_FIELDS = ("title", "subtitle", "content", "cost", "limit")
ACTION_EFFECT_TEMPLATES = {"set_state": "value", "draft": "content"}
_STRING_FIELDS = (
    "name",
    "script_id",
    "find_regex",
    "replace_string",
    "flags",
    "scope",
    "substitute_macros",
    "description",
    "folder",
)
_BOOL_FIELDS = ("run_on_edit", "disabled")
_INT_OR_NONE_FIELDS = ("min_depth", "max_depth")
_JS_FLAGS = frozenset("dgimsuvy")
_ACTION_ID = re.compile(r"[A-Za-z][A-Za-z0-9_:.-]{0,63}")
_STATE_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_:.-]{0,127}")
_MAX_ACTIONS = 50
_MAX_ACTION_FIELD_LENGTH = 10_000


def js_length(value: str) -> int:
    """Count UTF-16 code units, as Lumiverse does for input limits."""
    return len(value.encode("utf-16-le", errors="surrogatepass")) // 2


def _check_action_text(
    item: dict[str, Any], key: str, path: str, errors: list[str], *, required: bool = False
) -> None:
    value = item.get(key, "")
    if not isinstance(value, str):
        errors.append(f"'{path}.{key}' must be a string")
    elif required and not value.strip():
        errors.append(f"'{path}.{key}' must not be blank")
    elif js_length(value) > _MAX_ACTION_FIELD_LENGTH:
        errors.append(f"'{path}.{key}' must be at most {_MAX_ACTION_FIELD_LENGTH:,} characters")


def _check_action_effects(action: dict[str, Any], path: str, errors: list[str]) -> None:
    effects = action.get("effects", [])
    if not isinstance(effects, list) or len(effects) > 16:
        errors.append(f"'{path}.effects' must be an array of at most 16 effects")
        return
    if action.get("type") == "effects" and not effects:
        errors.append(f"'{path}.effects' must contain at least one effect for an effects-only action")
    seen: set[str] = set()
    for index, effect in enumerate(effects):
        field = f"{path}.effects[{index}]"
        kind = effect.get("type") if isinstance(effect, dict) else None
        if kind not in ("set_state", "draft", "fork"):
            errors.append(f"'{field}.type' must be set_state, draft, or fork")
            continue
        if kind == "set_state":
            key = effect.get("key")
            if not isinstance(key, str) or not _STATE_KEY.fullmatch(key.strip()):
                errors.append(f"'{field}.key' must be a fixed state key without capture references")
            if "value" not in effect:
                errors.append(f"'{field}.value' must be a string")
            else:
                _check_action_text(effect, "value", field, errors)
            continue
        if action.get("type") != "effects":
            errors.append(f"'{field}' requires an effects-only action")
        if kind in seen:
            errors.append(f"'{path}' may contain only one {kind} effect")
        seen.add(kind)
        if kind == "draft":
            _check_action_text(effect, "content", field, errors, required=True)
            if effect.get("mode") not in ("replace", "append"):
                errors.append(f"'{field}.mode' must be replace or append")


def validate_regex_actions(actions: Any) -> list[str]:
    """Check associative display actions and effects before Lumiverse import."""
    if not isinstance(actions, list) or len(actions) > _MAX_ACTIONS:
        return [f"'actions' must be an array of at most {_MAX_ACTIONS} actions"]
    errors: list[str] = []
    ids: set[str] = set()
    for index, action in enumerate(actions):
        path = f"actions[{index}]"
        if not isinstance(action, dict):
            errors.append(f"'{path}' must be an object")
            continue
        action_id = action.get("id")
        if not isinstance(action_id, str) or not _ACTION_ID.fullmatch(action_id.strip()):
            errors.append(f"'{path}.id' must start with a letter and use only letters, digits, _, :, . or - (max 64)")
        elif action_id.strip() in ids:
            errors.append(f"duplicate action id '{action_id.strip()}'")
        else:
            ids.add(action_id.strip())

        kind = action.get("type")
        if kind not in ("send", "append", "effects"):
            errors.append(f"'{path}.type' must be send, append, or effects")
        multi_select = action.get("multi_select", False)
        if not isinstance(multi_select, bool) or (multi_select and kind == "effects"):
            errors.append(f"'{path}.multi_select' must be a boolean and false for effects-only actions")
        for field in ACTION_TEMPLATE_FIELDS:
            _check_action_text(action, field, path, errors, required=field == "content" and kind in ("send", "append"))
        _check_action_effects(action, path, errors)
    return errors


def _normalize_regex_actions(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fill import-required fields on authored actions, preserving extensions."""
    actions = deepcopy(actions)
    for action in actions:
        for key, default in (("title", ""), ("subtitle", ""), ("content", ""),
                             ("cost", "1"), ("limit", "3"), ("multi_select", False)):
            action.setdefault(key, default)
        action["id"] = action["id"].strip()
        for effect in action.get("effects", []):
            if effect["type"] == "set_state":
                effect["key"] = effect["key"].strip()
    return actions


def validate_match_actions(metadata: dict[str, Any]) -> list[str]:
    actions = metadata.get("match_actions", [])
    supported = get_args(RegexMatchAction)
    errors: list[str] = []
    if not isinstance(actions, list) or any(action not in supported for action in actions):
        errors.append("'metadata.match_actions' must be an array of move_top, move_bottom, or repeat_back")
    elif "move_top" in actions and "move_bottom" in actions:
        errors.append("'metadata.match_actions' cannot contain both move_top and move_bottom")
    if "repeat_position" in metadata and metadata["repeat_position"] not in get_args(RegexRepeatPosition):
        errors.append("'metadata.repeat_position' must be start, end, start_nl, or end_nl")
    if "repeat_raw_match" in metadata and not isinstance(metadata["repeat_raw_match"], bool):
        errors.append("'metadata.repeat_raw_match' must be a boolean")
    return errors


def new_regex_export(*, exported_at: int = 0) -> dict[str, Any]:
    """Return an empty standalone Lumiverse regex export document."""
    return {
        "version": 1,
        "type": STANDALONE_TYPE,
        "scripts": [],
        "exported_at": exported_at,
    }


def _looks_like_preset(document: dict[str, Any]) -> bool:
    return any(
        key in document
        for key in ("blocks", "preset", "extensions", "presetVersion", "schemaVersion")
    )


def regex_scripts(
    document: dict[str, Any],
    *,
    container: RegexContainer = "auto",
    create: bool = False,
) -> tuple[list[dict[str, Any]], Literal["preset", "standalone"]]:
    """Return a document's script list and detected container kind.

    With ``create=True``, a missing ``extensions.regex_scripts`` list is
    created for a recognizable preset.  Standalone documents must already
    have their ``scripts`` list; use :func:`new_regex_export` for a new one.
    """
    if not isinstance(document, dict):
        raise ValueError("regex document must be a JSON object")

    standalone = document.get("type") == STANDALONE_TYPE or "scripts" in document
    preset = _looks_like_preset(document)

    if container == "standalone":
        if not standalone:
            raise ValueError("document is not a standalone Lumiverse regex export")
        kind: Literal["preset", "standalone"] = "standalone"
    elif container == "preset":
        if standalone and not preset:
            raise ValueError("document is a standalone regex export, not a preset")
        kind = "preset"
    elif standalone:
        kind = "standalone"
    elif preset:
        kind = "preset"
    else:
        raise ValueError(
            "could not detect JSON shape; expected a preset or standalone Lumiverse regex export"
        )

    if kind == "standalone":
        if create:
            existing_type = document.get("type")
            if existing_type is not None and existing_type != STANDALONE_TYPE:
                raise ValueError(
                    f"standalone 'type' must be '{STANDALONE_TYPE}', got {existing_type!r}"
                )
            document.setdefault("type", STANDALONE_TYPE)
            document.setdefault("version", 1)
        scripts = document.get("scripts")
        if not isinstance(scripts, list):
            raise ValueError("standalone regex export 'scripts' must be an array")
    else:
        extensions = document.get("extensions")
        if extensions is None and create:
            extensions = {}
            document["extensions"] = extensions
        if not isinstance(extensions, dict):
            if extensions is None:
                return [], kind
            raise ValueError("preset 'extensions' must be an object")

        scripts = extensions.get("regex_scripts")
        if scripts is None and create:
            scripts = []
            extensions["regex_scripts"] = scripts
        if scripts is None:
            return [], kind
        if not isinstance(scripts, list):
            raise ValueError("preset 'extensions.regex_scripts' must be an array")

    for index, script in enumerate(scripts):
        if not isinstance(script, dict):
            raise ValueError(f"regex script at index {index} must be an object")
    return scripts, kind


def new_regex_script(
    *,
    name: str,
    script_id: str,
    find_regex: str,
    replace_string: str,
    flags: str = "gi",
    placement: Optional[list[str]] = None,
    target: Optional[list[str] | str] = None,
    scope: str = "global",
    disabled: bool = False,
    description: str = "",
    sort_order: int = 100,
    options: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Build a reference-complete regex script like the ThreadBare entries."""
    script: dict[str, Any] = {
        "name": name,
        "script_id": script_id,
        "find_regex": find_regex,
        "replace_string": replace_string,
        "flags": flags,
        "placement": list(placement if placement is not None else ["ai_output"]),
        "scope": scope,
        "scope_id": None,
        "target": [target] if isinstance(target, str) else list(target if target is not None else ["display"]),
        "min_depth": None,
        "max_depth": None,
        "trim_strings": [],
        "run_on_edit": True,
        "substitute_macros": "none",
        "disabled": disabled,
        "sort_order": sort_order,
        "description": description,
        "folder": "",
        "actions": [],
        "metadata": {},
    }
    if options:
        reserved = set(REQUIRED_FIELDS) | {"flags", "placement", "target", "scope", "disabled", "description", "sort_order"}
        overlap = reserved.intersection(options)
        if overlap:
            fields = ", ".join(sorted(overlap))
            raise ValueError(f"options cannot override explicit fields: {fields}")
        script.update(deepcopy(options))

    result = validate_regex_script(script)
    if result["errors"]:
        raise ValueError("; ".join(result["errors"]))
    script["actions"] = _normalize_regex_actions(script["actions"])
    if script.get("trim_strings") is False:
        script["trim_strings"] = []
    return script


def validate_regex_script(script: dict[str, Any]) -> dict[str, list[str]]:
    """Structurally validate one JavaScript regex script."""
    errors: list[str] = []
    warnings: list[str] = []

    for field in REQUIRED_FIELDS:
        if field not in script:
            errors.append(f"missing required field '{field}'")

    for field in _STRING_FIELDS:
        if field in script and not isinstance(script[field], str):
            errors.append(f"'{field}' must be a string")
    for field in ("name", "script_id"):
        if isinstance(script.get(field), str) and not script[field].strip():
            errors.append(f"'{field}' must not be blank")
    pattern = script.get("find_regex")
    if isinstance(pattern, str) and not 0 < js_length(pattern) <= MAX_REGEX_PATTERN_LENGTH:
        errors.append(f"'find_regex' must contain between 1 and {MAX_REGEX_PATTERN_LENGTH:,} characters")

    flags = script.get("flags")
    if isinstance(flags, str):
        invalid = sorted(set(flags) - _JS_FLAGS)
        duplicates = sorted({flag for flag in flags if flags.count(flag) > 1})
        if invalid:
            errors.append(f"'flags' contains unsupported JavaScript flags: {''.join(invalid)}")
        if duplicates:
            errors.append(f"'flags' contains duplicate flags: {''.join(duplicates)}")
        if "u" in flags and "v" in flags:
            errors.append("'flags' cannot contain both u and v")

    for field, choices in (("placement", get_args(RegexPlacement)), ("target", get_args(RegexTarget))):
        if field in script:
            values = script[field]
            if field == "target" and isinstance(values, str):
                values = [values]  # Lumiverse also accepts legacy single-target exports.
            if not isinstance(values, list) or (field == "target" and not values) or any(value not in choices for value in values):
                errors.append(f"'{field}' must contain supported values: {', '.join(choices)}")
        else:
            warnings.append(f"missing optional field '{field}'")
    for field, choices in (("scope", get_args(RegexScope)), ("substitute_macros", get_args(RegexMacroMode))):
        if field in script and script[field] not in choices:
            errors.append(f"'{field}' must be one of: {', '.join(choices)}")
    scope_id = script.get("scope_id")
    if scope_id is not None and not isinstance(scope_id, str):
        errors.append("'scope_id' must be a string or null")
    elif script.get("scope") in ("chat", "character") and not (scope_id and scope_id.strip()):
        errors.append("'scope_id' is required for chat and character scopes")
    trim_strings = script.get("trim_strings", [])
    if trim_strings is False:
        warnings.append("legacy 'trim_strings: false' should be [] for Lumiverse import")
    elif not isinstance(trim_strings, list) or not all(isinstance(value, str) for value in trim_strings):
        errors.append("'trim_strings' must be an array of strings")
    for field in _BOOL_FIELDS:
        if field in script and not isinstance(script[field], bool):
            errors.append(f"'{field}' must be a boolean")
    for field in _INT_OR_NONE_FIELDS:
        value = script.get(field)
        if value is not None and (type(value) is not int or value < 0):
            errors.append(f"'{field}' must be a non-negative integer or null")
    if all(type(script.get(field)) is int for field in _INT_OR_NONE_FIELDS) and script["min_depth"] > script["max_depth"]:
        errors.append("'min_depth' cannot exceed 'max_depth'")
    if "sort_order" in script and (not isinstance(script["sort_order"], int) or isinstance(script["sort_order"], bool)):
        errors.append("'sort_order' must be an integer")
    if "metadata" in script:
        if isinstance(script["metadata"], dict):
            errors.extend(validate_match_actions(script["metadata"]))
        else:
            errors.append("'metadata' must be an object")
    if "actions" in script:
        errors.extend(validate_regex_actions(script["actions"]))
    return {"errors": errors, "warnings": warnings}


def validate_regex_document(
    document: dict[str, Any], *, container: RegexContainer = "auto"
) -> dict[str, Any]:
    """Validate a preset's embedded scripts or a standalone export."""
    errors: list[str] = []
    warnings: list[str] = []
    try:
        scripts, kind = regex_scripts(document, container=container)
    except ValueError as exc:
        return {"ok": False, "container": None, "script_count": 0, "errors": [str(exc)], "warnings": []}

    if kind == "standalone":
        if document.get("type") != STANDALONE_TYPE:
            errors.append(f"standalone 'type' must be '{STANDALONE_TYPE}'")
        if not isinstance(document.get("version"), int):
            errors.append("standalone 'version' must be an integer")

    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    for index, script in enumerate(scripts):
        result = validate_regex_script(script)
        label = script.get("script_id") or script.get("name") or str(index)
        errors.extend(f"script[{index}] ({label}): {message}" for message in result["errors"])
        warnings.extend(f"script[{index}] ({label}): {message}" for message in result["warnings"])

        script_id = script.get("script_id")
        if isinstance(script_id, str):
            if script_id in seen_ids:
                errors.append(f"duplicate script_id '{script_id}'")
            seen_ids.add(script_id)
        name = script.get("name")
        if isinstance(name, str):
            if name in seen_names:
                warnings.append(f"duplicate script name '{name}'")
            seen_names.add(name)

    return {
        "ok": not errors,
        "container": kind,
        "script_count": len(scripts),
        "errors": errors,
        "warnings": warnings,
    }


def find_regex_script(
    document: dict[str, Any], identifier: str
) -> tuple[dict[str, Any], int, Literal["preset", "standalone"]]:
    """Find by exact script_id, falling back to an exact unique name."""
    scripts, kind = regex_scripts(document)
    id_matches = [(index, script) for index, script in enumerate(scripts) if script.get("script_id") == identifier]
    if len(id_matches) == 1:
        index, script = id_matches[0]
        return script, index, kind
    if len(id_matches) > 1:
        raise ValueError(f"multiple regex scripts have script_id '{identifier}'")

    name_matches = [(index, script) for index, script in enumerate(scripts) if script.get("name") == identifier]
    if len(name_matches) == 1:
        index, script = name_matches[0]
        return script, index, kind
    if len(name_matches) > 1:
        raise ValueError(f"multiple regex scripts have name '{identifier}'; use script_id")
    raise KeyError(f"regex script '{identifier}' not found")


def insert_regex_script(
    document: dict[str, Any],
    script: dict[str, Any],
    *,
    container: RegexContainer = "auto",
    index: Optional[int] = None,
) -> tuple[int, Literal["preset", "standalone"]]:
    """Insert a validated script, rejecting duplicate IDs."""
    result = validate_regex_script(script)
    if result["errors"]:
        raise ValueError("; ".join(result["errors"]))
    scripts, kind = regex_scripts(document, container=container, create=True)
    script_id = script["script_id"]
    if any(existing.get("script_id") == script_id for existing in scripts):
        raise ValueError(f"regex script_id '{script_id}' already exists")

    if index is None:
        index = len(scripts)
    if index < 0 or index > len(scripts):
        raise ValueError(f"index must be between 0 and {len(scripts)}")
    copy = deepcopy(script)
    if copy.get("trim_strings") is False:
        copy["trim_strings"] = []
    scripts.insert(index, copy)
    return index, kind


def update_regex_script(
    document: dict[str, Any],
    identifier: str,
    updates: dict[str, Any],
    *,
    remove_fields: Optional[list[str]] = None,
) -> tuple[dict[str, Any], int, Literal["preset", "standalone"]]:
    """Patch a script atomically and return the updated script."""
    if not isinstance(updates, dict):
        raise ValueError("updates must be an object")
    current, index, kind = find_regex_script(document, identifier)
    candidate = deepcopy(current)
    candidate.update(deepcopy(updates))
    if isinstance(updates.get("target"), str):
        candidate["target"] = [updates["target"]]
    for field in remove_fields or []:
        if field in REQUIRED_FIELDS:
            raise ValueError(f"cannot remove required field '{field}'")
        candidate.pop(field, None)

    result = validate_regex_script(candidate)
    if result["errors"]:
        raise ValueError("; ".join(result["errors"]))
    if "actions" in updates and "actions" in candidate:
        candidate["actions"] = _normalize_regex_actions(candidate["actions"])
    if candidate.get("trim_strings") is False:
        candidate["trim_strings"] = []

    scripts, _ = regex_scripts(document, container=kind)
    new_id = candidate["script_id"]
    if any(i != index and script.get("script_id") == new_id for i, script in enumerate(scripts)):
        raise ValueError(f"regex script_id '{new_id}' already exists")
    scripts[index] = candidate
    return candidate, index, kind


def delete_regex_script(
    document: dict[str, Any], identifier: str
) -> tuple[dict[str, Any], int, Literal["preset", "standalone"]]:
    """Delete a script by ID or unique exact name."""
    _, index, kind = find_regex_script(document, identifier)
    scripts, _ = regex_scripts(document, container=kind)
    return scripts.pop(index), index, kind


def script_summary(script: dict[str, Any], index: int) -> dict[str, Any]:
    """Return a compact script summary suitable for MCP listings."""
    return {
        "index": index,
        "name": script.get("name"),
        "script_id": script.get("script_id"),
        "disabled": script.get("disabled", False),
        "flags": script.get("flags", ""),
        "placement": script.get("placement", []),
        "target": script.get("target", []),
        "sort_order": script.get("sort_order"),
        "find_regex_chars": len(script.get("find_regex", "")) if isinstance(script.get("find_regex", ""), str) else None,
        "replace_string_chars": len(script.get("replace_string", "")) if isinstance(script.get("replace_string", ""), str) else None,
        "actions": len(script.get("actions", [])) if isinstance(script.get("actions", []), list) else None,
    }
