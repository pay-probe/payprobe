"""Rule matching shared by the broker responders (NATS ADR-0006, Kafka ADR-0015).

The operator vocabulary is the one the HTTP and TCP responders use: ``eq``,
``prefix``, ``contains``, ``in``, ``regex``, ``gte``, ``lte``. A bare value means
``eq``. Paths are dotted (``a.b.0.c``) into decoded bodies of dicts and lists.
"""

from __future__ import annotations

import re
from typing import Any


def match_condition(value: Any, cond: Any) -> bool:
    """Does a message value satisfy a rule condition?"""
    sval = "" if value is None else str(value)
    if isinstance(cond, dict):
        if "eq" in cond and sval != str(cond["eq"]):
            return False
        if "prefix" in cond and not sval.startswith(str(cond["prefix"])):
            return False
        if "contains" in cond and str(cond["contains"]) not in sval:
            return False
        if "in" in cond and sval not in [str(x) for x in cond["in"]]:
            return False
        if "regex" in cond and not re.search(str(cond["regex"]), sval):
            return False
        if "gte" in cond and not _num_ge(value, cond["gte"]):
            return False
        return not ("lte" in cond and not _num_le(value, cond["lte"]))
    return sval == str(cond)


def _num_ge(value: Any, bound: Any) -> bool:
    try:
        return float(value) >= float(bound)
    except (TypeError, ValueError):
        return str(value) >= str(bound)


def _num_le(value: Any, bound: Any) -> bool:
    try:
        return float(value) <= float(bound)
    except (TypeError, ValueError):
        return str(value) <= str(bound)


def dig(body: Any, path: str) -> Any:
    """Resolve a dotted ``a.b.c`` path into a decoded body (dicts/lists)."""
    cur = body
    for part in str(path).split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            cur = cur[idx] if 0 <= idx < len(cur) else None
        else:
            return None
    return cur
