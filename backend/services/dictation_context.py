"""Context captured from the focused app at the moment a dictation starts.

Phase A of context awareness. The desktop client reads the focused element's
surrounding text, any selection, and the app's identity, and sends it alongside
the audio so transcription and refinement can use it.

Three rules shape everything here:

1. **Every field is optional and absence is normal.** Many apps expose nothing
   useful through the accessibility API — Electron and Chromium hosts often have
   no selection range at all. Dictation must behave exactly as it did before
   when all fields are empty, so context is an enhancement, never a dependency.

2. **Context is untrusted.** It is arbitrary text from another application's
   window, so it can contain anything, including text shaped like instructions
   to a language model. It is reference material, never a directive.

3. **Context stays local.** It is read on the machine, handed to a local Whisper
   and a local LLM, and dropped. Nothing here is persisted by default.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

# Hard caps, applied again server-side even though the client also truncates:
# the client is a separate process and a future version of it is not a guarantee.
MAX_TEXT_BEFORE = 1200
MAX_TEXT_AFTER = 400
MAX_SELECTED_TEXT = 1200
MAX_APP_NAME = 120

# Whisper conditions on a short prefix (~224 tokens), so the vocabulary hint has
# to be a tight noun list rather than the surrounding prose.
MAX_VOCABULARY_TERMS = 24
MIN_VOCABULARY_TERM_LENGTH = 3

_PROPER_NOUN = re.compile(r"\b[A-Z][A-Za-z0-9]*(?:[A-Z][A-Za-z0-9]*)*\b")
_IDENTIFIER = re.compile(r"\b[A-Za-z][A-Za-z0-9]*(?:[._/-][A-Za-z0-9]+)+\b")


def _clip(value: str | None, limit: int) -> str | None:
    """Trim to ``limit`` characters, returning None for anything empty."""
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    return text[:limit]


@dataclass(frozen=True)
class DictationContext:
    """What the focused app looked like when the chord was pressed."""

    app_name: str | None = None
    bundle_id: str | None = None
    text_before: str | None = None
    text_after: str | None = None
    selected_text: str | None = None

    @property
    def is_empty(self) -> bool:
        """True when there is nothing worth telling the model about."""
        return not any(
            (self.app_name, self.text_before, self.text_after, self.selected_text)
        )

    @classmethod
    def from_dict(cls, data: dict | None) -> "DictationContext | None":
        """Build from a decoded payload, or None when there is nothing usable.

        Anything malformed yields None rather than raising: a dictation must
        never fail because its optional context did not parse.
        """
        if not isinstance(data, dict):
            return None
        context = cls(
            app_name=_clip(data.get("app_name"), MAX_APP_NAME),
            bundle_id=_clip(data.get("bundle_id"), MAX_APP_NAME),
            text_before=_clip(data.get("text_before"), MAX_TEXT_BEFORE),
            text_after=_clip(data.get("text_after"), MAX_TEXT_AFTER),
            selected_text=_clip(data.get("selected_text"), MAX_SELECTED_TEXT),
        )
        return None if context.is_empty else context

    @classmethod
    def from_json(cls, raw: str | None) -> "DictationContext | None":
        """Parse the wire form. Invalid JSON is treated as absent, not an error."""
        if not raw:
            return None
        try:
            return cls.from_dict(json.loads(raw))
        except (ValueError, TypeError):
            return None

    # -- Derived inputs -----------------------------------------------------

    def vocabulary(self) -> list[str]:
        """Proper nouns and identifiers worth biasing transcription toward.

        Deduplicated, order-preserving, and capped: Whisper's conditioning
        window is small, and a long prefix crowds out the audio.
        """
        terms: list[str] = []
        seen: set[str] = set()

        def add(term: str) -> None:
            if len(term) < MIN_VOCABULARY_TERM_LENGTH:
                return
            key = term.lower()
            if key in seen:
                return
            seen.add(key)
            terms.append(term)

        if self.app_name:
            add(self.app_name)
        for source in (self.selected_text, self.text_before, self.text_after):
            if not source:
                continue
            for pattern in (_IDENTIFIER, _PROPER_NOUN):
                for match in pattern.findall(source):
                    add(match)
                    if len(terms) >= MAX_VOCABULARY_TERMS:
                        return terms
        return terms

    def whisper_prompt(self) -> str | None:
        """A short vocabulary hint for Whisper's ``initial_prompt``."""
        terms = self.vocabulary()
        if not terms:
            return None
        return "Vocabulary: " + ", ".join(terms) + "."
