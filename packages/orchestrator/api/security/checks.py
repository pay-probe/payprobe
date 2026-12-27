"""The security checks of ADR-0021 and how a finished run becomes findings.

A **check** is one weakness a security run looks for. It has a stable ``id``
(the technique it exercises, from :data:`payprobe_common.security_scope.TECHNIQUES`),
a human title, a severity, a one-line fix and the control it maps to. The
descriptive text lives here, on the orchestrator, not in the worker's attack
code: the worker only reports *which* check-case ran and whether the target was
``safe`` or ``unsafe``; the catalog supplies the words a person reads.

Phase 2 builds the first four checks. The rest are declared here with no
``case`` yet so the catalog is the one place the set is listed.

Deriving findings from a run is a pure read of the run summary:

* every scenario (and fixture) may carry ``security_checks``: a list of
  ``{"check", "case", "verdict", "target", "detail"}`` the worker emitted. The
  ``detail`` is already field-redacted in the worker; it is redacted again in
  the store, because a finding is a permanent ledger row (invariant #8).
* ``verdict == "unsafe"`` records (opens or reopens) the finding for that
  ``(environment, check, case, target)``; ``verdict == "safe"`` resolves it
  (a retest that proved the control is now enforced); ``verdict == "error"``
  (the case could not be decided) changes nothing — an inconclusive run never
  closes a finding nor opens one.

A run that was stopped or errored before a case ran simply carries no
``security_checks`` for it, so nothing about that case changes.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

log = logging.getLogger("payprobe.security.checks")


@dataclass(frozen=True)
class Check:
    """One weakness the module looks for."""

    id: str
    title: str
    severity: str  # critical | high | medium | low
    #: what to do about it, one line, shown on the finding
    fix: str
    #: the control this check exercises, for the operator and the report
    control: str
    #: PCI DSS v4.0 requirement references this check speaks to (ADR item 6).
    pci: tuple[str, ...] = field(default_factory=tuple)
    #: False until an attack technique for it is built (phases 2 to 4).
    built: bool = False


#: severity ranking, worst first, for ordering a list of findings.
SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


#: the ten checks, keyed by technique id. Phase 2 builds 1, 5, 6 and 9.
CHECKS: dict[str, Check] = {
    "mac_tamper": Check(
        id="mac_tamper",
        title="Message authentication code not verified",
        severity="critical",
        fix="Verify the MAC on every inbound financial message and reject one "
        "that does not match before acting on the message.",
        control="Message integrity (MAC on DE 64 / DE 128).",
        pci=("6.2.4", "4.2.1"),
        built=True,
    ),
    "webhook_forgery": Check(
        id="webhook_forgery",
        title="Webhook accepted without a valid signature",
        severity="high",
        fix="Require and verify the webhook signature; reject a missing or "
        "wrong signature, and reject one whose timestamp is outside the "
        "accepted window.",
        control="Webhook authenticity (signed notifications, ADR-0009).",
        pci=("6.2.4", "8.3.1"),
        built=True,
    ),
    "cross_tenant": Check(
        id="cross_tenant",
        title="One tenant can read or act on another tenant's resource",
        severity="critical",
        fix="Scope every read and write to the caller's tenant; refuse a "
        "reference to a resource the caller's tenant does not own.",
        control="Tenant isolation (data-scoped, not route-scoped).",
        pci=("7.2.1", "7.2.2"),
        built=True,
    ),
    "data_leak": Check(
        id="data_leak",
        title="Sensitive data returned in a response",
        severity="high",
        fix="Never echo a full PAN, PIN, PIN block, CVV or key in a response; "
        "mask or remove it before the message leaves the service.",
        control="Sensitive-data hygiene (PCI DSS account data).",
        pci=("3.3.1", "3.4.1"),
        built=True,
    ),
    # --- declared, not built yet (phases 3 and 4) -----------------------------
    "frame_fuzz": Check(
        id="frame_fuzz", title="Malformed frame not rejected cleanly",
        severity="medium", fix="Reject a malformed frame with a defined error; "
        "do not crash, hang or mis-parse.", control="Protocol robustness."),
    "duplicate": Check(
        id="duplicate", title="Duplicate transaction not detected",
        severity="high", fix="Detect a replayed transaction by its key and "
        "refuse it.", control="Replay / duplicate detection."),
    "cryptogram_replay": Check(
        id="cryptogram_replay", title="EMV cryptogram accepted twice",
        severity="high", fix="Reject a reused application cryptogram (ATC / "
        "un-predictable number).", control="EMV cryptogram freshness."),
    "idempotency_conflict": Check(
        id="idempotency_conflict",
        title="Same idempotency key, different payload, accepted",
        severity="high", fix="Refuse the same idempotency key with a different "
        "payload; never apply a money-moving command twice.",
        control="Idempotency (single-execution)."),
    "card_testing_burst": Check(
        id="card_testing_burst", title="Card-testing burst not throttled",
        severity="medium", fix="Rate-limit and lock out a burst of failing "
        "authorisations from one source.", control="Card-testing defence."),
    "tls_policy": Check(
        id="tls_policy", title="Weak TLS accepted",
        severity="high", fix="Refuse TLS below the required version and weak "
        "cipher suites; verify the peer certificate.",
        control="Transport security."),
}

#: the checks phase 2 built, in report order.
BUILT = tuple(c for c in CHECKS.values() if c.built)


def _entries(summary: dict | None) -> list[dict]:
    """Every ``security_checks`` entry a run summary carries, across its
    scenarios and its fixtures, in the order they ran."""
    out: list[dict] = []
    if not isinstance(summary, dict):
        return out
    groups: list[dict] = list(summary.get("scenarios") or [])
    fixtures = summary.get("fixtures") or {}
    if isinstance(fixtures, dict):
        for key in ("before", "after"):
            groups += list(fixtures.get(key) or [])
    for sc in groups:
        if not isinstance(sc, dict):
            continue
        for entry in sc.get("security_checks") or []:
            if isinstance(entry, dict) and entry.get("check") and entry.get("case"):
                out.append(entry)
    return out


def derive_findings(
    store, run_id: str, environment: str, record_id: str, summary: dict | None
) -> dict:
    """Open, reopen or resolve a finding for every check-case the run decided.

    Returns a small tally for the log and the audit trail. Never raises on one
    bad entry: a finding is best-effort bookkeeping over an already-finished
    run, and one malformed case must not lose the rest."""
    opened = resolved = skipped = 0
    seen: set[tuple[str, str, str]] = set()
    for entry in _entries(summary):
        check = str(entry.get("check"))
        case = str(entry.get("case"))
        verdict = str(entry.get("verdict") or "error")
        target = str(entry.get("target") or "")
        meta = CHECKS.get(check)
        if meta is None:
            log.warning("security run %s: unknown check %r in summary", run_id, check)
            skipped += 1
            continue
        key = (check, case, target)
        if key in seen:
            # a case that ran more than once in a run: the last verdict wins,
            # so an earlier opposite verdict does not leave a stale row
            pass
        seen.add(key)
        try:
            if verdict == "unsafe":
                store.record_finding(
                    run_id=run_id, record_id=record_id, environment=environment,
                    check=check, case=case, severity=meta.severity, title=meta.title,
                    detail=dict(entry.get("detail") or {}), fix=meta.fix, target=target,
                )
                opened += 1
            elif verdict == "safe":
                store.resolve_finding(
                    run_id=run_id, environment=environment, check=check,
                    case=case, target=target,
                )
                resolved += 1
            else:
                skipped += 1
        except Exception as exc:  # noqa: BLE001 - one bad case must not lose the rest
            log.error("security run %s: could not record check %s/%s: %s",
                      run_id, check, case, exc)
            skipped += 1
    return {"opened": opened, "resolved": resolved, "skipped": skipped}
