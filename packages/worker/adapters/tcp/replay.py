"""Captured ISO 8583 traffic as a runnable regression baseline (ADR-0018).

The one home for turning recorded request/response pairs into scenario steps.
The proxy capture (:func:`.capture.build_scenario_draft`) and the Playground
(``orchestrator.api.playground.build_playground_scenario``) both build their
ISO 8583 steps through :func:`build_step`, so the two never drift.

Three jobs:

* :func:`pair_exchanges` pairs each response with its request on the same
  client connection, by DE 11 (and DE 41) and response class, not by "the next
  frame". Requests left without an answer are counted, never turned into steps.
* :func:`tokenize_request` makes the captured request runnable again: card data
  comes from the scenario's card pool, the STAN / RRN / times are fresh per run,
  material that cannot be replayed (PIN block, tracks 1 and 3, MAC) is dropped.
* :func:`baseline_assertions` turns the recorded response into expectations
  the existing assertion engine checks: MTI, the field list, an echo check for
  every field the host echoed, and the recorded value of every other field
  outside the ignore set.

Input rows are always redacted again here (``redact_values`` is idempotent),
whatever the proxy's ``capture.redact`` setting: a builder never reads card data
in the clear, and never reads the raw hex.
"""

from __future__ import annotations

from typing import Any

from payprobe_common.redact import is_masked

from .capture import redact_values

#: Response fields not compared by value by default: times (7, 12, 13),
#: settlement date (15), host-made RRN (37) and authorization code (38),
#: balances (54), issuer EMV data (55), MACs (64, 128). An echo still counts.
DEFAULT_IGNORE: frozenset[str] = frozenset(
    {"7", "12", "13", "15", "37", "38", "54", "55", "64", "128"}
)

#: Request DE -> the generator token it becomes when tokenizing.
_TOKENS: dict[str, str] = {
    "2": "${card.pan}",
    "14": "${card.expiry}",
    "35": "${card.track2}",
    "7": "${now.fmt(%m%d%H%M%S)}",
    "11": "${seq.stan(6)}",
    "13": "${now.fmt(%m%d)}",
    "37": "${now.rrn}",
}
#: DE 12 by captured length: hhmmss (1987) or YYMMDDhhmmss (1993).
_DE12_TOKENS: dict[int, str] = {6: "${now.fmt(%H%M%S)}", 12: "${now.fmt(%y%m%d%H%M%S)}"}
#: Request DEs dropped when tokenizing: masked or PIN material that cannot be
#: replayed (34, 36, 45, 52, 53), and MACs the connection computes (64, 128).
_DROP: frozenset[str] = frozenset({"34", "36", "45", "52", "53", "64", "128"})
_CARD_DES: frozenset[str] = frozenset({"2", "14", "35"})


def response_mti(mti: Any) -> str | None:
    """The response class of a request MTI (third digit + 1: ``0100`` ->
    ``0110``, ``0420`` -> ``0430``), or None when ``mti`` is not a request."""
    s = str(mti or "")
    if len(s) != 4 or not s.isdigit() or int(s[2]) % 2:
        return None
    return s[:2] + str(int(s[2]) + 1) + s[3]


def _de(row: dict, key: str) -> Any:
    return (row.get("values") or {}).get(key)


def _matches(req: dict, resp: dict) -> bool:
    expected = response_mti(req.get("mti"))
    if expected and resp.get("mti") and expected != resp.get("mti"):
        return False
    stan = _de(resp, "11")
    if stan is not None and _de(req, "11") is not None:
        if str(stan) != str(_de(req, "11")):
            return False
        term, req_term = _de(resp, "41"), _de(req, "41")
        if term is not None and req_term is not None and str(term) != str(req_term):
            return False
    return True


