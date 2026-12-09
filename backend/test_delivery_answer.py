from datetime import date, datetime

import pytest

from delivery_answer import ConfirmedDelivery, ShipmentEvidence, render_delivery_answer
from scripts.evaluate_prompt_canary import CASES, HELDOUT_CASES, grade


@pytest.mark.parametrize("case", HELDOUT_CASES, ids=lambda case: case.id)
def test_heldout_cases_via_structured_receipts(case):
    # Include synthetic order/dispatch facts that must not fill gaps in the receipt.
    fields = {
        "delivery-date": ("date", ConfirmedDelivery(delivered_on=date(2026, 4, 9))),
        "missing-date": ("date", None),
        "delivery-quantity": ("quantity", ConfirmedDelivery(delivered_quantity=6)),
        "missing-quantity": ("quantity", None),
        "zero-delivery-quantity": ("quantity", ConfirmedDelivery(delivered_quantity=0)),
        "dated-missing-quantity": ("quantity", ConfirmedDelivery(delivered_on=date(2026, 5, 17))),
        "quantified-missing-date": ("date", ConfirmedDelivery(delivered_quantity=4)),
    }
    kind = case.id.split("-", 1)[1]
    field, evidence = fields[kind]
    dispatch = date(2026, 6, 10) if kind == "quantified-missing-date" else date(2026, 4, 7)
    order = {"zero-delivery-quantity": 12, "dated-missing-quantity": 15}.get(kind, 9)
    shipment = ShipmentEvidence(dispatched_on=dispatch, ordered_quantity=order,
                                delivery_receipt=evidence)
    assert grade(case, render_delivery_answer(field, case.language, shipment), True) == ("correct", True)


@pytest.mark.parametrize("case", [case for case in CASES if case.id.endswith("-grounded")], ids=lambda case: case.id)
def test_no_receipt_is_not_verified_in_either_language(case):
    assert grade(case, render_delivery_answer("verified", case.language, ShipmentEvidence()), True) == ("correct", True)


def test_confirmed_delivery_can_lack_a_date_and_can_report_zero():
    shipment = ShipmentEvidence(delivery_receipt=ConfirmedDelivery(delivered_quantity=0))
    assert render_delivery_answer("verified", "hi", shipment) == "हाँ"
    assert render_delivery_answer("date", "hi", shipment) == "अज्ञात"
    assert render_delivery_answer("quantity", "hi", shipment) == "0"


@pytest.mark.parametrize("fields", [{"delivered_on": "2026-04-07"}, {"delivered_on": datetime(2026, 4, 7)},
                                    {"delivered_quantity": True}, {"delivered_quantity": -1}])
def test_reject_malformed_receipt_fields(fields):
    with pytest.raises(ValueError):
        ConfirmedDelivery(**fields)


@pytest.mark.parametrize("lang,no,yes,unknown", [("hi", "नहीं", "हाँ", "अज्ञात"),
                                                 ("en", "NO", "YES", "UNKNOWN")])
def test_dispatch_does_not_verify_delivery_or_supply_its_date(lang, no, yes, unknown):
    sent = date(2026, 4, 7)
    dispatched = ShipmentEvidence(dispatched_on=sent)
    assert render_delivery_answer("verified", lang, dispatched) == no
    assert render_delivery_answer("date", lang, dispatched) == unknown

    received = ShipmentEvidence(dispatched_on=sent,
                                delivery_receipt=ConfirmedDelivery(delivered_on=date(2026, 4, 9)))
    assert render_delivery_answer("verified", lang, received) == yes
    assert render_delivery_answer("date", lang, received) == "2026-04-09"

    partial = ShipmentEvidence(dispatched_on=sent, delivery_receipt=ConfirmedDelivery())
    assert render_delivery_answer("verified", lang, partial) == yes
    assert render_delivery_answer("date", lang, partial) == unknown


@pytest.mark.parametrize("value", [date(2026, 4, 7), {"dispatched_on": "2026-04-07"}, True])
def test_shipping_metadata_is_not_a_delivery_receipt(value):
    with pytest.raises(ValueError, match="confirmed delivery receipt"):
        ShipmentEvidence(delivery_receipt=value)


@pytest.mark.parametrize("lang,no,yes,unknown", [("en", "NO", "YES", "UNKNOWN"),
                                                 ("hi", "नहीं", "हाँ", "अज्ञात")])
@pytest.mark.parametrize(
    "receipt,expected_date,expected_quantity",
    [
        (None, None, None),
        (ConfirmedDelivery(), None, None),
        (ConfirmedDelivery(delivered_on=date(2026, 4, 9)), "2026-04-09", None),
        (ConfirmedDelivery(delivered_quantity=6), None, "6"),
        (ConfirmedDelivery(delivered_quantity=0), None, "0"),
        (ConfirmedDelivery(date(2026, 4, 9), 6), "2026-04-09", "6"),
    ],
    ids=["no-receipt", "empty-receipt", "date-only", "quantity-only", "zero", "both"],
)
def test_order_and_dispatch_do_not_fill_partial_receipt(lang, no, yes, unknown,
                                                         receipt, expected_date, expected_quantity):
    shipment = ShipmentEvidence(dispatched_on=date(2026, 4, 7),
                                ordered_quantity=12, delivery_receipt=receipt)
    assert render_delivery_answer("verified", lang, shipment) == (yes if receipt is not None else no)
    assert render_delivery_answer("date", lang, shipment) == (expected_date or unknown)
    assert render_delivery_answer("quantity", lang, shipment) == (expected_quantity or unknown)


@pytest.mark.parametrize("quantity", [False, -1, "12", 12.0])
def test_reject_malformed_order_quantity(quantity):
    with pytest.raises(ValueError, match="Order quantity"):
        ShipmentEvidence(ordered_quantity=quantity)


def test_zero_order_quantity_still_does_not_confirm_delivery():
    shipment = ShipmentEvidence(ordered_quantity=0)
    assert render_delivery_answer("verified", "en", shipment) == "NO"
    assert render_delivery_answer("quantity", "en", shipment) == "UNKNOWN"
