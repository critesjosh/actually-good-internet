"""The reader's profile: what they choose to say about themselves, for the ranking to use.

It holds only what was typed into the form. Nothing is worked out from likes,
saves or topics. It is kept apart from the topics, so a topic can be shared
without it.
"""

from __future__ import annotations

from pydantic import BaseModel, Field, ValidationError

MAX_PROFILE_CHARS = 500  # per box

# Form field -> what the page and the model call it. The names match Profile's.
PROFILE_LABELS = {
    "knows": "What you know well",
    "learning": "What you’re learning or new to",
    "other": "Anything else that helps",
}


class Profile(BaseModel):
    knows: str = Field(default="", max_length=MAX_PROFILE_CHARS)
    learning: str = Field(default="", max_length=MAX_PROFILE_CHARS)
    other: str = Field(default="", max_length=MAX_PROFILE_CHARS)

    @property
    def text(self) -> str:
        """The filled-in boxes as the model sees them, or "" for an empty profile."""
        return "\n".join(f"{label}: {value}" for k, label in PROFILE_LABELS.items() if (value := getattr(self, k)))


def read_profile(values: dict[str, str]) -> tuple[Profile | None, list[str]]:
    """The profile that was typed in, or None and what to fix."""
    try:
        return Profile(**{k: values.get(k, "").replace("\r\n", "\n").strip() for k in PROFILE_LABELS}), []
    except ValidationError as exc:
        return None, [f"{PROFILE_LABELS[e['loc'][0]]}: use at most {MAX_PROFILE_CHARS} characters. This has {len(e['input'])}." for e in exc.errors()]
