"""What a report says about itself, as codes.

Caveats, reasons and suggestions used to be English sentences. A shop in Naples could not show
them, no schema could check what they said, and nothing but reading them told one from another. A
code says the same thing once, and whoever shows it to a person says it in their language. What
each code means is written in spec/03-matching.md; the names below are the schema's own, and a
test holds the two together.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

ZONES = frozenset(
    {
        "overall", "neck", "shoulders", "chest", "bust", "waist", "hip", "thigh", "calf",
        "sleeve_length", "arm_width", "inseam", "rise", "total_length", "foot_length",
        "foot_width",
    }
)

# Why a size among the alternatives was not a candidate.
ALREADY_RETURNED = "already_returned"
TOO_TIGHT = "too_tight_to_alter"
OUTSIDE_LIMIT = "outside_person_limit"
NOT_MEASURED = "not_measured"

# Why a line of the explanation has no judgement.
UNPUBLISHED = "garment_not_measured"
UNMEASURED = "body_not_measured"
FROM_HISTORY = "from_history"

# Every caveat, with the detail it carries, if any.
CAVEATS: dict[str, str | None] = {
    # Why no size is named, or where one comes from without measurements.
    "no_size_low_signal": None,
    "no_size_all_returned": None,
    "no_size_history_returned": None,
    "no_size_fits": "reasons",
    "no_history_for_brand": None,
    "no_history_for_garment": None,
    "history_other_size_system": None,
    # How far to trust the size.
    "low_confidence": None,
    "history_only": None,
    "measurements_estimated": None,
    "closest_size_only": None,
    "outside_generic_ease": None,
    "critical_zone_off": None,
    "returned_sizes_removed": "size_labels",
    "size_out_of_stock": None,
    # What the garment leaves unsaid.
    "garment_without_measurements": None,
    "critical_zones_not_published": "zones",
    "zones_not_published": "zones",
    "sizes_incomplete": "size_labels",
    "intended_ease_missing": None,
    "intended_ease_reversed": "zones",
    "stretch_missing": None,
    "tolerance_missing": None,
    "duplicate_size_labels": "size_labels",
    # What the profile leaves unsaid, or keeps private.
    "profile_without_usable_measurements": None,
    "profile_measurements_missing": None,
    "profile_measurements_unknown": "measurements",
    "zones_kept_private": None,
    "reasons_kept_private": None,
    # What the implementation cannot use.
    "garment_measurements_not_used": "measurements",
    "intended_ease_not_used": "zones",
    "critical_zones_not_supported": "zones",
    "no_critical_zones_for_category": None,
    "profile_version_newer": None,
    "garment_version_newer": None,
}

# What would make the next answer better.
SUGGESTIONS: dict[str, str | None] = {
    "add_measurements": "measurements",
    "remeasure": "measurements",
    "record_outcomes": None,
}

_NAME = re.compile(r"[a-z][a-z0-9_]*")


def is_zone(name: object) -> bool:
    """Whether a report can name this zone: one of the vocabulary, or an x_ extension."""
    return isinstance(name, str) and (
        name in ZONES or (name.startswith("x_") and is_measurement(name))
    )


def is_measurement(name: object) -> bool:
    """Whether a report can name this measurement, known here or not."""
    return isinstance(name, str) and _NAME.fullmatch(name) is not None


@dataclass(frozen=True)
class Notice:
    """One caveat or one suggestion: a code and, for the codes that have one, its detail."""

    code: str
    detail: tuple[str, ...] = ()

    def to_json(self) -> dict:
        name = CAVEATS.get(self.code) or SUGGESTIONS.get(self.code)
        return {"code": self.code, name: list(self.detail)} if name else {"code": self.code}


def about_names(code: str, names: Iterable[str]) -> list[Notice]:
    """The notice about these names, or none if there are none to give.

    A name no report can carry, a zone the vocabulary does not have or a measurement written
    "Chest width", comes only from a file nobody validated. It is left out, so that the report
    stays one the schema accepts, and ignored_keys tells whoever holds the file.
    """
    nameable = is_zone if CAVEATS.get(code) == "zones" else is_measurement
    kept = tuple(name for name in names if nameable(name))
    return [Notice(code, kept)] if kept else []
