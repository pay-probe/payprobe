"""Playground — ad-hoc execution helpers (ADR-0007).

The Playground is a *thin composition surface*: execution is fully delegated to
the one execution owner (``WorkerEngine`` / the adapter registry), target
resolution happens in ``main.py`` next to the run-path resolvers it mirrors
(``_connection_effective``, ``_group_adapter_config``). This module holds the
pieces that are pure enough to unit-test standalone:

* **Masking** — echoed request/response payloads are redacted with the same
  rules the proxy-tap :class:`~worker.adapters.tcp.capture.CaptureBuffer`
  applies (PAN keeps BIN + last 4; tracks/PIN/CVV are wiped), extended to
  common flat key names (``pan``, ``track2``, ``pin_block`` …) so JSON/HTTP
  payloads are covered too. Invariant #8: secrets and cardholder data never
  round-trip to the client in clear.
* **History** — a per-user, bounded, in-memory ring of recent interactions
  (the CaptureBuffer pattern: in-memory by design, not a file store). The raw
  request is kept *in memory only* so an entry can be re-fired verbatim; every
  view handed to a client is masked.
* **Promote** — ``build_playground_scenario`` turns history entries into a
  ScenarioDraft-shaped dict (the proxy-capture save-as-scenario precedent), so
  an exploration becomes a durable, replayable test. Values are the *masked*
  view: like a proxy capture, the promoted scenario is a template — replace
  masked card data (or attach a test-data pool) before running it for real.
"""
from __future__ import annotations

import time
from collections import deque
from typing import Any

from payprobe_common.redact import is_removed, redact_payload
from worker.adapters.tcp.capture import draft_description
from worker.adapters.tcp.replay import DraftReport, build_step, normalize_ignore

def mask_payload(payload: Any) -> Any:
    """A deep copy of ``payload`` with sensitive material masked.

    The rules live once, in ``payprobe_common/redact.py`` (ADR-0021 Decision
    12): ISO 8583 DE maps by field number, card numbers by key and by value,
    PIN / CVV / track keys, secret-named keys and credential headers. Never
    raises: masking is a display concern and must not fail an execute."""
    return redact_payload(payload)


def _masked_whole(node: Any, path: str = "") -> list[str]:
    """Dotted paths of the values the redactor masked whole (only ``*``) or
    removed (the ``[removed:<kind>]`` marker)."""
    if isinstance(node, dict):
        return [p for k, v in node.items()
                for p in _masked_whole(v, f"{path}.{k}" if path else str(k))]
    if isinstance(node, list):
        return [p for i, v in enumerate(node) for p in _masked_whole(v, f"{path}[{i}]")]
    if isinstance(node, str) and node and (set(node) == {"*"} or is_removed(node)):
        return [path or "(value)"]
    return []


class PlaygroundHistory:
    """Per-user bounded ring of recent playground interactions.

    In-memory by design (the CaptureBuffer precedent): a restart forgets it,
    which is fine — anything worth keeping is promoted via save-as-scenario.
    The stored entry keeps the *raw* request so re-fire replays it verbatim;
    :meth:`rows` / :meth:`get` return masked views only.
    """

    def __init__(self, max_entries: int = 200) -> None:
        self.max_entries = max(1, int(max_entries))
        self._rings: dict[str, deque[dict]] = {}
        self._seq = 0

    def add(self, user: str, *, target: dict, action: str, payload: dict,
            message_format_id: str | None, ok: bool, status: str,
            request: Any, response: Any, error: str | None,
            duration_ms: int, label: str | None = None) -> dict:
        """Record one interaction; returns the (masked) view of the new entry."""
        self._seq += 1
        entry = {
            "seq": self._seq,
            "ts": round(time.time(), 3),
            "user": user,
            "source": "playground",
            "target": target,
            "action": action,
            "message_format_id": message_format_id,
            "label": label,
            "ok": ok,
            "status": status,
            "error": error,
            "duration_ms": duration_ms,
            # raw request kept in memory only — re-fire needs it verbatim.
            "_payload": payload,
            "request": mask_payload(request),
            "response": mask_payload(response),
        }
        ring = self._rings.setdefault(user, deque(maxlen=self.max_entries))
        ring.append(entry)
        return self._view(entry)

    @staticmethod
    def _view(entry: dict) -> dict:
        """The client-facing (masked) shape: no raw payload."""
        return {k: v for k, v in entry.items() if not k.startswith("_")}

    def rows(self, user: str) -> list[dict]:
        """Masked entries for one user, newest first."""
        return [self._view(e) for e in reversed(self._rings.get(user, ()))]

    def get(self, user: str, seq: int) -> dict | None:
        """One RAW entry (for re-fire). Callers must not echo ``_payload``."""
        for e in self._rings.get(user, ()):
            if e["seq"] == seq:
                return e
        return None

    def clear(self, user: str) -> int:
        ring = self._rings.pop(user, None)
        return len(ring) if ring else 0


