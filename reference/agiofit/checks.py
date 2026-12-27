"""What this implementation refuses to read, and what it reads past.

It is not a validator: the schemas say what a valid document is, and any JSON Schema 2020-12
validator applies them. A file nobody validated can reach it all the same, and three mistakes used
to pass without a word: a number no measurement can have, an entry of never_share that names
nothing, and a misspelled key. The first two change the answer or what leaves with it, so they
stop it. The third is told to whoever runs the command, and to nobody else.

The limits and the keys below are the schemas' own, written out by hand so that this package keeps
no dependency. Tests hold the two to the same verdict.
"""

from __future__ import annotations

import math
import re
from typing import Callable

from .codes import is_measurement, is_zone
from .mapping import KNOWN_BODY_KEYS, MAPPED_ZONES, ZONE_MAPPINGS

SCHEMA_VERSION = "0.3.0"


class UnreadableNumber(ValueError):
    """Raised when a number the calculation reads is not one it can be.

    A confidence of 5 made an answer surer than a confidence of 1. A chest that is NaN, which
    Python's json reads, was compared with nothing and left the answer as sure as before. A length
    in "inches" was read as centimetres. The error names the field and not the number, because an
    error can end up in a log, and a number here can be a body measurement.
    """


class UnreadableDisclosureDefaults(ValueError):
    """Raised when what the person wrote about sharing cannot be read.

    never_share: ["chest"] names nothing, since the measurement is chest_circumference. The schema
    refuses it, and in a file nobody validated it kept nothing back: the judgement of the chest
    left from `explained` up and its ease from `scoped`. The report cannot warn of it: the verifier
    would learn what the person keeps private. Refusing tells whoever holds the profile, and the
    message is for them alone.
    """


# --------------------------------------------------------------------------- numbers

_Limit = tuple[Callable[[float], bool], str]
_ANY: _Limit = (lambda number: True, "a number")
_ABOVE_ZERO: _Limit = (lambda number: number > 0, "a number above 0")
_NOT_NEGATIVE: _Limit = (lambda number: number >= 0, "a number, 0 or more")
_SHARE: _Limit = (lambda number: 0 <= number <= 1, "a number from 0 to 1")


