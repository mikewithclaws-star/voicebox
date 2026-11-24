"""Per-app dictation profiles.

Phase C of context awareness. Phase A tells the refiner *what* was on screen;
this tells it *how to write* for the app the speaker is dictating into. The same
sentence should land as a Slack message in Slack and as an email in Mail, and
the only thing that reliably distinguishes those is the app itself.

Keyed on bundle id rather than the display name: names are localised and users
rename apps, while `com.tinyspeck.slackmacgap` is stable.

Built-in defaults cover a handful of obvious cases so the feature does something
useful before anyone configures it; a user entry for the same bundle id replaces
the default outright rather than merging, because a half-overridden instruction
is harder to reason about than a replaced one.
"""

from __future__ import annotations

from dataclasses import dataclass

MAX_INSTRUCTION_LENGTH = 400
MAX_PROFILES = 32


@dataclass(frozen=True)
class AppProfile:
    """How to write when dictating into one app."""

    bundle_id: str
    label: str
    instruction: str

    def to_dict(self) -> dict:
        return {
            "bundle_id": self.bundle_id,
            "label": self.label,
            "instruction": self.instruction,
        }


# Deliberately few. Each one is a guess about tone that the user can overrule,
# and a long list of guesses is worse than a short list plus an easy override.
DEFAULT_PROFILES: tuple[AppProfile, ...] = (
    AppProfile(
        bundle_id="com.tinyspeck.slackmacgap",
        label="Slack",
        instruction=(
            "Write as a chat message: conversational, short sentences, no "
            "salutation or sign-off."
        ),
    ),
    AppProfile(
        bundle_id="com.apple.mail",
        label="Mail",
        instruction=(
            "Write as an email: complete sentences and standard punctuation. "
            "Do not invent a greeting or sign-off that was not spoken."
        ),
    ),
    AppProfile(
        bundle_id="com.apple.dt.Xcode",
        label="Xcode",
        instruction=(
            "Technical context. Preserve identifiers, casing and symbol names "
            "exactly as spoken; prefer code spelling over prose spelling."
        ),
    ),
    AppProfile(
        bundle_id="com.apple.Terminal",
        label="Terminal",
        instruction=(
            "Technical context. Preserve commands, flags and paths exactly; do "
            "not add punctuation that would change a command's meaning."
        ),
    ),
    AppProfile(
        bundle_id="com.apple.Notes",
        label="Notes",
        instruction="Write as a plain note: keep it close to what was said.",
    ),
)


def _clean(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    collapsed = " ".join(value.split())
    return collapsed[:limit]


def normalize(entries: list[dict] | None) -> list[AppProfile]:
    """Clean user-supplied profiles.

    Drops anything without both a bundle id and an instruction, de-duplicates by
    bundle id keeping the first, and caps the list. Invalid entries are skipped
    rather than raising: this arrives from a settings form.
    """
    if not entries:
        return []

    cleaned: list[AppProfile] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        bundle_id = _clean(entry.get("bundle_id"), 200).casefold()
        instruction = _clean(entry.get("instruction"), MAX_INSTRUCTION_LENGTH)
        if not bundle_id or not instruction:
            continue
        if bundle_id in seen:
            continue
        seen.add(bundle_id)
        label = _clean(entry.get("label"), 80) or bundle_id
        cleaned.append(AppProfile(bundle_id=bundle_id, label=label,
                                  instruction=instruction))
        if len(cleaned) >= MAX_PROFILES:
            break
    return cleaned


def resolve(bundle_id: str | None,
            custom: list[dict] | None = None) -> AppProfile | None:
    """The profile for an app, or None when there is nothing to say.

    A user entry for the same bundle id wins over the built-in default.
    """
    if not bundle_id:
        return None
    key = bundle_id.strip().casefold()
    if not key:
        return None

    for profile in normalize(custom):
        if profile.bundle_id == key:
            return profile
    for profile in DEFAULT_PROFILES:
        if profile.bundle_id.casefold() == key:
            return profile
    return None


def refinement_section(profile: AppProfile | None) -> str | None:
    """The block appended to the refinement prompt.

    Phrased as how to write, never as what to write — the base instructions
    forbid adding content the speaker did not say, and a tone instruction must
    not read as permission to pad.
    """
    if profile is None:
        return None
    return (
        f"Destination ({profile.label}):\n"
        f"{profile.instruction}\n"
        "This governs tone and formatting only. Never add, remove or invent "
        "content the speaker did not say."
    )