def build_playground_scenario(
    entries: list[dict],
    name: str,
    *,
    card_pool: str | None = None,
    tokenize: bool = True,
    baseline: bool = True,
    ignore_fields: list[str] | None = None,
) -> dict:
    """Turn playground history entries into a ScenarioDraft-shaped dict.

    Each entry becomes one step replaying its action + (masked) request against
    the same target reference, oldest first. Function (crypto) entries become
    ``crypto`` nodes. An ISO 8583 entry (request ``{mti, values}``, response
    with ``fields``) is built by the shared replay builder (ADR-0018): the
    request is tokenized so it runs again and the response becomes the step's
    baseline assertions. Other entries keep a ``response_code`` assertion when
    the response has one. The draft carries ``_report``; callers pop it.
    """
    report = DraftReport()
    ignore = normalize_ignore(ignore_fields)
    steps: list[dict] = []
    #: step id -> fields the history view masked whole. An ISO 8583 step turns
    #: its masked fields into card-pool tokens; any other step would send them.
    masked: dict[str, list[str]] = {}
    for e in sorted(entries, key=lambda x: x["seq"]):
        sid = f"step_{len(steps) + 1:03d}"
        target = e.get("target") or {}
        kind = target.get("kind")
        if kind == "function":
            steps.append({
                "id": sid, "kind": "crypto",
                "config": {"operation": e.get("action"),
                           **(e.get("request") or {})},
            })
            if _masked_whole(e.get("request")):
                masked[sid] = _masked_whole(e.get("request"))
            continue
        request = e.get("request")
        response = e.get("response")
        if (isinstance(request, dict) and isinstance(request.get("values"), dict)
                and request.get("mti")):
            resp = None
            if isinstance(response, dict) and isinstance(response.get("fields"), dict):
                resp = {"mti": response.get("mti"), "values": response["fields"]}
            step, facts = build_step(
                sid, target.get("id") or "tcp_iso8583", request, resp,
                tokenize=tokenize, baseline=baseline, ignore=ignore)
            report.add(facts)
            rc = (response.get("response_code")
                  if isinstance(response, dict) else None)
            if resp is None and rc is not None:
                # a response without its field map still pins the outcome
                step["assertions"] = [
                    {"field": "response_code", "operator": "eq", "expected": rc}]
            step["action"] = e.get("action") or step["action"]
            if e.get("message_format_id"):
                step["payload"]["message_format_id"] = e["message_format_id"]
        else:
            payload = dict(request or {})
            if e.get("message_format_id"):
                payload.setdefault("message_format_id", e["message_format_id"])
            assertions: list[dict] = []
            rc = (response.get("response_code")
                  if isinstance(response, dict) else None)
            if rc is not None:
                assertions.append(
                    {"field": "response_code", "operator": "eq", "expected": rc})
            step = {
                "id": sid,
                "target": target.get("id") or "tcp_iso8583",
                "action": e.get("action"),
                "payload": payload,
                "assertions": assertions,
            }
            if _masked_whole(payload):
                masked[sid] = _masked_whole(payload)
        if kind in ("connection", "group") and target.get("id"):
            # the editor's connection binding — the run path re-points the step
            # exactly like _attach_connections does for authored scenarios.
            step["config"] = {"connection": target["id"]}
            if target.get("environment"):
                step["environment_override"] = target["environment"]
        steps.append(step)
    summary = {"steps": len(steps), "unanswered": 0, "unmatched_responses": 0,
               "undecoded": 0, "host_initiated": 0, **report.as_dict(card_pool)}
    if masked:
        where = "; ".join(f"{sid}: {', '.join(paths)}" for sid, paths in masked.items())
        summary["warnings"] = [
            *summary["warnings"],
            "History does not keep keys, PIN blocks, CVV and HSM command data, so these "
            f"values were saved as stars or as a [removed:...] marker and the step sends "
            f"them as they are ({where}). Type the values again in the scenario.",
        ]
    return {
        "name": name,
        "description": draft_description("Playground interactions", summary,
                                          card_pool),
        "tags": ["captured", "playground", "replay"],
        "card_pool": card_pool or "",
        "steps": steps,
        "_report": summary,
    }
