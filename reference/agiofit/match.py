"""Match a Fit Profile against a Cut Profile.

The point of this module is not the arithmetic — any team can write a better scorer. The point is
the *shape* of the answer: a size, an honest confidence, a per-zone explanation, and a list of
things the person could add to make the next answer better.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from .checks import SCHEMA_VERSION, check_disclosure_defaults, check_numbers
from .codes import (
    ALREADY_RETURNED,
    FROM_HISTORY,
    NOT_MEASURED,
    OUTSIDE_LIMIT,
    TOO_TIGHT,
    UNMEASURED,
    UNPUBLISHED,
    Notice,
    about_names,
)
from .mapping import (
    ZONE_MAPPINGS,
    BODY_KEY_BY_CATEGORY,
    MAPPED_ZONES,
    KNOWN_BODY_KEYS,
    HEMMED_ZONES,
    LENGTH_ZONES,
    PREFERENCE_SHIFT,
    RIGID_GIRTHS,
    SHORT_BY_DESIGN_CM,
    STRETCH_CLASS_FRACTION,
    body_key,
    critical_zones,
    default_ease,
    expected_zones,
    has_default_ease,
)

IN_TO_CM = 2.54

# A critical zone weighs three times as much as any other. One constant, because it is used
# twice: to choose the size, and to decide how much of an answer rests on label estimates.
CRITICAL_WEIGHT = 3.0

# The most a cold start may claim, and the most an answer may claim when the measurements behind
# it are label estimates. One constant for both, because both rest on the same evidence. A size
# the explanation calls too tight or too loose somewhere is held to it as well: it is the closest
# there is, a starting point like a guess from labels, not an answer.
COLD_START_CEILING = 0.40

# The confidence below which no size is named.
NAMED_FROM = 0.25

# The tolerance a body measurement is taken to have when the profile leaves it out: the wide end
# of what that kind of measurement usually carries, 1.5 cm for an instrument and 3 cm for anything
# else. A missing tolerance used to count as half a centimetre, the strictest in any profile, so
# leaving the field out made a measurement look more precise than declaring it honestly. Two
# numbers chosen, not measured, both taken from the example profile.
DEFAULT_TOLERANCE_CM = {
    "tape_measured": 1.5,
    "scan_3d": 1.5,
    "self_reported": 3.0,
    "inferred_from_history": 3.0,
    "imported_from_retailer": 3.0,
    "estimated_from_size_labels": 3.0,
}

# How far each kind of measurement is trusted, before its own confidence, its tolerance and its
# age are taken into account.
SOURCE_WEIGHT = {
    "scan_3d": 1.0,
    "tape_measured": 0.9,
    "imported_from_retailer": 0.6,
    "inferred_from_history": 0.5,
    "self_reported": 0.45,
    "estimated_from_size_labels": 0.25,
}

# How much a girth's uncertainty grows for each full year since it was measured. A body changes,
# and a waist taken three years ago is a less precise answer to how wide the waist is now. The
# lengths of an adult do not change and are left alone. One centimetre a year is a choice, not a
# measurement.
AGE_DRIFT_CM_PER_YEAR = 1.0

# How far one outcome moves the ease of a zone, in cm, before the cap. On a girth it is also the
# yardstick for the outcome's age: a lesson of LEARNED_STEP_CM, learnt on a body that may have
# moved AGE_DRIFT_CM_PER_YEAR every full year since, weighs LEARNED_STEP_CM / (LEARNED_STEP_CM +
# that drift) next to the others, the curve along which a tape measurement of the usual
# tolerance loses precision.
LEARNED_STEP_CM = 1.5

# How finely a body measurement the person listed in never_share counts towards an answer, in
# centimetres of a chest: about an ordinary size. Every other measurement takes the same share of
# it as its zone takes of any shift (offset_scale): 0.8 cm of a neck, 1 cm of a shoulder.
PRIVATE_STEP_CM = 4.0
PRIVATE_STEPS_CM: dict[str, float] = {
    key: PRIVATE_STEP_CM * m.offset_scale
    for m in ZONE_MAPPINGS
    for key in {m.body_key} | {k for (_, zone), k in BODY_KEY_BY_CATEGORY.items() if zone == m.zone}
}


class UnsupportedSchemaVersion(ValueError):
    """Raised when a document is written to a major version this code cannot read."""


class UnreadableDate(ValueError):
    """Raised when a date the calculation reads is not one this code can read.

    A date that could not be read used to count as no age at all, so measurements taken five
    years earlier and written "14/03/2021" counted as taken that day: the most favourable age
    there is, and no less invented than any other. Refusing is the only way not to invent one,
    and the error names the field, so the date can be corrected where it was written.
    """


# The four levels a report can be serialised at, in increasing order of disclosure.
DISCLOSURE_LEVELS: tuple[str, ...] = ("result_only", "explained", "scoped", "full")


class UnknownDisclosureLevel(ValueError):
    """Raised when asked for a disclosure level this code does not know.

    Serialisation removes what a level forbids, so an unrecognised level used to remove
    nothing: "Result_only" produced the full numeric ease, the one output the arithmetic
    leak exists to prevent. A typo has to fail closed, and refusing is the only way to fail
    closed without guessing what the caller meant.
    """


def _checked_level(level: object, origin: str) -> str:
    if level not in DISCLOSURE_LEVELS:
        raise UnknownDisclosureLevel(
            f"{origin} asks for disclosure level {level!r}; the known levels are "
            + ", ".join(DISCLOSURE_LEVELS)
            + "."
        )
    return str(level)


def _disclosure_level(profile: dict, requested: str | None) -> str:
    """The level to serialise at: the one requested, else the person's, else the least.

    The profile's default_level is the person's standing preference. Ignoring it meant that
    both example profiles, which declare result_only, came out at explained: more disclosure
    than the person had written down. It is a default, not a ceiling. A level named here is
    the level a report is serialised at: whoever calls this has already settled it. Settling
    it for a Match Request, from what was asked and what the person authorised, is what
    effective_level() and answer() are for.
    """
    check_disclosure_defaults(profile)
    if requested is not None:
        return _checked_level(requested, "The request")
    declared = (profile.get("disclosure_defaults") or {}).get("default_level")
    if declared is not None:
        return _checked_level(declared, "The fit profile")
    return DISCLOSURE_LEVELS[0]


def effective_level(profile: dict, asked: str | None, authorised: str | bool) -> str:
    """The level a report is serialised at: the lower of the level asked and the level authorised.

    Where the request names no level, the level asked is the person's default; where the person
    authorised the request without naming one, pass True, and the level authorised is their
    default too. So a report is never above what the verifier asked, never above what the person
    granted, and at what they granted when that is less than was asked (spec/04, AC3).
    """
    default = _disclosure_level(profile, None)
    requested = default if asked is None else _checked_level(asked, "The request")
    granted = default if authorised is True else _checked_level(authorised, "The authorisation")
    return min(requested, granted, key=DISCLOSURE_LEVELS.index)


REQUEST_KEYS = frozenset(
    {
        "schema_version",
        "cut_profile_id",
        "cut_profile_uri",
        "verifier",
        "disclosure_level",
        "justification",
    }
)
VERIFIER_KEYS = frozenset({"name", "uri"})
VERIFIER_NAME_MAX = 120
JUSTIFICATION_MAX = 500
_IDENTIFIER = re.compile(r"\S{8,}")
# https, no credentials, no query, no fragment: where something that differs from one person to
# the next usually travels.
_ADDRESS = re.compile(r"https://[^\s/?#@]+(/[^\s?#]*)?")
_NOT_AN_ADDRESS = " is not an https address free of credentials, query and fragment."


def _address(value: object) -> bool:
    return isinstance(value, str) and bool(_ADDRESS.fullmatch(value))


def _text(value: object, longest: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= longest and bool(value.strip())


def request_problems(request: object, garment: dict | None = None) -> list[str]:
    """What is wrong with a Match Request, for whoever runs the vault. Empty when nothing is.

    The same checks as schemas/match-request.schema.json, written out by hand so that this
    package keeps no dependency; a test holds the two to the same verdict. They look at the shape
    of a request. That a verifier sends the same request to everyone (spec/03, MR3) is not
    something a vault can see, and is not checked here.

    None of this is for the verifier: declining is sending no report, with no reason (AC2).
    """
    if not isinstance(request, dict):
        return ["The request is not a JSON object."]
    problems = []
    extra = sorted(set(request) - REQUEST_KEYS)
    if extra:
        problems.append(
            "The request carries fields a Match Request does not have: " + ", ".join(extra) + "."
        )
    if request.get("schema_version") != SCHEMA_VERSION:
        problems.append(f"The request is not written for version {SCHEMA_VERSION}.")
    wanted = request.get("cut_profile_id")
    if not isinstance(wanted, str) or not _IDENTIFIER.fullmatch(wanted):
        problems.append("The request does not name a Cut Profile by a usable identifier.")
    elif garment is not None and garment.get("cut_profile_id") != wanted:
        problems.append("The Cut Profile at hand is not the one the request names.")
    if "cut_profile_uri" in request and not _address(request["cut_profile_uri"]):
        problems.append("cut_profile_uri" + _NOT_AN_ADDRESS)
    verifier = request.get("verifier")
    if not isinstance(verifier, dict):
        problems.append("The request does not say who is asking.")
    else:
        if set(verifier) - VERIFIER_KEYS:
            problems.append("verifier carries fields a Match Request does not have.")
        if not _text(verifier.get("name"), VERIFIER_NAME_MAX):
            problems.append("verifier.name is missing, blank or too long.")
        if "uri" in verifier and not _address(verifier["uri"]):
            problems.append("verifier.uri" + _NOT_AN_ADDRESS)
    level = request.get("disclosure_level")
    if "disclosure_level" in request and level not in DISCLOSURE_LEVELS:
        problems.append("The request asks for a disclosure level this version does not have.")
    if "justification" in request and not _text(request["justification"], JUSTIFICATION_MAX):
        problems.append("justification is blank or too long.")
    if level == "full" and "justification" not in request:
        problems.append("The request asks for full and carries no justification.")
    return problems


def answer(
    profile: dict,
    garment: dict,
    request: dict,
    *,
    authorised: str | bool | None = None,
) -> MatchReport | None:
    """Answer a Match Request with a report, or with nothing.

    `authorised` is an input: None or False when the person has not authorised the request, True
    when they have without naming a level, or the level they granted. This function applies it.
    It does not collect it, show the request to anyone, or prove that a person gave it: that
    takes an application with an interface, and this is not one (spec/04, AC4).

    Nothing comes back without an authorisation, for a request that is not a Match Request, for
    one that names another Cut Profile, or for one that asks for `full` and does not say why.
    Declining is returning None: no reason, and nothing about the profile (AC2). Otherwise the
    report is at the lower of the level asked and the level authorised (AC3). Nothing a request
    says is copied into the report, and no address it names is contacted (spec/03, MR6).

    A document that cannot be read raises, as in recommend. That message is for whoever runs the
    vault: the verifier gets no report, and no reason, like any request that is declined.
    """
    if authorised is None or authorised is False:
        return None
    if authorised is not True:
        _checked_level(authorised, "The authorisation")
    if request_problems(request, garment):
        return None
    level = effective_level(profile, request.get("disclosure_level"), authorised)
    return recommend(profile, garment, disclosure_level=level)


def _version_notes(profile: dict, garment: dict) -> list[Notice]:
    """Refuse a different major version, note a newer minor one.

    A major difference means fields have moved or gone, so reading the document
    anyway would mean looking for values where they no longer are and answering
    from what happened to be found. A newer minor version only adds, so the parts
    this code knows are still where it expects them; ignoring the rest is safe, but
    the reader deserves to be told the answer was computed from a subset.
    """
    def compat(parts: list[int]) -> tuple[int, ...]:
        # Under a zero major, semantic versioning treats every minor bump as free
        # to break, and this project is using it that way: 0.2 moves fields that
        # 0.1 had elsewhere. So while the major is zero the minor is the line that
        # cannot be crossed; from 1.0 on, the major alone is.
        return (parts[0],) if parts[0] > 0 else tuple(parts[:2])

    notes = []
    mine_parts = [int(p) for p in SCHEMA_VERSION.split(".")]
    mine = compat(mine_parts)
    for kind, doc, newer in (
        ("fit profile", profile, "profile_version_newer"),
        ("cut profile", garment, "garment_version_newer"),
    ):
        declared = str(doc.get("schema_version", ""))
        parts = declared.split(".")
        if not declared or not parts[0].isdigit():
            raise UnsupportedSchemaVersion(
                f"The {kind} declares no readable schema_version."
            )
        nums = [int(p) for p in parts if p.isdigit()]
        if len(nums) < 2 or compat(nums) != mine:
            raise UnsupportedSchemaVersion(
                f"The {kind} is version {declared}; this implementation reads "
                f"{SCHEMA_VERSION} and cannot read across that difference."
            )
        if len(nums) > 2 and nums[2] > mine_parts[2]:
            notes.append(Notice(newer))
    return notes


def _check_dates(profile: dict) -> None:
    """Refuse a profile with a date the calculation reads and this code cannot.

    Read are the dates of the measurements this implementation knows, for any category, of every
    outcome and of every preference that gives one. A missing one the schema requires cannot be
    read either. A date nothing here reads, such as the profile's own updated_at, is a
    validator's to check.
    """
    measurements = ((profile.get("body") or {}).get("measurements")) or {}
    unreadable = [
        f"body.measurements.{key}.observed_at ({measurement.get('observed_at')!r})"
        for key, measurement in sorted(measurements.items())
        if key in KNOWN_BODY_KEYS and _moment(measurement.get("observed_at")) is None
    ]
    unreadable += [
        f"history[{index}].occurred_at ({item.get('occurred_at')!r})"
        for index, item in enumerate(profile.get("history", []))
        if _moment(item.get("occurred_at")) is None
    ]
    unreadable += [
        f"preferences[{index}].updated_at ({pref['updated_at']!r})"
        for index, pref in enumerate(profile.get("preferences", []))
        if "updated_at" in pref and _moment(pref["updated_at"]) is None
    ]
    if unreadable:
        raise UnreadableDate(
            "The fit profile has dates this implementation cannot read: "
            + ", ".join(unreadable)
            + ". A date is written as RFC 3339 has it, such as 2026-03-14T18:00:00Z."
        )


# --------------------------------------------------------------------------- loading


def _load(path: str | Path) -> dict:
    # utf-8-sig reads UTF-8 with or without the mark that Windows tools write at the start, which
    # Python's json refuses.
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


load_fit_profile = _load
load_cut_profile = _load
load_match_request = _load


def _cm(value: float, unit: str) -> float:
    return value * IN_TO_CM if unit == "in" else float(value)


def _body_tolerance_cm(measurement: dict) -> float:
    """A body measurement's tolerance, in centimetres.

    A declared tolerance is in the unit of its measurement: reading 0.59 in as 0.59 cm made the
    same person, written in inches, look two and a half times more precise, and could turn a waist
    judged roomy into one judged too loose. One left out falls back on DEFAULT_TOLERANCE_CM.
    """
    if "tolerance" in measurement:
        return _cm(measurement["tolerance"], measurement["unit"])
    return DEFAULT_TOLERANCE_CM.get(measurement.get("source"), max(DEFAULT_TOLERANCE_CM.values()))


def _now() -> datetime:
    """The moment of the calculation, in one place, so that a test can hold the clock still."""
    return datetime.now(timezone.utc)


# A date-time as RFC 3339 writes it, the format the schemas name: a date, a T, a time, perhaps a
# fraction of a second, then Z or an offset, the two letters in either case. Read with a pattern
# rather than datetime.fromisoformat, which reads more than this, and reads it differently from
# one Python version to the next.
_DATE_TIME = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})[Tt](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?"
    r"(?:([Zz])|([+-])(\d{2}):([0-5]\d))"
)


def _moment(stamp: object) -> datetime | None:
    """A date from a profile as a moment, or None if it is not a date-time RFC 3339 writes."""
    match = _DATE_TIME.fullmatch(stamp) if isinstance(stamp, str) else None
    if match is None:
        return None
    year, month, day, hour, minute, second = (int(part) for part in match.groups()[:6])
    fraction, zulu, sign, offset_hours, offset_minutes = match.groups()[6:]
    # A leap second, which RFC 3339 allows and datetime cannot hold, reads as the one before.
    second = 59 if second == 60 else second
    try:
        offset = timedelta(hours=int(offset_hours or 0), minutes=int(offset_minutes or 0))
        zone = timezone.utc if zulu else timezone(-offset if sign == "-" else offset)
        microsecond = int((fraction or "0")[:6].ljust(6, "0"))
        return datetime(year, month, day, hour, minute, second, microsecond, tzinfo=zone)
    except ValueError:
        return None


def _years_since(stamp: object, now: datetime) -> int:
    """Full years, of 365 days, between a date in the profile and the calculation.

    recommend refuses a profile with a date it cannot read before any age is taken. Counting one
    as no age at all, as this used to, gave it the most favourable age there is.
    """
    then = _moment(stamp)
    if then is None:
        raise UnreadableDate(
            f"The fit profile has a date this implementation cannot read: {stamp!r}."
        )
    return max(0, (now - then).days // 365)


def _as_counted(body: dict, never: set[str]) -> dict:
    """The body measurements as an answer counts them: those the person listed in never_share only
    to the nearest step, and no surer than that.

    What a report leaves out can still be read from the size, and from the scores of the
    alternatives, by whoever wrote the garment: 81 sizes a centimetre apart placed a chest within
    a centimetre. Counted to the step, every chest on the same one gets the same answer about any
    garment, at any level, however many are asked about. Noise would not do: it averages out when
    the question comes again. A measurement counted this way is known within half a step, so that
    is the least its tolerance can be, and the answer is less sure for it.
    """
    counted = dict(body)
    for key, step in PRIVATE_STEPS_CM.items():
        measurement = body.get(key)
        if measurement is None or not {"body", key} & never:
            continue
        counted[key] = {
            **measurement,
            "value": math.floor(_cm(measurement["value"], measurement["unit"]) / step + 0.5) * step,
            "unit": "cm",
            "tolerance": max(_body_tolerance_cm(measurement), step / 2),
        }
    return counted


def _measurement_quality(measurement: dict, linear: bool, now: datetime) -> float:
    """How far an answer can lean on one body measurement, from 0 to 1.

    Its source and the producer's own confidence say how far the number is trusted. One without a
    confidence counts for its source alone: the producer has said nothing against it, and it used
    to count for half, without a word, the same tape measurement at 0.67 instead of 0.76. Its
    tolerance says how precise it is: wider than the usual one for its source, as
    DEFAULT_TOLERANCE_CM has it, and the measurement counts for less in proportion, so a tape
    measurement declared within 3 cm counts like a remembered one within 3. Narrower than usual
    earns nothing extra. A girth also loses AGE_DRIFT_CM_PER_YEAR of precision for every full
    year since it was taken.
    """
    source = measurement.get("source", "self_reported")
    trust = SOURCE_WEIGHT.get(source, 0.4) * float(measurement.get("confidence", 1.0))
    usual = DEFAULT_TOLERANCE_CM.get(source, max(DEFAULT_TOLERANCE_CM.values()))
    uncertainty = _body_tolerance_cm(measurement)
    if not linear:
        uncertainty += AGE_DRIFT_CM_PER_YEAR * _years_since(measurement.get("observed_at"), now)
    precision = min(1.0, usual / uncertainty) if uncertainty > 0 else 1.0
    return trust * precision


# --------------------------------------------------------------------------- results


@dataclass
class ExplanationLine:
    zone: str
    assessment: str
    critical: bool = False
    ease_cm: float | None = None
    intended_ease_cm: tuple[float, float] | None = None
    # Why there is no judgement, for a zone that has none.
    reason: str | None = None
    # Whether the reason speaks about a layer the person listed whole in never_share. Such a line
    # stays on the report, for the person, and is never serialised.
    withheld: bool = False


@dataclass
class MatchReport:
    cut_profile_id: str
    recommended_size: str | None
    confidence: float
    disclosure_level: str = "result_only"
    # How well the recommended size meets its ease bands, or None if no size is named or none was
    # compared. On the scale of the alternatives' scores, and serialised where they are.
    recommended_score: float | None = None
    # One marked "withheld" was set aside for a reason the person keeps private. It stays on the
    # report, for them, and is never serialised.
    alternatives: list[dict] = field(default_factory=list)
    explanation: list[ExplanationLine] = field(default_factory=list)
    based_on: dict = field(default_factory=dict)
    caveats: list[Notice] = field(default_factory=list)
    improve_by: list[Notice] = field(default_factory=list)
    computed_at: str = ""
    correctable: bool = True
    # Zones whose explanation never leaves, because the person listed their measurement in
    # never_share. Kept on the report and never serialised: to_json reads it to drop the lines.
    withheld_zones: list[str] = field(default_factory=list)
    # Body measurements under names this implementation does not know. Kept on the report and
    # named by to_json only where an explanation is sent.
    unknown_measurements: list[str] = field(default_factory=list)
    # The caveats that speak about a layer the person listed whole in never_share. Kept on the
    # report and never serialised.
    withheld_caveats: list[Notice] = field(default_factory=list)
    # Whether the bands of the explanation stay on the report at every level: they carry the
    # preferences and the history, and the person listed one of them in never_share.
    withheld_bands: bool = False

    def to_json(self) -> dict:
        """Serialise at the declared disclosure level.

        At result_only the report says what kind of answer it is and nothing about the profile:
        what the answer rests on and what would improve it stay on the report, for the person,
        and leave from explained up. The same counts and the same suggestion, reaching every shop
        Luca asked for a shirt, were nearly a signature.

        At ``result_only`` and ``explained`` the numeric ease values are stripped. Publishing both
        the ease and the garment measurement would let anyone subtract one from the other and
        recover the body measurement the person chose not to send. The numbers are admitted by
        naming the levels that allow them, and a level this code does not know is refused, so a
        typo can only ever stop an answer, never widen it.

        The score of an alternative leaves with them, from scoped up. It is computed from the same
        distances: on a jumper in five ordinary sizes, the scores at explained gave the chest back
        within a few millimetres. The order of the alternatives is left as it is.

        The band a zone was judged against leaves only at full. It is the garment's, moved by the
        person's preferences and by what their history taught, and the shop knows the band it
        published: Luca's shoulders at 0.5 to 2.5 cm, against the 0 to 2 of the Oxford, told it
        about the shirts he had sent back, at scoped, which promises the measurements this
        garment needs. With preferences or history in never_share it leaves at no level and from
        no zone: taken out only where it moved, it would say where.

        A zone whose measurement the person listed in never_share is left out altogether,
        judgement included: "as cut", read against the published garment and its ease band,
        narrows the body measurement to the width of the band.

        A measurement under a name this implementation does not know is named, so that the person
        can find it, but only where an explanation is sent: at result_only the name would tell
        the verifier what the profile holds, and nothing more.

        A layer the person listed whole in never_share is not told through what the report says
        either. A caveat, or the reason of an alternative or of an explanation line, that speaks
        about it stays on the report, for the person, and an alternative goes with its reason: its
        score, often the highest, would say that it was set aside. From explained up one caveat
        says that part of the reasoning was kept back; at result_only nothing, as for the zones.
        """
        level = _checked_level(self.disclosure_level, "This report")
        held = set(self.withheld_caveats)
        caveats = [caveat for caveat in self.caveats if caveat not in held]
        out = {
            "schema_version": SCHEMA_VERSION,
            "cut_profile_id": self.cut_profile_id,
            "computed_at": self.computed_at,
            "disclosure_level": level,
            "recommended_size": self.recommended_size,
            "confidence": round(self.confidence, 2),
            "correctable": True,
            "based_on": self.based_on,
            "caveats": [caveat.to_json() for caveat in caveats],
            "improve_by": [suggestion.to_json() for suggestion in self.improve_by],
        }
        if level == "result_only":
            del out["based_on"], out["improve_by"]
            return out
        numeric = level in ("scoped", "full")
        if numeric and self.recommended_score is not None:
            out["recommended_score"] = self.recommended_score
        out["alternatives"] = [
            {key: value for key, value in alt.items() if numeric or key != "score"}
            for alt in self.alternatives
            if not alt.get("withheld")
        ]
        lines = []
        band_kept_back = False
        for line in self.explanation:
            if line.zone in self.withheld_zones or line.withheld:
                continue
            d = {k: v for k, v in asdict(line).items() if v is not None and k != "withheld"}
            if not numeric:
                d.pop("ease_cm", None)
                d.pop("intended_ease_cm", None)
            elif level == "full" and not self.withheld_bands:
                if d.get("intended_ease_cm"):
                    d["intended_ease_cm"] = list(d["intended_ease_cm"])
            else:
                band_kept_back = band_kept_back or (level == "full" and "intended_ease_cm" in d)
                d.pop("intended_ease_cm", None)
            lines.append(d)
        out["explanation"] = lines
        # Said only where an explanation is sent: at result_only there is nothing to withhold,
        # and any of these would only tell the verifier something about the profile.
        told = []
        if any(line.zone in self.withheld_zones for line in self.explanation):
            told.append(Notice("zones_kept_private"))
        # A band kept back at full is reasoning kept back too.
        if (
            held
            or band_kept_back
            or any(alt.get("withheld") for alt in self.alternatives)
            or any(line.withheld for line in self.explanation)
        ):
            told.append(Notice("reasons_kept_private"))
        told += about_names("profile_measurements_unknown", self.unknown_measurements)
        out["caveats"] += [notice.to_json() for notice in told]
        return out


# --------------------------------------------------------------------------- helpers


# Where a date that is not there stands among the others: before all of them. One that is there
# and cannot be read never gets this far, since recommend refuses it.
UNREADABLE = datetime.min.replace(tzinfo=timezone.utc)


def _when(stamp: object) -> datetime:
    """A timestamp as a moment, for ordering. One that is missing comes first.

    Dates are compared as moments, not as text: 2026-05-05T02:00:00+02:00 is midnight in UTC
    and comes before 2026-05-05T01:00:00Z, which text ordering gets the wrong way round.
    """
    moment = _moment(stamp)
    return UNREADABLE if moment is None else moment


def _preference_shift(profile: dict, category: str, zone: str, scale: float) -> float:
    """How far the person's stated wishes move the ease band of one zone.

    One preference decides each zone. One about the zone itself wins over one about the
    garment overall; between two at the same level, what the person declared wins over what a
    system inferred, and then the more recent wins. Preferences used to be added together, so
    a repeated import counted twice, "relaxed overall" widened shoulders the person had asked
    to keep regular, and a declared wish and an inferred one cancelled out without anyone
    being told.

    The shift is taken at the zone's own scale, the one a learned offset is taken at. It used to
    be whole on every girth, so "relaxed" asked a collar for four more centimetres, where a
    centimetre is a whole size: every collar of a shirt came out tight, and one three
    centimetres larger than the neck was judged snug.
    """
    pref = _deciding_preference(profile, category, zone)
    if pref is None:
        return 0.0
    weight = float(pref.get("strength", 1.0)) * float(pref.get("confidence", 0.7))
    base = PREFERENCE_SHIFT.get(pref.get("preference", "regular"), 0.0)
    return base * weight * scale


def _deciding_preference(profile: dict, category: str, zone: str) -> dict | None:
    """The one preference that decides a zone, chosen as _preference_shift says, or None.

    The same one says how far the ease band moves and whether the zone has a constraint, so two
    preferences never speak for one zone.
    """
    candidates = [
        pref
        for pref in profile.get("preferences", [])
        if pref.get("category") == category and pref.get("zone") in (zone, "overall")
    ]
    if not candidates:
        return None
    # Among equals, the one written last: max keeps the first of its ties, so read backwards.
    return max(
        reversed(candidates),
        key=lambda p: (
            p.get("zone") == zone,
            p.get("source") == "declared",
            _when(p.get("updated_at")),
        ),
    )


def _ruled_out(profile: dict, category: str, zone: str) -> frozenset[str]:
    """What the person has said they cannot wear at one zone: the directions ruled out, if any.

    A constraint is a preference the person declared at full strength. One inferred from history
    is a system's guess at what the person wants, and a guess is not a "never". One with no
    strength written is a taste: the shift takes it whole, but a constraint has to be said, not
    assumed. Strength used to scale the shift and nothing else, so "I cannot wear anything tight
    at the neck" weighed like "I prefer it relaxed", only more.
    """
    pref = _deciding_preference(profile, category, zone)
    if pref is None or pref.get("source") != "declared" or "strength" not in pref:
        return frozenset()
    if float(pref["strength"]) < 1.0:
        return frozenset()
    return RULED_OUT.get(pref.get("preference"), frozenset())


def _usable_stretch(garment: dict) -> float:
    fabric = garment.get("fabric") or {}
    pct = (fabric.get("stretch_pct") or {}).get("horizontal")
    if pct is not None:
        # Only half of the comfortable extension is treated as usable for fit.
        return float(pct) / 100.0 * 0.5
    return STRETCH_CLASS_FRACTION.get(fabric.get("stretch_class", "none"), 0.0)


def _declares_stretch(garment: dict) -> bool:
    """Whether the garment says how far its fabric gives across, by class or by percentage.

    One that says neither is judged as if it did not stretch, as _usable_stretch has it, and the
    answer says so. One declared rigid is not one about which nothing is known.
    """
    fabric = garment.get("fabric") or {}
    across = (fabric.get("stretch_pct") or {}).get("horizontal")
    return "stretch_class" in fabric or across is not None


def _label_key(label: object) -> str | None:
    """A size label as a person reads it, to line a past purchase up against a garment's sizes.

    The history and the garment are written by different people, and labels compared letter by
    letter missed for a space: a 41 sent back and recorded as "41 " was recommended again, and
    a purchase written that way taught the cold start nothing. Spaces at the ends, repeated
    spaces and capitals do not make another label. Anything else does: "IT 41" is not "41",
    because reading it so would take knowing that IT is a size system, which is the size-chart
    knowledge this model does without.
    """
    if label is None:
        return None
    return " ".join(str(label).split()).casefold()


def _distinct_sizes(garment: dict) -> dict:
    """The garment with a size written twice counted once.

    Two entries are one size when their labels read alike, as _label_key reads them, and their
    measurements are the same: a size repeated by mistake, or once for each colour. The second
    used to stand next to the first as if it were another size to be mistaken for, and took the
    margin, and with it some confidence, from an answer nothing was wrong with. Of the two, one
    that is in stock is kept. Entries that read alike and are measured differently are two
    garments under one label: both stay, and the report says so.
    """
    kept: list[dict] = []
    for size in garment.get("sizes", []):
        for index, other in enumerate(kept):
            if _label_key(size["size_label"]) == _label_key(other["size_label"]) and size.get(
                "finished_measurements"
            ) == other.get("finished_measurements"):
                if other.get("availability") == "out_of_stock":
                    kept[index] = size
                break
        else:
            kept.append(size)
    return dict(garment, sizes=kept)


def _one_label_for_two(garment: dict) -> list[Notice]:
    """The caveat for a label that stands for more than one size, or nothing.

    The answer names a label, so a label standing for two different garments makes the answer
    unusable however good the arithmetic behind it was, and however little of it there was: a cold
    start names a label too. Labels are told apart as _label_key reads them, and each is named
    once, as it is first written.
    """
    first: dict[str | None, str] = {}
    repeated: set[str] = set()
    for size in garment.get("sizes", []):
        key = _label_key(size["size_label"])
        if key in first:
            repeated.add(first[key])
        else:
            first[key] = str(size["size_label"]).strip()
    return [Notice("duplicate_size_labels", tuple(sorted(repeated)))] if repeated else []


def _out_of_stock(garment: dict, label: str) -> bool:
    """Whether the size that goes by this label, every one of them if more do, is out of stock.

    Only an out_of_stock counts: a garment that says nothing about availability, or says it does
    not know, has not said that the size cannot be bought.
    """
    stock = [
        size.get("availability")
        for size in garment.get("sizes", [])
        if _label_key(size["size_label"]) == _label_key(label)
    ]
    return bool(stock) and all(availability == "out_of_stock" for availability in stock)


def _reference_key(reference: object) -> str | None:
    """A reference to a Cut Profile as it is meant, to join a past purchase to this garment.

    A size sent back and recorded against an identifier with a space at the end pointed at no
    document, and the size was recommended again. Spaces around an identifier do not make another
    one. Its capitals do, because an identifier may be a URL or a key where they count, and
    reading past them would join two documents. An empty reference is no reference.
    """
    key = reference.strip() if isinstance(reference, str) else ""
    return key or None


RETURNED_FOR_SIZE = {
    "returned_too_small",
    "returned_too_large",
    "returned_wrong_shape",
    "exchanged_for_smaller",
    "exchanged_for_larger",
}


def _sizes_already_returned(profile: dict, garment: dict) -> set[str]:
    """Size labels this person sent back, for this exact Cut Profile.

    Keyed on cut_profile_id and nothing else: a brand or style match means a
    similar garment, which is a weaker claim and already handled by the learned
    offset. "kept" and "returned_other" are left out because neither says the
    size was wrong. The labels come back as _label_key reads them, and the garment's
    are read the same way before they are compared; the identifiers are compared as
    _reference_key reads them.
    """
    cut_id = _reference_key(garment.get("cut_profile_id"))
    if not cut_id:
        return set()
    labels = set()
    for entry in profile.get("history", []):
        ref = entry.get("garment_ref", {})
        if _reference_key(ref.get("cut_profile_id")) != cut_id:
            continue
        if entry.get("outcome") in RETURNED_FOR_SIZE:
            labels.add(_label_key(ref.get("size_label")))
    return {l for l in labels if l}


# Which way an outcome pushes the ease when it does not say where the garment was wrong. One not
# listed here, a garment of the wrong shape or sent back for another reason, gives no way to push
# on its own, and teaches only through its zone_feedback.
OUTCOME_DIRECTION = {
    "returned_too_small": 1.0,
    "exchanged_for_larger": 1.0,
    "returned_too_large": -1.0,
    "exchanged_for_smaller": -1.0,
}

# Which way, and how far, a per-zone verdict pushes the ease of that zone.
VERDICT_DIRECTION = {
    "too_tight": 1.0,
    "snug": 0.5,
    "right": 0.0,
    "roomy": -0.5,
    "too_loose": -1.0,
    "too_short": 1.0,
    "short": 0.5,
    "long": -0.5,
    "too_long": -1.0,
}

# The direction of a flaw, from the verdict that names it. "right" names no flaw.
# For a length, tight is too little of it and loose too much.
FLAW_DIRECTION = {
    "too_tight": "tight",
    "snug": "tight",
    "roomy": "loose",
    "too_loose": "loose",
    "too_short": "tight",
    "short": "tight",
    "long": "loose",
    "too_long": "loose",
}

# The judgements that say a size does not fit at a zone, and those that say it nearly does.
CLEARLY_WRONG = frozenset({"too_tight", "too_loose", "too_short", "too_long"})
SLIGHTLY_OFF = frozenset({"snug", "roomy", "short", "long"})

# The same judgement of a length, in the words of a length.
LENGTH_WORDS = {
    "too_tight": "too_short",
    "snug": "short",
    "roomy": "long",
    "too_loose": "too_long",
}

# How much a flaw counts when the person has already kept a garment despite it, in that
# zone and in that direction. Half is a choice, not a measurement: one number to change
# when evidence says so.
TOLERATED_WEIGHT = 0.5

# What a preference held as a constraint rules out, in the directions of FLAW_DIRECTION. A
# relaxed or oversized fit rules out tight, a fitted or very fitted one loose, and a regular fit
# both: it asks for neither.
RULED_OUT = {
    "very_fitted": frozenset({"loose"}),
    "fitted": frozenset({"loose"}),
    "regular": frozenset({"tight", "loose"}),
    "relaxed": frozenset({"tight"}),
    "oversized": frozenset({"tight"}),
}


def _same_category(ref: dict, garment: dict) -> bool:
    """Whether a past garment is the same kind of garment as this one.

    An entry without a category used to be dropped, and every lesson it carried with it: an
    importer that could not map a shop's categories onto the schema's, and honestly left the
    field out, erased the whole history. Without a category an entry still counts when it is
    the same model, the same style_id of the same brand, which the specification defines as the
    same design in the same cut. Any other entry without one stays out: guessing what kind of
    garment it was would be inventing it.
    """
    category = ref.get("category")
    if category is not None:
        return category == garment.get("category")
    return (
        bool(ref.get("brand"))
        and bool(ref.get("style_id"))
        and ref.get("brand") == garment.get("brand")
        and ref.get("style_id") == garment.get("style_id")
    )


def _history(profile: dict) -> list[dict]:
    """The history, with every event in it once.

    Entries carry no identifier, so the same event written twice, by an import run again or by the
    person and the shop recording one purchase in the same terms, used to count twice, and the
    answer looked surer for reading the same thing again. Who wrote an entry and which import
    brought it do not make it another event; a date is compared as a moment, not as text, a size
    label as _label_key reads it and a reference to a Cut Profile as _reference_key does; the
    order of a list is not part of what it says, and an
    empty list says no more than a missing one. Entries that differ in anything else stay two:
    deciding they are one would be guessing.
    """
    seen: set[str] = set()
    events = []
    for item in profile.get("history", []):
        event = {key: value for key, value in item.items() if key not in ("source", "import_ref")}
        moment = _when(item.get("occurred_at"))
        if moment != UNREADABLE:
            event["occurred_at"] = moment.timestamp()
        ref = event.get("garment_ref")
        if isinstance(ref, dict) and "size_label" in ref:
            event["garment_ref"] = dict(ref, size_label=_label_key(ref["size_label"]))
        if isinstance(ref, dict) and "cut_profile_id" in ref:
            event["garment_ref"] = dict(
                event["garment_ref"], cut_profile_id=_reference_key(ref["cut_profile_id"])
            )
        for name in ("zone_feedback", "kept_despite"):
            if event.get(name):
                event[name] = sorted(event[name], key=lambda v: json.dumps(v, sort_keys=True))
            else:
                event.pop(name, None)
        fingerprint = json.dumps(event, sort_keys=True)
        if fingerprint not in seen:
            seen.add(fingerprint)
            events.append(item)
    return events


def _history_offsets(
    profile: dict, garment: dict, now: datetime
) -> tuple[dict[str, float], int, int, dict[str, float]]:
    """Learned bias from what actually happened, in cm of ease, zone by zone.

    Returns (offsets_by_zone, total_relevant_outcomes, same_brand_outcomes, evidence_by_zone).
    Same-brand outcomes count double, because sizing drift is overwhelmingly brand-specific. A
    returned or exchanged garment that says where it was wrong, through zone_feedback, moves only
    those zones, each in the direction of its verdict, whatever it was returned for: a shirt of
    the wrong shape, too tight at the shoulders, used to teach nothing about shoulders. A verdict
    on "overall" covers the zones not named one by one. Only an outcome that does not say where
    moves every zone the same way. A kept garment moves nothing here: what it records is what was
    accepted, and _tolerances reads that.

    On a girth a recent outcome outweighs an old one. An outcome tells how a garment fitted the
    body of that day, and a body moves at the girths, so each one weighs LEARNED_STEP_CM /
    (LEARNED_STEP_CM + AGE_DRIFT_CM_PER_YEAR for every full year since) next to the others. A
    return from years ago used to weigh as much as last month's, and could cancel it. The lengths
    of an adult do not move, and there every outcome keeps its weight. Age alone moves no band:
    outcomes of one age keep the average they had, and what changes is how sure the answer is,
    through evidence_by_zone, as it is for a measurement.
    """
    brand = garment.get("brand")
    directions = {m.zone: 0.0 for m in ZONE_MAPPINGS}
    mass = {m.zone: 0.0 for m in ZONE_MAPPINGS}
    evidence = {m.zone: 0.0 for m in ZONE_MAPPINGS}
    total = 0
    same_brand = 0
    for item in _history(profile):
        ref = item.get("garment_ref", {})
        if not _same_category(ref, garment):
            continue
        weight = 1.0
        total += 1
        if brand and ref.get("brand") == brand:
            weight = 2.0
            same_brand += 1
        drift = AGE_DRIFT_CM_PER_YEAR * _years_since(item.get("occurred_at"), now)
        outcome = OUTCOME_DIRECTION.get(item.get("outcome"))
        verdicts = {f.get("zone"): f.get("verdict") for f in item.get("zone_feedback") or []}
        for mapping in ZONE_MAPPINGS:
            zone = mapping.zone
            recency = 1.0 if mapping.linear else LEARNED_STEP_CM / (LEARNED_STEP_CM + drift)
            mass[zone] += recency
            evidence[zone] += weight * recency
            if item.get("outcome") == "kept":
                continue
            if verdicts:
                verdict = verdicts.get(zone, verdicts.get("overall"))
                directions[zone] += weight * recency * VERDICT_DIRECTION.get(verdict, 0.0)
            elif outcome is not None:
                directions[zone] += weight * recency * outcome
    if total == 0:
        return {}, 0, 0, {}
    # LEARNED_STEP_CM per net weighted step, capped so history can nudge but not override the body.
    offsets = {
        zone: max(-3.0, min(3.0, LEARNED_STEP_CM * direction / mass[zone]))
        for zone, direction in directions.items()
    }
    return offsets, total, same_brand, evidence


def _tolerances(profile: dict, garment: dict) -> dict[str, set[str]]:
    """The flaws this person has already accepted, zone by zone, in this category.

    A garment kept despite a zone records a tolerated compromise: a waist found roomy, and the
    shirt kept anyway. kept_despite says which zone; the verdict on that zone in the same entry
    says which way. A zone listed without a verdict of its own says what was tolerated but not
    which way, and teaches nothing, because guessing the direction would be inventing the lesson.
    The compromise is the person's, not the brand's, so any brand counts. And it is a set: the
    same garment imported twice teaches it once.
    """
    tolerated: dict[str, set[str]] = {}
    for item in profile.get("history", []):
        if item.get("outcome") != "kept":
            continue
        if not _same_category(item.get("garment_ref", {}), garment):
            continue
        verdicts = {f.get("zone"): f.get("verdict") for f in item.get("zone_feedback") or []}
        for zone in item.get("kept_despite") or []:
            direction = FLAW_DIRECTION.get(verdicts.get(zone))
            if direction:
                tolerated.setdefault(zone, set()).add(direction)
    return tolerated


@dataclass(eq=False)
class _Candidate:
    """One size as it was compared. Two are the same only when they are the same object: a
    garment may list two sizes under one label."""

    score: float
    label: str
    lines: list[ExplanationLine]
    # The zones this size misses, beyond the tolerances, only against a generic ease band or a
    # fabric nobody described, and which way. No size is ruled out for these alone.
    guessed: dict[str, str]
    # Whether the size leaves out a measurement that decides the fit and that others publish.
    incomplete: bool
    # The size as the garment has it.
    size: dict


def _clearly_wrong(
    lines: list[ExplanationLine], tolerated: dict[str, set[str]]
) -> list[ExplanationLine]:
    """The zones a size is judged clearly wrong at, as far as this person is concerned.

    Too tight or too loose is the explanation saying that the size does not fit there, beyond
    what the tolerances of both measurements account for, and the answer is held to it. A flaw
    the person has already kept a garment despite, in that direction, is the exception: the
    judgement still says so, as it always does, but for this person it is no reason to doubt
    the size. A leg that is too long is the other: a hem shortens it, and trousers nine
    centimetres too long, which fitted everywhere else, used to come out as the closest size and
    not one that fits. One that is too short stays wrong, since there is nothing to let down.
    """
    return [
        line
        for line in lines
        if line.assessment in CLEARLY_WRONG
        and FLAW_DIRECTION[line.assessment] not in tolerated.get(line.zone, ())
        and not (FLAW_DIRECTION[line.assessment] == "loose" and line.zone in HEMMED_ZONES)
    ]


def _no_size_closer(
    best: _Candidate,
    compared: list[_Candidate],
    tolerated: dict[str, set[str]],
    supposed: set[str],
    category: str,
) -> list[str]:
    """The critical zones where a size is snug or roomy and no size of the garment comes closer.

    Snug and roomy are no reason to doubt a size: where another size would do better at that zone,
    this one was chosen for how it does at the others. Where none would, the person is at the end
    of what the garment is made in, and nothing said so: the smallest shirt, four centimetres
    roomy at the collar, came out at 0.88, surer than a shirt that fitted, because no other size
    came near it. Every size measured at the zone is looked at, the ones that were not candidates
    too, since what is said is about the garment.

    Left out, as elsewhere: a flaw the person has kept a garment despite, a leg that is too long,
    and a zone judged on the generic band, which was chosen for no garment in particular.
    """
    zones = []
    for line in best.lines:
        if not line.critical or line.assessment not in SLIGHTLY_OFF:
            continue
        direction = FLAW_DIRECTION[line.assessment]
        if direction in tolerated.get(line.zone, ()):
            continue
        if direction == "loose" and line.zone in HEMMED_ZONES:
            continue
        if line.zone in supposed and not has_default_ease(category, line.zone):
            continue
        eases = [
            other.ease_cm
            for size in compared
            for other in size.lines
            if other.zone == line.zone and other.ease_cm is not None
        ]
        if line.ease_cm == (min(eases) if direction == "loose" else max(eases)):
            zones.append(line.zone)
    return zones


def _cannot_be_let_out(
    lines: list[ExplanationLine], tolerated: dict[str, set[str]], guessed: dict[str, str]
) -> bool:
    """Whether a size is too tight at a critical zone, where a seam cannot be let out.

    A miss that rests only on a generic band, or on a fabric nobody described, does not count: a
    pair of jeans with two centimetres of ease at the hips, which is how jeans are cut, used to get
    no size at all, because the generic band of a girth starts at six.
    """
    return any(
        line.critical and FLAW_DIRECTION[line.assessment] == "tight" and line.zone not in guessed
        for line in _clearly_wrong(lines, tolerated)
    )


def _breaks_a_constraint(
    lines: list[ExplanationLine],
    ruled_out: dict[str, frozenset[str]],
    guessed: dict[str, str],
) -> bool:
    """Whether a size is too tight or too loose where the person has ruled that out.

    Unlike in _clearly_wrong, a garment the person once kept despite that flaw does not excuse
    it: the constraint is what the person says now, the kept garment what they accepted then. A
    miss against a generic band counts too, because here it is not alone: the person has said
    which way they cannot wear.
    """
    for line in lines:
        missed = guessed.get(line.zone)
        if missed is None and line.assessment in CLEARLY_WRONG:
            missed = FLAW_DIRECTION[line.assessment]
        if missed == "loose" and line.zone in HEMMED_ZONES:
            continue
        if missed in ruled_out.get(line.zone, ()):
            return True
    return False


def _incomplete_sizes(garment: dict, crit: set[str]) -> list[bool]:
    """Which sizes leave out a measurement that decides the fit and that another size publishes.

    A score is a mean over the zones a size was compared on, so the fewer they are the easier it
    is to score well: beside four sizes measured at five places, an XXL measured at the sleeve
    alone was the size named. A size whose critical zones are only some of those another size
    publishes cannot be compared with it. Where no size publishes a critical zone, every zone
    counts. This reads the garment alone, so it says nothing about the person.
    """
    published = [
        {m.zone for m in ZONE_MAPPINGS if m.garment_key in size.get("finished_measurements", {})}
        for size in garment.get("sizes", [])
    ]
    everything = set().union(*published)
    decisive = (crit & everything) or everything
    held = [zones & decisive for zones in published]
    return [any(zones < other for other in held) for zones in held]


def _short_by_design(garment: dict) -> set[str]:
    """The zones where the garment stops short on purpose, and which are not compared.

    A pair of shorts with an inseam of 22 cm, against a leg of 81, was too short by 59 and named
    only as the closest there was, for a person it fitted. The longest of the sizes decides, so a
    zone is compared for all of them or for none. This reads the garment alone, so it says nothing
    about the person. A garment that gives an ease for the zone, or calls it critical, has said how
    long it is meant to be there, and is taken at its word.
    """
    declared = garment.get("intended_ease") or {}
    crit = critical_zones(garment.get("category", ""), garment)
    short = set()
    for mapping in ZONE_MAPPINGS:
        limit = SHORT_BY_DESIGN_CM.get(mapping.zone)
        if limit is None or mapping.zone in declared or mapping.zone in crit:
            continue
        lengths = [
            _cm(measurement["value"], measurement["unit"])
            for size in garment.get("sizes", [])
            if (measurement := (size.get("finished_measurements") or {}).get(mapping.garment_key))
        ]
        if lengths and max(lengths) < limit:
            short.add(mapping.zone)
    return short


def _best_first(sizes: list[_Candidate]) -> list[_Candidate]:
    """The sizes by score, and the smaller first among those that score the same.

    Every size inside the bands scores the same, and a band can hold two or three. The first the
    garment listed used to win, so one garment had two answers, the smaller size or the larger,
    depending on which end its maker began the list from. Smaller is told by the critical zones
    first, a waist before an inseam, and only by zones judged in every size.
    """
    if not sizes:
        return []
    eases = [{x.zone: x for x in c.lines if x.ease_cm is not None} for c in sizes]
    shared = set.intersection(*(set(e) for e in eases))

    def room(ease: dict[str, ExplanationLine], critical: bool) -> float:
        return round(sum(ease[z].ease_cm for z in shared if ease[z].critical == critical), 1)

    order = sorted(
        range(len(sizes)),
        key=lambda i: (-sizes[i].score, room(eases[i], True), room(eases[i], False)),
    )
    return [sizes[i] for i in order]


def _assess(ease: float, lo: float, hi: float, slack: float, give: float = 0.0) -> str:
    """The judgement of one zone. What the fabric gives counts on the tight side only."""
    if ease < lo - slack - give:
        return "too_tight"
    if ease < lo:
        return "snug"
    if ease > hi + slack:
        return "too_loose"
    if ease > hi:
        return "roomy"
    return "as_cut"


# --------------------------------------------------------------------------- the matcher


def recommend(
    profile: dict,
    garment: dict,
    disclosure_level: str | None = None,
    now: datetime | None = None,
) -> MatchReport:
    # How old a measurement is depends on the day of the calculation. A caller that needs the
    # same answer on any day, a test or a demo, passes the day.
    now = now or _now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    # What cannot be read stops the answer here, before anything is computed from it.
    version_notes = _version_notes(profile, garment)
    disclosure_level = _disclosure_level(profile, disclosure_level)
    check_numbers(profile, garment)
    _check_dates(profile)
    garment = _distinct_sizes(garment)
    withheld_zones = _withheld_zones(profile, garment.get("category", ""))
    # What the report says about a layer the person listed whole in never_share stays on the
    # report, for the person, and to_json keeps it from the verifier. With the history listed,
    # returned_sizes_removed and its 41 would tell the shop, at every level, which size the
    # person had sent back.
    never = _never_shared(profile)
    held_back: list[Notice] = []

    def private(*layers: str) -> bool:
        return bool(never.intersection(layers))

    def about(caveat: Notice, *layers: str) -> Notice:
        """The caveat, held back from the verifier if it speaks about a layer kept private."""
        if private(*layers):
            held_back.append(caveat)
        return caveat

    def about_zones(caveat: Notice, zones: Iterable[str]) -> Notice:
        """The caveat, held back if every zone it rests on is one the person keeps private.

        It names none of them, but with the others explained beside it, it does not need to.
        """
        if withheld_zones and set(zones) <= set(withheld_zones):
            held_back.append(caveat)
        return caveat

    category = garment.get("category", "")
    flat = garment.get("measurement_method") == "flat_laid"
    crit = critical_zones(category, garment)
    stretch = _usable_stretch(garment)
    prod_tol = garment.get("production_tolerance") or {"value": 1.0, "unit": "cm"}
    prod_tol_cm = _cm(prod_tol["value"], prod_tol["unit"])
    declared_ease = garment.get("intended_ease") or {}

    body = _as_counted(
        ((profile.get("body") or {}).get("measurements")) or {}, _never_shared(profile)
    )
    unknown_measurements = _unknown_measurements(profile, body)
    history_offsets, history_n, brand_history_n, history_evidence = _history_offsets(
        profile, garment, now
    )
    tolerated = _tolerances(profile, garment)
    ruled_out = {m.zone: _ruled_out(profile, category, m.zone) for m in ZONE_MAPPINGS}

    caveats: list[Notice] = list(version_notes)
    # The zones judged against a category default because the garment declares no usable band
    # for them. A set, since the band belongs to the document and not to a size.
    supposed_bands: set[str] = set()
    # The zones whose declared band no value can satisfy. Read from the garment and not from the
    # comparison: named only where something was compared, they would say which measurements the
    # profile has.
    reversed_ease_zones = sorted(
        zone
        for zone, band in declared_ease.items()
        if zone in MAPPED_ZONES
        and _cm(band["min"], band["unit"]) > _cm(band["max"], band["unit"])
    )
    # What the garment leaves unsaid and the comparison assumes instead: a fabric that does not
    # stretch, a production tolerance of 1 cm. Counted only where the assumption was used, on a
    # girth for the fabric and on a measurement without a tolerance of its own for the tolerance,
    # so an answer that compared nothing assumed neither. Each used to pass without a word, and an
    # answer about a garment that declares neither was as sure as one about a garment that does.
    declares_stretch = _declares_stretch(garment)
    declares_tolerance = bool(garment.get("production_tolerance"))
    assumed_stretch = assumed_tolerance = False

    # A measurement this implementation has no mapping for is silently dropped
    # otherwise. Saying so is the difference between an answer that can be
    # corrected and one that only looks complete. A sleeve or a leg that is short by
    # design is not compared either, and is named with them.
    short_zones = _short_by_design(garment)
    known_keys = {m.garment_key for m in ZONE_MAPPINGS if m.zone not in short_zones}
    unused_keys = sorted(
        {
            key
            for size in garment.get("sizes", [])
            for key in (size.get("finished_measurements") or {})
        }
        - known_keys
    )

    # The same silence, one vocabulary over. A zone with no mapping is dropped whether the garment
    # named it or our own category default did, and the answer comes out looking as complete as one
    # where every zone was weighed.
    unreachable_critical = sorted(crit - MAPPED_ZONES)
    unused_ease_zones = sorted(set(declared_ease) - MAPPED_ZONES)
    expected = expected_zones(category, garment)

    incomplete_sizes = _incomplete_sizes(garment, crit)
    scored: list[_Candidate] = []
    # What the answer rests on, for based_on: the measurements compared, the preferences that
    # decided a zone compared, and whether what the history taught moved one.
    compared: set[str] = set()
    deciding: list[dict] = []
    offset_applied = False

    for size, incomplete in zip(garment.get("sizes", []), incomplete_sizes):
        label = size["size_label"]
        finished = size.get("finished_measurements", {})
        lines: list[ExplanationLine] = []
        guessed: dict[str, str] = {}
        penalty = 0.0
        weight_total = 0.0

        for mapping in ZONE_MAPPINGS:
            if mapping.zone in short_zones:
                continue
            gm = finished.get(mapping.garment_key)
            key = body_key(category, mapping.zone)
            bm = body.get(key)
            is_critical = mapping.zone in crit
            if gm is None:
                if is_critical or mapping.zone in expected:
                    # A zone the garment never published is not the same as a zone this category
                    # does not have. Skipping it took the zone out of the denominator too, so a
                    # document that left out the shoulders of a shirt scored like one that
                    # measured them and found them right. The same held for the zones that are
                    # not critical: a shirt measured at the collar and the shoulders alone scored
                    # above the same shirt measured at five places.
                    lines.append(
                        ExplanationLine(
                            zone=mapping.zone,
                            assessment="unknown",
                            critical=is_critical,
                            reason=UNPUBLISHED,
                        )
                    )
                continue
            if bm is None:
                lines.append(
                    ExplanationLine(
                        zone=mapping.zone,
                        assessment="unknown",
                        critical=is_critical,
                        reason=UNMEASURED,
                    )
                )
                continue

            compared.add(key)
            preference = _deciding_preference(profile, category, mapping.zone)
            if preference is not None and all(preference is not p for p in deciding):
                deciding.append(preference)
            if abs(history_offsets.get(mapping.zone, 0.0)) > 0.01:
                offset_applied = True

            # A width taken flat is half a girth, and so is its tolerance: one factor turns both
            # into girths, so the two cannot come apart. A tolerance follows its measurement the
            # way it follows its unit.
            to_girth = 2.0 if flat and mapping.doubles_when_flat_laid else 1.0
            g_cm = _cm(gm["value"], gm["unit"]) * to_girth
            b_cm = _cm(bm["value"], bm["unit"])
            ease = g_cm - b_cm
            # What the fabric can give is room for a garment tighter than it was meant to be, and
            # nothing for one that is not. It used to widen every girth, so the same shirt in a
            # stretch cloth came out too loose at the collar for the person it fitted in a rigid
            # one. A garment is measured without stretching it, and its ease is taken the same way.
            stretches = not mapping.linear and mapping.zone not in RIGID_GIRTHS
            give = g_cm * stretch if stretches else 0.0
            if stretches and not declares_stretch:
                assumed_stretch = True

            band = declared_ease.get(mapping.zone)
            if mapping.zone in reversed_ease_zones:
                # An empty interval is not a typo whose intention is known: it is a
                # document asserting something impossible. Swapping the two numbers
                # would be guessing, so the declared ease is treated as absent and
                # the fallback is paid for like any other.
                band = None
            if band is not None:
                lo = _cm(band["min"], band["unit"])
                hi = _cm(band["max"], band["unit"])
            else:
                lo, hi = default_ease(
                    category,
                    mapping.zone,
                    mapping.linear,
                    rigid=declares_stretch and not stretch,
                    lettered=garment.get("size_system") == "alpha",
                )
                supposed_bands.add(mapping.zone)
            generic = band is None and not has_default_ease(category, mapping.zone)

            shift = _preference_shift(profile, category, mapping.zone, mapping.offset_scale)
            shift += history_offsets.get(mapping.zone, 0.0) * mapping.offset_scale
            lo, hi = lo + shift, hi + shift

            # A garment's tolerance is in the unit of its measurement too, and on the same girth.
            garment_tol = _cm(gm["tolerance"], gm["unit"]) if "tolerance" in gm else prod_tol_cm
            garment_tol *= to_girth
            if "tolerance" not in gm and not declares_tolerance:
                assumed_tolerance = True
            meas_tol = garment_tol + _body_tolerance_cm(bm)
            assessment = _assess(ease, lo, hi, meas_tol, give)
            if generic and assessment in ("too_tight", "too_loose"):
                # Outside a band chosen for no garment in particular. That is a reason to be less
                # sure, not a verdict, unless the garment is smaller than the body itself, which
                # takes no band to see; and even then a fabric nobody described may give.
                smaller_than_the_body = ease < -(meas_tol + give)
                if not smaller_than_the_body or (stretches and not declares_stretch):
                    guessed[mapping.zone] = FLAW_DIRECTION[assessment]
                if not smaller_than_the_body:
                    assessment = "snug" if assessment == "too_tight" else "roomy"

            if ease < lo:
                distance = lo - ease
            elif ease > hi:
                distance = ease - hi
            else:
                distance = 0.0

            scale = max(1.0, meas_tol + (1.0 if mapping.linear else 3.0))
            if ease < lo:
                scale += give
            zone_penalty = distance / scale
            if is_critical and ease < lo:
                zone_penalty *= 1.5  # too tight in a zone that cannot be let out
            missed = "loose" if ease > hi else "tight"
            if distance and missed in tolerated.get(mapping.zone, ()):
                zone_penalty *= TOLERATED_WEIGHT  # a flaw this person has kept a garment despite
            w = CRITICAL_WEIGHT if is_critical else 1.0
            penalty += zone_penalty * w
            weight_total += w

            lines.append(
                ExplanationLine(
                    zone=mapping.zone,
                    assessment=(
                        LENGTH_WORDS.get(assessment, assessment)
                        if mapping.zone in LENGTH_ZONES
                        else assessment
                    ),
                    critical=is_critical,
                    ease_cm=round(ease, 1),
                    intended_ease_cm=(round(lo, 1), round(hi, 1)),
                )
            )

        if weight_total == 0:
            continue
        # Whether the size is in stock is not weighed: the score says how it fits. It used to be
        # halved when it was not, and then the answer named the second best. A shop that says one
        # size after another is sold out would read the best and the second from two answers, and
        # know more of the body than either tells.
        score = 1.0 / (1.0 + penalty / weight_total)
        scored.append(_Candidate(score, label, lines, guessed, incomplete, size))

    scored = _best_first(scored)
    measured = scored

    # A history entry pointing at this very document is not evidence about a
    # similar garment: it is this garment, already worn by this person. Where the
    # outcome says the size was wrong, recommending it again would make the
    # correctability the specification promises purely nominal. The entry does not
    # outweigh the calculation, it removes one option from it.
    returned_labels = _sizes_already_returned(profile, garment)
    rejected = [c for c in scored if _label_key(c.label) in returned_labels]
    left = [c for c in scored if c not in rejected]
    all_returned = bool(rejected) and not left

    # A size that cannot be compared with the others, because it leaves out what decides the fit,
    # leaves the candidates too, and so does one that does not fit. A size judged too tight where
    # the garment cannot be let out does not, however it does elsewhere and however it compares
    # with the others. Like a size already returned, it comes back among the alternatives with
    # the reason. The scores weigh such a zone heavily already, so this seldom changes which size
    # wins. It matters when every size is too tight there: the answer used to be the least tight
    # of them, named with the confidence of one that fits. A size outside a constraint the person
    # declared is held the same way, and comes back with a reason of its own, which names neither
    # the zone nor the preference.
    def does_not_fit(size: _Candidate, lines: list[ExplanationLine]) -> str | None:
        """Why a size does not fit, going by these of its lines, or None if nothing says so."""
        if _cannot_be_let_out(lines, tolerated, size.guessed):
            return TOO_TIGHT
        if _breaks_a_constraint(lines, ruled_out, size.guessed):
            return OUTSIDE_LIMIT
        return None

    def shown(lines: list[ExplanationLine]) -> list[ExplanationLine]:
        """The lines that may leave: those about a measurement the person keeps private do not."""
        return [line for line in lines if line.zone not in withheld_zones]

    unmeasured = [c for c in left if c.incomplete]
    unfit = {c: why for c in left if not c.incomplete and (why := does_not_fit(c, c.lines))}
    candidates = [c for c in left if c not in unmeasured and c not in unfit]
    nothing_fits = bool(left) and not candidates
    # With no candidate the answer still says how the closest size does, among those that can be
    # compared if there are any.
    scored = candidates or left or rejected
    scored = [c for c in scored if not c.incomplete] or scored

    # The day and no more, in UTC: a time to the second is the same in reports computed together
    # for two verifiers, and lets them recognise one person (spec/04-privacy.md, DI2).
    computed_at = now.astimezone(timezone.utc).date().isoformat()

    if not scored:
        # Cold start: nothing to compare numerically. Fall back on what the person actually wore.
        # This path is the whole argument for the history layer — it works with zero measurements.
        label, conf, why_none, purchases, removed = _history_only_size(
            profile, garment, returned_labels
        )
        # Which side is empty decides who is being told to do something. Blaming the
        # profile when the garment carries no measurements sends the one person who
        # cannot fix it off to measure themselves again.
        garment_has_measurements = any(
            size.get("finished_measurements") for size in garment.get("sizes", [])
        )
        nothing_to_compare = (
            Notice("garment_without_measurements")
            if not garment_has_measurements
            else about(Notice("profile_without_usable_measurements"), "body")
        )
        if label is not None:
            line = ExplanationLine(
                "overall", "unknown", reason=FROM_HISTORY, withheld=private("history")
            )
        elif not garment_has_measurements:
            line = ExplanationLine("overall", "unknown", reason=UNPUBLISHED)
        else:
            line = ExplanationLine(
                "overall", "unknown", reason=UNMEASURED, withheld=private("body")
            )
        return MatchReport(
            cut_profile_id=garment.get("cut_profile_id", ""),
            recommended_size=label,
            confidence=conf,
            disclosure_level=disclosure_level,
            explanation=[line],
            # The answer rests on the purchases it was derived from, all of the garment's brand, or
            # of the garment itself when it names none: any other is refused here, and nothing was
            # compared.
            based_on=_based_on(
                profile,
                compared=set(),
                preferences=0,
                history=purchases,
                same_brand=purchases if garment.get("brand") else 0,
                offset_applied=False,
            ),
            caveats=(
                [nothing_to_compare]
                + ([about(Notice("history_only"), "history")] if label else [])
                + (
                    [about(Notice("returned_sizes_removed", tuple(removed)), "history")]
                    if label and removed
                    else []
                )
                # With no size named, why the history could not be used.
                + [about(notice, "history") for notice in why_none]
                + version_notes
                + _one_label_for_two(garment)
                + ([Notice("size_out_of_stock")] if label and _out_of_stock(garment, label) else [])
            ),
            improve_by=_improvements(body, profile, garment),
            computed_at=computed_at,
            withheld_zones=withheld_zones,
            unknown_measurements=unknown_measurements,
            withheld_caveats=held_back,
        )

    best = scored[0]
    best_lines = best.lines
    # The distance from the next best size, or None when there is no other to be mistaken for. A
    # size set aside because it was not measured enough might have been the better one, so beside
    # it no distance counts: leaving out what would have told must not make an answer surer.
    margin = best.score - scored[1].score if len(scored) > 1 else None
    if unmeasured:
        margin = 0.0

    confidence = _confidence(
        body=body,
        lines=best_lines,
        margin=margin,
        history_evidence=history_evidence,
        supposed_bands=supposed_bands,
        unreachable_critical_n=len(unreachable_critical),
        assumed_n=int(assumed_stretch) + int(assumed_tolerance),
        category=category,
        now=now,
    )

    ceiling = _label_estimate_ceiling(body, best_lines, category)
    if confidence > ceiling:
        confidence = ceiling
        caveats.append(
            # Capped as it is for an answer drawn from purchase history alone.
            about(Notice("measurements_estimated"), "body")
        )

    # intended_ease_missing, further down, is the caveat that goes with this one.
    confidence = min(confidence, _generic_band_ceiling(best_lines, supposed_bands, category))

    # An answer is held to its own explanation. A size named while the explanation calls it too
    # tight or too loose somewhere used to come with the confidence of one that fits: for a
    # 120 cm chest the answer was a 42 at 0.80, a shirt with no ease left there. It is still
    # named, as the closest there is, but no surer than a cold start, and the person is told at
    # every level, without the zone, which only the explanation names, unless they keep the body
    # to themselves, or the one measurement it rests on. A zone outside a generic band holds the
    # answer the same way and for less: nobody said how this garment is meant to fit there.
    if not (all_returned or nothing_fits):
        misfits = [line.zone for line in _clearly_wrong(best_lines, tolerated)]
        doubts = [
            zone
            for zone, missed in best.guessed.items()
            if missed not in tolerated.get(zone, ())
            and not (missed == "loose" and zone in HEMMED_ZONES)
        ]
        if misfits:
            confidence = min(confidence, COLD_START_CEILING)
            caveats.append(about_zones(Notice("closest_size_only"), misfits))
        elif doubts:
            confidence = min(confidence, COLD_START_CEILING)
            caveats.append(about_zones(Notice("outside_generic_ease"), doubts))
        elif confidence >= NAMED_FROM and (
            at_the_end := _no_size_closer(best, measured, tolerated, supposed_bands, category)
        ):
            # The confidence stays: it says how sure the choice among these sizes is, and it is.
            caveats.append(about_zones(Notice("critical_zone_off"), at_the_end))

    if supposed_bands:
        caveats.append(Notice("intended_ease_missing"))
    # About the garment, not the profile, so said at every level.
    if assumed_stretch:
        caveats.append(Notice("stretch_missing"))
    if assumed_tolerance:
        caveats.append(Notice("tolerance_missing"))
    caveats += _one_label_for_two(garment)
    caveats += about_names("intended_ease_reversed", reversed_ease_zones)
    caveats += about_names("garment_measurements_not_used", unused_keys)
    if not crit:
        caveats.append(Notice("no_critical_zones_for_category"))
    caveats += about_names("critical_zones_not_supported", unreachable_critical)
    caveats += about_names("intended_ease_not_used", unused_ease_zones)
    # Which side is missing decides which caveat it is, as in the cold start. A zone the
    # garment does not publish is named at every level, critical or not, since the garment is the
    # shop's own; one the profile lacks is named only where an explanation is sent, since naming
    # it here would tell the verifier what the profile lacks. A shirt without its shoulders used
    # to be put down to the profile, which had them.
    unpublished = sorted(line.zone for line in best_lines if line.reason == UNPUBLISHED)
    decisive = {line.zone for line in best_lines if line.critical}
    caveats += about_names(
        "critical_zones_not_published", [zone for zone in unpublished if zone in decisive]
    )
    caveats += about_names(
        "zones_not_published", [zone for zone in unpublished if zone not in decisive]
    )
    if any(line.reason == UNMEASURED for line in best_lines):
        caveats.append(about(Notice("profile_measurements_missing"), "body"))
    if confidence < 0.4:
        caveats.append(Notice("low_confidence"))

    left_aside = sorted(
        {
            size["size_label"]
            for size, incomplete in zip(garment.get("sizes", []), incomplete_sizes)
            if incomplete
        }
    )
    if left_aside:
        # About the garment, so said at every level, and of every such size, whatever else was
        # found about it: which of them had another reason is the person's.
        caveats.append(Notice("sizes_incomplete", tuple(left_aside)))
    if rejected and not all_returned:
        sent_back = tuple(sorted({c.label for c in rejected}))
        caveats.append(about(Notice("returned_sizes_removed", sent_back), "history"))
    if all_returned:
        # Every size on offer has already come back. Naming one anyway would be
        # worse than naming none, and the person is owed the reason rather than
        # a silent shrug.
        caveats.append(about(Notice("no_size_all_returned"), "history"))
    if nothing_fits:
        # The same, for sizes too tight where they cannot be let out, outside a constraint the
        # person declared or not measured enough, and the reason goes out at every level: without
        # it a result_only answer reads as not knowing, when what is known is that nothing here
        # fits. It names no zone and no preference, and it is held back when it speaks about
        # something the person keeps to themselves: the sizes are judged against the body, a
        # constraint is a preference, and where some sizes came back the garment has one more
        # than these reasons account for.
        by_constraint = OUTSIDE_LIMIT in unfit.values()
        reasons = [why for why in (TOO_TIGHT, OUTSIDE_LIMIT) if why in unfit.values()]
        reasons += [NOT_MEASURED] if unmeasured else []
        nothing = about(
            Notice("no_size_fits", tuple(reasons)),
            *(["preferences"] if by_constraint else []),
            *(["history"] if rejected else []),
        )
        if any(does_not_fit(c, shown(c.lines)) is None for c in unfit):
            held_back.append(nothing)
        caveats.append(nothing)
    if all_returned or nothing_fits:
        # The reason has just been given, and "not enough signal" would be false next to it.
        recommended = None
    else:
        recommended = best.label if confidence >= NAMED_FROM else None
        if recommended is None:
            caveats.append(Notice("no_size_low_signal"))
        elif _out_of_stock({"sizes": [best.size]}, best.label):
            caveats.append(Notice("size_out_of_stock"))

    def set_aside(size: _Candidate) -> dict:
        """A size that was not a candidate, as an alternative that says why.

        What the garment left out comes first, because it is the shop's own and gives nothing
        away. A reason that speaks about a layer the person keeps private marks the size as
        withheld, and so does one that rests only on a measurement they keep private: too tight to
        alter, said of each size of a sweater, whose only critical zone is the chest, was a
        judgement of the chest they had asked to keep.
        """
        withheld = False
        if size.incomplete:
            reason = NOT_MEASURED
        elif size in rejected:
            reason, withheld = ALREADY_RETURNED, private("history")
        elif (why := does_not_fit(size, shown(size.lines))) is not None:
            reason, withheld = why, why == OUTSIDE_LIMIT and private("preferences")
        else:
            reason, withheld = unfit[size], True
        aside = {"size_label": size.label, "score": round(size.score, 2), "reason": reason}
        return {**aside, "withheld": True} if withheld else aside

    # The closest size comes first among them when it is not the one named: an answer too unsure
    # to name a size used to list the others and leave out the best.
    if all_returned or nothing_fits:
        offered = []
    else:
        offered = scored[1:4] if recommended is not None else scored[:3]

    return MatchReport(
        cut_profile_id=garment.get("cut_profile_id", ""),
        recommended_size=recommended,
        recommended_score=None if recommended is None else round(best.score, 2),
        confidence=confidence,
        disclosure_level=disclosure_level,
        alternatives=[{"size_label": c.label, "score": round(c.score, 2)} for c in offered]
        + [set_aside(c) for c in [*rejected, *unmeasured, *unfit]],
        explanation=best_lines,
        based_on=_based_on(
            profile,
            compared=compared,
            preferences=len(deciding),
            history=history_n,
            same_brand=brand_history_n,
            offset_applied=offset_applied,
        ),
        caveats=caveats,
        improve_by=_improvements(body, profile, garment),
        computed_at=computed_at,
        withheld_zones=withheld_zones,
        unknown_measurements=unknown_measurements,
        withheld_caveats=held_back,
        withheld_bands=bool(never.intersection(("preferences", "history"))),
    )


def _never_shared(profile: dict) -> set[str]:
    """What the person listed in never_share: measurement keys, or whole layers."""
    return set((profile.get("disclosure_defaults") or {}).get("never_share") or [])


def _based_on(
    profile: dict, *, compared: set[str], preferences: int, history: int, same_brand: int,
    offset_applied: bool
) -> dict:
    """What an answer rests on, in counts: what it used, not what the profile holds.

    The counts used to be of the whole profile: seven measurements and four preferences for a
    shirt compared on five and decided by two, as if the inseam, or a preference about trousers,
    had a part in it. At every level, that told the verifier how full the profile is, and not what
    the answer rests on. A measurement the person listed in never_share is not counted, and a
    layer listed whole leaves its counts out: a zero would say that nothing of the kind was used.
    """
    never = _never_shared(profile)
    based_on: dict = {}
    if "body" not in never:
        based_on["body_signals"] = len(compared - never)
    if "preferences" not in never:
        based_on["preference_signals"] = preferences
    if "history" not in never:
        based_on["history_signals"] = history
        based_on["brand_specific_history_signals"] = same_brand
        based_on["learned_offset_applied"] = offset_applied
    return based_on


def _unknown_measurements(profile: dict, body: dict) -> list[str]:
    """The body measurements this implementation cannot read, by the names they were given.

    Such a measurement is left out of the answer, which used to say only that some zone had no
    matching measurement, while improve_by asked for the very measurement the person had just
    written as "chest". Keys prefixed x_ are extensions the schema allows, so not knowing them is
    expected and they are not named. Nor is anything the person listed in never_share: a name
    alone says that the measurement exists.
    """
    never = _never_shared(profile)
    if "body" in never:
        return []
    return sorted(
        key
        for key in body
        if key not in KNOWN_BODY_KEYS and not key.startswith("x_") and key not in never
    )


def _withheld_zones(profile: dict, category: str) -> list[str]:
    """The zones whose explanation must never leave, because the person listed them.

    never_share names measurement keys or whole layers. A zone is withheld when the body
    measurement it is compared against for this category is named, or when the whole body
    layer is: a trouser waist kept private takes the waist out of a pair of jeans, and leaves
    the waist of a shirt where it is. The measurement still counts, to a step (_as_counted): the
    computation happens where the profile lives, and what the list governs is what leaves it.
    """
    never = _never_shared(profile)
    if not never:
        return []
    return sorted(
        m.zone for m in ZONE_MAPPINGS if "body" in never or body_key(category, m.zone) in never
    )


def _label_estimate_ceiling(body: dict, lines: list[ExplanationLine], category: str) -> float:
    """How confident an answer may be, given which of its measurements are label estimates.

    A size label from one brand says close to nothing about another's, which is why a cold
    start is capped. A body measurement estimated from size labels is that same evidence
    written down as a measurement, and letting it lift an answer past the cap would undo the
    cap one step removed. Above the ceiling, confidence is earned only by the measurements
    used that are not label estimates, critical zones weighing as much as they do when the
    size is chosen. Measurements the garment does not use are not counted, either way.
    """
    return _ceiling(
        lines,
        {
            zone
            for zone in MAPPED_ZONES
            if (body.get(body_key(category, zone)) or {}).get("source")
            == "estimated_from_size_labels"
        },
    )


def _generic_band_ceiling(
    lines: list[ExplanationLine], supposed_bands: set[str], category: str
) -> float:
    """How confident an answer may be, given which of its zones had only the generic ease band.

    That band was chosen for no garment in particular. A size inside it used to be as sure as one
    judged on a band of its category, and the band is about three sizes wide: a coat cut with 19
    cm of ease at the chest, an ordinary coat, came out two sizes too small at 0.55. Being
    inside a guess is no better evidence than being outside it, so the same ceiling holds as for
    measurements estimated from labels, and in the same proportion: at 0.40 when nothing else was
    behind the answer, and higher as more of it, critical zones counting triple, was judged on the
    ease the garment gives or its category has.
    """
    return _ceiling(
        lines, {zone for zone in supposed_bands if not has_default_ease(category, zone)}
    )


def _ceiling(lines: list[ExplanationLine], guesses: set[str]) -> float:
    """The most an answer may claim when some of the zones it judged, these, rest on a guess."""
    total = guessed = 0.0
    for line in lines:
        if line.assessment == "unknown":
            continue
        weight = CRITICAL_WEIGHT if line.critical else 1.0
        total += weight
        if line.zone in guesses:
            guessed += weight
    if not total or not guessed:
        return 1.0
    return round(COLD_START_CEILING + (1.0 - COLD_START_CEILING) * (total - guessed) / total, 3)


def _confidence(
    *, body, lines, margin, history_evidence, supposed_bands, unreachable_critical_n, assumed_n,
    category, now
) -> float:
    known = [l for l in lines if l.assessment != "unknown"]
    if not known:
        return 0.05
    # Over the zones the garment was expected to publish, not over the ones it did: a zone left
    # out is a line here, unknown, and counts against the answer like one the profile lacks.
    coverage = len(known) / max(1, len(lines))
    # A critical zone this implementation cannot reach counts against the score, not out of it.
    # Leaving it out of the denominator made an answer that never looked at the bust of a dress
    # score exactly like one where the bust had been measured and fitted.
    critical_known = [l for l in known if l.critical]
    critical_total = len([l for l in lines if l.critical]) + unreachable_critical_n
    # An empty critical set is not full coverage of nothing. It means this implementation has no
    # critical zones for the category and nothing was weighted as harder to alter than the rest,
    # which is a gap in the answer and has to cost like one. DEFAULT_EASE already works this way:
    # a missing ease band falls back and pays a penalty instead of passing unnoticed.
    critical_coverage = len(critical_known) / critical_total if critical_total else 0.0

    # How good the measurements behind this answer are: only those this garment uses, critical
    # zones weighing as much as they do when the size is chosen. An average over the whole profile
    # let a measurement no shirt reads, or a handful of invented ones, move every answer. The
    # history behind the answer is weighed the same way, zone by zone, so an old outcome says less
    # about a girth, as an old measurement does, and as much as ever about a length.
    linear_zones = {m.zone: m.linear for m in ZONE_MAPPINGS}
    weighted = history = total = 0.0
    for line in known:
        measurement = body[body_key(category, line.zone)]
        weight = CRITICAL_WEIGHT if line.critical else 1.0
        weighted += weight * _measurement_quality(measurement, linear_zones[line.zone], now)
        history += weight * min(1.0, history_evidence.get(line.zone, 0.0) / 6.0)
        total += weight
    source_quality = weighted / total
    history_factor = history / total

    margin_factor = 1.0 if margin is None else min(1.0, margin / 0.12)
    # What judging against category defaults costs is a share of the zones compared, not a count
    # of comparisons. Counted once for every size and every zone, the same missing band cost four
    # times as much on a garment of four sizes, reached the cap at its second zone, and cost a
    # garment less the fewer measurements it published.
    supposed = [line for line in known if line.zone in supposed_bands]
    fallback_penalty = 0.15 * len(supposed) / len(known)
    # The fabric or the tolerance the garment does not declare, each assumed. A term of its own:
    # a garment with no ease bands at all reaches the cap above already, and counted there these
    # would cost nothing on exactly the garments that leave out the most.
    assumed_penalty = 0.03 * assumed_n

    raw = (
        0.05
        + 0.25 * coverage
        + 0.20 * critical_coverage
        + 0.25 * source_quality
        + 0.15 * margin_factor
        + 0.10 * history_factor
        - fallback_penalty
        - assumed_penalty
    )
    return max(0.0, min(1.0, round(raw, 3)))


def _improvements(body: dict, profile: dict, garment: dict) -> list[Notice]:
    """What the person could add, or take again, to make the next answer better.

    It asks only for the measurements this garment uses, critical zones first. It used to go
    through the whole vocabulary in alphabetical order: a shirt asked Luca for his thigh and his
    inseam, and asked a new profile for its arm, chest and hips, leaving out the neck and the
    shoulders, the two zones a shirt cannot be let out at.

    It leaves only from explained up, and even there it never names a measurement the person
    listed in never_share, and none at all when the whole body layer is listed. A remeasure with
    hip_circumference would tell the verifier that the profile holds the hips the person had
    kept to themselves, and that they were taken from memory. Nor does it ask for a history the
    person listed: offered only when the history is empty, the suggestion told the verifier, by
    its absence, that there is one.
    """
    out: list[Notice] = []
    never = _never_shared(profile)

    def nameable(key: str) -> bool:
        return "body" not in never and key not in never

    category = garment.get("category", "")
    crit = critical_zones(category, garment)
    published = {
        key
        for size in garment.get("sizes", [])
        for key in (size.get("finished_measurements") or {})
    }
    short = _short_by_design(garment)
    used = sorted(
        (m for m in ZONE_MAPPINGS if m.garment_key in published and m.zone not in short),
        key=lambda m: (m.zone not in crit, body_key(category, m.zone)),
    )
    needed = [body_key(category, m.zone) for m in used]
    missing = [k for k in needed if k not in body and nameable(k)]
    if missing:
        out.append(Notice("add_measurements", tuple(missing[:3])))
    weak = [
        k
        for k in needed
        if k in body
        and body[k].get("source") in ("self_reported", "estimated_from_size_labels")
        and nameable(k)
    ]
    if weak:
        out.append(Notice("remeasure", tuple(weak[:3])))
    if not profile.get("history") and "history" not in never:
        out.append(Notice("record_outcomes"))
    return out


def _same_size_system(ref: dict, garment: dict) -> bool:
    """False only when both sides name a system and the two disagree.

    A label means nothing without its system: a 42 is a different garment in IT, US
    and UK. The field is optional inside garment_ref, so absence is not treated as
    conflict; dropping entries that simply do not say would throw away usable
    history on no evidence.
    """
    a, b = ref.get("size_system"), garment.get("size_system")
    return not (a and b and a != b)


def _labels_by_size(garment: dict) -> list[str]:
    """Size labels ordered from smallest to largest, by measurement.

    Stepping one size up or down only means something on an ordered list, and
    nothing requires a document to list its sizes in order. An order taken from the
    labels would need to know that 40 precedes 41, that M precedes L, and that
    28/32 is not orderable at all, which is the size-chart knowledge this model
    exists to avoid. The measurements are already there and say it plainly: a
    larger size is a larger number.

    Sizes that share no measurement with the others cannot be placed, and are
    dropped rather than guessed at.
    """
    sizes = garment.get("sizes", [])
    counts: dict[str, int] = {}
    for size in sizes:
        for key in size.get("finished_measurements") or {}:
            counts[key] = counts.get(key, 0) + 1
    if not counts:
        return [s["size_label"] for s in sizes]
    # The measurement most sizes agree on, ties broken by name so the choice is
    # not left to dictionary order.
    key = sorted(counts, key=lambda k: (-counts[k], k))[0]

    placed = []
    for size in sizes:
        m = (size.get("finished_measurements") or {}).get(key)
        if m is None:
            continue
        placed.append((_cm(m["value"], m["unit"]), size["size_label"]))
    placed.sort()
    return [label for _, label in placed]


def _history_only_size(
    profile: dict, garment: dict, returned_labels: set[str]
) -> tuple[str | None, float, list[Notice], int, list[str]]:
    """Guess a size from past outcomes alone, with no body measurements at all.

    Only same-brand history is trusted here: a size label from one brand says almost nothing about
    another brand's label, and pretending otherwise is how size charts got their reputation. A
    garment that names no brand has no brand in common with anything: two missing names used to
    pass for one brand, and a size came out of another maker's label. What is left is a purchase
    of this very garment, joined by its cut_profile_id, whose labels are these.

    The latest purchase counts most, found by its moment: ordered as text, a date written in
    another time zone could pass for the latest when it was not. A size already sent back for this
    garment is not a guess worth making, here as where there are measurements: a 41 returned as
    too small and a 42 returned as too large used to answer 42.

    The number of purchases the size was derived from comes back with it: they are what the answer
    rests on, and no others. So do the sizes left out because they had been returned and, when no
    size comes out, the reasons why.
    """
    labels = _labels_by_size(garment)
    # Where each label stands, as _label_key reads it: the first, if two read alike.
    positions: dict[str | None, int] = {}
    for index, label in enumerate(labels):
        positions.setdefault(_label_key(label), index)
    brand = garment.get("brand")
    cut_id = _reference_key(garment.get("cut_profile_id"))
    step = {
        "kept": 0,
        "returned_too_small": 1,
        "exchanged_for_larger": 1,
        "returned_too_large": -1,
        "exchanged_for_smaller": -1,
    }

    crossed_systems = False
    removed: set[str] = set()
    candidates: list[tuple[datetime, str, float]] = []  # (occurred_at, label, weight)
    for item in _history(profile):
        ref = item.get("garment_ref", {})
        same_garment = cut_id is not None and _reference_key(ref.get("cut_profile_id")) == cut_id
        same_brand = bool(brand) and ref.get("brand") == brand and _same_category(ref, garment)
        if not (same_garment or same_brand):
            continue
        if not _same_size_system(ref, garment):
            crossed_systems = True
            continue
        position = positions.get(_label_key(ref.get("size_label")))
        if position is None:
            continue
        delta = step.get(item.get("outcome"))
        if delta is None:
            continue
        idx = position + delta
        if not 0 <= idx < len(labels):
            continue
        if _label_key(labels[idx]) in returned_labels:
            removed.add(labels[idx])
            continue
        style = ref.get("style_id")
        same_style = same_garment or (bool(style) and style == garment.get("style_id"))
        candidates.append((_when(item.get("occurred_at")), labels[idx], 1.5 if same_style else 1.0))

    if not candidates:
        if removed:
            why = [Notice("no_size_history_returned")]
        elif brand:
            why = [Notice("no_history_for_brand")]
        else:
            # Without a brand, only purchases of this very garment could have said something.
            why = [Notice("no_history_for_garment")]
        if crossed_systems:
            why.append(Notice("history_other_size_system"))
        return None, 0.0, why, 0, sorted(removed)

    candidates.sort(reverse=True)  # most recent first
    scores: dict[str, float] = {}
    for rank, (_, label, weight) in enumerate(candidates):
        scores[label] = scores.get(label, 0.0) + weight * (0.7**rank)
    best = max(scores, key=scores.get)

    # Deliberately capped. A size guessed from labels is a starting point, never a confident answer.
    confidence = min(COLD_START_CEILING, 0.18 + 0.07 * len(candidates))
    agreement = scores[best] / sum(scores.values())
    confidence *= 0.6 + 0.4 * agreement
    return best, round(confidence, 3), [], len(candidates), sorted(removed)