def pair_exchanges(rows: list[dict]) -> tuple[list[tuple[dict, dict]], dict]:
    """Pair captured requests (``c2u``) with responses (``u2c``).

    A response pairs with the oldest open request on the same connection
    (``conn``) whose response class matches its MTI and, when both carry DE 11,
    whose DE 11 (and DE 41, when both carry it) equals it. Without DE 11 the
    oldest open request of the right class wins (FIFO). Returns the pairs in
    request order and ``{"unanswered", "unmatched_responses", "undecoded",
    "host_initiated"}``.

    Only request-class client messages are queued and only response-class host
    messages are matched. A request the *host* sends (a ``0800`` echo test, say)
    and the client's answer to it are counted in ``host_initiated`` and never
    replayed: a client-side scenario cannot play the host's part.
    """
    open_reqs: dict[Any, list[dict]] = {}
    pairs: list[tuple[dict, dict]] = []
    stats = {"unanswered": 0, "unmatched_responses": 0, "undecoded": 0, "host_initiated": 0}
    for row in rows:
        if row.get("undecoded") or row.get("mti") is None:
            stats["undecoded"] += 1
            continue
        is_request = response_mti(row.get("mti")) is not None
        pending = open_reqs.setdefault(row.get("conn"), [])
        if row.get("direction") == "c2u" and is_request:
            pending.append(row)
        elif row.get("direction") == "u2c" and is_request:
            stats["host_initiated"] += 1
        elif row.get("direction") == "u2c":
            for i, req in enumerate(pending):
                if _matches(req, row):
                    pairs.append((pending.pop(i), row))
                    break
            else:
                stats["unmatched_responses"] += 1
    stats["unanswered"] = sum(len(v) for v in open_reqs.values())
    pairs.sort(key=lambda p: p[0].get("seq", 0))
    return pairs, stats


