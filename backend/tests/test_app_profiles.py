"""Tests for per-app dictation profiles (Phase C)."""

from backend.services.app_profiles import (
    DEFAULT_PROFILES,
    MAX_INSTRUCTION_LENGTH,
    MAX_PROFILES,
    AppProfile,
    normalize,
    refinement_section,
    resolve,
)
from backend.services.dictation_context import DictationContext
from backend.services.refinement import RefinementFlags, build_refinement_prompt


# --- Built-in defaults ----------------------------------------------------------


def test_defaults_are_keyed_on_bundle_id_not_name():
    """Display names are localised and renameable; bundle ids are not."""
    for profile in DEFAULT_PROFILES:
        assert "." in profile.bundle_id
        assert profile.instruction


def test_default_bundle_ids_are_unique():
    ids = [p.bundle_id.casefold() for p in DEFAULT_PROFILES]
    assert len(set(ids)) == len(ids)


def test_a_known_app_resolves():
    profile = resolve("com.tinyspeck.slackmacgap")
    assert profile is not None
    assert profile.label == "Slack"


def test_bundle_id_matching_ignores_case():
    assert resolve("COM.APPLE.MAIL") is not None


def test_an_unknown_app_resolves_to_nothing():
    assert resolve("com.example.unknown") is None


def test_absent_bundle_id_resolves_to_nothing():
    assert resolve(None) is None
    assert resolve("") is None
    assert resolve("   ") is None


# --- User overrides --------------------------------------------------------------


def test_a_user_entry_beats_the_built_in_default():
    custom = [{
        "bundle_id": "com.tinyspeck.slackmacgap",
        "label": "Slack (mine)",
        "instruction": "Terse. No greetings ever.",
    }]
    profile = resolve("com.tinyspeck.slackmacgap", custom)
    assert profile.label == "Slack (mine)"
    assert "Terse" in profile.instruction


def test_a_user_entry_can_add_an_unknown_app():
    custom = [{"bundle_id": "com.example.crm", "label": "CRM",
               "instruction": "Formal, third person."}]
    assert resolve("com.example.crm", custom).label == "CRM"


# --- Normalising -----------------------------------------------------------------


def test_entries_without_an_instruction_are_dropped():
    assert normalize([{"bundle_id": "com.a.b", "label": "A"}]) == []


def test_entries_without_a_bundle_id_are_dropped():
    assert normalize([{"instruction": "Be terse."}]) == []


def test_non_dict_entries_are_ignored():
    assert normalize(["nope", 42, None, {"bundle_id": "com.a.b",
                                         "instruction": "Be terse."}]) != []


def test_duplicate_bundle_ids_keep_the_first():
    entries = [
        {"bundle_id": "com.a.b", "instruction": "first"},
        {"bundle_id": "COM.A.B", "instruction": "second"},
    ]
    cleaned = normalize(entries)
    assert len(cleaned) == 1
    assert cleaned[0].instruction == "first"


def test_label_defaults_to_the_bundle_id():
    assert normalize([{"bundle_id": "com.a.b", "instruction": "x y"}])[0].label == "com.a.b"


def test_long_instructions_are_truncated():
    entry = [{"bundle_id": "com.a.b", "instruction": "x" * 5000}]
    assert len(normalize(entry)[0].instruction) == MAX_INSTRUCTION_LENGTH


def test_the_list_is_capped():
    entries = [{"bundle_id": f"com.a.{i}", "instruction": "x y"} for i in range(200)]
    assert len(normalize(entries)) == MAX_PROFILES


def test_empty_input_is_empty():
    assert normalize(None) == []
    assert normalize([]) == []


# --- Refinement section -----------------------------------------------------------


def test_section_is_none_without_a_profile():
    assert refinement_section(None) is None


def test_section_governs_tone_not_content():
    """A tone instruction must not read as permission to pad the transcript."""
    section = refinement_section(AppProfile("com.a.b", "App", "Be terse."))
    assert "Be terse." in section
    lowered = section.lower()
    assert "tone and formatting only" in lowered
    assert "never add" in lowered


def test_section_names_the_destination():
    section = refinement_section(resolve("com.apple.mail"))
    assert "Mail" in section


# --- Reaching the prompt -----------------------------------------------------------


def test_profile_reaches_the_refinement_prompt():
    flags = RefinementFlags()
    context = DictationContext(app_name="Slack",
                               bundle_id="com.tinyspeck.slackmacgap")
    prompt = build_refinement_prompt(flags, context)
    assert "chat message" in prompt.lower()


def test_an_unknown_app_leaves_the_prompt_unchanged():
    """Additive, like the rest: an unrecognised app must add nothing."""
    flags = RefinementFlags()
    known = DictationContext(bundle_id="com.example.nothing", app_name="Nothing")
    with_unknown = build_refinement_prompt(flags, known)
    # The app name still appears via the context block, but no destination
    # section should.
    assert "Destination (" not in with_unknown


def test_profiles_compose_with_vocabulary_and_context():
    flags = RefinementFlags()
    context = DictationContext(app_name="Mail", bundle_id="com.apple.mail",
                               text_before="Dear Sam,")
    prompt = build_refinement_prompt(flags, context, vocabulary=["HireCockpit"])
    assert "Destination (Mail)" in prompt
    assert "HireCockpit" in prompt
    assert "Dear Sam," in prompt


def test_tone_rules_precede_the_untrusted_context():
    """Every instruction must be established before untrusted text appears."""
    flags = RefinementFlags()
    context = DictationContext(app_name="Mail", bundle_id="com.apple.mail",
                               text_before="SOME UNTRUSTED TEXT")
    prompt = build_refinement_prompt(flags, context)
    assert prompt.index("Destination (Mail)") < prompt.index("SOME UNTRUSTED TEXT")
