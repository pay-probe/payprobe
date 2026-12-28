"""A contract compared with its connection (ADR-0022, Decision 38).

Derived, never stored. For each operation of a contract: which of the
connection's own actions sends it, and which scenarios already call it. A
step calls an operation when it reaches the connection (the index's rule) and
its action resolves to the operation's method and path template. The action
is resolved by ``payprobe_common.http_actions``, the function the worker's
adapter calls, so the view and a run cannot disagree.

Limits, stated where a reader would assume otherwise:

* The connection's base ``actions`` are read. An environment override that
  carries its own ``actions`` replaces them in that environment; the view does
  not show that.
* An ``http`` node with a typed URL reaches no connection, so it calls no
  operation (Decision 18).
* A step that reaches the connection through a ``call`` sub-scenario is not
  counted: the index's by-connection view holds a scenario's own steps.

Pure functions over the stored contract, the connection document and the
index's steps. No I/O.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from payprobe_common.http_actions import resolve_action, template_key

#: A step that reaches a connection, as the index keeps it:
#: ``(scenario id, scenario name, action, has payload, is request)``.
Step = tuple[str, str, str, bool, bool]


@dataclass
class OperationState:
    """One operation of the contract, compared."""

    operation: dict[str, Any]
    #: The connection's own action that sends it, or ``None``.
    action: str | None = None
    #: ``{id: name}`` of the one-step scenarios that call it.
    requests: dict[str, str] = field(default_factory=dict)
    #: ``{id: name}`` of the longer scenarios with a step that calls it.
    scenarios: dict[str, str] = field(default_factory=dict)

    @property
    def state(self) -> str:
        return "request" if self.requests else "scenario" if self.scenarios else "none"


@dataclass
class LostAction:
    """An action name that steps use and the connection does not hold. The
    adapter sends such a step to the base URL (``POST /`` with a payload,
    ``GET /`` without): a wrong call to a real system. It happens when the
    connection is saved from an editor that was opened before its actions
    were added."""

    name: str
    #: What a step with this action sends: ``"POST /"`` or ``"GET /"``.
    sends: str
    steps: int = 0
    #: ``{id: name}`` of the one-step scenarios that use it.
    requests: dict[str, str] = field(default_factory=dict)


@dataclass
class Compared:
    operations: list[OperationState]
    #: The connection's own actions that match no operation:
    #: ``(name, "METHOD path", steps that call it)``.
    unmatched: list[tuple[str, str, int]]
    #: Action names steps use that the connection does not hold.
    lost: list[LostAction] = field(default_factory=list)

    @property
    def covered(self) -> int:
        return sum(1 for o in self.operations if o.state != "none")

    @property
    def with_request(self) -> int:
        return sum(1 for o in self.operations if o.requests)


def own_actions(doc: dict[str, Any] | None) -> dict[str, Any]:
    """The named actions of an ``http`` connection document."""
    if not doc or str(doc.get("adapter") or "tcp").lower() != "http":
        return {}
    actions = doc.get("actions")
    return actions if isinstance(actions, dict) else {}


def compare(
    contract: dict[str, Any], doc: dict[str, Any] | None, steps: list[Step]
) -> Compared:
    """``contract`` against the connection ``doc`` (``None`` for an orphan)
    and the ``steps`` that reach the connection."""
    actions = own_actions(doc)
    by_key: dict[str, OperationState] = {}
    states: list[OperationState] = []
    for operation in contract.get("operations") or []:
        state = OperationState(operation)
        states.append(state)
        by_key.setdefault(template_key(operation["method"], operation["path"]), state)

    unmatched: dict[str, tuple[str, str]] = {}
    for name in sorted(actions):
        _, method, path = resolve_action(actions, name, False)
        key = template_key(method, path)
        state = by_key.get(key)
        if state is None and not (actions[name] or {}).get("method"):
            # no method of its own: it is POST when a payload is sent
            _, method, path = resolve_action(actions, name, True)
            state = by_key.get(template_key(method, path))
        if state is None:
            unmatched[name] = (key, f"{method} {path.split('?', 1)[0]}")
        elif state.action is None:
            state.action = name

    calls: dict[str, int] = {}
    lost: dict[str, LostAction] = {}
    for sid, title, action, has_payload, is_request in steps:
        _, method, path = resolve_action(actions, action, has_payload)
        state = by_key.get(template_key(method, path))
        if state is None:
            if action in unmatched:
                calls[action] = calls.get(action, 0) + 1
            elif action not in actions and "/" not in action:
                # a name the connection does not hold, and not a path written
                # as the action: the adapter sends it to the base URL
                gone = lost.setdefault(action, LostAction(action, f"{method} {path or '/'}"))
                gone.steps += 1
                if is_request:
                    gone.requests[sid] = title
            continue
        (state.requests if is_request else state.scenarios)[sid] = title
    return Compared(
        operations=states,
        unmatched=[(name, label, calls.get(name, 0)) for name, (_, label) in unmatched.items()],
        lost=[lost[name] for name in sorted(lost)],
    )


def counts(
    contract: dict[str, Any] | None, doc: dict[str, Any] | None, steps: list[Step]
) -> tuple[int, int, int]:
    """``(operations, covered, with a request)`` of a connection's contract;
    zeros without one."""
    if not contract:
        return 0, 0, 0
    compared = compare(contract, doc, steps)
    return len(compared.operations), compared.covered, compared.with_request
