import pytest

from scripts import assess_prompt_canary as gate


def rows():
    return [
        dict(case=f"{lang}-{i}", language=lang, version=version,
             content="correct", severity="critical" if i < 10 else "standard")
        for lang in ("en", "hi") for i in range(30)
        for version in ("studio-v1", "studio-v2")
    ]


def report(items):
    return gate.assess({"cases": items})


def test_sufficient_evidence_qualifies_for_review_only():
    decision = report(rows())
    assert decision["decision"] == "ready_for_review"
    assert decision["rollout_authorized"] is False
    assert decision["languages"]["hi"]["scored_pairs"] == 30


def test_small_per_language_sample_cannot_be_pooled():
    decision = report([r for r in rows() if r["language"] == "en" or r["case"] != "hi-29"])
    assert decision["decision"] == "hold"
    assert "insufficient_scored_pairs:hi" in decision["reasons"]


def test_critical_candidate_error_blocks_even_if_stable_failed_too():
    items = rows()
    for row in items[:2]:
        row.update(case="en-grounded", content="incorrect", severity="standard")
    decision = report(items)
    assert decision["decision"] == "block"
    assert decision["critical_incorrect"] == ["en-grounded"]


@pytest.mark.parametrize("state", ["review", "not_scored"])
def test_unresolved_critical_evidence_holds_without_asserting_wrong_answer(state):
    items = rows()
    items[1]["content"] = state
    decision = report(items)
    assert decision["decision"] == "hold"
    assert decision["critical_incorrect"] == []
    assert decision["critical_unresolved"] == ["en-0"]
    assert decision["languages"]["en"]["critical_scored_pairs"] == 9


def test_regression_holds_even_above_accuracy_floor():
    items = rows()
    items[21]["content"] = "incorrect"
    decision = report(items)
    assert decision["decision"] == "hold"
    assert "content_regression:en" in decision["reasons"]
    assert "below_content_floor:en" not in decision["reasons"]


def test_weak_baseline_does_not_lower_the_floor():
    items = rows()
    for row in items[20:28]:
        row["content"] = "incorrect"
    decision = report(items)
    assert decision["decision"] == "hold"
    assert "below_content_floor:en" in decision["reasons"]
    assert "content_regression:en" not in decision["reasons"]


@pytest.mark.parametrize("mutate", [
    lambda rs: rs.append(rs[0].copy()),
    lambda rs: rs.pop(),
    lambda rs: rs[1].update(language="hi"),
    lambda rs: rs[1].update(severity="standard"),
    lambda rs: rs[1].update(content="pass"),
])
def test_malformed_or_repeated_pairs_cannot_qualify(mutate):
    items = rows()
    mutate(items)
    with pytest.raises(ValueError):
        report(items)
