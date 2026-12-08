from collections import Counter

import pytest

from scripts import evaluate_prompt_canary as ev


@pytest.mark.parametrize("value", ["https://example.com", "http://127.0.0.1@example.com", "http://127.0.0.1/api"])
def test_evaluator_rejects_nonlocal_or_nonorigin_url(value):
    with pytest.raises(ValueError):
        ev.local_url(value)


def fake_fetch(bad=False):
    sessions = ev.cohorts(10)
    lookup = {case.prompt: case.expected for case in ev.CASES}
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
