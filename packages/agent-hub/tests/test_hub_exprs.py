"""${...} templating and the condition evaluator: pure, no database."""

import pytest
from agent_hub.exprs import ExpressionError, check, evaluate, lookup, refs_in, render

CTX = {
    "inputs": {"network": "main-topology", "tps": 120, "tags": ["smoke", "nats"]},
    "review": {"json": {"verdict": "approve", "reasons": []}, "status": "done"},
    "planner": {"proposed": [{"tool": "create_scenario"}], "plan_id": "p1", "json": None},
}


def test_lookup_walks_dicts_and_lists_and_tolerates_missing():
    assert lookup(CTX, "inputs.network") == "main-topology"
    assert lookup(CTX, "review.json.verdict") == "approve"
    assert lookup(CTX, "inputs.tags.1") == "nats"
    assert lookup(CTX, "inputs.tags.9") is None
    assert lookup(CTX, "nope.at.all") is None
    assert lookup(CTX, "planner.json.anything") is None  # None mid-path


def test_render_passes_values_through_and_interpolates():
    assert render("${inputs.tps}", CTX) == 120  # whole-string ref keeps the type
    assert render("${planner.proposed}", CTX) == [{"tool": "create_scenario"}]
    assert render("Certify ${inputs.network} at ${inputs.tps} tps", CTX) == (
        "Certify main-topology at 120 tps"
    )
    assert render("plan: ${planner.proposed}", CTX) == 'plan: [{"tool": "create_scenario"}]'
    assert render("missing: [${nope}]", CTX) == "missing: []"
    assert render({"a": "${inputs.network}", "b": ["${inputs.tps}", 1]}, CTX) == {
        "a": "main-topology",
        "b": [120, 1],
    }
    assert render(42, CTX) == 42


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ('${review.json.verdict} == "approve"', True),
        ('${review.json.verdict} != "approve"', False),
        ("${inputs.tps} > 100", True),
        ("${inputs.tps} >= 120 and ${inputs.tps} < 200", True),
        ('"smoke" in ${inputs.tags}', True),
        ('"prod" not in ${inputs.tags}', True),
        ("not ${planner.json}", True),  # None is falsy
        ("${planner.plan_id} == null", False),
        ("${missing.path} == null", True),  # missing resolves to None, not an error
        ("${review.status} == 'done' or false", True),
        ("(${inputs.tps} > 500) or (${review.json.verdict} == 'approve')", True),
        ("${inputs.tps} in [100, 120]", True),
        ("true", True),
        ("False", False),
    ],
)
def test_evaluate_supported_subset(expr, expected):
    assert evaluate(expr, CTX) is expected


@pytest.mark.parametrize(
    "expr",
    [
        "__import__('os').system('id')",
        "${inputs.tps}.bit_length()",
        "inputs['tps'] > 1",
        "len(${inputs.tags}) > 0",
        "x == 1",
        "${inputs.tps} + 1 > 100",
        "lambda: 1",
        "${inputs.tps} >",
    ],
)
def test_evaluate_refuses_everything_outside_the_subset(expr):
    with pytest.raises(ExpressionError):
        evaluate(expr, CTX)


def test_evaluate_ordering_a_non_number_is_an_error_not_a_guess():
    with pytest.raises(ExpressionError):
        evaluate("${review.json.verdict} > 3", CTX)


# -- check(): the publish-time twin of evaluate() (assessment item 69) ------------------

GOOD = [
    '${review.json.verdict} == "approve"',
    "${inputs.tps} >= 120 and ${inputs.tps} < 200",
    '"smoke" in ${inputs.tags}',
    "not ${planner.json}",
    "${missing.path} == null",
    "(${inputs.tps} > 500) or (${review.json.verdict} == 'approve')",
    "${inputs.tps} in [100, 120]",
    "${rerun.passed} == true",
    "true",
    "1 == 1",
]
BAD = [
    "rerun.passed",  # the mistake that prompted the check: no bare node.field
    "__import__('os').system('id')",
    "${inputs.tps}.bit_length()",
    "inputs['tps'] > 1",
    "len(${inputs.tags}) > 0",
    "x == 1",
    "${inputs.tps} + 1 > 100",
    "lambda: 1",
    "${inputs.tps} >",
    "${inputs.tps} is 1",
    "",
]


@pytest.mark.parametrize("expr", GOOD)
def test_check_accepts_what_evaluate_runs(expr):
    check(expr)
    evaluate(expr, CTX)  # and it does run


@pytest.mark.parametrize("expr", BAD)
def test_check_refuses_what_evaluate_refuses(expr):
    with pytest.raises(ExpressionError):
        check(expr)
    with pytest.raises(ExpressionError):
        evaluate(expr, CTX)


def test_check_looks_at_structure_not_values():
    # ordering a non-number depends on the data: check accepts, evaluate decides
    check("${review.json.verdict} > 3")
    # evaluate stops a comparison chain at the first false link and never
    # reaches the call; check reads the whole expression
    assert evaluate("1 > 2 > len(${inputs.tags})", CTX) is False
    with pytest.raises(ExpressionError):
        check("1 > 2 > len(${inputs.tags})")


def test_refs_in_lists_every_reference():
    assert refs_in("${a.b} == 1 and ${ inputs.x } in ${c}") == ["a.b", "inputs.x", "c"]
