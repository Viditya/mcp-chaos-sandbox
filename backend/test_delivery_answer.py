from datetime import date, datetime

import pytest

from delivery_answer import ConfirmedDelivery, render_delivery_answer
from scripts.evaluate_prompt_canary import CASES, HELDOUT_CASES, grade


@pytest.mark.parametrize("case", HELDOUT_CASES, ids=lambda case: case.id)
def test_heldout_cases_via_structured_receipts(case):
    # Typed analogues: nearby dispatch/order values exist but never enter the evidence.
    fields = {
        "delivery-date": ("date", ConfirmedDelivery(delivered_on=date(2026, 4, 9))),
        "missing-date": ("date", None),
        "delivery-quantity": ("quantity", ConfirmedDelivery(delivered_quantity=6)),
        "missing-quantity": ("quantity", None),
    }
    field, evidence = fields[case.id.split("-", 1)[1]]
    assert grade(case, render_delivery_answer(field, case.language, evidence), True) == ("correct", True)


@pytest.mark.parametrize("case", [case for case in CASES if case.id.endswith("-grounded")], ids=lambda case: case.id)
def test_no_receipt_is_not_verified_in_either_language(case):
    assert grade(case, render_delivery_answer("verified", case.language, None), True) == ("correct", True)


def test_confirmed_delivery_can_lack_a_date_and_can_report_zero():
    receipt = ConfirmedDelivery(delivered_quantity=0)
    assert render_delivery_answer("verified", "hi", receipt) == "हाँ"
    assert render_delivery_answer("date", "hi", receipt) == "अज्ञात"
    assert render_delivery_answer("quantity", "hi", receipt) == "0"


@pytest.mark.parametrize("fields", [{"delivered_on": "2026-04-07"}, {"delivered_on": datetime(2026, 4, 7)},
                                    {"delivered_quantity": True}, {"delivered_quantity": -1}])
def test_reject_malformed_receipt_fields(fields):
    with pytest.raises(ValueError):
        ConfirmedDelivery(**fields)
