"""Small parsing helpers shared by adapters."""
from __future__ import annotations

import json
import re
from typing import Any, Optional


def extract_balanced_json(text: str, marker: str, *, replace_undefined: bool = False) -> Any:
    """Extract a JSON object/array following a JS assignment marker.

    Naively handles brace depth; strings/escapes are skipped so braces inside
    strings do not confuse the scanner.
    """
    i = text.find(marker)
    if i < 0:
        return None
    raw = text[i + len(marker):].lstrip()
    if not raw or raw[0] not in "{[":
        return None
    depth = 0
    in_str = False
    escape = False
    end = -1
    for idx, ch in enumerate(raw):
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 0:
                end = idx + 1
                break
    if end < 0:
        return None
    blob = raw[:end]
    if replace_undefined:
        blob = re.sub(r"(?<=[:,\[])\s*undefined\b", "null", blob)
    try:
        return json.loads(blob)
    except Exception:
        try:
            return json.loads(blob, strict=False)
        except Exception:
            return None


def clean_text(value: Any, limit: int = 300) -> str:
    if value is None:
        return ""
    txt = re.sub(r"<[^>]+>", "", str(value))
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:limit]


def walk_dicts(obj: Any, depth: int = 0):
    """Yield all nested dicts."""
    if depth > 18:
        return
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            if isinstance(v, (dict, list)):
                yield from walk_dicts(v, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            if isinstance(v, (dict, list)):
                yield from walk_dicts(v, depth + 1)