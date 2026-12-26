"""The `matches` assertion operator (ADR-0021 phase 0 item 3).

The scenario model lets a step assert with `matches`. Before this test the
adapter base class had no such operator, so every `matches` assertion failed.
"""

from worker.adapters.base.base_adapter import BaseAdapter, StepResult


class _Adapter(BaseAdapter):
    async def connect(self) -> None:  # pragma: no cover - not used
        pass

    async def health_check(self) -> bool:  # pragma: no cover - not used
        return True

    async def execute(self, action: str, payload: dict) -> StepResult:  # pragma: no cover
        raise NotImplementedError

    async def disconnect(self) -> None:  # pragma: no cover - not used
        pass


def _assert(response: dict, field: str, expected) -> bool:
    rule = {"field": field, "operator": "matches", "expected": expected}
    return _Adapter({}).assert_response(response, [rule])[0].passed


def test_matches_passes_when_the_pattern_is_found():
    assert _assert({"rrn": "000000123456"}, "rrn", r"^\d{12}$")


def test_matches_fails_when_the_pattern_is_not_found():
    assert not _assert({"rrn": "12AB"}, "rrn", r"^\d{12}$")


def test_matches_searches_like_the_condition_operator():
    # runner._compare uses re.search, so an unanchored pattern may match inside
    assert _assert({"message": "declined: do not honour"}, "message", "do not")


def test_matches_compares_a_number_as_text():
    assert _assert({"status": 201}, "status", r"^2\d\d$")


def test_matches_fails_on_an_invalid_pattern():
    assert not _assert({"rrn": "123"}, "rrn", "([")


def test_matches_fails_on_a_missing_field():
    # a missing field must not pass as the text "None"
    assert not _assert({}, "rrn", "None")
