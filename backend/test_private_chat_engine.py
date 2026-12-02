import time

import pytest

from private_chat_engine import MAX_INPUT_CHARS, analyze_export, parse_export, redact_text

def test_empty_and_wrong_input_are_rejected():
    with pytest.raises(ValueError): analyze_export('')
    with pytest.raises(TypeError): analyze_export(None)
    with pytest.raises(TypeError): parse_export(None)

def test_whatsapp_message_parsing_preserves_provenance():
    rows = parse_export('21/05/19, 10:07 pm - Ami: Meerut OYO pe lelo..\n21/05/19, 10:08 pm - Akrati Tyagi: Ddn to mil jaate hoge?')
    assert len(rows) == 2
    assert rows[0].sender == 'Ami'
    assert rows[0].date == '21/05/19'
    assert rows[0].time == '10:07 pm'
    assert rows[0].line_number == 1

def test_multiline_ocr_or_export_message_is_joined_to_previous_message():
    rows = parse_export('21/05/19, 10:07 pm - Ami: Meerut OYO pe\nle lo..\n21/05/19, 10:08 pm - Akrati Tyagi: Ddn')
    assert len(rows) == 2
    assert rows[0].text == 'Meerut OYO pe\nle lo..'

@pytest.mark.parametrize(('text', 'category'), [
    ('Going to Rishikesh', 'travel'),
    ('Yesterday’s Mussoorie', 'travel'),
    ('Nanitaal and Shimla', 'travel'),
    ('Meerut OYO pe lelo', 'stay_or_room'),
    ('Room pe aa jaana', 'stay_or_room'),
    ('2 whatsapp chlana', 'secrecy_or_deletion'),
    ('new memory card me save rakho', 'secrecy_or_deletion'),
    ('Miss you, Mussoorie ki yaad', 'relationship_language'),
    ('<Media omitted> bheji di pic', 'media'),
    ('phone number pe call karna', 'contact_or_phone'),
])
def test_known_chat_scenarios_are_categorized(text, category):
    report = analyze_export(f'21/05/19, 10:07 pm - Ami: {text}')
    assert report['category_counts'].get(category, 0) >= 1

def test_hindi_and_ocr_variants_are_supported():
    report = analyze_export('19/12/18, 10:29 pm - Ami: Mussoorie Shimla Nanitaal\n27/05/18, 8:22 am - Ami: Mussoorie ki yd agyi')
    terms = {item['term'] for item in report['top_terms']}
    assert {'mussoorie', 'shimla', 'nanitaal'} <= terms

def test_participant_counts_and_date_span_are_deterministic():
    report = analyze_export('01/01/18, 1:00 pm - Ami: hello\n02/01/18, 2:00 pm - Ami: OYO\n02/01/18, 3:00 pm - Celine: room')
    assert report['messages_parsed'] == 3
    assert report['date_span'] == {'first': '01/01/18', 'last': '02/01/18'}
    assert report['participants'][0] == {'name': 'Ami', 'message_count': 2}

def test_default_and_bounded_top_terms():
    report = analyze_export('21/05/19, 10:07 pm - Ami: OYO hotel room call phone love pic', top_terms=3)
    assert len(report['top_terms']) <= 3
    with pytest.raises(ValueError): analyze_export('21/05/19, 10:07 pm - Ami: OYO', top_terms=0)
    with pytest.raises(ValueError): analyze_export('21/05/19, 10:07 pm - Ami: OYO', top_terms=101)

def test_offline_and_inference_policy_contract_is_explicit():
    report = analyze_export('21/05/19, 10:07 pm - Ami: OYO pe lelo')
    assert report['mode'] == 'local_deterministic'
    assert report['api_calls'] == 0
    assert report['inference_policy']['direct_text_evidence'] is True
    assert report['inference_policy']['photo_or_ocr_provenance_required'] is True
    assert report['inference_policy']['identity_inference'] is False
    assert report['inference_policy']['consent_inference'] is False
    assert report['inference_policy']['sexual_activity_inference'] is False
    assert report['inference_policy']['unwritten_events'] is False

def test_redaction_removes_phone_and_email_but_keeps_chat_structure():
    text = '21/05/19, 10:07 pm - Ami: call 9650117110 or test@example.com'
    clean = redact_text(text)
    assert '9650117110' not in clean
    assert 'test@example.com' not in clean
    assert '[PHONE_REDACTED]' in clean
    assert '[EMAIL_REDACTED]' in clean
    assert '21/05/19' in clean

def test_no_false_phone_redaction_for_short_numbers():
    assert redact_text('OTP 123456') == 'OTP 123456'

def test_media_omitted_is_evidence_of_media_marker_only():
    report = analyze_export('15/05/18, 11:33 am - Ami: <Media omitted>')
    assert report['category_counts'].get('media', 0) == 1
    assert report['inference_policy']['unwritten_events'] is False

