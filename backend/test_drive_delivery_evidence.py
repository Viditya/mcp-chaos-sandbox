import pytest

from backend.drive_delivery_evidence import DeliveryEvidenceState, DeliveryProof, EvidenceSource


@pytest.mark.parametrize(("proof", "source"), [
    (DeliveryProof.SUBMITTED, None),
    (DeliveryProof.UNKNOWN, None),
    (DeliveryProof.UNKNOWN, EvidenceSource.FIXTURE),
    (DeliveryProof.UNKNOWN, EvidenceSource.AUTHORIZED_LIVE),
    (DeliveryProof.CONFIRMED_FIXTURE, EvidenceSource.FIXTURE),
    (DeliveryProof.CONFIRMED_LIVE, EvidenceSource.AUTHORIZED_LIVE),
])
def test_valid_state_and_source_shape(proof, source):
    state = DeliveryEvidenceState(proof, source)
    assert state.proof is proof
    assert state.source is source


@pytest.mark.parametrize(("proof", "source"), [
    ("confirmed_live", EvidenceSource.AUTHORIZED_LIVE),
    (DeliveryProof.CONFIRMED_LIVE, "authorized_live"),
    (DeliveryProof.CONFIRMED_LIVE, EvidenceSource.FIXTURE),
    (DeliveryProof.CONFIRMED_LIVE, None),
    (DeliveryProof.CONFIRMED_FIXTURE, EvidenceSource.AUTHORIZED_LIVE),
    (DeliveryProof.CONFIRMED_FIXTURE, None),
    (DeliveryProof.SUBMITTED, EvidenceSource.FIXTURE),
    (DeliveryProof.SUBMITTED, EvidenceSource.AUTHORIZED_LIVE),
])
def test_reject_untyped_or_inconsistent_proof(proof, source):
    with pytest.raises(ValueError):
        DeliveryEvidenceState(proof, source)
