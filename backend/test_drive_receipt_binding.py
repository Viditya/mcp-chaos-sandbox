from dataclasses import replace

import pytest

from backend.drive_delivery_evidence import (
    DeliveryIntent, DeliveryProof, EvidenceSource, IndexObservation,
    ProviderObservation, verify_fixture_receipt,
)


BYTES, TEXT = "a" * 64, "b" * 64
INTENT = DeliveryIntent("run", "operation", "account", "folder", BYTES, "namespace", "doc", TEXT)
PROVIDER = ProviderObservation(EvidenceSource.FIXTURE, "operation", "account", "folder", "file", BYTES)
INDEX = IndexObservation("run", "operation", "file", BYTES, "namespace", "doc", TEXT)


def test_matching_fixture_confirms_without_equating_source_bytes_and_indexed_text():
    assert BYTES != TEXT
    state = verify_fixture_receipt(INTENT, PROVIDER, INDEX)
    assert state.proof is DeliveryProof.CONFIRMED_FIXTURE
    assert state.source is EvidenceSource.FIXTURE


@pytest.mark.parametrize("field,value", [
    ("operation_id", "another-operation"),
    ("account_id", "another-account"),
    ("folder_id", "another-folder"),
    ("object_id", "another-file"),
    ("object_id", ""),
    ("source_sha256", TEXT),
    ("source", EvidenceSource.AUTHORIZED_LIVE),
    ("source", "fixture"),
])
def test_wrong_provider_observation_stays_unknown(field, value):
    assert verify_fixture_receipt(
        INTENT, replace(PROVIDER, **{field: value}), INDEX,
    ).proof is DeliveryProof.UNKNOWN


@pytest.mark.parametrize("field,value", [
    ("run_id", "another-run"),
    ("operation_id", "another-operation"),
    ("object_id", "another-file"),
    ("source_sha256", TEXT),
    ("index_namespace", "another-namespace"),
    ("document_id", "another-document"),
    ("indexed_text_sha256", BYTES),
])
def test_wrong_index_observation_stays_unknown(field, value):
    assert verify_fixture_receipt(
        INTENT, PROVIDER, replace(INDEX, **{field: value}),
    ).proof is DeliveryProof.UNKNOWN


@pytest.mark.parametrize("provider,index", [(None, INDEX), (PROVIDER, None), (None, None)])
def test_incomplete_observations_stay_unknown(provider, index):
    assert verify_fixture_receipt(INTENT, provider, index).proof is DeliveryProof.UNKNOWN


def test_invalid_digest_stays_unknown_even_when_all_inputs_agree():
    assert verify_fixture_receipt(
        replace(INTENT, source_sha256="bad"),
        replace(PROVIDER, source_sha256="bad"),
        replace(INDEX, source_sha256="bad"),
    ).proof is DeliveryProof.UNKNOWN
