"""PayProbe BaseAdapter — all adapters extend this class."""

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class AssertionResult:
    field: str
    expected: Any
    actual: Any
    operator: str
    passed: bool


@dataclass
class StepResult:
    success: bool
    request_payload: Any
    response_payload: Any
    duration_ms: int
    assertions: list = field(default_factory=list)
    raw_log: str = ""
    error: str | None = None

    @property
    def failed(self) -> bool:
        return not self.success or not all(a.passed for a in self.assertions)


class BaseAdapter(ABC):
    #: the verified scope of the security run this adapter belongs to
    #: (ADR-0021), set by the registry before ``connect``. ``None`` in every
    #: ordinary run. An adapter that dials passes it to ``guard_connect``.
    security_scope = None

    def __init__(self, config: dict, pool_size: int = 100):
        self.config = config
        self.pool_size = pool_size
        self.session_context: dict = {}

    @abstractmethod
    async def connect(self) -> None:
        """Establish connection / warm up pool."""

    @abstractmethod
    async def health_check(self) -> bool:
        """Phase 1 component check. Never raise — return False on error."""

    @abstractmethod
    async def execute(self, action: str, payload: dict) -> StepResult:
        """Execute one step. Must be fully async."""

    @abstractmethod
    async def disconnect(self) -> None:
        """Release all resources."""

    def late_replies(self) -> int:
        """Replies that arrived after their request had timed out. Adapters
        that correlate replies to requests (TCP, HSM) count them; the rest
        cannot tell, and report 0."""
        return 0

    def assert_response(self, response: dict, assertions: list[dict]) -> list:
        results = []
        for rule in assertions:
            actual = self._extract_field(response, rule["field"])
            passed = self._evaluate(actual, rule["operator"], rule.get("expected"))
            results.append(
                AssertionResult(
                    field=rule["field"],
                    expected=rule.get("expected"),
                    actual=actual,
                    operator=rule["operator"],
                    passed=passed,
                )
            )
        return results

    def _extract_field(self, data: dict, path: str) -> Any:
        """Dotted-path lookup with list indices: ``body.details[0].issue``
        digs into lists the way provider payloads nest them (ADR-0009 —
        Stripe/PayPal/MCP responses put the interesting field inside an
        array). A missing key, out-of-range index or type mismatch is
        ``None``, never an exception — an assertion on it just fails."""
        current: Any = data
        for part in path.split("."):
            name, _, rest = part.partition("[")
            if name:
                if not isinstance(current, dict):
                    return None
                current = current.get(name)
            while rest:
                idx, _, rest = rest.partition("]")
                rest = rest.lstrip("[")
                try:
                    current = current[int(idx)]
                except (TypeError, ValueError, IndexError, KeyError):
                    return None
        return current

    def _evaluate(self, actual: Any, operator: str, expected: Any) -> bool:
        if operator in ("lt", "gt", "lte", "gte"):
            # numeric when both sides are numbers or numeric strings: an Avro
            # decimal arrives as "5000.00" (ADR-0016), as the flow runner and
            # the Kafka/NATS matcher already compare
            try:
                actual, expected = float(actual), float(expected)
            except (TypeError, ValueError):
                pass
        if operator == "matches":
            # same rule as the condition operator (runner._compare): a regex
            # search over the text of the value. A missing field or a pattern
            # that does not compile fails the assertion, it never raises.
            if actual is None:
                return False
            try:
                return re.search(str(expected), str(actual)) is not None
            except re.error:
                return False
        try:
            ops = {
                "eq": lambda a, e: a == e,
                "ne": lambda a, e: a != e,
                "lt": lambda a, e: a < e,
                "gt": lambda a, e: a > e,
                "lte": lambda a, e: a <= e,
                "gte": lambda a, e: a >= e,
                "present": lambda a, e: a is not None,
                "absent": lambda a, e: a is None,
                "contains": lambda a, e: e in str(a),
                # the response must NOT carry the expected substring (ADR-0021:
                # a data-leak check asserts a field it sent is not echoed back).
                # A missing field passes: absence cannot leak.
                "not_contains": lambda a, e: a is None or str(e) not in str(a),
            }
            return ops[operator](actual, expected)
        except (TypeError, KeyError):
            return False
