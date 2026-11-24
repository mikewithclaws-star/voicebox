"""Tests for dictation context awareness (Phase A).

The invariants that matter most here are the defensive ones: context is
optional, untrusted, and must never be able to break a dictation.
"""

import json

from backend.services.dictation_context import (
    MAX_TEXT_AFTER,
    MAX_TEXT_BEFORE,
    MAX_VOCABULARY_TERMS,
    DictationContext,
)


# --- Parsing -----------------------------------------------------------------


def test_absent_context_is_none():
    assert DictationContext.from_json(None) is None
    assert DictationContext.from_json("") is None


def test_malformed_json_is_treated_as_absent():
    """A dictation must never fail because its optional context did not parse."""
    assert DictationContext.from_json("{not json") is None
    assert DictationContext.from_json("[]") is None
    assert DictationContext.from_json("null") is None
    assert DictationContext.from_json('"a string"') is None


def test_empty_fields_yield_no_context():
    payload = json.dumps({"app_name": "", "text_before": "   ", "selected_text": None})
    assert DictationContext.from_json(payload) is None


def test_fields_round_trip():
    payload = json.dumps(
        {
            "app_name": "Slack",
            "bundle_id": "com.tinyspeck.slackmacgap",
            "text_before": "Hey ",
            "text_after": " thanks",
            "selected_text": "draft",
        }
    )
    context = DictationContext.from_json(payload)
    assert context is not None
    assert context.app_name == "Slack"
    assert context.text_before == "Hey"
    assert context.selected_text == "draft"
    assert not context.is_empty


def test_oversized_text_is_clipped_server_side():
    """The client truncates too, but it is a separate process — trust nothing."""
    payload = json.dumps({"text_before": "x" * 50_000, "text_after": "y" * 50_000})
    context = DictationContext.from_json(payload)
    assert context is not None
    assert len(context.text_before) == MAX_TEXT_BEFORE
    assert len(context.text_after) == MAX_TEXT_AFTER


def test_non_dict_payload_is_ignored():
    assert DictationContext.from_dict(None) is None
    assert DictationContext.from_dict([]) is None
    assert DictationContext.from_dict("nope") is None


# --- Vocabulary ---------------------------------------------------------------


def test_vocabulary_picks_up_proper_nouns_and_identifiers():
    context = DictationContext(
        app_name="Terminal",
        text_before="We deployed HireCockpit using kube-ctl and the ShipyardLabs account",
    )
    terms = context.vocabulary()
    assert "HireCockpit" in terms
    assert "ShipyardLabs" in terms
    assert "kube-ctl" in terms


def test_vocabulary_is_deduplicated_case_insensitively():
    context = DictationContext(text_before="GitHub github GITHUB GitHub")
    assert len(context.vocabulary()) == 1


def test_vocabulary_is_capped():
    """Whisper conditions on a short prefix; a long one crowds out the audio."""
    words = " ".join(f"Term{i}" for i in range(200))
    context = DictationContext(text_before=words)
    assert len(context.vocabulary()) <= MAX_VOCABULARY_TERMS


def test_vocabulary_skips_very_short_tokens():
    context = DictationContext(text_before="A I Go To")
    assert all(len(term) >= 3 for term in context.vocabulary())


def test_whisper_prompt_is_none_without_vocabulary():
    assert DictationContext(text_before="the and of").whisper_prompt() is None


def test_whisper_prompt_lists_terms():
    context = DictationContext(text_before="Deploying HireCockpit now")
    prompt = context.whisper_prompt()
    assert prompt is not None
    assert "HireCockpit" in prompt
