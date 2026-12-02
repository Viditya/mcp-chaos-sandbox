import pytest

from private_chat_engine import analyze_export, parse_export, redact_text

def test_empty_and_wrong_input_are_rejected():
    with pytest.raises(ValueError): analyze_export('')
    with pytest.raises(TypeError): analyze_export(None)
    with pytest.raises(TypeError): parse_export(None)

def test_whatsapp_message_parsing_preserves_provenance():
    rows = parse_export(
        '21/05/19, 10:07 pm - Ami: café — नमस्ते\n'
        'blurred OCR noise without a timestamp\n'
        '22/05/19, 10:08 pm - Celine: [unclear]'
    )
    assert 'blurred OCR noise' in rows[0].text


def test_sensitive_terms_are_visible_text_labels_only():
    report = analyze_export('21/05/19, 10:07 pm - Ami: adult content')
    assert report['sensitivity']['scope'] == 'visible_text_only'
    assert report['inference_policy']['unwritten_events'] is False


def test_analysis_rejects_oversized_input_deterministically():
    with pytest.raises(ValueError):
        analyze_export('x' * 250001)
