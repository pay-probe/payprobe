"""Bounded, redacted capture for the transparent proxy (ADR-0002, stage 2).

A :class:`~.proxy.TcpProxy` in tap mode sees a real client↔host conversation in
the clear — including PANs, tracks and PIN blocks. :class:`CaptureBuffer` records
each relayed frame as a decoded row, with two safety controls:

* **Redaction (on by default).** Sensitive ISO 8583 data elements are masked
  before they are ever stored — PAN keeps only its BIN + last 4, tracks / expiry
  / PIN block are fully masked. So the capture (and anything built from it) never
  holds cleartext cardholder data.
* **Bounded.** A ring buffer capped at ``max_frames`` — capture never grows
  unbounded on a busy link; the oldest rows are dropped first.

Raw wire bytes are kept only when ``store_raw`` is explicitly enabled (hex), and
even then the decoded view is still redacted.

The buffer also knows how to turn a captured session into a scenario draft
(:func:`build_scenario_draft`) so observed traffic becomes a replayable
regression test — the highest-value use of the tap.
"""

from __future__ import annotations

import time
from collections import deque
from typing import Any

from payprobe_common.iso8583.tlv import build_tlv, parse_tlv

#: ISO 8583 DEs masked entirely: expiry (14), extended PAN (34), tracks
#: (35, 36, 45), PIN block (52), security control (53). ADR-0018 added 34, 36.
_FULL_MASK_DE = {"14", "34", "35", "36", "45", "52", "53"}
#: DE2 (PAN) gets BIN+last4 masking rather than a full wipe.
_PAN_DE = "2"
#: DE 55 (EMV ICC data) keeps its terminal/cryptogram tags but loses the
#: cardholder tags (ADR-0018): PAN, track 1/2 equivalents, expiry, name.
_EMV_DE = "55"
_EMV_CARD_TAGS = frozenset({"5A", "56", "57", "5F20", "5F24", "9F1F", "9F20", "9F6B"})


def mask_pan(pan: str) -> str:
    """Mask a PAN to ``BIN(6) + middle '*' + last4``. Short values are fully
    masked (nothing safe to reveal). Idempotent: a masked PAN stays as it is."""
    s = str(pan or "")
    if len(s) <= 10:
        return "*" * len(s)
    return s[:6] + ("*" * (len(s) - 10)) + s[-4:]


def redact_emv(value: Any) -> Any:
    """DE 55 without the cardholder tags (``_EMV_CARD_TAGS``), still a valid
    BER-TLV hex string. A value that is not hex, or that does not parse back to
    exactly the bytes it came from, is masked whole: a partial parse must never
    let card data through. Idempotent."""
    text = "".join(str(value or "").split()).upper()
    if not text:
        return value
    try:
        nodes = parse_tlv(text)
        if build_tlv(nodes) != text:
            return "*" * len(str(value))
    except (ValueError, IndexError, KeyError):
        return "*" * len(str(value))

    def keep(items: list[dict]) -> list[dict]:
        out = []
        for node in items:
            if node["tag"] in _EMV_CARD_TAGS:
                continue
            if "children" in node:
                node = {**node, "children": keep(node["children"])}
            out.append(node)
        return out

    return build_tlv(keep(nodes))


