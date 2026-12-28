"""``run`` nodes (ADR-0020): what a workflow may ask the platform to run, and
how the answer is read.

A ``run`` node is executed by the engine, never by a model: it is not a
toolkit tool, so no allowlist, chat loop or plan can name it. This module is
the pure part: the request contract per kind, the reference check, and the
verdict a finished platform run becomes in the workflow's results.

The request runs registry content **by reference**. Inline environments,
inline scenarios and inline data rows are refused, so what a human approves
at the gate is a list of ids and one environment name, not a document.
"""

from __future__ import annotations

import re
from typing import Any

RUN_KINDS: tuple[str, ...] = ("scenario_run", "load_run")

#: default wait for a run node without ``timeout_s`` (seconds)
DEFAULT_TIMEOUT_S = 3600

#: request keys a workflow may set, per kind (everything else is refused)
ALLOWED_KEYS: dict[str, frozenset[str]] = {
    "scenario_run": frozenset(
        {
            "scenario_ids",
            "project_id",
            "set_id",
            # ADR-0022: every scenario that covers a registered service. Frozen
            # at the gate as a name and resolved by the orchestrator at start.
            "service",
            # ADR-0022 Decision 47: beside ``service``, also the scenarios of
            # every service that depends on it. Not a selector.
            "with_dependents",
            "environment_name",
            "label",
            "data_table",
            "requires_topology",
            "fixtures",
        }
    ),
    "load_run": frozenset(
        {
            "scenario_ids",
            "mix",
            "provision_scenario_id",
            "environment_name",
            "label",
            "type",
            "duration_s",
            "workers",
            "target_tps",
            "start_tps",
            "end_tps",
            "ramp_s",
            "base_tps",
            "spike_tps",
            "spike_every_s",
            "spike_duration_s",
            "connections",
        }
    ),
}

#: at least one of these must select what runs
SELECTORS: dict[str, tuple[str, ...]] = {
    "scenario_run": ("scenario_ids", "project_id", "set_id", "service"),
    "load_run": ("scenario_ids", "mix"),
}

#: a selector the orchestrator refuses beside any other one (ADR-0022): the
#: same answer here, at publish time, before a human is asked to approve
EXCLUSIVE_SELECTORS: dict[str, tuple[str, ...]] = {"scenario_run": ("service",)}

#: statuses of a platform run that is still going
NOT_FINISHED = frozenset({"pending", "running", "starting", "stopping", "cancelling"})

_REF = re.compile(r"\$\{\s*([A-Za-z0-9_.-]+)\s*\}")

#: scenarios named in a scenario run's headline (the report keeps the rest)
MAX_NAMED_SCENARIOS = 20

#: load-run counters copied into the node result as they are
_LOAD_KEYS = (
    "sent",
    "received",
    "errors",
    "aborted",
    "throttled",
    "late_replies",
    "tps",
    "target_tps",
    "elapsed_s",
    "send_elapsed_s",
    "last_error",
)


def _scenario_headline(summary: dict) -> dict:
    """The headline of a scenario run's summary as the orchestrator stores it
    (``{status, phases, scenarios: [{scenario_id, name, status, steps, ...}]}``):
    counts, and which scenarios did not pass. Steps stay in the run report."""
    out: dict[str, Any] = {"status": summary.get("status")}
    scenarios = [s for s in summary.get("scenarios") or [] if isinstance(s, dict)]
    if scenarios:
        red = [s for s in scenarios if s.get("status") != "passed"]
        out["total"] = len(scenarios)
        out["passed"] = len(scenarios) - len(red)
        out["not_passed"] = len(red)
        out["not_passed_scenarios"] = [
            {"scenario_id": s.get("scenario_id"), "name": s.get("name"), "status": s.get("status")}
            for s in red[:MAX_NAMED_SCENARIOS]
        ]
    if summary.get("error"):
        out["error"] = str(summary["error"])[:500]
    return out


def _load_headline(summary: dict) -> dict:
    """The headline of a load run's roll-up (the coordinator's snapshot):
    counters as they are, latency percentiles flattened to ``p50_ms`` etc."""
    out: dict[str, Any] = {"status": summary.get("status")}
    out.update({k: summary[k] for k in _LOAD_KEYS if summary.get(k) is not None})
    latency = summary.get("latency_ms")
    if isinstance(latency, dict):
        out.update({f"{k}_ms": latency[k] for k in ("p50", "p95", "p99", "max") if k in latency})
    return out


def ref_roots(value: Any) -> set[str]:
    """First segment of every ``${a.b.c}`` reference inside a JSON-like value
    (``inputs``, ``event`` or a node id)."""
    out: set[str] = set()
    if isinstance(value, str):
        out |= {m.group(1).split(".")[0] for m in _REF.finditer(value)}
    elif isinstance(value, dict):
        for v in value.values():
            out |= ref_roots(v)
    elif isinstance(value, list):
        for v in value:
            out |= ref_roots(v)
    return out


