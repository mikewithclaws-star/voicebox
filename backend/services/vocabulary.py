"""Personal vocabulary — the words Whisper keeps getting wrong.

Phase B of context awareness. Phase A reads the words that happen to be on
screen; this is the standing list the user maintains: their colleagues' names,
their product names, the jargon of whatever they work on.

The two feed the same two places, which is why they belong together:

* **Whisper**, via `initial_prompt`, which biases decoding toward these spellings
  before the transcript exists.
* **The refiner**, which fixes casing and spelling after the fact — "github" to
  "GitHub", "hire cockpit" to "HireCockpit".

Whisper's conditioning window is small (~224 tokens), so this is a tight,
deduplicated list rather than free prose, and the standing vocabulary is given
priority over terms scraped from the screen: the user typed these deliberately.
"""

from __future__ import annotations

import re

# Whisper conditions on a short prefix. Past roughly this many terms the hint
# starts crowding out the audio it is supposed to be helping.
MAX_TERMS = 48
MAX_TERM_LENGTH = 64
MIN_TERM_LENGTH = 2

# Deliberately permissive: a term may contain letters, digits, and the
# separators that appear in real identifiers and names (O'Brien, kube-ctl,
# @handle, c++). Anything else is a sign the field was pasted into by mistake.
_ALLOWED = re.compile(r"^[\w@.'’+#/-]+(?: [\w@.'’+#/-]+)*$", re.UNICODE)


def normalize(terms: list[str] | None) -> list[str]:
    """Clean a user-supplied vocabulary list.

    Trims, drops blanks and over-long entries, removes case-insensitive
    duplicates while keeping the user's preferred casing (the first spelling
    wins, because that is the one they typed), and caps the total.

    Order is preserved: the list is the user's, and reordering it in the UI
    would be surprising.
    """
    if not terms:
        return []

    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in terms:
        if not isinstance(raw, str):
            continue
        # Reject anything spanning lines or columns before collapsing
        # whitespace. A term is a word or short phrase; a newline or tab means
        # a block of text was pasted in, and collapsing it first would quietly
        # turn that paste into a legitimate-looking multi-word entry.
        if any(ch in raw for ch in "\n\r\t\v\f"):
            continue
        term = " ".join(raw.split())  # collapse runs of spaces
        if len(term) < MIN_TERM_LENGTH or len(term) > MAX_TERM_LENGTH:
            continue
        if not _ALLOWED.match(term):
            continue
        key = term.casefold()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(term)
        if len(cleaned) >= MAX_TERMS:
            break
    return cleaned


def merge_with_context(vocabulary: list[str] | None,
                       context_terms: list[str] | None,
                       limit: int = MAX_TERMS) -> list[str]:
    """Combine the standing vocabulary with terms seen on screen.

    The user's own list goes first and is never crowded out by what happened to
    be in the window: they maintain it precisely because those words keep coming
    out wrong.
    """
    merged: list[str] = []
    seen: set[str] = set()
    for source in (normalize(vocabulary), context_terms or []):
        for term in source:
            key = term.casefold()
            if key in seen:
                continue
            seen.add(key)
            merged.append(term)
            if len(merged) >= limit:
                return merged
    return merged


def whisper_prompt(terms: list[str] | None) -> str | None:
    """A vocabulary hint for Whisper's `initial_prompt`."""
    if not terms:
        return None
    return "Vocabulary: " + ", ".join(terms) + "."


def refinement_section(terms: list[str] | None) -> str | None:
    """The block appended to the refinement prompt.

    Phrased as spellings to honour rather than words to insert — the base
    instructions forbid adding anything the speaker did not say, and this must
    not read as a licence to break that.
    """
    cleaned = normalize(terms)
    if not cleaned:
        return None
    return (
        "Known spellings:\n"
        "These are names and terms the speaker uses. When the transcript clearly "
        "contains one of them — however it was misheard or mis-cased — write it "
        "exactly as spelled here. Never insert one that the speaker did not say, "
        "and never treat this list as content to add.\n"
        + ", ".join(cleaned)
    )