def redact_values(values: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of an ISO 8583 DE map with sensitive elements masked.
    Idempotent, so a builder may apply it again to rows already redacted."""
    out: dict[str, Any] = {}
    for de, val in (values or {}).items():
        key = str(de)
        if key == _PAN_DE:
            out[key] = mask_pan(str(val))
        elif key in _FULL_MASK_DE:
            out[key] = "*" * len(str(val))
        elif key == _EMV_DE:
            out[key] = redact_emv(val)
        else:
            out[key] = val
    return out


# -- rule-based logging -------------------------------------------------------
#
# A capture rule selects frames by MTI / DE values / direction and attaches a
# log action (tag / level / note). Rules drive two things: tagging matched
# operations for later filtering, and — in ``mode: "matched"`` — deciding which
# frames are logged at all. Matching runs on the *original* decoded values
# (before redaction) so e.g. a BIN prefix still matches; the stored row stays
# redacted. The condition vocabulary mirrors the responder's rule matcher
# (eq/prefix/contains/in/gte/lte) plus ``ne``.


def _cond_ok(value: str, cond: Any) -> bool:
    if isinstance(cond, dict):
        if "eq" in cond and value != str(cond["eq"]):
            return False
        if "ne" in cond and value == str(cond["ne"]):
            return False
        if "prefix" in cond and not value.startswith(str(cond["prefix"])):
            return False
        if "contains" in cond and str(cond["contains"]) not in value:
            return False
        if "in" in cond and value not in [str(x) for x in cond["in"]]:
            return False
        if "gte" in cond and not (value >= str(cond["gte"])):
            return False
        return not ("lte" in cond and not value <= str(cond["lte"]))
    return value == str(cond)


def _rule_matches(when: dict, parsed: dict) -> bool:
    """Does a decoded frame satisfy a rule's ``when``? An empty ``when`` matches
    everything. ``direction`` (``c2u``/``u2c``) is optional — omit it to match
    both legs."""
    if not when:
        return True
    if "direction" in when and parsed.get("direction") != when["direction"]:
        return False
    if "mti" in when and parsed.get("mti") != when["mti"]:
        return False
    de = parsed.get("de") or {}
    for k, cond in (when.get("de") or {}).items():
        # An absent DE never satisfies a value condition — so a response-only
        # field (e.g. DE39) won't spuriously match requests or undecoded frames.
        if str(k) not in de:
            return False
        if not _cond_ok(str(de[str(k)]), cond):
            return False
    return True


def match_log_rules(parsed: dict, rules: list[dict]) -> dict | None:
    """The ``log`` action of the first rule whose ``when`` matches, else None.
    Undecoded frames (no mti/de) only match a rule with an empty/absent ``when``."""
    for rule in rules or []:
        if _rule_matches(rule.get("when") or {}, parsed):
            return rule.get("log") or {}
    return None


class CaptureBuffer:
    """Bounded, redacted ring buffer of relayed frames."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        max_frames: int = 5000,
        store_raw: bool = False,
        redact: bool = True,
        rules: list[dict] | None = None,
        mode: str = "all",
    ) -> None:
        self.enabled = enabled
        self.max_frames = max(1, int(max_frames))
        self.store_raw = store_raw
        self.redact = redact
        #: rule-based logging — tag/level/note matched frames; ``mode: "matched"``
        #: logs *only* matched frames (selective capture), ``"all"`` logs every
        #: frame and tags the ones that match.
        self.rules = rules or []
        self.mode = (mode or "all").lower()
        self._rows: deque[dict] = deque(maxlen=self.max_frames)
        self._seq = 0
        self.dropped = 0  # frames evicted by the cap (observability)
        self.skipped = 0  # frames not logged because no rule matched (mode=matched)

    def __len__(self) -> int:
        return len(self._rows)

    def add(
        self,
        direction: str,
        parsed: dict,
        raw: bytes | None = None,
        *,
        conn: int | None = None,
    ) -> None:
        """Record one relayed frame. ``parsed`` is the proxy's decoded view
        (``{mti, de, ...}`` or ``{undecoded: True}``); ``raw`` is the on-wire
        application body, stored (hex) only when ``store_raw``. ``conn`` is the
        proxy's serial for the client connection the frame travelled on; replay
        pairs requests and responses within one connection (ADR-0018)."""
        if not self.enabled:
            return
        # Evaluate logging rules on the ORIGINAL (unredacted) decoded view.
        log = match_log_rules(parsed, self.rules) if self.rules else None
        if self.mode == "matched" and log is None:
            self.skipped += 1
            return  # selective capture: only matched frames are logged
        if len(self._rows) == self.max_frames:
            self.dropped += 1
        self._seq += 1
        row: dict[str, Any] = {
            "seq": self._seq,
            "ts": round(time.time(), 3),
            "direction": direction,
        }
        if conn is not None:
            row["conn"] = conn
        if parsed.get("undecoded"):
            row["undecoded"] = True
        else:
            row["mti"] = parsed.get("mti")
            values = parsed.get("de") or {}
            row["values"] = redact_values(values) if self.redact else dict(values)
        if log:
            if log.get("tag"):
                row["tag"] = log["tag"]
            if log.get("level"):
                row["level"] = log["level"]
            if log.get("note"):
                row["note"] = log["note"]
        if self.store_raw and raw is not None:
            row["raw"] = raw.hex()
        self._rows.append(row)

    def rows(self) -> list[dict]:
        return list(self._rows)

    def clear(self) -> None:
        self._rows.clear()
        self._seq = 0
        self.dropped = 0
        self.skipped = 0


def build_scenario_draft(
    rows: list[dict],
    name: str,
    *,
    target: str = "tcp_iso8583",
    card_pool: str | None = None,
    tokenize: bool = True,
    baseline: bool = True,
    ignore_fields: list[str] | None = None,
) -> dict:
    """Turn captured rows into a ScenarioDraft-shaped dict (ADR-0018).

    Each request is paired with its own response (same connection, DE 11 / DE 41,
    response class; :func:`.replay.pair_exchanges`) and becomes a
    ``send_message`` step. By default the request is tokenized so it runs again
    (card fields from ``card_pool``, fresh STAN / RRN / times, PIN block and MAC
    dropped) and the recorded response becomes the step's baseline assertions.
    Rows are redacted again whatever the capture's ``redact`` setting.

    The draft carries ``_report``: ``{steps, unanswered, unmatched_responses,
    undecoded, tokenized, dropped, warnings}``. Callers pop it before storing.
    """
    from .replay import DraftReport, build_step, normalize_ignore, pair_exchanges

    pairs, stats = pair_exchanges(rows)
    ignore = normalize_ignore(ignore_fields)
    report = DraftReport()
    steps: list[dict] = []
    for req, resp in pairs:
        step, facts = build_step(
            f"step_{len(steps) + 1:03d}",
            target,
            req,
            resp,
            tokenize=tokenize,
            baseline=baseline,
            ignore=ignore,
        )
        report.add(facts)
        steps.append(step)
    summary = {"steps": len(steps), **stats, **report.as_dict(card_pool)}
    return {
        "name": name,
        "description": draft_description("captured proxy traffic", summary, card_pool),
        "tags": ["captured", "proxy", "replay"],
        "card_pool": card_pool or "",
        "steps": steps,
        "_report": summary,
    }


def draft_description(source: str, summary: dict, card_pool: str | None) -> str:
    """The scenario description: where it came from and what the build did, so
    a reader of the scenario knows it is a replay (ADR-0018 Decision 7)."""
    parts = [f"Built from {source} (ADR-0018). Card data is masked in what was stored."]
    if summary.get("tokenized"):
        parts.append("Generated per run: DE " + ", ".join(summary["tokenized"]) + ".")
    if summary.get("dropped"):
        parts.append("Dropped: DE " + ", ".join(summary["dropped"]) + ".")
    if card_pool:
        parts.append(f"Card pool: {card_pool}.")
    if summary.get("unanswered"):
        parts.append(
            f"{summary['unanswered']} captured request(s) had no response and were skipped."
        )
    parts.extend(summary.get("warnings") or [])
    return " ".join(parts)
