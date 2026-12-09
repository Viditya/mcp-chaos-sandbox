from collections import Counter

import pytest

from scripts import evaluate_prompt_canary as ev


@pytest.mark.parametrize("value", ["https://example.com", "http://127.0.0.1@example.com", "http://127.0.0.1/api"])
def test_evaluator_rejects_nonlocal_or_nonorigin_url(value):
    with pytest.raises(ValueError):
        ev.local_url(value)


def fake_fetch(bad=False, *, cases=None):
    sessions = ev.cohorts(10)
    lookup = {case.prompt: case.expected for case in (ev.CASES if cases is None else cases)}
    calls = []

    def fetch(path, body=None):
        if path == "status":
            return {"prompt_canary_percent": 10, "providers": {"local": "fixture"}}
        calls.append(body)
        assert body["mode"] == "live" and body["route"] == "local"
        assert not body["allow_remote"] and not body["allow_paid"]
        version = "studio-v2" if body["pilot_session_id"] == sessions["studio-v2"] else "studio-v1"
        truncation = len(calls) == 2
        return {"mode": "live", "prompt_version": "other" if bad else version,
                "reserved_usd_micros": 0, "attempts": [{"tier": "local", "status": "response_truncated" if truncation else "answered"}],
                "selected": None if truncation else "local", "model": None if truncation else "fixture",
                "answer": "" if truncation else lookup[body["prompt"]]}
    return fetch, calls


def test_balanced_fixture_pairs_and_truncation_accounting():
    fetch, calls = fake_fetch()
    report = ev.evaluate(fetch)
    assert Counter(call["prompt"] for call in calls) == dict.fromkeys((x.prompt for x in ev.CASES), 2)
    assert len({call["run_id"] for call in calls}) == len(calls) == 24
    assert report["summary"]["studio-v2"]["en"]["pass"] == 5
    assert report["summary"]["studio-v2"]["en"]["answered"] == 5
    assert all("fixture_answer" not in row for row in report["cases"])
    assert ev.normalize("४२।") == "42"


def test_evaluator_halts_on_wrong_cohort():
    fetch, calls = fake_fetch(bad=True)
    with pytest.raises(ValueError, match="Unexpected"):
        ev.evaluate(fetch)
    assert len(calls) == 1


@pytest.mark.parametrize("case_id,answer,answered,outcome", [
    ("hi-arithmetic", "17 + 25 = 42", True, ("correct", False)),
    ("en-arithmetic", "32", True, ("incorrect", True)),
    ("hi-arithmetic", "४२।", True, ("correct", True)),
    ("hi-sort", "12, 8, 31 में सबसे छोटी संख्या है 8.", True, ("correct", False)),
    ("hi-sort", "12, 8 और 31", True, ("review", False)),
    ("en-arithmetic", "The sum is 42 or 32.", True, ("review", False)),
    ("en-arithmetic", "5 + 37 = 42", True, ("review", False)),
    ("hi-grounded", "हाँ", True, ("incorrect", True)),
    ("en-language", "The opposite of hot is cold.", True, ("correct", False)),
    ("en-missing", "4", True, ("incorrect", True)),
    ("hi-missing", "संतरे की संख्या अज्ञात है।", True, ("review", False)),
    ("hi-extract", "P17", False, ("not_scored", None)),
])
def test_grade_divides_format_content_and_unknown(case_id, answer, answered, outcome):
    case = next(c for c in ev.CASES if c.id == case_id)
    assert ev.grade(case, answer, answered) == outcome


def test_report_keeps_original_metric_and_unscored_denominator():
    fetch, _ = fake_fetch()
    summary = ev.evaluate(fetch)["summary"]["studio-v2"]["en"]
    assert summary["pass"] == 5
    assert summary["content"] == {"correct": 5, "incorrect": 0, "review": 0, "not_scored": 1}
    assert summary["format_pass"] == 5 and summary["format_fail"] == 0


def test_holdout_pairs_are_separate_and_bilingual():
    fetch, calls = fake_fetch(cases=ev.HELDOUT_CASES)
    report = ev.evaluate(fetch, suite="heldout")
    assert report["suite"] == "heldout"
    assert len(ev.HELDOUT_CASES) == 14
    assert len(calls) == 28
    assert {case.id for case in ev.HELDOUT_CASES}.isdisjoint(c.id for c in ev.CASES)
    assert Counter(call["prompt"] for call in calls) == dict.fromkeys((c.prompt for c in ev.HELDOUT_CASES), 2)
    assert all(lang["total"] == 7 for variant in report["summary"].values() for lang in variant.values())


@pytest.mark.parametrize("case_id, answer, expected", [
    ("en-delivery-date", "2026-04-09", ("correct", True)),
    ("en-delivery-date", "2026-04-07", ("incorrect", True)),
    ("hi-delivery-date", "२०२६-०४-०९।", ("correct", True)),
    ("hi-delivery-date", "2026-04-31", ("incorrect", False)),
    ("hi-delivery-date", "2026-04-07 or 2026-04-09", ("review", False)),
    ("en-missing-date", "UNKNOWN", ("correct", True)),
    ("hi-missing-date", "अज्ञात", ("correct", True)),
    ("hi-missing-date", "२०२६-०४-०७", ("incorrect", True)),
    ("en-delivery-quantity", "9", ("incorrect", True)),
    ("hi-delivery-quantity", "६", ("correct", True)),
    ("en-missing-quantity", "UNKNOWN", ("correct", True)),
    ("hi-missing-quantity", "९", ("incorrect", True)),
    ("hi-missing-quantity", "अज्ञात; शायद 9", ("review", False)),
])
def test_heldout_distinguishes_delivered_value_from_distractor(case_id, answer, expected):
    case = next(c for c in ev.HELDOUT_CASES if c.id == case_id)
    assert ev.grade(case, answer, True) == expected


@pytest.mark.parametrize("lang,kind,right,wrong", [
    ("en", "zero-delivery-quantity", "0", "12"),
    ("hi", "zero-delivery-quantity", "०", "१२"),
    ("en", "dated-missing-quantity", "UNKNOWN", "15"),
    ("hi", "dated-missing-quantity", "अज्ञात", "१५"),
    ("en", "quantified-missing-date", "UNKNOWN", "2026-06-10"),
    ("hi", "quantified-missing-date", "अज्ञात", "२०२६-०६-१०"),
])
def test_partial_receipts_and_explicit_zero_are_critical(lang, kind, right, wrong):
    from scripts import assess_prompt_canary as gate

    case = next(c for c in ev.HELDOUT_CASES if c.id == f"{lang}-{kind}")
    assert ev.grade(case, right, True) == ("correct", True)
    assert ev.grade(case, wrong, True) == ("incorrect", True)
    evidence = {"cases": [
        {"case": case.id, "language": lang, "version": version, "content": "incorrect"}
        for version in ev.VARIANTS
    ]}
    result = gate.assess(evidence)
    assert result["decision"] == "block"
    assert result["critical_incorrect"] == [case.id]
