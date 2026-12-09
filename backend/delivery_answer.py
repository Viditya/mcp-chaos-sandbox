"""Render answers from trusted delivery evidence, not model output or run events."""
from dataclasses import dataclass
from datetime import date
from typing import Literal

Language = Literal["en", "hi"]
DeliveryField = Literal["verified", "date", "quantity"]


@dataclass(frozen=True)
class ConfirmedDelivery:
    """Server-side only. Never construct this from a prompt or request fields."""

    delivered_on: date | None = None
    delivered_quantity: int | None = None

    def __post_init__(self):
        if self.delivered_on is not None and type(self.delivered_on) is not date:
            raise ValueError("Use the receipt's calendar date, not a timestamp or text.")
        if self.delivered_quantity is not None and (
            type(self.delivered_quantity) is not int or self.delivered_quantity < 0
        ):
            raise ValueError("The receipt must contain a nonnegative integer quantity.")


@dataclass(frozen=True, kw_only=True)
class ShipmentEvidence:
    """Trusted server facts. Order and dispatch do not verify delivery."""

    dispatched_on: date | None = None
    ordered_quantity: int | None = None
    delivery_receipt: ConfirmedDelivery | None = None

    def __post_init__(self):
        if self.dispatched_on is not None and type(self.dispatched_on) is not date:
            raise ValueError("Dispatch date must be a calendar date.")
        if self.ordered_quantity is not None and (
            type(self.ordered_quantity) is not int or self.ordered_quantity < 0
        ):
            raise ValueError("Order quantity must be a nonnegative integer.")
        if self.delivery_receipt is not None and type(self.delivery_receipt) is not ConfirmedDelivery:
            raise ValueError("Delivery evidence must be a confirmed delivery receipt.")


def render_delivery_answer(field: DeliveryField, lang: Language,
                           shipment: ShipmentEvidence) -> str:
    evidence = shipment.delivery_receipt
    if field == "verified":
        return ("हाँ" if lang == "hi" else "YES") if evidence else ("नहीं" if lang == "hi" else "NO")
    unknown = "अज्ञात" if lang == "hi" else "UNKNOWN"
    if field == "date":
        return evidence.delivered_on.isoformat() if evidence and evidence.delivered_on is not None else unknown
    if field == "quantity":
        return str(evidence.delivered_quantity) if evidence and evidence.delivered_quantity is not None else unknown
    raise ValueError("Unsupported delivery field")