def _is_number(value: object) -> bool:
    """Whether a value is a number in JSON: true is not one, and neither are NaN and infinity."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _wrong_numbers(holder: dict, where: str, **limits: _Limit) -> list[str]:
    """The fields of one object that are not within their limits. One left out is not wrong."""
    return [
        f"{where}.{key} is not {wanted}"
        for key, (allowed, wanted) in limits.items()
        if key in holder and not (_is_number(holder[key]) and allowed(holder[key]))
    ]


def _wrong_length(holder: dict, where: str, *required: str, **limits: _Limit) -> list[str]:
    """The same for an object that carries a unit, which is wrong without its required fields."""
    if not isinstance(holder, dict):
        return [f"{where} is not an object"]
    missing = [f"{where}.{key} is missing" for key in required if key not in holder]
    wrong_unit = [] if holder.get("unit") in ("cm", "in") else [f"{where}.unit is not cm or in"]
    return missing + _wrong_numbers(holder, where, **limits) + wrong_unit


def check_numbers(profile: dict, garment: dict) -> None:
    """Refuse a number the calculation reads and cannot use, in either document.

    Read are the measurements this implementation knows, on both sides, with their tolerances and
    their confidence, how strong and how sure each preference is, the bands of ease, the
    production tolerance and the stretch. The rest is a validator's to check. So is whether a
    number is a likely one: a chest of 10,000 cm is within the schema, and gets an answer that
    says the size it names is not one that fits.
    """
    body = ((profile.get("body") or {}).get("measurements")) or {}
    in_profile = [
        problem
        for key in sorted(KNOWN_BODY_KEYS & set(body))
        for problem in _wrong_length(
            body[key], f"body.measurements.{key}", "value",
            value=_ABOVE_ZERO, confidence=_SHARE, tolerance=_NOT_NEGATIVE,
        )
    ]
    for index, preference in enumerate(profile.get("preferences", [])):
        in_profile += _wrong_numbers(
            preference, f"preferences[{index}]", strength=_SHARE, confidence=_SHARE
        )

    in_garment = []
    known = {mapping.garment_key for mapping in ZONE_MAPPINGS}
    for index, size in enumerate(garment.get("sizes", [])):
        measurements = size.get("finished_measurements") or {}
        for key in sorted(known & set(measurements)):
            in_garment += _wrong_length(
                measurements[key], f"sizes[{index}].finished_measurements.{key}", "value",
                value=_ABOVE_ZERO, tolerance=_NOT_NEGATIVE,
            )
    ease = garment.get("intended_ease") or {}
    for zone in sorted(MAPPED_ZONES & set(ease)):
        in_garment += _wrong_length(
            ease[zone], f"intended_ease.{zone}", "min", "max", min=_ANY, max=_ANY
        )
    if garment.get("production_tolerance"):
        in_garment += _wrong_length(
            garment["production_tolerance"], "production_tolerance", "value", value=_NOT_NEGATIVE
        )
    stretch = (garment.get("fabric") or {}).get("stretch_pct") or {}
    in_garment += _wrong_numbers(stretch, "fabric.stretch_pct", horizontal=_NOT_NEGATIVE)

    said = [
        f"The {kind} has numbers this implementation cannot read: " + "; ".join(problems) + "."
        for kind, problems in (("fit profile", in_profile), ("cut profile", in_garment))
        if problems
    ]
    if said:
        raise UnreadableNumber(" ".join(said))


# --------------------------------------------------------------------------- keys

_MEASUREMENT = ("value", "unit", "source", "confidence", "observed_at", "tolerance", "method")
_TRAITS = ("shoulder_slope", "torso_length", "posture", "limb_length")
_REFERENCE = (
    "brand", "style_id", "gtin", "cut_profile_id", "category", "size_label", "size_system",
)


def _keys(*plain: str, **nested: dict) -> dict:
    return {**dict.fromkeys(plain), **nested}


# The keys each document may carry. None stands for a value with no keys of its own, and "*" for
# names the document chooses.
FIT_PROFILE_KEYS = _keys(
    "schema_version", "profile_id", "updated_at",
    units=_keys("length"),
    body=_keys(
        measurements={"*": _keys(*_MEASUREMENT)},
        morphology=dict.fromkeys(_TRAITS, _keys("value", "source", "confidence")),
    ),
    preferences=_keys(
        "category", "zone", "preference", "strength", "source", "confidence", "updated_at"
    ),
    history=_keys(
        "occurred_at", "outcome", "kept_despite", "source", "import_ref",
        garment_ref=_keys(*_REFERENCE),
        zone_feedback=_keys("zone", "verdict"),
    ),
    disclosure_defaults=_keys("default_level", "never_share"),
)
CUT_PROFILE_KEYS = _keys(
    "schema_version", "cut_profile_id", "brand", "style_id", "style_name", "category", "cut",
    "size_system", "measurement_method", "critical_zones",
    sizes=_keys(
        "size_label", "gtins", "availability",
        finished_measurements={"*": _keys("value", "unit", "tolerance")},
    ),
    intended_ease={"*": _keys("min", "max", "unit")},
    fabric=_keys(
        "stretch_class", "recovery", "composition", stretch_pct=_keys("horizontal", "vertical")
    ),
    production_tolerance=_keys("value", "unit"),
    derived_from=_keys("cut_profile_id", "relationship"),
    provenance=_keys(
        "published_by", "verification_method", "source_url", "dpp_id", "published_at"
    ),
)


def _unknown_keys(value: object, known: dict | None, where: str = "") -> list[str]:
    if isinstance(value, list):
        return [
            path
            for index, item in enumerate(value)
            for path in _unknown_keys(item, known, f"{where}[{index}]")
        ]
    if known is None or not isinstance(value, dict):
        return []
    found = []
    for key, inner in value.items():
        path = f"{where}.{key}" if where else key
        if key in known or "*" in known:
            found += _unknown_keys(inner, known.get(key, known.get("*")), path)
        else:
            found.append(path)
    return found


def ignored_keys(profile: dict, garment: dict) -> list[str]:
    """The keys of both documents that no schema of this version has, and that nothing here reads,
    and the names in the garment that a report cannot repeat.

    A schema refuses them. Read past in silence, "tollerance" left a measurement with the usual
    tolerance of its kind and nobody told. This is for whoever holds the files: it never goes
    into a report, which would tell the verifier what the profile holds.
    """
    return [f"fit profile: {path}" for path in _unknown_keys(profile, FIT_PROFILE_KEYS)] + [
        f"cut profile: {path}"
        for path in _unknown_keys(garment, CUT_PROFILE_KEYS) + _unusable_names(garment)
    ]


def _unusable_names(garment: dict) -> list[str]:
    """The zones and the measurements of a garment under names no report can carry.

    A caveat names what an implementation does not use, and these it leaves out: "collar" is not a
    zone of the vocabulary, and "Chest width" not a measurement of any.
    """
    ease = garment.get("intended_ease") or {}
    named = [f"critical_zones: {z}" for z in garment.get("critical_zones") or [] if not is_zone(z)]
    named += [f"intended_ease.{zone}" for zone in ease if not is_zone(zone)]
    return named + [
        f"sizes[{index}].finished_measurements.{key}"
        for index, size in enumerate(garment.get("sizes") or [])
        for key in size.get("finished_measurements") or {}
        if not is_measurement(key)
    ]


# --------------------------------------------------------------------------- never_share

# What a person can keep back whole.
LAYERS = ("body", "preferences", "history")

# A name the schema allows without knowing it.
EXTENSION = re.compile(r"x_[a-z][a-z0-9_]*")


def check_disclosure_defaults(profile: dict) -> None:
    """Refuse a profile whose disclosure_defaults may not say what the person meant.

    An entry of never_share is a layer, a body measurement or an x_ extension, as in the schema. A
    name of the profile's own is refused here even where the profile holds a measurement under it,
    because the schema refuses the measurement too: under x_ it can be held and kept back. A key
    the schema does not have is refused in disclosure_defaults, where "never_shared" would keep
    nothing back, and at the top of the profile, where it may be disclosure_defaults itself under
    another name. At the top of a profile written for a later patch it may also be something added
    since, and is let through.
    """
    problems = []
    if profile.get("schema_version") == SCHEMA_VERSION:
        problems += [
            f"{key} is not a key of a Fit Profile" for key in profile if key not in FIT_PROFILE_KEYS
        ]
    defaults = profile.get("disclosure_defaults", {})
    if not isinstance(defaults, dict):
        problems.append("disclosure_defaults is not an object")
        defaults = {}
    problems += [
        f"disclosure_defaults.{key} is not default_level or never_share"
        for key in defaults
        if key not in FIT_PROFILE_KEYS["disclosure_defaults"]
    ]
    entries = defaults.get("never_share", [])
    if not isinstance(entries, list):
        problems.append("disclosure_defaults.never_share is not a list")
        entries = []
    unknown = [
        entry
        for entry in entries
        if not isinstance(entry, str)
        or not (entry in LAYERS or entry in KNOWN_BODY_KEYS or EXTENSION.fullmatch(entry))
    ]
    if unknown:
        problems.append(
            "disclosure_defaults.never_share names "
            + ", ".join(repr(entry) for entry in unknown)
            + ", which is not a layer ("
            + ", ".join(LAYERS)
            + "), nor an x_ name, nor one of "
            + ", ".join(sorted(KNOWN_BODY_KEYS))
        )
    if problems:
        raise UnreadableDisclosureDefaults(
            "What the fit profile keeps private cannot be read, so nothing is computed: "
            + "; ".join(problems)
            + "."
        )
