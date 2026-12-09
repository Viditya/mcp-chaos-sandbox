"""Offline evidence vocabulary; this module does not verify delivery."""
from dataclasses import dataclass
from enum import Enum


class EvidenceSource(str, Enum):
    FIXTURE = "fixture"
    AUTHORIZED_LIVE = "authorized_live"


class DeliveryProof(str, Enum):
    SUBMITTED = "submitted"
    UNKNOWN = "unknown"
    CONFIRMED_FIXTURE = "confirmed_fixture"
    CONFIRMED_LIVE = "confirmed_live"


@dataclass(frozen=True)
class DeliveryEvidenceState:
    """Internal representation, never constructed from caller or model fields."""

    proof: DeliveryProof
    source: EvidenceSource | None = None

    def __post_init__(self):
        if not isinstance(self.proof, DeliveryProof):
            raise ValueError("Delivery proof must be a typed state.")
        if self.source is not None and not isinstance(self.source, EvidenceSource):
            raise ValueError("Evidence source must be a typed source.")
        if self.proof is DeliveryProof.SUBMITTED and self.source is not None:
            raise ValueError("An intent alone has no observation source.")
        required_source = {
            DeliveryProof.CONFIRMED_FIXTURE: EvidenceSource.FIXTURE,
            DeliveryProof.CONFIRMED_LIVE: EvidenceSource.AUTHORIZED_LIVE,
        }.get(self.proof)
        if required_source is not None and self.source is not required_source:
            raise ValueError("Confirmed proof requires its matching trusted source.")