def tokenize_request(values: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    """The request's DE map made runnable: ``(values, tokenized, dropped)``.

    Card fields become ``${card.*}`` (the scenario's card pool), STAN / RRN /
    times become per-run generators, unreplayable material is dropped. Other
    fields keep their captured values."""
    out: dict[str, Any] = {}
    tokenized: list[str] = []
    dropped: list[str] = []
    for de, val in values.items():
        key = str(de)
        if key in _DROP:
            dropped.append(key)
            continue
        token = _TOKENS.get(key)
        if key == "12":
            token = _DE12_TOKENS.get(len(str(val)))
        if token:
            out[key] = token
            tokenized.append(key)
        else:
            out[key] = val
    return out, tokenized, dropped


def _is_masked(value: Any) -> bool:
    """True for a value the redactor masked (``*``) or removed (the
    ``[removed:<kind>]`` marker): neither is the recorded value."""
    return is_masked(value)


def baseline_assertions(
    request_values: dict[str, Any],
    response: dict,
    ignore: frozenset[str] | set[str] = DEFAULT_IGNORE,
    not_sent: frozenset[str] | set[str] = frozenset(),
) -> list[dict]:
    """Expectations for a replayed step from its recorded response.

    ``request_values`` are the *recorded* (redacted) request fields, before
    tokenizing; ``response`` is the recorded row ``{mti, values}``. Per field,
    in order: echoed by the host -> ``eq ${request.values.<de>}``; in
    ``ignore`` -> nothing; masked -> nothing (``de_list`` holds its presence);
    otherwise -> ``eq <recorded value>``. ``not_sent`` are request DEs the
    replay drops (PIN block, track 1, MAC): an echo of one cannot be checked
    against a request that no longer carries it, so it is treated like any
    other field."""
    values = {str(k): v for k, v in (response.get("values") or {}).items()}
    out: list[dict] = []
    if response.get("mti"):
        out.append({"field": "mti", "operator": "eq", "expected": response["mti"]})
    if values:
        out.append(
            {
                "field": "de_list",
                "operator": "eq",
                "expected": sorted(int(k) for k in values if k.isdigit()),
            }
        )
    req = {str(k): v for k, v in (request_values or {}).items()}
    for key in sorted(values, key=lambda k: int(k) if k.isdigit() else 999):
        val = values[key]
        if key in req and key not in not_sent and req[key] == val:
            out.append(
                {
                    "field": f"fields.{key}",
                    "operator": "eq",
                    "expected": f"${{request.values.{key}}}",
                }
            )
        elif key in ignore or _is_masked(val):
            continue
        else:
            out.append({"field": f"fields.{key}", "operator": "eq", "expected": val})
    return out


def build_step(
    sid: str,
    target: str,
    request: dict,
    response: dict | None,
    *,
    tokenize: bool = True,
    baseline: bool = True,
    ignore: frozenset[str] | set[str] = DEFAULT_IGNORE,
) -> tuple[dict, dict]:
    """One ``send_message`` step from a recorded request (``{mti, values}``)
    and its recorded response (``{mti, values}`` or None). Returns the step and
    ``{"tokenized": [...], "dropped": [...], "emv": bool}`` for the save report.
    Both sides are redacted again here, whatever the source did."""
    req_values = redact_values(request.get("values") or {})
    resp = None
    if response is not None:
        resp = {"mti": response.get("mti"), "values": redact_values(response.get("values") or {})}
    if tokenize:
        values, tokenized, dropped = tokenize_request(req_values)
    else:
        values, tokenized, dropped = dict(req_values), [], []
    if resp is None:
        assertions: list[dict] = []
    elif baseline:
        assertions = baseline_assertions(req_values, resp, ignore, not_sent=frozenset(dropped))
    else:
        rc = resp["values"].get("39")
        assertions = (
            [{"field": "response_code", "operator": "eq", "expected": rc}] if rc is not None else []
        )
    step = {
        "id": sid,
        "target": target,
        "action": "send_message",
        "payload": {"mti": request.get("mti"), "values": values},
        "assertions": assertions,
    }
    facts = {
        "tokenized": tokenized,
        "dropped": dropped,
        "emv": "55" in req_values,
        # the masked PAN (BIN + last 4) tells captured cards apart, nothing more
        "card": req_values.get("2") if "2" in tokenized else None,
    }
    return step, facts


class DraftReport:
    """Collects what a build did, for the save response and the description."""

    def __init__(self) -> None:
        self.tokenized: set[str] = set()
        self.dropped: set[str] = set()
        self.emv = False
        self.card_fields = False
        self.cards: set[str] = set()

    def add(self, facts: dict) -> None:
        if facts.get("card"):
            self.cards.add(str(facts["card"]))
        self.tokenized |= set(facts.get("tokenized") or [])
        self.dropped |= set(facts.get("dropped") or [])
        self.emv = self.emv or bool(facts.get("emv"))
        self.card_fields = self.card_fields or bool(self.tokenized & _CARD_DES)

    def warnings(self, card_pool: str | None) -> list[str]:
        out: list[str] = []
        if self.card_fields and not card_pool:
            out.append(
                "The requests carry card fields taken from the card pool, and no card pool "
                "is set: the run fails with 'card.*: card pool is empty' until the scenario "
                "names one."
            )
        if len(self.cards) > 1:
            out.append(
                f"The capture holds {len(self.cards)} different cards, and a run binds one "
                "card from the pool for every step: answers that depend on the card (BIN "
                "routing, limits, a blocked card) can fail as false regressions. Save one "
                "scenario per card, or edit the steps."
            )
        if self.emv:
            out.append(
                "DE 55 is replayed as captured, without the cardholder tags: the cryptogram "
                "(9F26) is the captured one, so a host that verifies it declines."
            )
        if self.dropped & {"52"}:
            out.append(
                "DE 52 (PIN block) was dropped: a PIN transaction needs a PIN-block step "
                "before it replays."
            )
        if self.dropped & {"64", "128"}:
            out.append(
                "The MAC (DE 64/128) was dropped: set a MAC spec on the connection so it is "
                "computed on send."
            )
        return out

    def as_dict(self, card_pool: str | None) -> dict:
        return {
            "tokenized": sorted(self.tokenized, key=int),
            "dropped": sorted(self.dropped, key=int),
            "warnings": self.warnings(card_pool),
        }


def normalize_ignore(ignore: list[str] | None) -> frozenset[str]:
    """The ignore set from a request (``["7", "DE 38", 54]``), or the default."""
    if ignore is None:
        return DEFAULT_IGNORE
    out = set()
    for item in ignore:
        digits = "".join(ch for ch in str(item) if ch.isdigit())
        if digits:
            out.add(str(int(digits)))
    return frozenset(out)