def key_problems(kind: str | None, request: dict) -> list[str]:
    """Publish-time check on the request's *keys* (values may be templates)."""
    if kind not in ALLOWED_KEYS:
        return [f"unknown run kind '{kind}' (one of: {', '.join(RUN_KINDS)})"]
    problems: list[str] = []
    extra = sorted(set(request) - ALLOWED_KEYS[kind])
    if extra:
        problems.append(
            f"request keys not allowed for {kind}: {', '.join(extra)} "
            "(a run node names registry content by reference; inline documents are refused)"
        )
    if "environment_name" not in request:
        problems.append("request needs 'environment_name'")
    if not any(k in request for k in SELECTORS[kind]):
        problems.append(f"request needs one of: {', '.join(SELECTORS[kind])}")
    for key in EXCLUSIVE_SELECTORS.get(kind, ()):
        beside = sorted(k for k in SELECTORS[kind] if k != key and k in request)
        if key in request and beside:
            problems.append(
                f"'{key}' selects the scenarios of the run: remove {', '.join(beside)} "
                f"or remove '{key}'"
            )
    if "with_dependents" in request and "service" not in request:
        problems.append(
            "'with_dependents' widens a run by service: add 'service' or remove "
            "'with_dependents'"
        )
    return problems


def _ids(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(v, str) and v for v in value)


def value_problems(kind: str | None, request: Any) -> list[str]:
    """Check on the *rendered* request, at the gate and again before the
    start: keys, a named environment, and a non-empty selection by id."""
    if not isinstance(request, dict):
        return ["request must render to an object"]
    problems = key_problems(kind, request)
    if problems:
        return problems
    assert kind is not None
    env = request.get("environment_name")
    if not isinstance(env, str) or not env.strip():
        problems.append("environment_name is empty")
    chosen = [k for k in SELECTORS[kind] if request.get(k)]
    if not chosen:
        problems.append(f"nothing selected: {', '.join(SELECTORS[kind])} are all empty")
    if request.get("scenario_ids") is not None and not _ids(request["scenario_ids"]):
        problems.append("scenario_ids must be a non-empty list of scenario ids")
    for key in ("project_id", "set_id", "service", "provision_scenario_id", "data_table"):
        v = request.get(key)
        if v is not None and not isinstance(v, str):
            problems.append(f"{key} must be a string")
    if request.get("with_dependents") is not None and not isinstance(
        request["with_dependents"], bool
    ):
        problems.append("with_dependents must be true or false")
    if request.get("mix") is not None:
        mix = request["mix"]
        ok = (
            isinstance(mix, list)
            and bool(mix)
            and all(
                isinstance(e, dict)
                and isinstance(e.get("scenario_id"), str)
                and e["scenario_id"]
                and set(e) <= {"scenario_id", "weight"}
                for e in mix
            )
        )
        if not ok:
            problems.append("mix must be a list of {scenario_id, weight} (no inline scenarios)")
    if request.get("fixtures") is not None:
        fx = request["fixtures"]
        ok = (
            isinstance(fx, dict)
            and set(fx) <= {"before", "after"}
            and all(_ids(v) for v in fx.values())
        )
        if not ok:
            problems.append("fixtures must be {before: [ids], after: [ids]}")
    return problems


def finished(detail: dict) -> bool:
    return str(detail.get("status") or "").lower() not in NOT_FINISHED


def verdict(kind: str, platform_run_id: str, detail: dict) -> dict:
    """What a finished platform run becomes in the workflow's results. A red
    run is data here (``passed: false``), never a failed node.

    ``passed`` is the platform's own status: ``passed`` for a scenario run,
    ``completed`` for a load run. A load run that ran to its end is
    ``passed`` whatever its error count, and so is one an operator stopped
    from its own page (the orchestrator ends both ``completed``): a condition
    decides on the numbers in ``summary`` (``errors``, ``p95_ms``, ``sent``)."""
    status = str(detail.get("status") or "unknown").lower()
    raw = detail.get("summary")
    # a live load run answers with the flat snapshot, a stored one nests it
    summary = raw if isinstance(raw, dict) else detail
    if kind == "scenario_run":
        good, headline = "passed", _scenario_headline(summary)
    else:
        good, headline = "completed", _load_headline(summary)
    headline["status"] = headline.get("status") or status
    return {
        "kind": kind,
        "run_id": platform_run_id,
        "status": status,
        "passed": status == good,
        "environment": detail.get("environment"),
        "label": detail.get("label"),
        "summary": headline,
    }


__all__ = [
    "ALLOWED_KEYS",
    "DEFAULT_TIMEOUT_S",
    "EXCLUSIVE_SELECTORS",
    "RUN_KINDS",
    "SELECTORS",
    "finished",
    "key_problems",
    "ref_roots",
    "value_problems",
    "verdict",
]