def test_sensitive_markers_are_classified_without_crashing_or_inference():
    report = analyze_export(
        '21/05/19, 10:07 pm - Ami: explicit NSFW text marker'
    )
    assert report['status'] == 'processed'
    assert report['sensitivity'] == {
        'sensitive_content_detected': True,
        'labels': ['sensitive_text_marker'],
        'message_count': 1,
        'scope': 'visible_text_only',
    }
    assert report['api_calls'] == 0
    assert report['inference_policy']['identity_inference'] is False
    assert report['inference_policy']['consent_inference'] is False
    assert report['inference_policy']['sexual_activity_inference'] is False


def test_unicode_normalization_and_malformed_ocr_noise_do_not_break_processing():
    report = analyze_export(
        '21/05/19, 10:07 pm - Ami: café — नमस्ते\n'
        'blurred OCR noise without a timestamp\n'
        '22/05/19, 10:08 pm - Celine: [unclear]'
    )
    assert report['status'] == 'processed'
    assert report['messages_parsed'] == 2
    assert report['participants'][0]['name'] == 'Ami'
    assert 'blurred OCR noise' in report['evidence'][0]['message']['text'] or report['messages_parsed'] == 2


def test_sensitive_terms_are_visible_text_labels_only():
    report = analyze_export('21/05/19, 10:07 pm - Ami: adult content')
    assert report['sensitivity']['scope'] == 'visible_text_only'
    assert report['inference_policy']['unwritten_events'] is False


def test_analysis_rejects_oversized_input_deterministically():
    with pytest.raises(ValueError):
        analyze_export('x' * (MAX_INPUT_CHARS + 1))


def test_redaction_scales_for_long_text_without_email_addresses():
    source = 'x' * 20_000_000
    started = time.perf_counter()
    assert redact_text(source) == source
    assert time.perf_counter() - started < 5


def test_sensitive_markers_are_classified_without_crashing_or_inference():
    report = analyze_export(
        '21/05/19, 10:07 pm - Ami: explicit NSFW text marker'
    )
    assert report['status'] == 'processed'
    assert report['sensitivity'] == {
        'sensitive_content_detected': True,
        'labels': ['sensitive_text_marker'],
        'message_count': 1,
        'scope': 'visible_text_only',
    }
    assert report['api_calls'] == 0
    assert report['inference_policy']['identity_inference'] is False
    assert report['inference_policy']['consent_inference'] is False
    assert report['inference_policy']['sexual_activity_inference'] is False


def test_unicode_normalization_and_malformed_ocr_noise_do_not_break_processing():
    source = (
        '21/05/19, 10:07 pm - Ami: café — नमस्ते\n'
        'blurred OCR noise without a timestamp\n'
        '22/05/19, 10:08 pm - Celine: [unclear]'
    )
    report = analyze_export(source)
    assert report['status'] == 'processed'
    assert report['messages_parsed'] == 2
    assert report['participants'][0]['name'] == 'Ami'
    rows = parse_export(source)
    assert 'blurred OCR noise' in rows[0].text


def test_sensitive_terms_are_visible_text_labels_only():
    report = analyze_export('21/05/19, 10:07 pm - Ami: adult content')
    assert report['sensitivity']['scope'] == 'visible_text_only'
    assert report['inference_policy']['unwritten_events'] is False


def test_analysis_rejects_oversized_input_deterministically():
    with pytest.raises(ValueError):
        analyze_export('x' * (MAX_INPUT_CHARS + 1))


def test_bracketed_exports_and_hyphen_dates_are_supported():
    rows = parse_export('[02-01-19, 10:07 pm] - Ami: OYO')
    assert len(rows) == 1
    assert rows[0].date == '02/01/19'
    assert rows[0].sender == 'Ami'


def test_date_span_is_chronological_not_lexicographic():
    report = analyze_export(
        '10/12/19, 10:07 pm - Ami: hello\n'
        '02/01/20, 10:08 pm - Ami: hello'
    )
    assert report['date_span'] == {'first': '10/12/19', 'last': '02/01/20'}


def test_parse_quality_surfaces_ignored_preamble_lines():
    report = analyze_export(
        'Chat exported from WhatsApp\n'
        '21/05/19, 10:07 pm - Ami: hello\n'
        'OCR continuation'
    )
    assert report['parse_quality']['ignored_lines'] == 1
    assert report['parse_quality']['continuation_lines'] == 1
    assert report['parse_quality']['warning']


def test_term_matching_avoids_embedded_word_false_positives():
    report = analyze_export('21/05/19, 10:07 pm - Ami: phonebook')
    assert report['category_counts'].get('contact_or_phone', 0) == 0


def test_redaction_handles_spaced_indian_phone_numbers():
    clean = redact_text('call +91 96501 17110')
    assert '96501 17110' not in clean
    assert '[PHONE_REDACTED]' in clean
