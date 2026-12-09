"""Offline evidence vocabulary and synthetic receipt binding."""
import re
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


@dataclass(frozen=True)
class DeliveryIntent:
    run_id: str
    operation_id: str
    account_id: str
    folder_id: str
    source_sha256: str
    index_namespace: str
    document_id: str
    indexed_text_sha256: str


@dataclass(frozen=True)
class ProviderObservation:
    source: EvidenceSource
    operation_id: str
    account_id: str
    folder_id: str
    object_id: str
    source_sha256: str


@dataclass(frozen=True)
class IndexObservation:
    run_id: str
    operation_id: str
    object_id: str
    source_sha256: str
    index_namespace: str
    document_id: str
    indexed_text_sha256: str


def verify_fixture_receipt(
    intent: DeliveryIntent,
    provider: ProviderObservation | None,
    index: IndexObservation | None,
) -> DeliveryEvidenceState:
    """Match trusted observations. This offline path cannot attest live delivery.

    Callers must supply one independently looked-up provider observation and a
    persisted index readback, never an upload response or caller-supplied data.
    Missing or non-unique lookups are passed as None.
    """
    unknown = DeliveryEvidenceState(DeliveryProof.UNKNOWN)
    if (type(intent) is not DeliveryIntent or type(provider) is not ProviderObservation
            or type(index) is not IndexObservation or provider.source is not EvidenceSource.FIXTURE):
        return unknown
    if not all(isinstance(s, str) and s and s == s.strip() for s in (
        intent.run_id, intent.operation_id, intent.account_id, intent.folder_id,
        intent.index_namespace, intent.document_id, provider.object_id,
    )):
        return unknown
    if not all(isinstance(s, str) and re.fullmatch(r"[0-9a-f]{64}", s) for s in (
        intent.source_sha256, intent.indexed_text_sha256,
    )):
        return unknown
    if (provider.operation_id, provider.account_id, provider.folder_id,
            provider.source_sha256) != (
            intent.operation_id, intent.account_id, intent.folder_id, intent.source_sha256):
        return unknown
    if index != IndexObservation(
        intent.run_id, intent.operation_id, provider.object_id, intent.source_sha256,
        intent.index_namespace, intent.document_id, intent.indexed_text_sha256,
    ):
        return unknown
    return DeliveryEvidenceState(DeliveryProof.CONFIRMED_FIXTURE, EvidenceSource.FIXTURE)
