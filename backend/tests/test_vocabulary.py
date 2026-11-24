"""Tests for the personal vocabulary (Phase B).

The list is user-typed, so the defensive cases matter: pasted junk, duplicates
in different casing, and entries long enough to crowd out Whisper's audio
conditioning.
"""

from backend.services.dictation_context import DictationContext
from backend.services.refinement import RefinementFlags, build_refinement_prompt
from backend.services.vocabulary import (
    MAX_TERMS,
    merge_with_context,
    normalize,
    refinement_section,
    whisper_prompt,
)


# --- Normalising ---------------------------------------------------------------


def test_empty_input_is_empty():
    assert normalize(None) == []
    assert normalize([]) == []


def test_whitespace_is_trimmed_and_collapsed():
    assert normalize(["  GitHub  ", "Hire   Cockpit"]) == ["GitHub", "Hire Cockpit"]


def test_blanks_are_dropped():
    assert normalize(["", "   ", "GitHub"]) == ["GitHub"]


def test_duplicates_are_removed_case_insensitively_keeping_first_spelling():
    # The first spelling wins: that is the casing the user typed.
    assert normalize(["GitHub", "github", "GITHUB"]) == ["GitHub"]


def test_order_is_preserved():
    terms = ["Zebra", "Apple", "Mango"]
    assert normalize(terms) == terms


def test_real_identifiers_survive():
    terms = ["kube-ctl", "O'Brien", "c++", "@jamiepine", "voicebox.sh", "Qwen3-TTS"]
    assert normalize(terms) == terms


def test_pasted_junk_is_rejected():
    # A field someone pasted a sentence or markup into.
    junk = ["<script>alert(1)</script>", "a, b, c", "line\nbreak", "tab\tsep"]
    assert normalize(junk) == []


def test_single_characters_are_dropped():
    assert normalize(["a", "I", "ok"]) == ["ok"]


def test_overlong_terms_are_dropped():
    assert normalize(["x" * 500]) == []


def test_the_list_is_capped():
    assert len(normalize([f"Term{i}" for i in range(500)])) == MAX_TERMS


def test_non_strings_are_ignored():
    assert normalize(["GitHub", None, 42, {"a": 1}]) == ["GitHub"]


# --- Merging with on-screen context --------------------------------------------


def test_the_users_own_list_comes_first():
    """They maintain it because those words keep coming out wrong."""
    merged = merge_with_context(["HireCockpit"], ["Slack", "Safari"])
    assert merged[0] == "HireCockpit"


def test_merge_deduplicates_across_sources():
    merged = merge_with_context(["GitHub"], ["github", "Slack"])
    assert merged == ["GitHub", "Slack"]


def test_merge_respects_the_limit():
    merged = merge_with_context([f"A{i}" for i in range(40)],
                                [f"B{i}" for i in range(40)],
                                limit=10)
    assert len(merged) == 10
    # The cap must not starve the user's list in favour of screen scrapings.
    assert all(term.startswith("A") for term in merged)


def test_merge_handles_either_side_being_empty():
    assert merge_with_context(None, ["Slack"]) == ["Slack"]
    assert merge_with_context(["GitHub"], None) == ["GitHub"]
    assert merge_with_context(None, None) == []


def test_merge_feeds_the_same_shape_context_produces():
    context = DictationContext(app_name="Slack", text_before="Deploying HireCockpit")
    merged = merge_with_context(["Qwen3-TTS"], context.vocabulary())
    assert merged[0] == "Qwen3-TTS"
    assert "HireCockpit" in merged


# --- Whisper hint ---------------------------------------------------------------


def test_whisper_prompt_is_none_when_empty():
    assert whisper_prompt([]) is None
    assert whisper_prompt(None) is None


def test_whisper_prompt_lists_the_terms():
    prompt = whisper_prompt(["GitHub", "HireCockpit"])
    assert "GitHub" in prompt and "HireCockpit" in prompt


# --- Refinement section ----------------------------------------------------------


def test_refinement_section_is_none_when_empty():
    assert refinement_section([]) is None
    assert refinement_section(None) is None


def test_refinement_section_forbids_inserting_unsaid_words():
    """The base prompt forbids adding content; this must not read as a licence."""
    section = refinement_section(["GitHub"])
    assert "never insert" in section.lower()
    assert "GitHub" in section


def test_vocabulary_reaches_the_refinement_prompt():
    flags = RefinementFlags()
    plain = build_refinement_prompt(flags)
    with_vocab = build_refinement_prompt(flags, vocabulary=["HireCockpit"])
    assert "HireCockpit" in with_vocab
    assert len(with_vocab) > len(plain)


def test_no_vocabulary_leaves_the_prompt_untouched():
    """Additive, like context: absent vocabulary must change nothing."""
    flags = RefinementFlags()
    assert build_refinement_prompt(flags, vocabulary=[]) == build_refinement_prompt(flags)
    assert build_refinement_prompt(flags, vocabulary=None) == build_refinement_prompt(flags)


def test_vocabulary_and_context_compose():
    flags = RefinementFlags()
    context = DictationContext(app_name="Slack", text_before="ship it")
    prompt = build_refinement_prompt(flags, context, vocabulary=["HireCockpit"])
    assert "HireCockpit" in prompt
    assert "Slack" in prompt
