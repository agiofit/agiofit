import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from agiofit import (
    load_fit_profile,
    load_cut_profile,
    recommend,
    UnknownDisclosureLevel,
    UnreadableDate,
    UnreadableDisclosureDefaults,
    UnreadableNumber,
    UnsupportedSchemaVersion,
    Notice,
    answer,
    effective_level,
    ignored_keys,
    request_problems,
)
from agiofit.codes import CAVEATS, SUGGESTIONS, ZONES
from agiofit.mapping import KNOWN_BODY_KEYS
from agiofit.match import PRIVATE_STEPS_CM, _as_counted

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples"
SCHEMAS = ROOT / "schemas"


@pytest.fixture
def mature():
    return load_fit_profile(EXAMPLES / "profile-mature.json")


@pytest.fixture
def cold():
    return load_fit_profile(EXAMPLES / "profile-cold-start.json")


@pytest.fixture
def shirt():
    return load_cut_profile(EXAMPLES / "cut-shirt.json")


# The day every test computes on. A measurement's age changes the answer, and a test must not
# start failing because a year went by.
TODAY = datetime(2026, 10, 8, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    monkeypatch.setattr("agiofit.match._now", lambda: TODAY)


def _codes(notices):
    """The codes of these caveats or suggestions, as a report holds them or as it sends them."""
    return [notice["code"] if isinstance(notice, dict) else notice.code for notice in notices]


# --------------------------------------------------------------------- schema conformance

# A date-time as RFC 3339 writes it, for the format check below: written here rather than taken
# from the implementation, so that the two can disagree.
RFC3339_DATE_TIME = re.compile(
    r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(\.\d+)?([Zz]|[+-]\d{2}:\d{2})"
)


def _formats(jsonschema):
    """A format checker that asserts, as spec/00 asks of a validator. jsonschema checks uuid on
    its own, and date-time and uri only with packages this suite does not install, so those two
    are checked here."""
    checker = jsonschema.FormatChecker()

    @checker.checks("date-time")
    def date_time(value):
        return not isinstance(value, str) or RFC3339_DATE_TIME.fullmatch(value) is not None

    @checker.checks("uri", raises=ValueError)
    def uri(value):
        return not isinstance(value, str) or bool(urlsplit(value).scheme)

    return checker


def test_examples_validate_against_schemas():
    jsonschema = pytest.importorskip("jsonschema")
    formats = _formats(jsonschema)
    profile_schema = json.loads((SCHEMAS / "fit-profile.schema.json").read_text())
    cut_schema = json.loads((SCHEMAS / "cut-profile.schema.json").read_text())
    report_schema = json.loads((SCHEMAS / "match-report.schema.json").read_text())

    for name in ("profile-mature.json", "profile-cold-start.json"):
        profile = json.loads((EXAMPLES / name).read_text())
        jsonschema.validate(profile, profile_schema, format_checker=formats)
    shown = ("shirt", "tshirt", "sweatshirt", "jeans", "skirt", "jacket", "coat")
    names = [f"cut-{name}.json" for name in shown]
    assert sorted(names) == sorted(path.name for path in EXAMPLES.glob("cut-*.json"))
    for name in names:
        garment = json.loads((EXAMPLES / name).read_text())
        jsonschema.validate(garment, cut_schema, format_checker=formats)

    profile = load_fit_profile(EXAMPLES / "profile-mature.json")
    garment = load_cut_profile(EXAMPLES / "cut-shirt.json")
    report = recommend(profile, garment).to_json()
    jsonschema.validate(report, report_schema, format_checker=formats)


def test_a_format_is_checked_where_nothing_here_reads_it():
    """JSON Schema 2020-12 reads format as a note unless a validator is told otherwise, so a
    profile_id written as an email address passed, though the schema asks for a uuid and the
    specification forbids deriving one from an email, and so did an updated_at of "yesterday".
    This implementation reads neither and does not police them: the suite validates with
    formats asserted, as spec/00 asks a validator to."""
    import copy

    jsonschema = pytest.importorskip("jsonschema")
    formats = _formats(jsonschema)
    profile_schema = json.loads((SCHEMAS / "fit-profile.schema.json").read_text())
    cut_schema = json.loads((SCHEMAS / "cut-profile.schema.json").read_text())

    profile = json.loads((EXAMPLES / "profile-mature.json").read_text())
    wrong = dict(profile, profile_id="mario.rossi@example.com")
    jsonschema.validate(wrong, profile_schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(wrong, profile_schema, format_checker=formats)
    # A date is held by a pattern too, whatever the validator makes of format.
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(dict(profile, updated_at="yesterday"), profile_schema)

    garment = json.loads((EXAMPLES / "cut-shirt.json").read_text())
    for field, value in (("published_at", "February 2026"), ("source_url", "not a link")):
        wrong = copy.deepcopy(garment)
        wrong["provenance"][field] = value
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(wrong, cut_schema, format_checker=formats)


# --------------------------------------------------------------------- core behaviour

def test_recommends_a_plausible_size(mature, shirt):
    report = recommend(mature, shirt)
    assert report.recommended_size in {"40", "41"}
    assert report.confidence > 0.5


def test_shoulders_are_treated_as_critical(mature, shirt):
    report = recommend(mature, shirt)
    shoulders = next(l for l in report.explanation if l.zone == "shoulders")
    assert shoulders.critical is True


def test_smallest_size_is_never_the_answer(mature, shirt):
    """Size 39 is too tight at the shoulders for this body; it must not win."""
    report = recommend(mature, shirt)
    assert report.recommended_size != "39"


def test_history_pushes_upward(mature, shirt):
    """Two shirts returned or exchanged for being too small must bias the result upward."""
    without = dict(mature)
    without["history"] = []
    biased = recommend(mature, shirt)
    neutral = recommend(without, shirt)
    sizes = ["39", "40", "41", "42"]
    assert sizes.index(biased.recommended_size) >= sizes.index(neutral.recommended_size)
    assert biased.based_on["learned_offset_applied"] is True


def test_cold_start_still_answers_but_says_so(cold, shirt):
    """No measurements at all, one kept shirt from the same brand: still a usable answer."""
    report = recommend(cold, shirt)
    assert report.based_on["body_signals"] == 0
    assert report.recommended_size == "41"
    assert 0.1 < report.confidence < 0.45, "a label-derived guess must never look confident"
    assert report.improve_by, "a cold-start answer must tell the person how to improve it"


def test_cold_start_ignores_other_brands(cold, shirt):
    other = json.loads(json.dumps(cold))
    other["history"][0]["garment_ref"]["brand"] = "SomeoneElse"
    assert recommend(other, shirt).recommended_size is None


def test_every_report_is_correctable(mature, shirt):
    assert recommend(mature, shirt).to_json()["correctable"] is True


def _valid_report():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((SCHEMAS / "match-report.schema.json").read_text(encoding="utf-8"))
    return jsonschema.Draft202012Validator(schema).is_valid


def test_the_schema_asks_every_report_to_say_it_is_correctable(mature, cold, shirt):
    valid = _valid_report()
    for profile in (mature, cold):
        for level in ("result_only", "explained", "scoped", "full"):
            out = recommend(profile, shirt, level).to_json()
            assert valid(out)
            del out["correctable"]
            assert not valid(out)


def test_a_report_says_the_day_it_was_computed_and_not_the_time(mature, cold, shirt):
    # Reports computed together for two verifiers would carry the same second (DI2).
    valid = _valid_report()
    # Already the 28th where the person is, still the 27th in UTC.
    late = datetime(2026, 12, 28, 0, 30, tzinfo=timezone(timedelta(hours=1)))
    for profile in (mature, cold):
        for level in ("result_only", "explained", "scoped", "full"):
            out = recommend(profile, shirt, level, now=late).to_json()
            assert out["computed_at"] == "2026-12-27"
            assert valid(out)
            for with_time in ("2026-12-27T23:30:00+00:00", "2026-12-27T23:30:00Z"):
                assert not valid({**out, "computed_at": with_time})


# --------------------------------------------------------------------- privacy behaviour

# The eight keys a result_only report may carry. Pinned as a set because a leak
# arrives as a new key, not as a new digit: widening this is a deliberate act and
# has to be argued for in the diff that widens it. based_on and improve_by are not
# among them: they describe the profile, not the answer.
RESULT_ONLY_KEYS = {
    "schema_version",
    "cut_profile_id",
    "computed_at",
    "disclosure_level",
    "recommended_size",
    "confidence",
    "correctable",
    "caveats",
}


def test_result_only_leaks_nothing(mature, shirt):
    out = recommend(mature, shirt, disclosure_level="result_only").to_json()
    assert set(out) == RESULT_ONLY_KEYS

    # Free prose is the one allowed field a measurement could travel inside, so it
    # is the only place worth sweeping for digits. Sweeping the whole document
    # instead collides with the timestamp, the confidence score and any size label
    # that happens to be a number: Italian sizes reach 46, which is also the shoulder
    # measurement below.
    prose = " ".join(out["caveats"])
    for measure in ("100", "88", "46"):  # chest, waist, shoulders
        assert measure not in prose


def test_explained_level_drops_numeric_ease(mature, shirt):
    out = recommend(mature, shirt, disclosure_level="explained").to_json()
    assert out["explanation"], "explained level must still carry per-zone reasoning"
    for line in out["explanation"]:
        assert "ease_cm" not in line
        assert "intended_ease_cm" not in line


def test_scoped_level_keeps_numbers(mature, shirt):
    out = recommend(mature, shirt, disclosure_level="scoped").to_json()
    assert any("ease_cm" in line for line in out["explanation"])


# --------------------------------------------------------------------- unit handling

def test_flat_laid_measurements_are_doubled(mature, shirt):
    """A flat-laid chest width of 58 cm is a 116 cm circumference, not a 58 cm one."""
    report = recommend(mature, shirt, disclosure_level="scoped").to_json()
    chest = next(l for l in report["explanation"] if l["zone"] == "chest")
    assert chest["ease_cm"] > 5  # would be deeply negative if doubling were skipped


def test_zone_vocabulary_stays_identical_across_schemas():
    # The Cut Profile carries its own copy of the zone enum so that it can be
    # validated without fetching a second document, and so does the Match Report,
    # where a zone that could be any text could say anything. A copy is only safe while
    # something notices when it drifts, and this is that something.
    fit = json.loads((SCHEMAS / "fit-profile.schema.json").read_text(encoding="utf-8"))
    cut = json.loads((SCHEMAS / "cut-profile.schema.json").read_text(encoding="utf-8"))
    report = json.loads((SCHEMAS / "match-report.schema.json").read_text(encoding="utf-8"))
    assert cut["$defs"]["zone"]["enum"] == fit["$defs"]["zone"]["enum"]
    assert report["$defs"]["zone"]["enum"] == fit["$defs"]["zone"]["enum"]


def test_the_measurements_a_person_can_name_are_the_ones_the_schema_lists():
    """A person can keep back what they can write down, and nothing else has a name. The list is
    in the schema once, for body.measurements and for never_share alike, and it is the one the
    reference implementation reads. While never_share took any text, "chest" was valid and kept
    nothing back."""
    import copy

    jsonschema = pytest.importorskip("jsonschema")
    from agiofit.checks import LAYERS, check_disclosure_defaults

    schema = json.loads((SCHEMAS / "fit-profile.schema.json").read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(schema)
    assert set(schema["$defs"]["measurement_name"]["anyOf"][0]["enum"]) == KNOWN_BODY_KEYS

    profile = json.loads((EXAMPLES / "profile-mature.json").read_text(encoding="utf-8"))
    inseam = profile["body"]["measurements"]["inseam"]

    def valid_as_an_entry(entry):
        kept = copy.deepcopy(profile)
        kept["disclosure_defaults"]["never_share"] = [entry]
        try:
            check_disclosure_defaults(kept)
            read = True
        except UnreadableDisclosureDefaults:
            read = False
        assert validator.is_valid(kept) == read, entry
        return read

    def valid_as_a_measurement(name):
        measured = copy.deepcopy(profile)
        measured["body"]["measurements"] = {name: inseam}
        return validator.is_valid(measured)

    for name in (*KNOWN_BODY_KEYS, "x_wrist"):
        assert valid_as_an_entry(name) and valid_as_a_measurement(name), name
    for layer in LAYERS:
        assert valid_as_an_entry(layer) and not valid_as_a_measurement(layer), layer
    for name in (
        "chest", "chest_circumferenc", "Chest_Circumference", "wrist_circumference", "shoulders",
        "x_", "x_Wrist", "", " inseam",
    ):
        assert not valid_as_an_entry(name) and not valid_as_a_measurement(name), name


def test_the_schema_descriptions_no_longer_say_what_the_errata_list():
    """spec/00-overview.md lists seven descriptions of the v0.1 schemas that say something the
    specification does not. A description is prose and no test can say that it is right; this one
    notices if a sentence known to be wrong comes back, if the sentence that replaced it goes, or
    if a field that is easy to misread loses its description."""
    texts = {
        path.name: path.read_text(encoding="utf-8") for path in sorted(SCHEMAS.glob("*.json"))
    }
    assert len(texts) == 4
    for wrong in (
        "expected to weight them differently",
        "so the two can be compared directly",
        "how much a verifier may receive",
        "the whole profile",
        "is not the same as a hard constraint",
        "numeric fields MUST be omitted",
        "rests on one self-reported measurement",
    ):
        for name, text in texts.items():
            assert wrong not in text, (name, wrong)

    fit = json.loads(texts["fit-profile.schema.json"])
    cut = json.loads(texts["cut-profile.schema.json"])
    report = json.loads(texts["match-report.schema.json"])
    alternative = report["properties"]["alternatives"]["items"]["properties"]
    for field, says in (
        (cut["properties"]["provenance"]["properties"]["published_by"], "no weight is assigned"),
        (cut["properties"]["cut"], "should not compute with it"),
        (fit["properties"]["disclosure_defaults"], "a default, not a ceiling"),
        (fit["$defs"]["disclosure_level"], "No level carries the profile itself"),
        (fit["$defs"]["fit_preference"]["properties"]["strength"], "states at 1"),
        (report["properties"]["explanation"], "Absent at result_only"),
        (report["properties"]["based_on"], "Not sent at result_only"),
        (fit["properties"]["units"], "each measurement carries its own unit"),
        (alternative["score"], "Not a confidence"),
    ):
        assert says in field["description"], says


def _in_inches(measurement):
    """The same measurement, tolerance included, written in inches."""
    measurement["value"] /= 2.54
    if "tolerance" in measurement:
        measurement["tolerance"] /= 2.54
    measurement["unit"] = "in"


def _answer(profile, garment):
    report = recommend(profile, garment, disclosure_level="scoped")
    return (
        report.recommended_size,
        report.confidence,
        [(line.zone, line.assessment, line.ease_cm) for line in report.explanation],
        report.alternatives,
    )


def test_a_tolerance_is_read_in_the_unit_of_its_measurement(mature, shirt):
    """The same person and the same shirt, written in inches, get the same answer. A tolerance
    of 0.59 in used to be read as 0.59 cm, so declaring in inches made a measurement look two
    and a half times more precise than it was."""
    import copy

    person = copy.deepcopy(mature)
    for measurement in person["body"]["measurements"].values():
        _in_inches(measurement)
    assert _answer(person, shirt) == _answer(mature, shirt)

    garment = copy.deepcopy(shirt)
    for size in garment["sizes"]:
        for measurement in size["finished_measurements"].values():
            _in_inches(measurement)
    assert _answer(mature, garment) == _answer(mature, shirt)


def test_a_flat_width_is_half_a_girth_and_so_is_its_tolerance(mature, shirt):
    """Plus or minus 1 cm across a flat chest is plus or minus 2 cm round it. The width was doubled
    and its tolerance was not, so a garment measured flat looked twice as precise at its girths as
    the same garment measured round: a 41 whose chest sat 1.5 cm past the brand's band was called
    too loose, and named only as the closest size, though the shirt itself varies by 2 cm there.
    The collar is laid flat too, but measured whole, and keeps its tolerance."""
    import copy

    person = copy.deepcopy(mature)
    # Taken as exact, so that only the garment's tolerance is left to judge by.
    for key in ("chest_circumference", "neck_circumference"):
        person["body"]["measurements"][key]["tolerance"] = 0

    # The 41 alone: 16 cm of ease at the chest, under the shirt's 1 cm production tolerance, and
    # 2 cm at the collar, under its own 0.5 cm.
    garment = copy.deepcopy(shirt)
    garment["sizes"] = [size for size in garment["sizes"] if size["size_label"] == "41"]

    def judged(zone, low, high):
        cut = copy.deepcopy(garment)
        cut["intended_ease"][zone] = {"min": low, "max": high, "unit": "cm"}
        report = recommend(person, cut, disclosure_level="explained")
        return next(line.assessment for line in report.explanation if line.zone == zone)

    assert judged("chest", 12, 14.5) == "roomy"  # 1.5 cm past: inside the 2 cm round the chest
    assert judged("chest", 12, 13.5) == "too_loose"  # 2.5 cm past: outside it
    assert judged("neck", 0.5, 1.25) == "too_loose"  # 0.75 cm past a whole 0.5 cm


def test_a_tolerance_left_out_is_not_the_strictest_one(mature, shirt):
    """A waist written from memory with no tolerance used to count as precise to half a
    centimetre, stricter than a waist taken with a tape and declared within 1.5. On a 41 that
    is 2 cm roomier at the waist than the brand intends, the tape got "roomy" and the memory
    "too loose". A tolerance left out now counts as the wide end of what its source carries."""
    import copy

    roomy = copy.deepcopy(shirt)
    for size in roomy["sizes"]:
        if size["size_label"] == "41":
            size["finished_measurements"]["waist_width"]["value"] = 58

    def waist(profile):
        report = recommend(profile, roomy, disclosure_level="explained")
        assert report.recommended_size == "41"
        return next(line.assessment for line in report.explanation if line.zone == "waist")

    remembered = copy.deepcopy(mature)
    measurement = remembered["body"]["measurements"]["waist_circumference"]
    measurement["source"] = "self_reported"
    del measurement["tolerance"]
    assert waist(mature) == "roomy"
    assert waist(remembered) == "roomy"


def test_leaving_tolerances_out_never_makes_an_answer_more_confident(mature, shirt):
    """Leaving the field out used to pay, because every measurement without a tolerance became
    the most precise one in the profile."""
    import copy

    without = copy.deepcopy(mature)
    for measurement in without["body"]["measurements"].values():
        measurement.pop("tolerance", None)
    assert recommend(without, shirt).confidence <= recommend(mature, shirt).confidence


def test_schemas_examples_and_reference_agree_on_the_version():
    """One version, said in four places: what the reference implementation reads and writes,
    what each schema requires, where each schema says it is served, and what the examples
    declare. A schema that moved without its address, or an example left behind, is a document
    that validates against nothing a reader can fetch."""
    from agiofit.match import SCHEMA_VERSION

    major, minor, _patch = SCHEMA_VERSION.split(".")
    schemas = sorted(SCHEMAS.glob("*.schema.json"))
    assert len(schemas) >= 3
    for path in schemas:
        schema = json.loads(path.read_text(encoding="utf-8"))
        assert schema["properties"]["schema_version"] == {"const": SCHEMA_VERSION}, path.name
        assert schema["$id"] == f"https://agiofit.org/schemas/v{major}.{minor}/{path.name}"
    examples = sorted(EXAMPLES.glob("*.json"))
    assert len(examples) >= 3
    for path in examples:
        document = json.loads(path.read_text(encoding="utf-8"))
        assert document["schema_version"] == SCHEMA_VERSION, path.name


def test_the_two_citation_files_say_the_same_thing():
    """CITATION.cff is what a person and GitHub read; .zenodo.json is what Zenodo reads when it
    archives a release, and when it is there Zenodo reads nothing else. It exists because Zenodo
    takes one licence and CITATION.cff rightly lists two: the archive is filed under the licence
    of the code, and the one of the specification is added to the record by hand. Everything
    else the two files say, they say alike."""
    cff = (ROOT / "CITATION.cff").read_text(encoding="utf-8")
    zenodo = json.loads((ROOT / ".zenodo.json").read_text(encoding="utf-8"))

    assert f'title: "{zenodo["title"]}"' in cff
    assert f'abstract: "{zenodo["description"]}"' in cff
    assert zenodo["upload_type"] == "software" and "type: software" in cff
    assert [f"https://orcid.org/{c['orcid']}" in cff for c in zenodo["creators"]] == [True]
    family, given = zenodo["creators"][0]["name"].split(", ")
    assert f'family-names: "{family}"' in cff and f'given-names: "{given}"' in cff
    listed = re.search(r"^keywords:\n((?:  - .+\n)+)", cff, re.MULTILINE).group(1)
    assert zenodo["keywords"] == [line[4:] for line in listed.splitlines()]

    # One licence, as a string: a list here is what stopped the archive of v0.2.0.
    assert zenodo["license"] == "Apache-2.0"
    assert "  - Apache-2.0\n  - CC-BY-4.0\n" in cff
    # The version and the date are the release's own: Zenodo takes them from the tag.
    assert "version" not in zenodo and "publication_date" not in zenodo


def test_the_package_says_the_version_it_implements():
    """The package has a version of its own, in two places, and it is the version of the
    documents it reads: a package that calls itself 0.1 while refusing every 0.1 document says
    the wrong thing to whoever installs it."""
    import agiofit
    from agiofit.match import SCHEMA_VERSION

    declared = re.search(
        r'^version = "([^"]+)"$',
        (ROOT / "reference" / "pyproject.toml").read_text(encoding="utf-8"),
        re.MULTILINE,
    ).group(1)
    assert agiofit.__version__ == declared
    assert agiofit.__version__.split(".")[:2] == SCHEMA_VERSION.split(".")[:2]


def test_the_package_and_the_citation_name_one_release():
    """A release has one number. The tag, the package on PyPI and the citation all carry it, and
    the workflow that publishes refuses to upload when they differ. Checked here as well, so that
    a citation left behind turns the build red before a tag is made rather than after."""
    declared = re.search(
        r'^version = "([^"]+)"$',
        (ROOT / "reference" / "pyproject.toml").read_text(encoding="utf-8"),
        re.MULTILINE,
    ).group(1)
    cff = (ROOT / "CITATION.cff").read_text(encoding="utf-8")
    assert re.search(r"^version: (\S+)$", cff, re.MULTILINE).group(1) == declared


def test_the_package_page_says_what_the_citation_says():
    """PyPI shows the package's own metadata, not CITATION.cff, so the licence, the links and the
    keywords are said twice and must say the same. The package carries the licence of the code
    alone, the first of the two the citation lists."""
    pyproject = (ROOT / "reference" / "pyproject.toml").read_text(encoding="utf-8")
    cff = (ROOT / "CITATION.cff").read_text(encoding="utf-8")

    def packaged(key):
        return re.search(rf'^{key} = "([^"]+)"$', pyproject, re.MULTILINE).group(1)

    def cited(key):
        return re.search(rf'^{key}: "?([^"\n]+)"?$', cff, re.MULTILINE).group(1)

    assert packaged("license") == "Apache-2.0" and "  - Apache-2.0\n" in cff
    assert packaged("Homepage") == cited("url")
    assert packaged("Source") == cited("repository-code")
    assert packaged("Citation") == f"https://doi.org/{cited('doi')}"
    keywords = re.search(r"^keywords = \[([^\]]*)\]$", pyproject, re.MULTILINE).group(1)
    listed = re.search(r"^keywords:\n((?:  - .+\n)+)", cff, re.MULTILINE).group(1)
    assert re.findall(r'"([^"]+)"', keywords) == [line[4:] for line in listed.splitlines()]


def test_a_document_from_another_version_is_refused(mature, shirt):
    # Under a zero major, a minor bump is free to break: 0.2 moves fields 0.1 had
    # elsewhere. Reading a 0.1 document anyway would mean looking for values where they
    # no longer are and answering from whatever happened to be found.
    import copy

    for version in ("0.1.0", "0.2.0", "0.4.0", "1.0.0", "", "abc"):
        garment = copy.deepcopy(shirt)
        garment["schema_version"] = version
        with pytest.raises(UnsupportedSchemaVersion):
            recommend(mature, garment)


def test_a_newer_patch_is_read_and_declared(mature, shirt):
    # A patch only fixes; what this code knows is still where it expects it. Going
    # ahead is safe, but the reader is owed the fact that part was ignored.
    import copy

    garment = copy.deepcopy(shirt)
    garment["schema_version"] = "0.3.4"
    out = recommend(mature, garment).to_json()

    assert out["recommended_size"] is not None
    assert "garment_version_newer" in _codes(out["caveats"])


def test_size_order_comes_from_measurements_not_from_the_file(cold, shirt):
    # Stepping one size up only means something on an ordered list, and nothing
    # requires a document to list its sizes in order. Taking the order from the
    # measurements makes the answer independent of how the file was written.
    import copy

    expected = recommend(cold, shirt).to_json()["recommended_size"]

    shuffled = copy.deepcopy(shirt)
    shuffled["sizes"] = list(reversed(shuffled["sizes"]))

    assert recommend(cold, shuffled).to_json()["recommended_size"] == expected


def test_a_repeated_size_label_is_declared(mature, shirt):
    # The answer names a label. A label standing for two different garments makes
    # it unusable however good the arithmetic behind it was.
    import copy

    garment = copy.deepcopy(shirt)
    twin = copy.deepcopy(garment["sizes"][2])
    twin["finished_measurements"]["chest_width"]["value"] += 6.0
    garment["sizes"].append(twin)

    caveats = recommend(mature, garment).to_json()["caveats"]
    assert {"code": "duplicate_size_labels", "size_labels": [twin["size_label"]]} in caveats


def test_a_repeated_label_is_told_as_a_person_reads_it(mature, cold, shirt):
    """ " 41 " next to "41" is one label to whoever reads the answer, and so is "l" next to "L".
    The history was already read so; the check for repeated labels compared them letter by letter
    and said nothing. A cold start names a label too, and never said it."""
    import copy

    for first, second in (("41", " 41 "), ("L", "l")):
        garment = copy.deepcopy(shirt)
        garment["sizes"][2]["size_label"] = first
        twin = copy.deepcopy(garment["sizes"][2])
        twin["size_label"] = second
        twin["finished_measurements"]["chest_width"]["value"] += 6.0
        garment["sizes"].append(twin)

        for profile in (mature, cold):
            caveats = recommend(profile, garment).to_json()["caveats"]
            told = [c for c in caveats if c["code"] == "duplicate_size_labels"]
            assert told == [{"code": "duplicate_size_labels", "size_labels": [first]}]


def test_a_size_written_twice_counts_once(mature, cold, shirt):
    """The same size listed again, by mistake or once for each colour, is not another size to be
    mistaken for: the answer stays what it was, its confidence included, and there is nothing to
    warn about. Between the two, the one in stock is the one compared."""
    import copy

    for label in ("41", " 41 "):
        for availability in ("in_stock", "out_of_stock"):
            for at in (0, 2, 4):
                garment = copy.deepcopy(shirt)
                twin = copy.deepcopy(garment["sizes"][2])
                twin.update(size_label=label, availability=availability, gtins=["4006381333931"])
                garment["sizes"].insert(at, twin)
                for profile in (mature, cold):
                    was = recommend(profile, shirt, "full", now=TODAY).to_json()
                    out = recommend(profile, garment, "full", now=TODAY).to_json()
                    assert out["recommended_size"].strip() == was.pop("recommended_size")
                    out.pop("recommended_size")
                    assert out == was


def test_an_empty_garment_is_not_blamed_on_the_profile(mature, shirt):
    # Both sides empty land in the same cold-start branch, but only one of the two
    # readers can act. Telling someone with a full profile to go and measure
    # themselves is advice aimed at the wrong person.
    import copy

    garment = copy.deepcopy(shirt)
    for size in garment["sizes"]:
        size["finished_measurements"] = {}

    assert "garment_without_measurements" in _codes(recommend(mature, garment).to_json()["caveats"])


def test_history_in_another_size_system_is_not_used(cold, shirt):
    # A label means nothing without its system: a 42 is a different garment in IT,
    # US and UK. The cold start path matches labels by position, so crossing
    # systems there would silently line up sizes that have nothing in common.
    import copy

    assert recommend(cold, shirt).to_json()["recommended_size"] is not None

    profile = copy.deepcopy(cold)
    for entry in profile["history"]:
        entry["garment_ref"]["size_system"] = "US"
    out = recommend(profile, shirt).to_json()

    assert out["recommended_size"] is None
    # The reason has to survive result_only, where explanation is withheld.
    stripped = recommend(profile, shirt, disclosure_level="result_only").to_json()
    assert "history_other_size_system" in _codes(stripped["caveats"])


def test_an_undeclared_size_system_is_not_treated_as_a_conflict(cold, shirt):
    # The field is optional inside garment_ref. Dropping entries that simply do
    # not say would throw away usable history on no evidence.
    import copy

    expected = recommend(cold, shirt).to_json()["recommended_size"]
    profile = copy.deepcopy(cold)
    for entry in profile["history"]:
        entry["garment_ref"].pop("size_system", None)

    assert recommend(profile, shirt).to_json()["recommended_size"] == expected


def test_a_past_purchase_of_the_same_model_counts_without_a_category(mature, cold, shirt):
    """An importer that cannot map a shop's categories onto ours leaves the field out, and every
    entry without it used to be dropped: the new profile, whose only purchase is a 41 of this
    very shirt, got no size at all. Brand and style_id together identify a model, so a past
    purchase of the same model needs no category to count."""
    import copy

    def uncategorised(profile):
        profile = copy.deepcopy(profile)
        for item in profile["history"]:
            ref = item["garment_ref"]
            if (ref.get("brand"), ref.get("style_id")) == (shirt["brand"], shirt["style_id"]):
                del ref["category"]
        return profile

    for profile in (mature, cold):
        before = recommend(profile, shirt)
        after = recommend(uncategorised(profile), shirt)
        assert (after.recommended_size, after.confidence, after.based_on) == (
            before.recommended_size,
            before.confidence,
            before.based_on,
        )


def test_a_past_purchase_of_another_model_without_a_category_stays_out(mature, shirt):
    """Without a category, a purchase of a different model could have been anything. It counts
    as if it were not there, rather than as a guess."""
    import copy

    uncategorised = copy.deepcopy(mature)
    for item in uncategorised["history"]:
        if item["garment_ref"]["style_id"] == "POPLIN-SLIM":
            del item["garment_ref"]["category"]
    removed = copy.deepcopy(mature)
    removed["history"] = [
        item for item in removed["history"] if item["garment_ref"]["style_id"] != "POPLIN-SLIM"
    ]
    assert recommend(uncategorised, shirt).confidence == recommend(removed, shirt).confidence


def test_a_reversed_ease_band_falls_back_and_says_so(mature, shirt):
    # min above max describes an interval no value can satisfy. Swapping the two
    # would be guessing at an intention; treating the band as absent is the same
    # fallback the spec already requires when the field is missing.
    import copy

    garment = copy.deepcopy(shirt)
    garment["intended_ease"]["chest"] = {"min": 12.0, "max": 8.0, "unit": "cm"}
    out = recommend(mature, garment, disclosure_level="explained").to_json()

    assert "intended_ease_reversed" in _codes(out["caveats"])
    assert out["confidence"] < recommend(mature, shirt).to_json()["confidence"]
    # The zone must not be judged against the impossible band.
    chest = [l for l in out["explanation"] if l["zone"] == "chest"][0]
    assert chest["assessment"] != "too_loose"


def test_a_single_point_ease_band_is_left_alone(mature, shirt):
    # min == max claims a precision no production line has, but it is coherent.
    # Judging the value rather than its consistency is not this check's job.
    import copy

    garment = copy.deepcopy(shirt)
    garment["intended_ease"]["chest"] = {"min": 10.0, "max": 10.0, "unit": "cm"}
    out = recommend(mature, garment).to_json()

    assert "intended_ease_reversed" not in _codes(out["caveats"])


def _returned(shirt, label, outcome="returned_too_small"):
    return {
        "occurred_at": "2026-07-01T00:00:00Z",
        "garment_ref": {
            "cut_profile_id": shirt["cut_profile_id"],
            "size_label": label,
        },
        "outcome": outcome,
        "source": "user",
    }


def test_a_size_already_returned_is_not_recommended_again(mature, shirt):
    # An entry pointing at this very document is not evidence about a similar
    # garment. Recommending back what the person sent back would make the
    # correctability the spec promises purely nominal.
    import copy

    first = recommend(mature, shirt).to_json()["recommended_size"]

    profile = copy.deepcopy(mature)
    profile["history"].append(_returned(shirt, first))
    out = recommend(profile, shirt, disclosure_level="explained").to_json()

    assert out["recommended_size"] != first
    # Removed, not hidden: it comes back as an alternative carrying the reason.
    assert any(
        alt["size_label"] == first and alt.get("reason") == "already_returned"
        for alt in out["alternatives"]
    )
    assert {"code": "returned_sizes_removed", "size_labels": [first]} in out["caveats"]


def test_the_join_needs_the_cut_profile_id(mature, shirt):
    # Same return, recorded without the identifier. A brand or style match means a
    # similar garment, which is a weaker claim and must not trigger exclusion.
    import copy

    first = recommend(mature, shirt).to_json()["recommended_size"]
    profile = copy.deepcopy(mature)
    entry = _returned(shirt, first)
    del entry["garment_ref"]["cut_profile_id"]
    entry["garment_ref"]["brand"] = shirt.get("brand", "Sartoria Esempio")
    profile["history"].append(entry)

    assert recommend(profile, shirt).to_json()["recommended_size"] == first


def test_keeping_a_garment_does_not_exclude_its_size(mature, shirt):
    import copy

    first = recommend(mature, shirt).to_json()["recommended_size"]
    profile = copy.deepcopy(mature)
    profile["history"].append(_returned(shirt, first, outcome="kept"))

    assert recommend(profile, shirt).to_json()["recommended_size"] == first


def test_no_size_is_named_when_every_size_came_back(mature, shirt):
    import copy

    profile = copy.deepcopy(mature)
    for size in shirt["sizes"]:
        profile["history"].append(_returned(shirt, size["size_label"]))
    out = recommend(profile, shirt).to_json()

    assert out["recommended_size"] is None
    assert "no_size_all_returned" in _codes(out["caveats"])
    # The reason is given, so the one for an answer that knows too little is not added beside it.
    assert "no_size_low_signal" not in _codes(out["caveats"])


def test_unused_measurements_are_declared(mature, shirt):
    # A measurement the implementation cannot map used to vanish without trace.
    # Naming it is what makes the answer correctable by whoever wrote the profile.
    import copy

    assert "garment_measurements_not_used" not in _codes(recommend(mature, shirt).to_json()["caveats"])

    extended = copy.deepcopy(shirt)
    extended["sizes"][0]["finished_measurements"]["x_yoke_width"] = {
        "value": 42.0,
        "unit": "cm",
    }
    caveats = recommend(mature, extended).to_json()["caveats"]
    assert {"code": "garment_measurements_not_used", "measurements": ["x_yoke_width"]} in caveats


def test_missing_garment_data_lowers_confidence(mature, shirt):
    stripped = json.loads(json.dumps(shirt))
    for size in stripped["sizes"]:
        size["finished_measurements"] = {"chest_width": size["finished_measurements"]["chest_width"]}
    assert recommend(mature, stripped).confidence < recommend(mature, shirt).confidence


def test_every_zone_is_either_mapped_or_knowingly_unmapped():
    """Eight of the sixteen zones have no mapping. That is allowed. Forgetting which is not.

    This test fails the day someone adds a zone to the schema, or mistypes one in ZONE_MAPPINGS.
    Updating the set below is the moment to decide what the implementation should say about it.
    """
    from agiofit.mapping import MAPPED_ZONES

    zones = set(json.loads((SCHEMAS / "fit-profile.schema.json").read_text())["$defs"]["zone"]["enum"])

    assert MAPPED_ZONES <= zones, "a mapping points at a zone the schema does not define"
    assert zones - MAPPED_ZONES == {
        "overall",       # the scope of a preference, not a measurement
        "bust",          # no body measurement name is defined for it yet
        "arm_width",     # sleeve_width exists on the garment side, nothing on the body side
        "calf",          # calf_width exists on the garment side, nothing on the body side
        "rise",          # the garment side is split into front_rise and back_rise
        "total_length",  # back_length and front_length on the garment side, nothing on the body side
        "foot_length",   # footwear is out of the measurement vocabulary, by decision
        "foot_width",
    }


def test_zones_that_cannot_be_evaluated_are_declared(mature, shirt):
    """Eight of the sixteen zones have no mapping. Dropping one in silence made the answer look
    as complete as one where every zone was weighed, whether the garment named the zone or the
    category default did."""
    import copy

    assert "critical_zones_not_supported" not in _codes(recommend(mature, shirt).to_json()["caveats"])

    declared = copy.deepcopy(shirt)
    declared["critical_zones"] = ["shoulders", "bust"]
    caveats = recommend(mature, declared).to_json()["caveats"]
    assert {"code": "critical_zones_not_supported", "zones": ["bust"]} in caveats

    defaulted = copy.deepcopy(shirt)
    defaulted["category"] = "dresses"
    del defaulted["critical_zones"]
    caveats = recommend(mature, defaulted).to_json()["caveats"]
    assert {"code": "critical_zones_not_supported", "zones": ["bust"]} in caveats, \
        "a category default is as silent as a declaration"

    ease = copy.deepcopy(shirt)
    ease["intended_ease"]["calf"] = {"min": 2.0, "max": 6.0, "unit": "cm"}
    caveats = recommend(mature, ease).to_json()["caveats"]
    assert {"code": "intended_ease_not_used", "zones": ["calf"]} in caveats


def test_a_critical_zone_that_cannot_be_evaluated_lowers_confidence(mature, shirt):
    """It used to raise it. A zone with no mapping produced no explanation line, so it fell out
    of the denominator of critical_coverage and the answer scored as if the zone had been
    measured and found to fit. No absolute number is asserted here: the arithmetic is not
    normative, the direction is."""
    import copy

    base = recommend(mature, shirt).confidence

    partly = copy.deepcopy(shirt)
    partly["critical_zones"] = ["shoulders", "neck", "bust"]
    assert recommend(mature, partly).confidence < base

    none_reachable = copy.deepcopy(shirt)
    none_reachable["critical_zones"] = ["bust"]
    assert recommend(mature, none_reachable).confidence < base


def test_a_critical_measurement_the_garment_omits_lowers_confidence(mature, shirt):
    """It used to raise it. An absent garment key produced no explanation line at all, so the zone
    left the denominator of critical_coverage together with the numerator, and a Cut Profile that
    never measured the shoulders of a shirt scored like one that did. The profile side of the same
    loop was already symmetric; the garment side was not."""
    import copy

    without = copy.deepcopy(shirt)
    for size in without["sizes"]:
        del size["finished_measurements"]["shoulder_width"]

    report = recommend(mature, without, disclosure_level="explained")
    assert report.confidence < recommend(mature, shirt).confidence

    shoulders = [l for l in report.to_json()["explanation"] if l["zone"] == "shoulders"]
    assert shoulders and shoulders[0]["assessment"] == "unknown"

    # Only the zones a shirt has earn the unknown line. A shirt has no thigh, and must not be
    # marked down for a measurement its category does not have.
    zones = {
        l["zone"]
        for l in recommend(mature, shirt, disclosure_level="explained").to_json()["explanation"]
    }
    assert "thigh" not in zones and "inseam" not in zones


def test_a_category_with_no_critical_zones_does_not_collect_the_credit(mature, shirt):
    """An empty critical set used to score as full coverage, so a category nobody had thought
    about was paid a fifth of the confidence for weighting nothing."""
    import copy

    unweighted = copy.deepcopy(shirt)
    unweighted["category"] = "swimwear"
    del unweighted["critical_zones"]

    report = recommend(mature, unweighted)
    assert "no_critical_zones_for_category" in _codes(report.to_json()["caveats"])

    # The same document naming one critical zone, which its measurements satisfy. That answer
    # knows strictly more, so it must score higher. While an empty set counted as full coverage
    # the two came out level, and naming a zone could only lose points.
    named = copy.deepcopy(unweighted)
    named["critical_zones"] = ["chest"]
    named_report = recommend(mature, named)
    assert named_report.confidence > report.confidence
    assert "no_critical_zones_for_category" not in _codes(named_report.to_json()["caveats"])


def test_every_category_either_has_critical_zones_or_declares_it_has_none():
    """The companion of the zone test above, on the other table. A category that falls through
    both is a silent hole: nothing is weighted, and nothing says so."""
    from agiofit.mapping import CRITICAL_ZONES, CATEGORIES_WITHOUT_CRITICAL_DEFAULTS

    categories = set(
        json.loads((SCHEMAS / "cut-profile.schema.json").read_text())["properties"]["category"]["enum"]
    )

    assert not (set(CRITICAL_ZONES) & CATEGORIES_WITHOUT_CRITICAL_DEFAULTS)
    assert set(CRITICAL_ZONES) | CATEGORIES_WITHOUT_CRITICAL_DEFAULTS == categories


def _measured_by(profile, estimated_keys):
    """The same body, with the named measurements estimated from size labels and the rest
    taken with a tape. History and preferences are cleared, so only the measurements speak."""
    import copy

    profile = copy.deepcopy(profile)
    profile["history"], profile["preferences"] = [], []
    for key, measurement in profile["body"]["measurements"].items():
        if key in estimated_keys:
            measurement["source"], measurement["confidence"] = "estimated_from_size_labels", 1.0
        else:
            measurement["source"], measurement["confidence"] = "tape_measured", 0.9
    return profile


def test_label_estimates_cannot_lift_an_answer_past_the_cold_start_ceiling(mature, shirt):
    """A body measurement estimated from size labels is a size label written down as a
    measurement. With every measurement estimated that way, the answer used to come out at
    0.63, above the 0.40 a cold start may claim from the very same kind of evidence."""
    every_key = set(mature["body"]["measurements"])
    report = recommend(_measured_by(mature, every_key), shirt)

    assert report.confidence <= 0.40
    assert "measurements_estimated" in _codes(report.caveats)


def test_guessing_the_critical_zones_costs_more_than_guessing_the_rest(mature, shirt):
    """Above the ceiling, confidence is earned by the measurements that are not label
    estimates, and a critical zone counts as much as it does when the size is chosen. Guessing
    the shoulders and neck of a shirt used to score higher than guessing its chest, waist and
    sleeve, the reverse of what matters."""
    critical_guessed = recommend(
        _measured_by(mature, {"shoulder_width", "neck_circumference"}), shirt
    )
    rest_guessed = recommend(
        _measured_by(mature, {"chest_circumference", "waist_circumference", "arm_length"}), shirt
    )

    assert critical_guessed.confidence < rest_guessed.confidence


def test_a_label_estimate_the_garment_does_not_use_costs_nothing_here(mature, shirt):
    """The mature profile's inseam is a label estimate, and a shirt never looks at it. The
    ceiling is about the evidence behind this answer, not about the profile as a whole."""
    assert mature["body"]["measurements"]["inseam"]["source"] == "estimated_from_size_labels"
    report = recommend(mature, shirt)

    assert "measurements_estimated" not in _codes(report.caveats)


def test_a_measurement_the_garment_does_not_use_does_not_move_the_confidence(mature, shirt):
    """The quality of the measurements used to be averaged over the whole profile: five invented
    measurements declared as 3D scans lifted the shirt's confidence, and an inseam estimated from
    size labels, which no shirt reads, pulled it down."""
    import copy

    base = recommend(mature, shirt).confidence

    padded = copy.deepcopy(mature)
    for name in ("x_a", "x_b", "x_c", "x_d", "x_e"):
        padded["body"]["measurements"][name] = {
            "value": 50,
            "unit": "cm",
            "source": "scan_3d",
            "confidence": 1.0,
            "observed_at": "2026-10-01T00:00:00Z",
            "tolerance": 0.5,
        }
    assert recommend(padded, shirt).confidence == base

    trimmed = copy.deepcopy(mature)
    del trimmed["body"]["measurements"]["inseam"]
    assert recommend(trimmed, shirt).confidence == base


def test_a_measurement_counts_for_how_precise_it_is_not_how_it_was_taken(mature, shirt):
    """A tolerance wider than usual for its source used to leave the confidence where it was. A
    chest taken with a tape but declared within 3 cm now counts like one remembered within 3."""
    import copy

    def with_chest(source, tolerance):
        profile = copy.deepcopy(mature)
        profile["body"]["measurements"]["chest_circumference"].update(
            source=source, tolerance=tolerance
        )
        return recommend(profile, shirt).confidence

    assert with_chest("tape_measured", 3.0) < with_chest("tape_measured", 1.0)
    assert with_chest("tape_measured", 3.0) == with_chest("self_reported", 3.0)


def test_an_old_girth_counts_for_less_than_a_fresh_one(mature, shirt):
    """Measurements from ten years ago used to count exactly like this year's. A girth now loses
    precision with every full year, while the lengths of an adult keep their value, and the day
    of the calculation can be given: five years on, the same profile is less sure."""
    import copy

    base = recommend(mature, shirt).confidence

    def dated(keys, when):
        profile = copy.deepcopy(mature)
        for key in keys:
            profile["body"]["measurements"][key]["observed_at"] = when
        return recommend(profile, shirt).confidence

    girths = ("chest_circumference", "waist_circumference", "neck_circumference")
    assert dated(girths, "2021-09-01T00:00:00Z") < dated(girths, "2025-09-01T00:00:00Z") < base
    assert dated(("shoulder_width", "arm_length"), "2016-01-01T00:00:00Z") == base
    later = datetime(2031, 10, 8, tzinfo=timezone.utc)
    assert recommend(mature, shirt, now=later).confidence < base


def test_an_unknown_disclosure_level_fails_closed(mature, shirt):
    """Serialisation removes what a level forbids, so a level it did not recognise used to
    remove nothing: "Result_only", capitalised, came out with the numeric ease that the
    arithmetic leak exists to withhold."""
    import copy

    with pytest.raises(UnknownDisclosureLevel):
        recommend(mature, shirt, disclosure_level="Result_only")

    # The same guard where the leak would happen, for a report built or changed by hand.
    report = recommend(mature, shirt, disclosure_level="result_only")
    report.disclosure_level = "resultonly"
    with pytest.raises(UnknownDisclosureLevel):
        report.to_json()

    # And from the profile, which nothing guarantees was validated before it got here.
    profile = copy.deepcopy(mature)
    profile["disclosure_defaults"]["default_level"] = "Result_only"
    with pytest.raises(UnknownDisclosureLevel):
        recommend(profile, shirt)


def test_with_no_level_requested_the_persons_default_applies(mature, shirt):
    """Both example profiles declare result_only, and both used to come out explained: more
    disclosure than the person had written down."""
    import copy

    def level(profile, **kw):
        return recommend(profile, shirt, **kw).to_json()["disclosure_level"]

    assert mature["disclosure_defaults"]["default_level"] == "result_only"
    assert level(mature) == "result_only"

    profile = copy.deepcopy(mature)
    profile["disclosure_defaults"]["default_level"] = "explained"
    assert level(profile) == "explained"

    # Nothing declared means the least disclosure, not the implementation's preference.
    del profile["disclosure_defaults"]
    assert level(profile) == "result_only"

    # The person's level is a default, not a ceiling: a request that names a level gets it.
    assert level(mature, disclosure_level="scoped") == "scoped"


def _trousers():
    """Two sizes of a plain trouser, enough to put the hips in play."""
    return {
        "schema_version": "0.3.0",
        "cut_profile_id": "test-trousers-hips",
        "category": "trousers",
        "size_system": "IT",
        "measurement_method": "circumference",
        "provenance": {"published_by": "brand"},
        "sizes": [
            {
                "size_label": label,
                "finished_measurements": {
                    "waist_width": {"value": waist, "unit": "cm"},
                    "hip_width": {"value": hip, "unit": "cm"},
                },
            }
            for label, waist, hip in (("48", 90, 104), ("50", 94, 108))
        ],
    }


def test_a_never_shared_measurement_leaves_no_trace_at_any_level(mature):
    """The mature profile lists its hips in never_share. At scoped the report used to carry
    an ease of 5 cm on a size that publishes 104 cm at the hip, and 104 - 5 is the 99 the
    person had withheld. A judgement alone does almost as much: "as cut", read against the
    ease band, places the hips inside an 8 cm window."""
    assert mature["disclosure_defaults"]["never_share"] == ["hip_circumference"]
    trousers = _trousers()

    # The hips still count towards the answer: they are used where the profile lives.
    report = recommend(mature, trousers, disclosure_level="scoped")
    assert any(line.zone == "hip" for line in report.explanation)

    for level in ("explained", "scoped", "full"):
        out = recommend(mature, trousers, disclosure_level=level).to_json()
        zones = {line["zone"] for line in out["explanation"]}
        assert "hip" not in zones
        assert "waist" in zones, "only the listed measurement is withheld"
        assert "zones_kept_private" in _codes(out["caveats"])

    # Where nothing is explained there is nothing to withhold, and nothing to announce.
    out = recommend(mature, trousers, disclosure_level="result_only").to_json()
    assert "zones_kept_private" not in _codes(out["caveats"])


def _chest(value, never=("chest_circumference",), unit="cm"):
    """A profile that holds one chest, and keeps it private unless told otherwise."""
    return {
        "schema_version": "0.3.0",
        "profile_id": "00000000-0000-4000-8000-000000000001",
        "updated_at": "2026-12-26T00:00:00Z",
        "units": {"length": unit},
        "body": {
            "measurements": {
                "chest_circumference": {
                    "value": value,
                    "unit": unit,
                    "source": "tape_measured",
                    "confidence": 0.9,
                    "observed_at": "2026-12-26T00:00:00Z",
                }
            }
        },
        "disclosure_defaults": {"never_share": list(never)},
    }


def _chest_only(category, widths, ease):
    """A garment that publishes a chest and nothing else, one size for each width."""
    return {
        "schema_version": "0.3.0",
        "cut_profile_id": "test-chest-only",
        "category": category,
        "size_system": "brand_specific",
        "measurement_method": "flat_laid",
        "critical_zones": ["chest"],
        "intended_ease": {"chest": {"min": ease[0], "max": ease[1], "unit": "cm"}},
        "provenance": {"published_by": "brand"},
        "sizes": [
            {
                "size_label": str(index),
                "finished_measurements": {"chest_width": {"value": width, "unit": "cm"}},
            }
            for index, width in enumerate(widths)
        ],
    }


def test_a_never_shared_measurement_counts_only_to_the_step():
    """A garment written for the purpose, 81 sizes a centimetre of chest apart, placed a chest
    within a centimetre from the size alone; and on a jumper in five ordinary sizes the scores of
    the alternatives placed it within millimetres. Both with the chest in never_share. Every
    chest on one step now gets the same report, about either garment and at any level."""
    moment = datetime(2026, 12, 26, tzinfo=timezone.utc)
    crafted = _chest_only("shirts", [45 + i / 2 for i in range(81)], (10, 11))
    jumper = _chest_only("knitwear", [50, 53, 56, 59, 62], (8, 14))
    on_one_step = (98, 98.7, 99.9, 100, 101.3, 101.99)

    def reports(garment, level, never):
        return {
            json.dumps(
                recommend(_chest(value, never), garment, level, moment).to_json(), sort_keys=True
            )
            for value in on_one_step
        }

    for garment, level in (
        (crafted, "result_only"),
        (jumper, "explained"),
        (crafted, "full"),
        (jumper, "full"),
    ):
        assert len(reports(garment, level, ["chest_circumference"])) == 1, level
        assert len(reports(garment, level, ["body"])) == 1, level
        assert len(reports(garment, level, [])) > 1, "the garment tells these chests apart"

    # The next step is another answer, or the measurement would count for nothing.
    sizes = {
        recommend(_chest(value), crafted, "result_only", moment).recommended_size
        for value in (101.99, 102)
    }
    assert len(sizes) == 2


def test_a_measurement_counted_to_the_step_is_no_surer_than_the_step():
    """Known within half a step, and the answer is less sure for it: the wider tolerance is the
    one that counts, the step's or the measurement's own. Every measurement the answer reads has
    a step, the unit it was written in does not change it, and the profile is left as it was."""
    assert set(PRIVATE_STEPS_CM) == KNOWN_BODY_KEYS

    jumper = _chest_only("knitwear", [50, 53, 56, 59, 62], (8, 14))
    kept, given = _chest(100), _chest(100, never=())
    assert recommend(kept, jumper).recommended_size == recommend(given, jumper).recommended_size
    assert recommend(kept, jumper).confidence < recommend(given, jumper).confidence

    def counted(profile):
        never = set(profile["disclosure_defaults"]["never_share"])
        return _as_counted(profile["body"]["measurements"], never)["chest_circumference"]

    assert (counted(kept)["value"], counted(kept)["tolerance"]) == (100, 2)
    assert counted(given) == given["body"]["measurements"]["chest_circumference"]
    vague = _chest(100)
    vague["body"]["measurements"]["chest_circumference"]["tolerance"] = 5
    assert counted(vague)["tolerance"] == 5
    inches = counted(_chest(39.0, unit="in"))  # 99.06 cm
    assert (inches["value"], inches["unit"], inches["tolerance"]) == (100, "cm", 2)
    assert kept == _chest(100)


def test_never_sharing_the_body_layer_withholds_every_zone(mature, shirt):
    """never_share names measurement keys or whole layers, and the body layer is every
    measurement in it."""
    import copy

    profile = copy.deepcopy(mature)
    profile["disclosure_defaults"]["never_share"] = ["body"]
    out = recommend(profile, shirt, disclosure_level="scoped").to_json()

    assert out["explanation"] == []
    assert out["recommended_size"] is not None
    assert "zones_kept_private" in _codes(out["caveats"])


def _bands(profile, garment):
    """The ease band each zone was judged against, after preferences and history."""
    report = recommend(profile, garment, disclosure_level="scoped")
    return {line.zone: line.intended_ease_cm for line in report.explanation}


def test_history_corrects_the_zone_it_names_not_every_zone(mature, shirt):
    """The mature profile's returns say "shoulders too tight, chest right". The correction
    used to land on every zone by fixed weights, the chest taking four times what the
    shoulders got: +2.0 cm on the zone that was right, +0.5 on the one that was wrong."""
    declared = shirt["intended_ease"]
    bands = _bands(mature, shirt)

    # The chest was right, so its band is the one the brand declared.
    assert bands["chest"] == (declared["chest"]["min"], declared["chest"]["max"])
    # The shoulders were too tight, so their band moves towards more ease.
    assert bands["shoulders"][0] > declared["shoulders"]["min"]


def test_an_outcome_that_does_not_say_where_still_moves_every_zone(mature, shirt):
    """Whoever did not say where the garment was wrong loses nothing: the outcome alone
    still moves every zone, by the per-zone scale."""
    import copy

    profile = copy.deepcopy(mature)
    for item in profile["history"]:
        item.pop("zone_feedback", None)
    bands = _bands(profile, shirt)

    assert bands["chest"][0] > shirt["intended_ease"]["chest"]["min"]


def _slim(shirt):
    """The same sizes, with the brand declaring less ease at the chest and waist: a slimmer
    intended fit, where the 40 and the 41 each get something wrong."""
    import copy

    slim = copy.deepcopy(shirt)
    slim["cut_profile_id"] = "sartoria-esempio:POPLIN-SLIM:2026"
    slim["style_id"] = "POPLIN-SLIM"
    slim["style_name"] = "Slim Poplin Shirt"
    for zone in ("chest", "waist"):
        slim["intended_ease"][zone] = {"min": 6, "max": 12, "unit": "cm"}
    return slim


def _full_at_the_waist(shirt):
    """A cut where the 40 and the 41 each get one thing wrong: the 40 is snug at the shoulders,
    and the 41, cut fuller at the waist than the closer waist the brand intends, is loose there.
    With the example's own grading the two sizes are one step apart at the waist and the answer
    turned on a few thousandths; the fuller 41 makes it turn on the flaw kept before."""
    import copy

    full = copy.deepcopy(shirt)
    full["cut_profile_id"] = "sartoria-esempio:POPLIN-EASY:2026"
    full["style_id"] = "POPLIN-EASY"
    full["style_name"] = "Easy Poplin Shirt"
    full["intended_ease"]["waist"] = {"min": 12, "max": 16, "unit": "cm"}
    for size in full["sizes"]:
        if size["size_label"] == "41":
            size["finished_measurements"]["waist_width"]["value"] = 58
    return full


def test_a_flaw_kept_before_counts_for_less_than_one_returned_before(mature, shirt):
    """The mature profile kept the 41 despite a roomy waist, and sent back two 40s for tight
    shoulders. On a cut where the 40 has snug shoulders and the 41 a loose waist, the kept
    compromise used to count for nothing, and the answer was the 40: the tight shoulders again."""
    import copy

    cut = _full_at_the_waist(shirt)
    report = recommend(mature, cut, disclosure_level="explained")
    assert report.recommended_size == "41"
    # The judgement is not softened: the waist is still reported as it is.
    waist = next(line for line in report.explanation if line.zone == "waist")
    assert waist.assessment == "too_loose"

    without = copy.deepcopy(mature)
    for item in without["history"]:
        item.pop("kept_despite", None)
    assert recommend(without, cut).recommended_size == "40"


def test_a_kept_flaw_teaches_only_the_direction_it_was_kept_in(mature, shirt):
    """kept_despite names a zone, not a direction. Without a verdict on that zone in the same
    entry there is nothing to learn, and a flaw the other way is not what was tolerated."""
    import copy

    cut = _full_at_the_waist(shirt)

    no_verdict = copy.deepcopy(mature)
    for item in no_verdict["history"]:
        kept = item.get("kept_despite") or []
        item["zone_feedback"] = [f for f in item.get("zone_feedback", []) if f["zone"] not in kept]
    assert recommend(no_verdict, cut).recommended_size == "40"

    other_way = copy.deepcopy(mature)
    for item in other_way["history"]:
        for verdict in item.get("zone_feedback", []):
            if verdict["zone"] in (item.get("kept_despite") or []):
                verdict["verdict"] = "snug"
    assert recommend(other_way, cut).recommended_size == "40"


def _with_preferences(profile, *preferences):
    """The profile with its preferences replaced by shirt ones, each (zone, preference, source,
    updated_at), taken whole. No strength is written, so each is a taste and none a constraint:
    these tests are about how far a preference moves a band, not about what it rules out."""
    import copy

    profile = copy.deepcopy(profile)
    profile["preferences"] = [
        {
            "category": "shirts",
            "zone": zone,
            "preference": preference,
            "source": source,
            "confidence": 1.0,
            "updated_at": when,
        }
        for zone, preference, source, when in preferences
    ]
    return profile


RELAXED = ("overall", "relaxed", "declared", "2026-09-01T00:00:00Z")


def test_a_preference_written_twice_counts_once(mature, shirt):
    """Preferences used to be added together: a profile imported twice asked for 4 cm more ease
    at the chest with every copy of "relaxed"."""
    once = _bands(_with_preferences(mature, RELAXED), shirt)
    assert _bands(_with_preferences(mature, RELAXED, RELAXED, RELAXED), shirt) == once


def test_a_preference_about_a_zone_wins_over_one_about_the_whole_garment(mature, shirt):
    """A "relaxed overall" with "regular shoulders" used to widen the shoulders as well, because
    the regular preference added nothing instead of replacing the general one."""
    regular_shoulders = ("shoulders", "regular", "declared", "2026-09-01T00:00:00Z")
    both = _bands(_with_preferences(mature, RELAXED, regular_shoulders), shirt)
    assert both["shoulders"] == _bands(_with_preferences(mature), shirt)["shoulders"]
    assert both["chest"] == _bands(_with_preferences(mature, RELAXED), shirt)["chest"]


def test_the_persons_own_word_and_then_the_latest_decide_a_preference(mature, shirt):
    """A declared "relaxed" and an inferred "fitted" used to cancel out without anyone being
    told, and a newer "regular" could not undo an older "relaxed"."""
    relaxed = _bands(_with_preferences(mature, RELAXED), shirt)
    inferred = ("overall", "fitted", "inferred_from_history", "2026-10-01T00:00:00Z")
    assert _bands(_with_preferences(mature, RELAXED, inferred), shirt) == relaxed
    assert _bands(_with_preferences(mature, inferred, RELAXED), shirt) == relaxed

    older = ("overall", "relaxed", "declared", "2025-01-01T00:00:00Z")
    newer = ("overall", "regular", "declared", "2026-01-01T00:00:00Z")
    latest = _bands(_with_preferences(mature, newer), shirt)
    assert _bands(_with_preferences(mature, older, newer), shirt) == latest
    assert _bands(_with_preferences(mature, newer, older), shirt) == latest


def test_the_same_outcome_written_twice_counts_once(mature, cold, shirt):
    """Entries carry no identifier, and one written twice used to count twice: an import run again
    made the answer surer without telling it anything new, and the new profile's only purchase,
    imported three times, went from 0.25 to 0.39. Who wrote it, which import brought it, the time
    zone of its date and the order of its lists do not make it another event."""
    import copy
    from datetime import timedelta

    def written_again(profile):
        again = copy.deepcopy(profile)
        for item in profile["history"]:
            twin = copy.deepcopy(item)
            twin["source"] = "retailer_import"
            twin["import_ref"] = "the-same-export-again"
            moment = datetime.fromisoformat(item["occurred_at"].replace("Z", "+00:00"))
            twin["occurred_at"] = moment.astimezone(timezone(timedelta(hours=2))).isoformat()
            if "zone_feedback" in twin:
                twin["zone_feedback"].reverse()
            again["history"].append(twin)
        return again

    for profile in (mature, cold):
        once = recommend(profile, shirt, "scoped").to_json()
        assert recommend(written_again(profile), shirt, "scoped").to_json() == once


def _outcome(when, size, outcome, zone, verdict):
    """One shirt of this very model, with a single verdict, as the person recorded it."""
    return {
        "occurred_at": when,
        "garment_ref": {
            "brand": "Sartoria Esempio",
            "style_id": "OXF-CLASSIC",
            "category": "shirts",
            "size_label": size,
        },
        "outcome": outcome,
        "zone_feedback": [{"zone": zone, "verdict": verdict}],
        "source": "user",
    }


def test_a_recent_outcome_outweighs_an_old_one_on_a_girth(mature, shirt):
    """A return from five years ago used to weigh as much as last month's: "chest too tight" then
    and "chest too loose" now cancelled out, and the band stayed where it was. A body moves at the
    girths, so the recent verdict now decides most of it. Shoulders do not grow, and two opposite
    verdicts there still cancel. Age alone moves no band: it makes the answer less sure."""
    import copy

    def bands_after(*history):
        profile = copy.deepcopy(mature)
        profile["history"] = list(history)
        return _bands(profile, shirt)

    old, recent = "2021-09-01T00:00:00Z", "2026-09-01T00:00:00Z"
    declared = shirt["intended_ease"]

    chest = bands_after(
        _outcome(old, "40", "returned_too_small", "chest", "too_tight"),
        _outcome(recent, "42", "returned_too_large", "chest", "too_loose"),
    )["chest"]
    assert chest[0] < declared["chest"]["min"]

    shoulders = bands_after(
        _outcome(old, "40", "returned_too_small", "shoulders", "too_tight"),
        _outcome(recent, "42", "returned_too_large", "shoulders", "too_loose"),
    )["shoulders"]
    assert shoulders == (declared["shoulders"]["min"], declared["shoulders"]["max"])

    aged = copy.deepcopy(mature)
    for item in aged["history"]:
        item["occurred_at"] = item["occurred_at"].replace("2026", "2021")
    assert _bands(aged, shirt) == _bands(mature, shirt)
    assert recommend(aged, shirt).confidence < recommend(mature, shirt).confidence


def test_the_latest_purchase_is_found_by_its_moment_not_its_text(cold, shirt):
    """A purchase dated 02:00 at UTC+2 happened at midnight in UTC, an hour before one dated
    01:00Z. Ordered as text it came second, passed for the latest, and the cold start named
    its size."""
    import copy

    profile = copy.deepcopy(cold)
    the_41 = profile["history"][0]
    the_41["occurred_at"] = "2026-05-05T01:00:00Z"
    the_40 = copy.deepcopy(the_41)
    the_40["garment_ref"]["size_label"] = "40"
    the_40["occurred_at"] = "2026-05-05T02:00:00+02:00"
    profile["history"] = [the_41, the_40]
    assert recommend(profile, shirt).recommended_size == "41"


def test_a_size_returned_under_another_spelling_is_not_recommended_again(mature, shirt):
    """The history and the garment are written by different people. A 41 sent back and recorded
    as "41 ", with a space at the end, used to be recommended again without a word, because the
    labels were compared letter by letter. Spaces do not make another label."""
    import copy

    first = recommend(mature, shirt).to_json()["recommended_size"]
    for spelling in (first + " ", "  " + first + "  "):
        profile = copy.deepcopy(mature)
        profile["history"].append(_returned(shirt, spelling))
        out = recommend(profile, shirt, disclosure_level="explained").to_json()

        assert out["recommended_size"] != first
        assert any(
            alt["size_label"] == first and alt.get("reason") == "already_returned"
            for alt in out["alternatives"]
        )


def test_a_past_purchase_written_with_other_spaces_or_capitals_still_counts(mature, cold, shirt):
    """A kept 41 recorded as " 41 " used to leave the new profile with no size at all, a kept "m "
    taught nothing about a garment labelled M, and a return written again by hand with a space
    counted as a second event. Spaces and capitals do not make another label."""
    import copy

    def relabelled(profile, label):
        profile = copy.deepcopy(profile)
        profile["history"][0]["garment_ref"]["size_label"] = label
        return profile

    assert recommend(relabelled(cold, " 41 "), shirt).to_json() == recommend(cold, shirt).to_json()

    lettered = copy.deepcopy(shirt)
    for size, letter in zip(lettered["sizes"], ("S", "M", "L", "XL")):
        size["size_label"] = letter
    assert recommend(relabelled(cold, "m "), lettered).recommended_size == "M"

    twice = copy.deepcopy(mature)
    again = copy.deepcopy(mature["history"][0])
    again["garment_ref"]["size_label"] += " "
    again["source"] = "user"
    again.pop("import_ref")
    twice["history"].append(again)
    once = recommend(mature, shirt, "scoped").to_json()
    assert recommend(twice, shirt, "scoped").to_json() == once


def test_a_size_system_inside_a_label_is_not_guessed(cold, shirt):
    """A label written "IT 41" could be read as the 41 only by knowing what IT means, which is
    the size-chart knowledge this model does without. It is not guessed. With no size named,
    the reason now reaches a result_only answer too, where the person can see that the history
    was not used."""
    import copy

    profile = copy.deepcopy(cold)
    profile["history"][0]["garment_ref"]["size_label"] = "IT 41"
    out = recommend(profile, shirt, disclosure_level="result_only").to_json()

    assert out["recommended_size"] is None
    assert "no_history_for_brand" in _codes(out["caveats"])


def test_a_measurement_under_a_name_this_implementation_does_not_know_is_named(
    mature, cold, shirt
):
    """Written as "chest" instead of chest_circumference, the chest used to vanish: the answer
    said only that some zone had no matching measurement, and improve_by asked for the very
    measurement the person had just written. The name now appears where an explanation is
    sent. Not at result_only, where it would only tell the verifier what the profile holds, and
    never for an x_ extension, which the schema allows on purpose."""
    import copy

    def named(profile, level):
        out = recommend(profile, shirt, disclosure_level=level).to_json()
        return [c for c in out["caveats"] if c["code"] == "profile_measurements_unknown"]

    renamed = copy.deepcopy(mature)
    measurements = renamed["body"]["measurements"]
    measurements["chest"] = measurements.pop("chest_circumference")
    measurements["x_torso_length"] = dict(measurements["chest"], value=70)

    said = {"code": "profile_measurements_unknown", "measurements": ["chest"]}
    assert named(renamed, "explained") == [said]
    assert named(renamed, "result_only") == []
    assert named(mature, "explained") == []

    # A profile whose only measurement is misnamed has nothing to compare at all.
    only = copy.deepcopy(cold)
    chest = mature["body"]["measurements"]["chest_circumference"]
    only["body"] = {"measurements": {"chest": chest}}
    assert named(only, "explained")


def test_a_never_shared_measurement_is_never_named(mature, shirt):
    """The mature profile keeps its hips to itself. Taken from memory, they used to come back at
    every level as "Re-measure with a tape: ..., hip_circumference, ...", telling the verifier
    that the profile holds them and how they were taken; and listing the whole body layer left
    every other name in place."""
    import copy

    def everything_said(profile, garment=shirt):
        said = []
        for level in ("result_only", "explained", "scoped", "full"):
            out = recommend(profile, garment, disclosure_level=level).to_json()
            said += out["caveats"] + out.get("improve_by", [])
        return json.dumps(said)

    def mentions(text, key):
        return key in text

    remembered = copy.deepcopy(mature)
    remembered["body"]["measurements"]["hip_circumference"]["source"] = "self_reported"
    # Trousers use the hips, so they are where a suggestion would ask for them again.
    assert not mentions(everything_said(remembered, _trousers()), "hip_circumference")
    assert mentions(everything_said(remembered), "arm_length")

    hidden = copy.deepcopy(mature)
    measurements = hidden["body"]["measurements"]
    measurements["x_hips"] = measurements.pop("hip_circumference")
    hidden["disclosure_defaults"]["never_share"] = ["x_hips"]
    assert not mentions(everything_said(hidden), "hips")

    whole = copy.deepcopy(mature)
    whole["disclosure_defaults"]["never_share"] = ["body"]
    said = everything_said(whole)
    for key in ("arm_length", "inseam", "thigh_circumference", "chest_circumference"):
        assert not mentions(said, key)


def test_a_preference_at_the_collar_moves_it_by_a_collar_not_by_a_chest(mature, shirt):
    """A preference used to move every girth by the same centimetres, so "relaxed" asked a collar
    for four more, where a centimetre is a whole size and the brand allows one and a half: every
    collar came out tight, and a "fitted" collar with the room the brand intends came out too
    loose. A preference now moves each zone by the scale a learned correction is taken at."""
    plain = _bands(_with_preferences(mature), shirt)
    relaxed = _bands(_with_preferences(mature, RELAXED), shirt)
    chest_moved = relaxed["chest"][0] - plain["chest"][0]
    neck_moved = relaxed["neck"][0] - plain["neck"][0]
    # Less than a collar size at the collar, the full step at the chest.
    assert 0 < neck_moved < 1.0 < chest_moved

    for preference, wrong in (
        ("relaxed", {"snug", "too_tight"}),
        ("oversized", {"snug", "too_tight"}),
        ("fitted", {"too_loose"}),
        ("very_fitted", {"too_loose"}),
    ):
        wish = ("neck", preference, "declared", "2026-09-01T00:00:00Z")
        report = recommend(_with_preferences(mature, wish), shirt, disclosure_level="explained")
        collar = next(line for line in report.explanation if line.zone == "neck")
        assert collar.assessment not in wrong, preference


def test_a_size_too_tight_where_it_cannot_be_let_out_is_not_named(mature, shirt):
    """A 46 cm neck closes no collar of this shirt, the largest being 43. The answer used to be
    the 42, at the confidence of a shirt that fits, and at result_only nothing said otherwise. A
    size too tight where a seam cannot be let out is no longer a candidate: when it is only some
    sizes, one of the others is named; when it is every size, none is, and the reason goes out
    at every level."""
    import copy

    def with_neck(cm):
        profile = copy.deepcopy(mature)
        profile["body"]["measurements"]["neck_circumference"]["value"] = cm
        return profile

    out = recommend(with_neck(46), shirt, disclosure_level="result_only").to_json()
    assert out["recommended_size"] is None
    assert {"code": "no_size_fits", "reasons": ["too_tight_to_alter"]} in out["caveats"]
    assert "no_size_low_signal" not in _codes(out["caveats"])

    explained = recommend(with_neck(46), shirt, disclosure_level="explained").to_json()
    labels = {size["size_label"] for size in shirt["sizes"]}
    assert {alt["size_label"] for alt in explained["alternatives"]} == labels
    assert {alt.get("reason") for alt in explained["alternatives"]} == {"too_tight_to_alter"}

    # At 43 cm only the 42 closes: it is named, and the others come back with the reason.
    out = recommend(with_neck(43), shirt, disclosure_level="explained").to_json()
    assert out["recommended_size"] == "42"
    noted = {alt["size_label"] for alt in out["alternatives"] if "reason" in alt}
    assert noted == {"39", "40", "41"}


def test_a_size_that_does_not_fit_elsewhere_is_named_only_as_the_closest(mature, shirt):
    """A 120 cm chest leaves the largest shirt no ease at all, and the 42 used to come out at
    0.80, with nothing said at result_only. The chest is not a critical zone of a shirt, so the
    size is still named, as the closest there is, but no surer than a cold start and with the
    reason at every level. A flaw the person has kept a garment despite does not count: the
    mature profile kept a shirt with a roomy waist, and a waist that is too loose leaves the
    answer as sure as it was."""
    import copy

    broad = copy.deepcopy(mature)
    broad["body"]["measurements"]["chest_circumference"]["value"] = 120
    out = recommend(broad, shirt, disclosure_level="result_only").to_json()
    assert out["recommended_size"] == "42"
    assert out["confidence"] <= 0.40
    assert "closest_size_only" in _codes(out["caveats"])

    slender = copy.deepcopy(mature)
    slender["body"]["measurements"]["waist_circumference"]["value"] = 74
    report = recommend(slender, shirt, disclosure_level="explained")
    waist = next(line for line in report.explanation if line.zone == "waist")
    assert waist.assessment == "too_loose"
    assert report.confidence > 0.40
    assert "closest_size_only" not in _codes(report.to_json()["caveats"])


def _measured(**values):
    """A profile with these body measurements, taken with a tape, and nothing else."""
    return {
        "schema_version": "0.3.0",
        "profile_id": "0b8a7d3e-5f0c-4a7e-9a35-2f1f6c1f0a11",
        "updated_at": "2026-08-01T09:00:00Z",
        "units": {"length": "cm"},
        "body": {
            "measurements": {
                key: {
                    "value": value,
                    "unit": "cm",
                    "source": "tape_measured",
                    "observed_at": "2026-08-01T09:00:00Z",
                }
                for key, value in values.items()
            }
        },
    }


SLIGHT = dict(
    neck_circumference=36,
    shoulder_width=40,
    chest_circumference=88,
    waist_circumference=74,
    arm_length=58,
)


def test_the_end_of_the_range_is_said_when_it_does_not_quite_fit(mature, shirt):
    """The smallest shirt is roomy at the collar and at the shoulders for a slight person, and
    used to come out at 0.88 with nothing said, surer than the shirt that fits the mature
    profile. It is still the size to name and the choice is as sure, so the confidence stays;
    what the reader is owed, at every level, is that the garment is made in nothing closer. The
    zone is not named, and a report that keeps those measurements back keeps the caveat back."""
    import copy

    slight = _measured(**SLIGHT)
    for level in ("result_only", "explained", "scoped", "full"):
        out = recommend(slight, shirt, level, now=TODAY).to_json()
        assert (out["recommended_size"], out["confidence"]) == ("39", 0.88)
        said = [c for c in out["caveats"] if c["code"] == "critical_zone_off"]
        assert said == [{"code": "critical_zone_off"}], "it does not say which zone"

    large = _measured(**dict(SLIGHT, neck_circumference=42.5, shoulder_width=48,
                             chest_circumference=106, waist_circumference=96, arm_length=64))
    report = recommend(large, shirt, "explained", now=TODAY)
    assert report.recommended_size == "42"
    assert {x.assessment for x in report.explanation if x.critical} == {"snug"}
    assert "critical_zone_off" in _codes(report.to_json()["caveats"])

    # only one shirt to be had, as second hand
    single = dict(shirt, sizes=[copy.deepcopy(shirt["sizes"][0])])
    assert "critical_zone_off" in _codes(recommend(slight, single, now=TODAY).to_json()["caveats"])

    for kept in (["neck_circumference", "shoulder_width"], ["body"]):
        private = dict(slight, disclosure_defaults={"never_share": kept})
        report = recommend(private, shirt, "explained", now=TODAY)
        assert "critical_zone_off" in _codes(report.caveats)
        assert "critical_zone_off" not in _codes(report.to_json()["caveats"])

    assert "critical_zone_off" not in _codes(recommend(mature, shirt, now=TODAY).caveats)


def test_the_end_of_the_range_is_not_said_when_it_is_not_so(shirt):
    """Another size would be closer at the roomy collar and was passed over for the shoulders;
    a flaw this person has kept a shirt despite; a zone nobody gave an ease for; a size already
    called wrong, which has a caveat of its own."""
    # a small collar on wide shoulders: the 39 would be closer at the neck
    wide = _measured(**dict(SLIGHT, neck_circumference=38, shoulder_width=46,
                            chest_circumference=98, waist_circumference=86, arm_length=62))
    report = recommend(wide, shirt, "explained", now=TODAY)
    neck = next(x for x in report.explanation if x.zone == "neck")
    assert neck.assessment == "roomy" and report.recommended_size != "39"
    assert "critical_zone_off" not in _codes(report.caveats)

    kept = dict(
        _measured(**SLIGHT),
        history=[
            {
                "occurred_at": "2026-06-01T00:00:00Z",
                "garment_ref": {"brand": "Altra Marca", "category": "shirts", "size_label": "39"},
                "outcome": "kept",
                "zone_feedback": [
                    {"zone": "neck", "verdict": "roomy"},
                    {"zone": "shoulders", "verdict": "roomy"},
                ],
                "kept_despite": ["neck", "shoulders"],
                "source": "user",
            }
        ],
    )
    report = recommend(kept, shirt, "explained", now=TODAY)
    assert {x.assessment for x in report.explanation if x.critical} == {"roomy"}
    assert "critical_zone_off" not in _codes(report.caveats)

    skirt = {
        "schema_version": "0.3.0",
        "cut_profile_id": "gonna",
        "category": "skirts",
        "measurement_method": "flat_laid",
        "critical_zones": ["waist"],
        "fabric": {"stretch_class": "none"},
        "production_tolerance": {"value": 1, "unit": "cm"},
        "sizes": [
            {
                "size_label": "M",
                "finished_measurements": {"waist_width": {"value": 38, "unit": "cm"}},
            }
        ],
    }
    report = recommend(_measured(waist_circumference=74), skirt, "explained", now=TODAY)
    assert "critical_zone_off" not in _codes(report.caveats)

    tiny = _measured(**dict(SLIGHT, neck_circumference=34, shoulder_width=38))
    caveats = recommend(tiny, shirt, now=TODAY).caveats
    assert "closest_size_only" in _codes(caveats)
    assert "critical_zone_off" not in _codes(caveats)


def _constraint(profile, zone, preference, **fields):
    """The profile with one more shirt preference, declared and at full strength unless fields
    say otherwise. A field given as None is left out."""
    import copy

    profile = copy.deepcopy(profile)
    added = {
        "category": "shirts",
        "zone": zone,
        "preference": preference,
        "strength": 1.0,
        "source": "declared",
        "confidence": 0.8,
        "updated_at": "2026-09-01T00:00:00Z",
    }
    added.update(fields)
    profile["preferences"].append({k: v for k, v in added.items() if v is not None})
    return profile


def test_a_constraint_the_person_declared_rules_a_size_out(mature, shirt):
    """An app writes "I cannot wear anything tight at the chest" as a regular chest at full
    strength. Strength only scaled a shift, and a regular fit has none, so the line changed
    nothing: at a 112 cm chest, which no size of this shirt leaves room for, the answer was the
    closest size. A preference the person declared at full strength is now a constraint: a size
    that breaks it is not a candidate, and when every size does, none is named, with the reason
    at every level. Below full strength, inferred from history or with no strength written, a
    preference is a taste, and the closest size is named as before."""
    import copy

    broad = copy.deepcopy(mature)
    broad["body"]["measurements"]["chest_circumference"]["value"] = 112

    held = _constraint(broad, "chest", "regular")
    out = recommend(held, shirt, disclosure_level="result_only").to_json()
    assert out["recommended_size"] is None
    assert {"code": "no_size_fits", "reasons": ["outside_person_limit"]} in out["caveats"]
    assert "no_size_low_signal" not in _codes(out["caveats"])

    for taste in ({"strength": 0.5}, {"source": "inferred_from_history"}, {"strength": None}):
        out = recommend(_constraint(broad, "chest", "regular", **taste), shirt).to_json()
        assert out["recommended_size"] == "42", taste


def test_a_constraint_rules_out_what_its_preference_asks_against(mature, shirt):
    """A relaxed or oversized fit held as a constraint rules out tight, a fitted one loose, and a
    regular one both. On the slim variant the 41 and the 42 are too loose at the chest: a regular
    chest held as a constraint rules them out, and they come back with a reason that names
    neither the zone nor the preference, while a relaxed one leaves them in. Nor does a garment
    kept despite the flaw excuse it: the mature profile kept a shirt with a roomy waist, and at a
    74 cm waist, too loose in the 41, the 41 is named only while a fitted waist is a taste."""
    import copy

    slim = _slim(shirt)
    held = recommend(_constraint(mature, "chest", "regular"), slim, disclosure_level="explained")
    out = held.to_json()
    assert out["recommended_size"] not in (None, "41", "42")
    noted = {
        alt["size_label"]
        for alt in out["alternatives"]
        if alt.get("reason") == "outside_person_limit"
    }
    assert {"41", "42"} <= noted
    relaxed = recommend(
        _constraint(mature, "chest", "relaxed"), slim, disclosure_level="explained"
    ).to_json()
    assert relaxed["recommended_size"] == "41"
    assert not any("reason" in alt for alt in relaxed["alternatives"])

    slender = copy.deepcopy(mature)
    slender["body"]["measurements"]["waist_circumference"]["value"] = 74
    held = recommend(_constraint(slender, "waist", "fitted"), shirt).to_json()
    assert held["recommended_size"] != "41"
    taste = recommend(_constraint(slender, "waist", "fitted", strength=0.5), shirt).to_json()
    assert taste["recommended_size"] == "41"


def test_a_date_that_cannot_be_read_stops_the_answer(mature, shirt):
    """A date that could not be read used to count as no age at all, so measurements taken five
    years earlier and written the Italian way, 14/03/2021, counted as taken that day, and the
    answer came out surer than it was, without a word. Today is no less an invented age than any
    other: a date this implementation reads and cannot read now stops the answer, naming the
    field. Dates are read as RFC 3339 writes them, the two letters in either case, the same on
    every Python this package supports, and a date nothing here reads stops nothing."""
    import copy

    def dated(when):
        profile = copy.deepcopy(mature)
        profile["body"]["measurements"]["waist_circumference"]["observed_at"] = when
        return profile

    for when in ("14/03/2021", "2021-03-14", "2021-03-14T18:00:00+0200", "yesterday"):
        with pytest.raises(UnreadableDate, match="waist_circumference.observed_at"):
            recommend(dated(when), shirt)

    def all_taken(when):
        profile = copy.deepcopy(mature)
        for measurement in profile["body"]["measurements"].values():
            measurement["observed_at"] = when
        return recommend(profile, shirt).confidence

    five_years = all_taken("2021-03-14T18:00:00Z")
    assert all_taken("2021-03-14t18:00:00z") == five_years
    assert all_taken("2021-03-14T20:00:00.5+02:00") == five_years
    assert five_years < recommend(mature, shirt).confidence

    # Read as moments, offsets included: of two preferences the later decides, and 06:00 at five
    # hours behind UTC is later than 10:00 in UTC.
    later = ("chest", "regular", "declared", "2026-09-01T06:00:00-05:00")
    earlier = ("chest", "relaxed", "declared", "2026-09-01T10:00:00Z")
    both = _bands(_with_preferences(mature, earlier, later), shirt)
    assert both == _bands(_with_preferences(mature, later), shirt)

    missing = copy.deepcopy(mature)
    del missing["body"]["measurements"]["neck_circumference"]["observed_at"]
    with pytest.raises(UnreadableDate, match="neck_circumference.observed_at"):
        recommend(missing, shirt)

    outcome = copy.deepcopy(mature)
    outcome["history"][0]["occurred_at"] = "yesterday"
    with pytest.raises(UnreadableDate, match=r"history\[0\]\.occurred_at"):
        recommend(outcome, shirt)

    wish = copy.deepcopy(mature)
    wish["preferences"][0]["updated_at"] = "last winter"
    with pytest.raises(UnreadableDate, match=r"preferences\[0\]\.updated_at"):
        recommend(wish, shirt)

    unread = dict(copy.deepcopy(mature), updated_at="yesterday")
    assert recommend(unread, shirt).confidence == recommend(mature, shirt).confidence


# --------------------------------------------------------------------- files nobody validated


def test_a_profile_that_misnames_what_it_keeps_private_gets_no_answer(
    mature, shirt, request_for_shirt
):
    """never_share: ["chest"] names nothing, since the measurement is chest_circumference. The
    schema refuses it now, and a file nobody validated can still carry it. The judgement of the
    chest left from explained up, its ease from scoped, and 116 cm of shirt less 16 of ease is the
    100 cm the person had asked to keep. No report can warn of it without telling the verifier, so
    the answer stops and says why to whoever holds the profile. An entry written another way, a
    misspelled key, and a misspelled disclosure_defaults fail the same way, at every level and for a
    request too."""
    import copy

    def keeping(*entries):
        profile = copy.deepcopy(mature)
        profile["disclosure_defaults"]["never_share"] = list(entries)
        return profile

    refused = [
        (keeping(entry), re.escape(repr(entry)))
        for entry in (
            "chest", "Body", "Chest_Circumference", "chest_circumference ", "", "x_", "X_wrist", 7,
            None,
        )
    ]
    refused.append((keeping("hip_circumference", "torace"), "'torace'"))
    text = copy.deepcopy(mature)
    text["disclosure_defaults"]["never_share"] = "chest_circumference"
    refused.append((text, "not a list"))
    past = copy.deepcopy(mature)
    past["disclosure_defaults"]["never_shared"] = ["chest_circumference"]
    refused.append((past, "never_shared"))
    refused.append((dict(copy.deepcopy(mature), disclosure_defaults=["body"]), "not an object"))
    renamed = copy.deepcopy(mature)
    renamed["disclosure_default"] = renamed.pop("disclosure_defaults")
    refused.append((renamed, "disclosure_default is not a key"))

    for profile, said in refused:
        for level in (None, "result_only", "explained", "scoped", "full"):
            with pytest.raises(UnreadableDisclosureDefaults, match=said):
                recommend(profile, shirt, disclosure_level=level)
        with pytest.raises(UnreadableDisclosureDefaults, match=said):
            answer(profile, shirt, request_for_shirt, authorised=True)
        assert answer(profile, shirt, request_for_shirt) is None

    # A name of the profile's own is no way round: the schema refuses the measurement as well.
    own = keeping("wrist")
    own["body"]["measurements"]["wrist"] = dict(own["body"]["measurements"]["inseam"])
    with pytest.raises(UnreadableDisclosureDefaults, match="'wrist'"):
        recommend(own, shirt)

    # A layer, a measurement not taken yet and an extension are all things a person can mean.
    held = keeping("body", "history", "trouser_waist_circumference", "x_wrist")
    held["body"]["measurements"]["x_wrist"] = dict(held["body"]["measurements"]["inseam"])
    assert recommend(held, shirt).recommended_size == "41"

    # A later patch may add a key at the top, and this code reads past it. Not in what it says
    # about sharing, where a key read past is a wish not kept.
    later = dict(copy.deepcopy(mature), schema_version="0.3.4", wardrobe=[])
    assert recommend(later, shirt).recommended_size == "41"
    later["disclosure_defaults"]["never_shared"] = ["body"]
    with pytest.raises(UnreadableDisclosureDefaults):
        recommend(later, shirt)


def test_a_number_the_schema_refuses_stops_the_answer(mature, shirt):
    """A confidence of 5 on every measurement took the answer from 0.84 to 1.00, a chest written
    in "inches" was read in centimetres, and a negative tolerance changed the answer without a
    word. The schemas refuse all three, but a file nobody validated reached the calculation. The
    limits here are written by hand, so each is held to the schema's own verdict."""
    import copy

    jsonschema = pytest.importorskip("jsonschema")
    schemas = {
        kind: jsonschema.Draft202012Validator(
            json.loads((SCHEMAS / f"{kind}.schema.json").read_text(encoding="utf-8"))
        )
        for kind in ("fit-profile", "cut-profile")
    }
    chest = ("body", "measurements", "chest_circumference")
    width = ("sizes", 2, "finished_measurements", "chest_width")
    fields = [
        ("fit-profile", (*chest, "value")),
        ("fit-profile", (*chest, "confidence")),
        ("fit-profile", (*chest, "tolerance")),
        ("fit-profile", (*chest, "unit")),
        ("fit-profile", ("preferences", 0, "strength")),
        ("fit-profile", ("preferences", 0, "confidence")),
        ("cut-profile", (*width, "value")),
        ("cut-profile", (*width, "tolerance")),
        ("cut-profile", (*width, "unit")),
        ("cut-profile", ("intended_ease", "chest", "min")),
        ("cut-profile", ("intended_ease", "chest", "max")),
        ("cut-profile", ("intended_ease", "chest", "unit")),
        ("cut-profile", ("production_tolerance", "value")),
        ("cut-profile", ("production_tolerance", "unit")),
        ("cut-profile", ("fabric", "stretch_pct", "horizontal")),
    ]
    values = (-100, -0.1, 0, 0.5, 1, 1.01, 5, 10000, True, None, "1", "cm", "in", "inches", [])

    def tried(kind, path, value):
        documents = {"fit-profile": copy.deepcopy(mature), "cut-profile": copy.deepcopy(shirt)}
        documents["cut-profile"]["fabric"] = {"stretch_pct": {"horizontal": 1}}
        documents["cut-profile"]["production_tolerance"] = {"value": 1, "unit": "cm"}
        holder = documents[kind]
        for step in path[:-1]:
            holder = holder[step]
        holder[path[-1]] = value
        try:
            recommend(documents["fit-profile"], documents["cut-profile"])
        except UnreadableNumber as error:
            assert path[-1] in str(error)
            return documents[kind], False
        return documents[kind], True

    for kind, path in fields:
        for value in values:
            document, read = tried(kind, path, value)
            assert read == schemas[kind].is_valid(document), (path, value)
        # Not JSON, and Python's json reads them all the same.
        for value in (float("nan"), float("inf")):
            assert not tried(kind, path, value)[1], (path, value)

    # The error can end in a log, and a log must not hold a body measurement.
    wrong = copy.deepcopy(mature)
    wrong["body"]["measurements"]["chest_circumference"]["value"] = -98.7
    with pytest.raises(UnreadableNumber) as refused:
        recommend(wrong, shirt)
    assert "98.7" not in str(refused.value)

    # Whether a number is a likely one is not in the schema and not here: it gets an answer, and
    # the answer says that the size it names is not one that fits.
    wrong["body"]["measurements"]["chest_circumference"]["value"] = 10000
    unlikely = recommend(wrong, shirt)
    assert unlikely.confidence <= 0.40
    assert "closest_size_only" in _codes(unlikely.caveats)


def test_the_keys_read_past_are_the_ones_no_schema_has():
    """The tables of keys are written by hand, for want of a dependency. This reads the schemas
    and builds them again, so a key added to one and not to the other turns this red."""
    from agiofit.checks import CUT_PROFILE_KEYS, FIT_PROFILE_KEYS

    def keys(node, root):
        if "$ref" in node:
            return keys(root["$defs"][node["$ref"].rsplit("/", 1)[1]], root)
        if "items" in node:
            return keys(node["items"], root)
        if "properties" in node:
            assert node["additionalProperties"] is False
            return {name: keys(inner, root) for name, inner in node["properties"].items()}
        if isinstance(node.get("additionalProperties"), dict):
            return {"*": keys(node["additionalProperties"], root)}
        return None

    for name, table in (("fit-profile", FIT_PROFILE_KEYS), ("cut-profile", CUT_PROFILE_KEYS)):
        schema = json.loads((SCHEMAS / f"{name}.schema.json").read_text(encoding="utf-8"))
        assert keys(schema, schema) == table


def test_a_misspelled_key_is_told_to_whoever_holds_the_file(tmp_path, capsys, mature, shirt):
    """ "tollerance" for tolerance was read past in silence, and the measurement took the usual
    tolerance of its kind. It is named now, on standard error and never in the report."""
    from agiofit.cli import main

    assert ignored_keys(mature, shirt) == []
    measurements = mature["body"]["measurements"]
    measurements["chest_circumference"]["tollerance"] = 1.0
    measurements["chst"] = dict(measurements["inseam"])
    mature["history"][0]["zone_feedbak"] = []
    shirt["sizes"][0]["finished_measurements"]["chest_width"]["tolerence"] = 1.0
    shirt["critical_zone"] = ["chest"]
    assert ignored_keys(mature, shirt) == [
        "fit profile: body.measurements.chest_circumference.tollerance",
        "fit profile: history[0].zone_feedbak",
        "cut profile: sizes[0].finished_measurements.chest_width.tolerence",
        "cut profile: critical_zone",
    ]

    files = [tmp_path / "profile.json", tmp_path / "shirt.json"]
    for path, document in zip(files, (mature, shirt)):
        path.write_text(json.dumps(document), encoding="utf-8")
    assert main([str(path) for path in files]) == 0
    printed = capsys.readouterr()
    for name in ("tollerance", "chst", "zone_feedbak", "tolerence", "critical_zone"):
        assert name in printed.err and name not in printed.out


def test_the_cli_says_in_one_line_why_there_is_no_report(tmp_path, capsys):
    """A missing file, a comma too many or a level written "Explained" printed twenty lines of
    Python, and the two files the wrong way round printed a report with no size and exited with
    0, which a script reads as an answer."""
    from agiofit.cli import main

    profile, garment = str(EXAMPLES / "profile-mature.json"), str(EXAMPLES / "cut-shirt.json")
    request = str(EXAMPLES / "match-request.json")

    def written(name, content):
        path = tmp_path / name
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        return str(path)

    mature = json.loads(Path(profile).read_text(encoding="utf-8"))
    for arguments, said in (
        ([str(tmp_path / "missing.json"), garment], "missing.json cannot be opened"),
        ([written("comma.json", '{"units": 1,}'), garment], "comma.json is not valid JSON"),
        ([written("list.json", "[]"), garment], "list.json is not a JSON object"),
        ([written("utf16.json", json.dumps(mature).encode("utf-16")), garment], "not UTF-8"),
        ([garment, profile], "The Fit Profile goes first"),
        ([profile, profile], "is not a Cut Profile"),
        ([garment, garment], "is not a Fit Profile"),
        ([profile, request], "is not a Cut Profile"),
        ([profile, garment, "Explained"], "'Explained'"),
        ([profile, garment, "--request", str(tmp_path / "no.json"), "--authorise"], "no.json"),
        ([profile, garment, "--request", request], "not authorised"),
        ([written("shape.json", json.dumps(dict(mature, body=[1]))), garment], "its schema"),
        ([written("old.json", '{"schema_version": "0.1.0"}'), garment], "0.1.0"),
    ):
        assert main(arguments) == 1, arguments
        printed = capsys.readouterr()
        assert printed.out == ""
        assert printed.err.startswith("No report. ") and said in printed.err, printed.err
        assert printed.err.count("\n") == 1


def test_a_file_saved_on_windows_is_read(tmp_path, capsys):
    """Windows tools write a mark at the start of a UTF-8 file, and Python's json refuses it."""
    from agiofit.cli import main

    files = []
    for name in ("profile-mature.json", "cut-shirt.json", "match-request.json"):
        files.append(tmp_path / name)
        files[-1].write_bytes(b"\xef\xbb\xbf" + (EXAMPLES / name).read_bytes())
    profile, garment, request = map(str, files)
    assert main([profile, garment, "--request", request, "--authorise"]) == 0
    assert json.loads(capsys.readouterr().out)["recommended_size"] == "41"


def test_the_unit_a_person_prefers_to_see_changes_nothing(mature, shirt):
    """units is the unit the person prefers to see, not the one the values are written in: each
    measurement carries its own. A profile whose units say inches while its measurements are in
    centimetres is valid, and a consumer that trusted units would read a 100 cm chest as 254 cm.
    Here it changes nothing, at any level."""
    import copy

    shown_in_inches = copy.deepcopy(mature)
    shown_in_inches["units"] = {"length": "in"}
    for level in ("result_only", "explained", "scoped", "full"):
        plain = recommend(mature, shirt, disclosure_level=level).to_json()
        assert recommend(shown_in_inches, shirt, disclosure_level=level).to_json() == plain, level


def test_morphology_is_descriptive_here(mature, shirt):
    """morphology says what measurements miss, sloped shoulders or a long torso, but there is no
    defensible way to turn "above average" into centimetres of ease, and this implementation does
    not try: the most extreme traits change nothing, at any level. A trait still carries its
    source, as every value does, and the examples use only sources that can say how a trait was
    judged."""
    import copy

    extreme = copy.deepcopy(mature)
    extreme["body"]["morphology"] = {
        trait: {"value": "much_above_average", "source": "self_reported"}
        for trait in ("shoulder_slope", "torso_length", "posture", "limb_length")
    }
    for level in ("result_only", "explained", "scoped", "full"):
        plain = recommend(mature, shirt, disclosure_level=level).to_json()
        assert recommend(extreme, shirt, disclosure_level=level).to_json() == plain, level

    judged = {"self_reported", "scan_3d", "inferred_from_history", "imported_from_retailer"}
    for name in ("profile-mature.json", "profile-cold-start.json"):
        profile = json.loads((EXAMPLES / name).read_text())
        for trait in ((profile.get("body") or {}).get("morphology") or {}).values():
            assert trait.get("source") in judged, name


def _schema_validator(name):
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((SCHEMAS / f"{name}.schema.json").read_text(encoding="utf-8"))
    return jsonschema.Draft202012Validator(schema).is_valid


def test_what_a_profile_can_no_longer_say(mature):
    """What the text asked for and the schema let through: a unit for a mass nothing has, a trait
    that does not say who judged it, a reference that no document can match, half a date."""
    import copy

    valid = _schema_validator("fit-profile")
    assert valid(mature)

    def changed(change):
        profile = copy.deepcopy(mature)
        change(profile)
        return valid(profile)

    trait = lambda p: p["body"]["morphology"]["shoulder_slope"]
    assert not changed(lambda p: p["units"].update(mass="kg"))
    assert not changed(lambda p: trait(p).pop("source"))
    for source in ("tape_measured", "estimated_from_size_labels"):
        assert not changed(lambda p: trait(p).update(source=source)), source
    for reference in ("", "short", "sartoria-esempio:OXF 2026"):
        assert not changed(
            lambda p: p["history"][0]["garment_ref"].update(cut_profile_id=reference)
        ), reference
    chest = lambda p: p["body"]["measurements"]["chest_circumference"]
    for stamp in ("2026-03-14", "2026-03-14T18:00:00", "2026-13-14T18:00:00Z", "14/03/2026"):
        assert not changed(lambda p: chest(p).update(observed_at=stamp)), stamp
    for stamp in ("2026-03-14T18:00:00Z", "2026-03-14t18:00:00.5+02:00"):
        assert changed(lambda p: chest(p).update(observed_at=stamp)), stamp


GIRTH_WORDS = ("too_tight", "snug", "roomy", "too_loose")
WORDS_OF_A_LENGTH = ("too_short", "short", "long", "too_long")


def test_a_length_has_words_of_its_own_in_every_document(mature, shirt):
    """snug and roomy are said of a girth. The schemas hold each zone to its own words, and the
    list of lengths is the same in both and in the reference."""
    import copy

    from agiofit.mapping import LENGTH_ZONES

    profile_valid = _schema_validator("fit-profile")
    report_valid = _schema_validator("match-report")
    zones = json.loads((SCHEMAS / "fit-profile.schema.json").read_text())["$defs"]["zone"]["enum"]
    assert LENGTH_ZONES <= set(zones)
    report = recommend(mature, shirt, "explained").to_json()
    for zone in zones:
        for word in GIRTH_WORDS + WORDS_OF_A_LENGTH:
            fits = (word in WORDS_OF_A_LENGTH) == (zone in LENGTH_ZONES)
            profile = copy.deepcopy(mature)
            profile["history"][0]["zone_feedback"] = [{"zone": zone, "verdict": word}]
            assert profile_valid(profile) == fits, (zone, word)
            report["explanation"] = [{"zone": zone, "assessment": word}]
            assert report_valid(report) == fits, (zone, word)
    # An extension names a zone this version knows nothing of, so it takes either.
    for word in GIRTH_WORDS + WORDS_OF_A_LENGTH:
        report["explanation"] = [{"zone": "x_train", "assessment": word}]
        assert report_valid(report), word


def test_a_sleeve_is_judged_and_remembered_as_a_length(mature, shirt):
    import copy

    def sleeve(cm, profile=mature):
        garment = copy.deepcopy(shirt)
        for size in garment["sizes"]:
            size["finished_measurements"]["sleeve_length"] = {"value": cm, "unit": "cm"}
        report = recommend(profile, garment, "full", now=TODAY)
        return next(x for x in report.explanation if x.zone == "sleeve_length")

    said = [sleeve(cm).assessment for cm in (50, 61, 64, 67, 80)]
    assert said == ["too_short", "short", "as_cut", "long", "too_long"]

    # A sleeve sent back as too short asks for a longer one next time, and one too long for less.
    def taught(verdict):
        profile = copy.deepcopy(mature)
        profile["history"] = [_outcome("2026-06-11T00:00:00Z", "41", "returned_other",
                                       "sleeve_length", verdict)]
        return sleeve(64, profile).intended_ease_cm[0]

    assert taught("too_short") > taught("short") > taught("right")
    assert taught("right") > taught("long") > taught("too_long")


def test_the_recommended_size_says_its_score_where_the_others_do(mature, cold, shirt):
    """The 42 at 0.95 beside a confidence of 0.84 read as the better size. The score of the size
    named is on the same scale, leaves at the same levels, and is there only for a size that was
    compared."""
    valid = _schema_validator("match-report")
    for level in EVERY_LEVEL:
        out = recommend(mature, shirt, level, now=TODAY).to_json()
        assert ("recommended_score" in out) == (level in ("scoped", "full")), level
        assert valid({**out, "recommended_score": 0.9}) == (level in ("scoped", "full")), level
        if "recommended_score" in out:
            assert out["recommended_score"] >= max(a["score"] for a in out["alternatives"])
            assert not valid({**out, "recommended_size": None})
        # From past purchases alone, no size was compared.
        assert "recommended_score" not in recommend(cold, shirt, level, now=TODAY).to_json()


def test_the_length_of_a_garment_is_published_and_moves_nothing(mature, shirt):
    """back_length and front_length have a name, so a seller can write them where a buyer looks,
    and no body measurement to stand beside, so no answer rests on them and the report says so."""
    import copy

    longer = copy.deepcopy(shirt)
    for size in longer["sizes"]:
        size["finished_measurements"]["back_length"] = {"value": 78, "unit": "cm"}
        size["finished_measurements"]["front_length"] = {"value": 81, "unit": "cm"}
    assert _schema_validator("cut-profile")(longer)
    before, after = (recommend(mature, g, "full", now=TODAY).to_json() for g in (shirt, longer))
    told = [c for c in after["caveats"] if c not in before["caveats"]]
    assert told == [
        {"code": "garment_measurements_not_used", "measurements": ["back_length", "front_length"]}
    ]
    assert dict(after, caveats=[]) == dict(before, caveats=[])


def test_a_reference_to_a_cut_profile_is_read_without_the_spaces_around_it(mature, shirt):
    """A size sent back and recorded against "sartoria-esempio:OXF-CLASSIC:2026 ", with a space
    at the end, used to point at no document, and the size came back recommended. Spaces around
    an identifier do not make another one. Its capitals do, since an identifier may be a URL or a
    key where they count, and an empty reference points at nothing. The same return written
    twice, once with the space, is one event."""
    import copy

    first = recommend(mature, shirt).to_json()["recommended_size"]
    cut_id = shirt["cut_profile_id"]

    def returned_as(*references):
        profile = copy.deepcopy(mature)
        for reference in references:
            entry = _returned(shirt, first)
            entry["garment_ref"].update(cut_profile_id=reference, category="shirts")
            profile["history"].append(entry)
        return recommend(profile, shirt, disclosure_level="explained").to_json()

    def noted_as_returned(report):
        return {
            alt["size_label"]
            for alt in report["alternatives"]
            if alt.get("reason") == "already_returned"
        }

    exact = returned_as(cut_id)
    assert noted_as_returned(exact) == {first}
    assert returned_as(cut_id + " ") == exact
    assert returned_as(" " + cut_id + " ") == exact
    for elsewhere in (cut_id.upper(), ""):
        assert noted_as_returned(returned_as(elsewhere)) == set(), elsewhere
    assert returned_as(cut_id, cut_id + " ") == exact

    # The garment's own identifier is read the same way.
    spaced = dict(copy.deepcopy(shirt), cut_profile_id=cut_id + " ")
    history = copy.deepcopy(mature)
    history["history"].append(_returned(shirt, first))
    report = recommend(history, spaced, disclosure_level="explained").to_json()
    assert noted_as_returned(report) == {first}


def test_based_on_counts_what_the_answer_used(mature, cold, shirt):
    """based_on counted what the profile holds: seven measurements and four preferences for a
    shirt compared on five and decided by two, as if the inseam, or a preference about trousers,
    had a part in it. At every level, that told the verifier how full the profile is. It counts
    what the answer rests on: the measurements compared, the preferences that decided a zone
    compared, the purchases read, and whether what they taught moved a zone compared. A cold
    start rests on the purchases of this brand it was derived from, and on nothing else."""
    import copy

    assert recommend(mature, shirt).based_on == {
        "body_signals": 5,
        "preference_signals": 2,
        "history_signals": 3,
        "brand_specific_history_signals": 3,
        "learned_offset_applied": True,
    }

    # A preference that decides no zone is not counted: the declared one decides overall.
    undecided = copy.deepcopy(mature)
    overall = next(
        p for p in undecided["preferences"] if (p["category"], p["zone"]) == ("shirts", "overall")
    )
    undecided["preferences"].append(
        dict(overall, preference="relaxed", source="inferred_from_history")
    )
    assert recommend(undecided, shirt).based_on["preference_signals"] == 2

    # Without the shoulders measured, neither the preference about them nor what the history
    # taught about them is used.
    unmeasured = copy.deepcopy(mature)
    del unmeasured["body"]["measurements"]["shoulder_width"]
    assert recommend(unmeasured, shirt).based_on == {
        "body_signals": 4,
        "preference_signals": 1,
        "history_signals": 3,
        "brand_specific_history_signals": 3,
        "learned_offset_applied": False,
    }

    alone = {
        "body_signals": 0,
        "preference_signals": 0,
        "history_signals": 1,
        "brand_specific_history_signals": 1,
        "learned_offset_applied": False,
    }
    assert recommend(cold, shirt).based_on == alone
    # A return to another brand, and a purchase of this one labelled in another size system,
    # are not what the answer was derived from.
    elsewhere = copy.deepcopy(cold)
    other_brand = copy.deepcopy(cold["history"][0])
    other_brand["garment_ref"]["brand"] = "SomeoneElse"
    other_brand["outcome"] = "returned_too_small"
    other_system = copy.deepcopy(cold["history"][0])
    other_system["garment_ref"].update(size_label="16", size_system="US")
    elsewhere["history"] += [other_brand, other_system]
    assert recommend(elsewhere, shirt).based_on == alone


def test_a_layer_in_never_share_leaves_its_counts_out(mature, shirt):
    """With history in never_share, every report still told the verifier how many purchases
    the person had made in this category, and how many of this brand. A layer the person lists
    leaves its counts out of based_on, at every level, rather than give them as zero, which
    would say that nothing of the kind was used, and a measurement listed alone is not counted.
    Preferences and history count towards the answer as before: the list governs what leaves."""
    import copy

    plain = recommend(mature, shirt)
    counts = plain.based_on
    layers = {
        "body": {"body_signals"},
        "preferences": {"preference_signals"},
        "history": {"history_signals", "brand_specific_history_signals", "learned_offset_applied"},
    }
    for layer, keys in layers.items():
        profile = copy.deepcopy(mature)
        profile["disclosure_defaults"]["never_share"] = [layer]
        for level in ("result_only", "explained", "scoped", "full"):
            report = recommend(profile, shirt, disclosure_level=level)
            if layer != "body":  # a body kept private counts to the step, as tested below
                assert (report.recommended_size, report.confidence) == (
                    plain.recommended_size,
                    plain.confidence,
                )
            left = {key: value for key, value in counts.items() if key not in keys}
            assert report.based_on == left, (layer, level)
            shown = None if level == "result_only" else left
            assert report.to_json().get("based_on") == shown, (layer, level)

    chest = copy.deepcopy(mature)
    chest["disclosure_defaults"]["never_share"] = ["chest_circumference"]
    assert recommend(chest, shirt).based_on == dict(counts, body_signals=4)


def _said(out):
    """Every code a serialised report says: caveats and suggestions, with the reasons one of them
    may carry, and the reason of each alternative and of each line."""
    said = [*out["caveats"], *out.get("improve_by", [])]
    entries = [*out.get("alternatives", []), *out.get("explanation", [])]
    return (
        _codes(said)
        + [reason for caveat in said for reason in caveat.get("reasons", [])]
        + [entry["reason"] for entry in entries if "reason" in entry]
    )


def test_a_layer_in_never_share_is_not_told_through_the_reasoning(mature, cold, shirt):
    """With the history in never_share and the 41 sent back, every report still said that the 41
    had been returned, at result_only too, and a constraint or measurements estimated from size
    labels were told the same way. A caveat or a reason about a layer the person listed whole does
    not leave, and a size set aside for such a reason leaves the alternatives with it: its score,
    often the highest, would say that it was set aside. The answer is the same. From explained up
    one caveat says that part of the reasoning was kept back, and at result_only nothing, as for
    the zones."""
    import copy

    returned = copy.deepcopy(mature)
    returned["history"].append(_returned(shirt, "41"))
    every_size = copy.deepcopy(mature)
    every_size["history"] += [_returned(shirt, size["size_label"]) for size in shirt["sizes"]]
    broad = copy.deepcopy(mature)
    broad["body"]["measurements"]["chest_circumference"]["value"] = 112
    estimated = copy.deepcopy(mature)
    for key in ("shoulder_width", "neck_circumference"):
        estimated["body"]["measurements"][key]["source"] = "estimated_from_size_labels"
    wide_neck = copy.deepcopy(mature)
    wide_neck["body"]["measurements"]["neck_circumference"]["value"] = 46
    wide_neck_returned = copy.deepcopy(wide_neck)
    wide_neck_returned["history"].append(_returned(shirt, "42"))
    wide_chest = copy.deepcopy(mature)
    wide_chest["body"]["measurements"]["chest_circumference"]["value"] = 120
    no_arm = copy.deepcopy(mature)
    del no_arm["body"]["measurements"]["arm_length"]

    cases = [
        ("history", returned, "returned_sizes_removed"),
        ("history", returned, "already_returned"),
        ("history", every_size, "no_size_all_returned"),
        ("history", cold, "history_only"),
        ("history", cold, "from_history"),
        ("history", wide_neck_returned, "no_size_fits"),
        ("preferences", _constraint(broad, "chest", "regular"), "outside_person_limit"),
        ("preferences", _constraint(mature, "chest", "relaxed"), "outside_person_limit"),
        ("body", estimated, "measurements_estimated"),
        ("body", wide_neck, "too_tight_to_alter"),
        ("body", _constraint(mature, "chest", "relaxed"), "outside_person_limit"),
        ("body", wide_chest, "closest_size_only"),
        ("body", no_arm, "profile_measurements_missing"),
        ("body", cold, "profile_without_usable_measurements"),
    ]
    reasons = {
        "history": {"already_returned"},
        "preferences": {"outside_person_limit"},
        "body": {"outside_person_limit", "too_tight_to_alter"},
    }
    for layer, profile, told in cases:
        if layer == "body" and "body" in profile:
            # Listed, the body counts to the step. Compared with the same steps written down as
            # measurements, so that what is tested is what the report says.
            profile = copy.deepcopy(profile)
            measurements = _as_counted(profile["body"]["measurements"], {"body"})
            profile["body"]["measurements"] = measurements
        said = _said(recommend(profile, shirt, disclosure_level="full").to_json())
        assert told in said, told
        listed = copy.deepcopy(profile)
        listed.setdefault("disclosure_defaults", {})["never_share"] = [layer]
        for level in ("result_only", "explained", "scoped", "full"):
            plain = recommend(profile, shirt, disclosure_level=level)
            held = recommend(listed, shirt, disclosure_level=level)
            assert (held.recommended_size, held.confidence) == (
                plain.recommended_size,
                plain.confidence,
            ), (told, level)
            plain_out, held_out = plain.to_json(), held.to_json()
            assert told not in _said(held_out), (told, level)
            assert [alt["size_label"] for alt in held_out.get("alternatives", [])] == [
                alt["size_label"]
                for alt in plain_out.get("alternatives", [])
                if alt.get("reason") not in reasons[layer]
            ], (told, level)
            kept_back = "reasons_kept_private" in _codes(held_out["caveats"])
            assert kept_back == (level != "result_only"), (told, level)
            assert "reasons_kept_private" not in _codes(plain_out["caveats"])
            if layer != "body":
                assert "zones_kept_private" not in _codes(held_out["caveats"]), (told, level)


def test_a_history_kept_private_is_not_asked_for(mature, shirt):
    """"Record how past garments actually fitted" was offered only when the history is empty, so
    with the history in never_share its absence told the verifier that there is one. It is not
    offered when the history is listed, whether it is empty or not."""
    import copy

    def asks(profile):
        return "record_outcomes" in _codes(recommend(profile, shirt).improve_by)

    empty = copy.deepcopy(mature)
    empty["history"] = []
    assert asks(empty) and not asks(mature)
    for profile in (empty, mature):
        listed = copy.deepcopy(profile)
        listed["disclosure_defaults"]["never_share"] = ["history"]
        assert not asks(listed)


def test_who_recorded_an_outcome_does_not_change_its_weight(mature, shirt):
    """Most of the mature profile's history came from a shop's export. The same outcomes written
    by the person, or by a marketplace, say the same thing about the same garments, and the
    reports are the same at every level: who recorded an outcome is not how much it counts, as
    who published a Cut Profile is not."""
    import copy

    for source in ("user", "retailer_import", "marketplace_import"):
        recorded = copy.deepcopy(mature)
        for entry in recorded["history"]:
            entry["source"] = source
        for level in ("result_only", "explained", "scoped", "full"):
            plain = recommend(mature, shirt, disclosure_level=level).to_json()
            assert recommend(recorded, shirt, disclosure_level=level).to_json() == plain, (
                source,
                level,
            )


def test_an_import_reference_never_leaves(mature, shirt):
    """import_ref names a batch, so that the person can delete it in one action. One written
    from a shop's customer code, which the specification forbids, still never reaches a report,
    at any level, and changes nothing in it."""
    import copy

    coded = copy.deepcopy(mature)
    for entry in coded["history"]:
        entry["import_ref"] = "shop-customer-8812345"
    for level in ("result_only", "explained", "scoped", "full"):
        out = recommend(coded, shirt, disclosure_level=level).to_json()
        assert "8812345" not in json.dumps(out), level
        assert out == recommend(mature, shirt, disclosure_level=level).to_json(), level


def test_a_band_leaves_only_at_full_and_never_with_a_private_layer(mature, shirt):
    """The band a zone was judged against is the garment's, moved by the person's preferences and
    by what their history taught, and the shop knows the band it published. At scoped, Luca's
    shoulders came out at 0.5 to 2.5 cm against the 0 to 2 of the Oxford, which told it about the
    shirts he sent back; with relaxed shirts in a profile that keeps its preferences private, the
    chest came out at 14.2 to 22.2 against 12 to 20. scoped promises the measurements a garment
    needs, so the band leaves only at full, and with preferences or history in never_share at no
    level, from no zone. The ease and the judgement stay."""
    import copy

    def lines(profile, level):
        return recommend(profile, shirt, disclosure_level=level).to_json()["explanation"]

    assert all("ease_cm" in l and "intended_ease_cm" not in l for l in lines(mature, "scoped"))
    shoulders = next(l for l in lines(mature, "full") if l["zone"] == "shoulders")
    assert shoulders["intended_ease_cm"] == [0.5, 2.5]

    relaxed = copy.deepcopy(mature)
    for pref in relaxed["preferences"]:
        if (pref["category"], pref["zone"]) == ("shirts", "overall"):
            pref["preference"] = "relaxed"
    chest = next(l for l in lines(relaxed, "full") if l["zone"] == "chest")
    assert chest["intended_ease_cm"] == [14.2, 22.2]

    for layer in ("preferences", "history"):
        listed = copy.deepcopy(relaxed)
        listed["disclosure_defaults"]["never_share"] = [layer]
        for level in ("scoped", "full"):
            out = recommend(listed, shirt, disclosure_level=level).to_json()
            plain = recommend(relaxed, shirt, disclosure_level=level).to_json()
            assert all("intended_ease_cm" not in l for l in out["explanation"]), (layer, level)
            assert [(l["zone"], l["assessment"], l["ease_cm"]) for l in out["explanation"]] == [
                (l["zone"], l["assessment"], l["ease_cm"]) for l in plain["explanation"]
            ], (layer, level)
            said = "reasons_kept_private" in _codes(out["caveats"])
            assert said == (level == "full"), (layer, level)


def test_each_level_carries_only_what_it_may(mature, cold, shirt):
    """spec/04 says what a report may carry at each level: no explanation and no alternatives at
    result_only, no ease and no score at explained, no band at scoped. The schema checks it for
    every producer, in the test after this one. Here the rule is checked as it is written, on
    reports of every kind, at every level."""
    import copy

    returned = copy.deepcopy(mature)
    returned["history"].append(_returned(shirt, "41"))
    wide_neck = copy.deepcopy(mature)
    wide_neck["body"]["measurements"]["neck_circumference"]["value"] = 46
    profiles = (mature, cold, returned, wide_neck, _constraint(mature, "chest", "relaxed"))
    for profile in profiles:
        for level in ("result_only", "explained", "scoped", "full"):
            out = recommend(profile, shirt, disclosure_level=level).to_json()
            lines = out.get("explanation", [])
            if level == "result_only":
                assert not {"explanation", "alternatives", "based_on", "improve_by"} & set(out)
            if level in ("result_only", "explained"):
                assert not any("ease_cm" in line for line in lines), level
                assert not any("score" in alt for alt in out.get("alternatives", [])), level
            else:
                assert all("score" in alt for alt in out["alternatives"]), level
            if level != "full":
                assert not any("intended_ease_cm" in line for line in lines), level


def test_the_schema_refuses_what_a_level_may_not_carry(mature, cold, shirt):
    """A report at explained with the ease in it used to validate, and 116 cm of shirt less 16 of
    ease is the chest. Whoever implemented from the schema alone was told that such a report was
    good. Every field is tried at every level, alone, on a report the reference wrote."""
    import copy

    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((SCHEMAS / "match-report.schema.json").read_text(encoding="utf-8"))
    valid = jsonschema.Draft202012Validator(schema).is_valid
    refused_at = {
        "explanation": {"result_only"},
        "alternatives": {"result_only"},
        "based_on": {"result_only"},
        "improve_by": {"result_only"},
        "ease_cm": {"result_only", "explained"},
        "intended_ease_cm": {"result_only", "explained", "scoped"},
        "score": {"result_only", "explained"},
    }
    written = {level: recommend(mature, shirt, level).to_json() for level in EVERY_LEVEL}
    full = written["full"]
    line = next(line for line in full["explanation"] if "intended_ease_cm" in line)
    plain = {key: line[key] for key in ("zone", "assessment")}

    for level, report in written.items():
        assert valid(report), level
        assert valid(recommend(cold, shirt, level).to_json()), level
        bare = {
            key: value
            for key, value in report.items()
            if key not in ("explanation", "alternatives", "based_on", "improve_by")
        }
        assert valid(bare), level
        for field, levels in refused_at.items():
            tried = copy.deepcopy(bare)
            if field in full:
                scored = level in ("scoped", "full")
                value = copy.deepcopy(full[field])
                if field == "explanation":
                    value = [plain]
                elif field == "alternatives":
                    value = [{"size_label": "42", **({"score": 0.95} if scored else {})}]
                tried[field] = value
            elif field == "score":
                tried["alternatives"] = [{"size_label": "42", "score": 0.95}]
            else:
                # In one line among others, where it is easy to miss.
                tried["explanation"] = [plain, {**plain, field: line[field]}, plain]
            assert valid(tried) == (level not in levels), (field, level)
        relabelled = dict(full, disclosure_level=level)
        assert valid(relabelled) == (level == "full"), level

    # A score left out where it belongs, and a zone that says more than a zone.
    unscored = dict(full, alternatives=[{"size_label": "42"}])
    assert not valid(unscored)
    for zone, allowed in (("chest", True), ("x_elbow", True), ("chest 100 cm", False)):
        assert valid(dict(full, explanation=[dict(plain, zone=zone)])) == allowed, zone


def test_no_caveat_says_what_the_level_leaves_out(mature, cold, shirt):
    """A code leaves no room for "ease 16 cm", but what a caveat carries beside it is text all the
    same: a size label is whatever the garment wrote. So what a report says is read here, for a
    number of the body, an ease or a score."""
    for profile in (mature, cold):
        scoped = recommend(profile, shirt, "scoped").to_json()
        private = {
            f"{number:g}"
            for measurement in (profile.get("body") or {}).get("measurements", {}).values()
            for number in (measurement["value"],)
        }
        private |= {f"{line['ease_cm']:g}" for line in scoped["explanation"] if "ease_cm" in line}
        private |= {f"{alt['score']:g}" for alt in scoped["alternatives"]}
        labels = {size["size_label"] for size in shirt["sizes"]}
        for level in ("result_only", "explained"):
            out = recommend(profile, shirt, level).to_json()
            said = json.dumps([out["caveats"], out.get("improve_by", []), _said(out)])
            numbers = set(re.findall(r"\d+(?:\.\d+)?", said)) - labels
            assert not numbers & private, (level, numbers & private)


def test_a_judgement_without_scores_leaves_a_chest_centimetres_wide():
    """What the scores gave away at explained. On a jumper in five ordinary sizes nearly every
    chest had a report of its own, to the millimetre; without them a report is shared by the
    chests around it, for some centimetres."""
    moment = datetime(2026, 12, 27, tzinfo=timezone.utc)
    jumper = _chest_only("knitwear", [50, 53, 56, 59, 62], (8, 12))
    chests = [88 + step / 10 for step in range(241)]

    def told_apart(level):
        return len(
            {
                json.dumps(
                    recommend(_chest(chest, never=()), jumper, level, moment).to_json(),
                    sort_keys=True,
                )
                for chest in chests
            }
        )

    assert told_apart("scoped") > 200
    assert told_apart("explained") < 60


def test_result_only_says_what_kind_of_answer_it_is(mature, shirt):
    """result_only carried what the answer rests on and what would improve it, and the same counts
    and the same suggestion, reaching every shop Luca asked for a shirt, were nearly a signature.
    They describe the profile, not the answer: they stay on the report, for the person, and leave
    from explained up. The caveats stay, because they say what kind of answer it is."""
    import copy

    report = recommend(mature, shirt, disclosure_level="result_only")
    out = report.to_json()
    assert "based_on" not in out and "improve_by" not in out
    assert report.based_on and report.improve_by
    for level in ("explained", "scoped", "full"):
        out = recommend(mature, shirt, disclosure_level=level).to_json()
        assert out["based_on"] == report.based_on, level
        assert out["improve_by"] == [s.to_json() for s in report.improve_by], level

    wide_neck = copy.deepcopy(mature)
    wide_neck["body"]["measurements"]["neck_circumference"]["value"] = 46
    out = recommend(wide_neck, shirt, disclosure_level="result_only").to_json()
    assert {"code": "no_size_fits", "reasons": ["too_tight_to_alter"]} in out["caveats"]


def test_a_zone_the_garment_leaves_out_is_named_and_not_blamed_on_the_profile(mature, shirt):
    """A shirt that did not publish its shoulders was reported as "Some zones could not be
    evaluated because the profile has no matching measurement.", though the profile had them, and
    the zone went unnamed, which requirement 7 of spec/03 asks against. The garment's own gaps are
    named at every level. A measurement the profile lacks is named only where an explanation is
    sent: at result_only its name would tell the verifier what the profile lacks."""
    import copy

    without = copy.deepcopy(shirt)
    for size in without["sizes"]:
        del size["finished_measurements"]["shoulder_width"]
    for level in ("result_only", "explained"):
        caveats = recommend(mature, without, disclosure_level=level).to_json()["caveats"]
        assert {"code": "critical_zones_not_published", "zones": ["shoulders"]} in caveats, level
        assert "profile_measurements_missing" not in _codes(caveats), level

    no_neck = copy.deepcopy(mature)
    del no_neck["body"]["measurements"]["neck_circumference"]
    caveats = recommend(no_neck, shirt, disclosure_level="result_only").to_json()["caveats"]
    assert "profile_measurements_missing" in _codes(caveats)
    assert "neck" not in json.dumps(caveats)
    out = recommend(no_neck, shirt, disclosure_level="explained").to_json()
    assert [line["zone"] for line in out["explanation"] if line["assessment"] == "unknown"] == [
        "neck"
    ]


def test_a_suggestion_asks_only_for_what_the_garment_uses(mature, cold, shirt):
    """improve_by went through the whole vocabulary in alphabetical order. For a shirt it asked
    Luca for his thigh and to measure his inseam again, which no shirt uses, and asked a new
    profile for its arm, chest and hips, leaving out the neck and the shoulders, the two zones a
    shirt cannot be let out at. It asks for what this garment uses, critical zones first."""
    assert recommend(mature, shirt).improve_by == [Notice("remeasure", ("arm_length",))]
    assert recommend(cold, shirt).improve_by == [
        Notice("add_measurements", ("neck_circumference", "shoulder_width", "arm_length"))
    ]


# --------------------------------------------------------------------- the waist of trousers


def _jeans():
    """Two sizes of a jean laid flat, apart only at the waist: the hips are the same in both, so
    the waist alone decides between them."""
    return {
        "schema_version": "0.3.0",
        "cut_profile_id": "test-jeans-waist",
        "category": "jeans",
        "size_system": "EU",
        "measurement_method": "flat_laid",
        "provenance": {"published_by": "brand"},
        "sizes": [
            {
                "size_label": label,
                "finished_measurements": {
                    "waist_width": {"value": waist, "unit": "cm"},
                    "hip_width": {"value": 55, "unit": "cm"},
                },
            }
            for label, waist in (("46", 44.5), ("48", 47))
        ],
    }


def _worn_low(mature):
    """The mature profile with a natural waist of 88 cm and trousers worn at 94, keeping nothing
    private, so that every zone can be read in the explanation."""
    import copy

    profile = copy.deepcopy(mature)
    measurements = profile["body"]["measurements"]
    measurements["waist_circumference"]["value"] = 88
    measurements["trouser_waist_circumference"]["value"] = 94
    profile["disclosure_defaults"]["never_share"] = []
    return profile


def test_a_waistband_is_compared_with_where_trousers_are_worn(mature, monkeypatch):
    """The waist of a jean was judged against the natural waist, the one a shirt is cut for.
    Laid flat at 44.5 cm, a waistband is 89 cm round: five short of where this person wears
    trousers, and one more than the natural waist, so it came out as cut, and the jean that does
    not close was the one recommended."""
    profile = _worn_low(mature)
    report = recommend(profile, _jeans())
    assert report.recommended_size == "48"
    waist = next(line for line in report.explanation if line.zone == "waist")
    assert waist.ease_cm == 0.0, "47 laid flat is 94 round, against 94"

    # The counterproof: compared with the natural waist, as before, the smaller one wins.
    monkeypatch.setattr("agiofit.mapping.BODY_KEY_BY_CATEGORY", {})
    assert recommend(profile, _jeans()).recommended_size == "46"


def test_without_a_trouser_waist_a_waistband_is_not_judged(mature):
    """Falling back on the natural waist would bring back, without a word, the error the
    trouser waist corrects. Without one, the waist of a jean is left unjudged, as a zone without
    its measurement always is; it is critical, so it still counts against the answer, and the
    person is asked for it."""
    import copy

    profile = _worn_low(mature)
    without = copy.deepcopy(profile)
    del without["body"]["measurements"]["trouser_waist_circumference"]

    report = recommend(without, _jeans())
    waist = next(line for line in report.explanation if line.zone == "waist")
    assert waist.assessment == "unknown" and waist.critical and waist.ease_cm is None
    assert report.confidence < recommend(profile, _jeans()).confidence

    # Not judged on the natural waist in any way: moving it changes nothing at all.
    elsewhere = copy.deepcopy(without)
    elsewhere["body"]["measurements"]["waist_circumference"]["value"] = 120
    for level in ("result_only", "explained", "scoped", "full"):
        assert (
            recommend(elsewhere, _jeans(), disclosure_level=level).to_json()
            == recommend(without, _jeans(), disclosure_level=level).to_json()
        ), level

    out = recommend(without, _jeans(), disclosure_level="explained").to_json()
    (asked,) = [s for s in out["improve_by"] if s["code"] == "add_measurements"]
    assert "trouser_waist_circumference" in asked["measurements"]


def test_a_trouser_waist_kept_private_leaves_the_jeans_and_not_the_shirt(mature, shirt):
    """A zone goes with the measurement it is compared against. Kept private, the trouser waist
    takes the waist out of every explanation of a jean, and is never named or counted; the
    waist of a shirt, judged on the natural waist, stays where it is. The measurement still
    counts towards the answer."""
    profile = _worn_low(mature)
    profile["disclosure_defaults"]["never_share"] = ["trouser_waist_circumference"]

    for level in ("explained", "scoped", "full"):
        jeans = recommend(profile, _jeans(), disclosure_level=level).to_json()
        zones = {line["zone"]: line["assessment"] for line in jeans["explanation"]}
        assert "waist" not in zones, level
        # The thigh and the inseam, which these jeans do not publish, are lines of their own.
        assert {zone for zone, verdict in zones.items() if verdict != "unknown"} == {"hip"}, level
        assert jeans["based_on"]["body_signals"] == 1, level
        shirts = recommend(profile, shirt, disclosure_level=level).to_json()
        assert "waist" in {line["zone"] for line in shirts["explanation"]}, level

    for level in ("result_only", "explained", "scoped", "full"):
        said = json.dumps(recommend(profile, _jeans(), disclosure_level=level).to_json())
        assert "trouser_waist" not in said and "trouser waist" not in said, level

    assert recommend(profile, _jeans()).recommended_size == "48"


def test_how_sure_an_answer_about_a_jean_is_rests_on_the_trouser_waist(mature):
    """How far an answer can lean on its measurements, and how far label estimates cap it, are
    judged on the measurements compared. For a jean that is the trouser waist: one estimated from
    size labels makes the answer less sure, and a natural waist estimated from them changes
    nothing, neither the confidence nor what the caveats say."""
    import copy

    profile = _worn_low(mature)
    base = recommend(profile, _jeans(), disclosure_level="full").to_json()

    natural = copy.deepcopy(profile)
    natural["body"]["measurements"]["waist_circumference"]["source"] = "estimated_from_size_labels"
    assert recommend(natural, _jeans(), disclosure_level="full").to_json() == base

    worn = copy.deepcopy(profile)
    worn["body"]["measurements"]["trouser_waist_circumference"]["source"] = (
        "estimated_from_size_labels"
    )
    assert recommend(worn, _jeans()).confidence < base["confidence"]


def test_the_trouser_waist_is_a_name_this_implementation_knows(mature, shirt):
    """Only trousers and jeans read the trouser waist, but the name is known whatever the
    garment: no answer lists it among the names this implementation does not know, and a date on
    it that cannot be read stops the answer for a shirt, as one on the inseam, which no shirt
    reads either, already did."""
    import copy

    for garment in (shirt, _jeans()):
        out = recommend(mature, garment, disclosure_level="explained").to_json()
        assert "profile_measurements_unknown" not in _codes(out["caveats"])

    for key in ("trouser_waist_circumference", "inseam"):
        profile = copy.deepcopy(mature)
        profile["body"]["measurements"][key]["observed_at"] = "14/03/2026"
        with pytest.raises(UnreadableDate, match=key + r"\.observed_at"):
            recommend(profile, shirt)


def test_the_trouser_waist_changes_nothing_for_a_shirt(mature, shirt):
    """A shirt is judged on the natural waist, as it always was: the example profile gives the
    same report at every level with its trouser waist and without it."""
    import copy

    without = copy.deepcopy(mature)
    del without["body"]["measurements"]["trouser_waist_circumference"]
    for level in ("result_only", "explained", "scoped", "full"):
        assert (
            recommend(mature, shirt, disclosure_level=level).to_json()
            == recommend(without, shirt, disclosure_level=level).to_json()
        ), level


# --------------------------------------------------------------------- what a garment leaves out

STRETCH_ASSUMED = "stretch_missing"
TOLERANCE_ASSUMED = "tolerance_missing"


def _assumed(out):
    """Which of the two assumptions a serialised report says it made."""
    return [c for c in _codes(out["caveats"]) if c in (STRETCH_ASSUMED, TOLERANCE_ASSUMED)]


def test_a_garment_that_leaves_out_its_fabric_or_its_tolerance_is_told_and_counted(mature, shirt):
    """Without its fabric, or without its production tolerance, the example shirt used to get the
    answer and the confidence of the shirt that declares both, judged rigid and within 1 cm
    without a word. The judgement is the same, since rigid and 1 cm are what the example
    declares, but each assumption is said, at every level, and costs 0.03."""
    import copy

    base = recommend(mature, shirt)
    no_fabric = copy.deepcopy(shirt)
    del no_fabric["fabric"]
    no_tolerance = copy.deepcopy(shirt)
    del no_tolerance["production_tolerance"]
    neither = copy.deepcopy(no_fabric)
    del neither["production_tolerance"]

    cases = (
        (shirt, [], 0.0),
        (no_fabric, [STRETCH_ASSUMED], 0.03),
        (no_tolerance, [TOLERANCE_ASSUMED], 0.03),
        (neither, [STRETCH_ASSUMED, TOLERANCE_ASSUMED], 0.06),
    )
    for garment, assumed, cost in cases:
        report = recommend(mature, garment)
        assert report.confidence == pytest.approx(base.confidence - cost), assumed
        assert report.explanation == base.explanation, "the calculation is the one of before"
        for level in ("result_only", "explained", "scoped", "full"):
            out = recommend(mature, garment, disclosure_level=level).to_json()
            assert _assumed(out) == assumed, (assumed, level)

    # Without its ease bands, as the builder writes a shirt for its owner, the answer is at the
    # cap of what category defaults cost already, and the two assumptions cost on top of it.
    bandless = copy.deepcopy(shirt)
    del bandless["intended_ease"]
    bare = copy.deepcopy(bandless)
    del bare["fabric"], bare["production_tolerance"]
    expected = recommend(mature, bandless).confidence - 0.06
    assert recommend(mature, bare).confidence == pytest.approx(expected)


def test_a_fabric_declared_rigid_is_not_a_fabric_nobody_described(mature, shirt):
    """What is undeclared is whether the fabric gives across: by class, or by a percentage
    across. A shirt that says it does not stretch is a shirt about which that is known; one that
    gives its composition, or how far it stretches lengthwise, has still not said it."""
    import copy

    base = recommend(mature, shirt).confidence
    for fabric, assumed in (
        ({"stretch_class": "none"}, []),
        ({"stretch_pct": {"horizontal": 0}}, []),
        ({"composition": "100% cotton"}, [STRETCH_ASSUMED]),
        ({"stretch_pct": {"vertical": 4}}, [STRETCH_ASSUMED]),
    ):
        garment = copy.deepcopy(shirt)
        garment["fabric"] = fabric
        report = recommend(mature, garment)
        assert _assumed(report.to_json()) == assumed, fabric
        assert report.confidence == pytest.approx(base - 0.03 * len(assumed)), fabric


def test_a_tolerance_given_measurement_by_measurement_is_a_declared_one(mature, shirt):
    """A garment without a production tolerance assumes 1 cm only for the measurements it
    compares without a tolerance of their own. With one on every measurement nothing is
    assumed; a measurement that was not compared, because the profile has nothing to compare it
    with, assumes nothing either."""
    import copy

    each = copy.deepcopy(shirt)
    del each["production_tolerance"]
    for size in each["sizes"]:
        for measurement in size["finished_measurements"].values():
            measurement.setdefault("tolerance", 1.0)
    report = recommend(mature, each)
    assert _assumed(report.to_json()) == []
    assert report.confidence == recommend(mature, shirt).confidence

    one_left = copy.deepcopy(each)
    del one_left["sizes"][0]["finished_measurements"]["chest_width"]["tolerance"]
    assert _assumed(recommend(mature, one_left).to_json()) == [TOLERANCE_ASSUMED]

    # The sleeves without a tolerance, and a profile without the arm to compare them with.
    sleeves = copy.deepcopy(each)
    for size in sleeves["sizes"]:
        del size["finished_measurements"]["sleeve_length"]["tolerance"]
    armless = copy.deepcopy(mature)
    del armless["body"]["measurements"]["arm_length"]
    assert _assumed(recommend(armless, sleeves).to_json()) == []
    assert _assumed(recommend(mature, sleeves).to_json()) == [TOLERANCE_ASSUMED]


def test_what_a_garment_leaves_out_counts_only_where_it_was_assumed(mature, cold, shirt):
    """A cold start compares nothing of the garment, so it assumes nothing about it: the same
    report, word for word, for a shirt that declares neither its fabric nor its tolerance. The
    fabric changes only a girth, so an answer that compared lengths alone assumed nothing about
    it either, until a girth is compared."""
    import copy

    neither = copy.deepcopy(shirt)
    del neither["fabric"], neither["production_tolerance"]
    for level in ("result_only", "explained", "scoped", "full"):
        assert (
            recommend(cold, neither, disclosure_level=level).to_json()
            == recommend(cold, shirt, disclosure_level=level).to_json()
        ), level

    no_fabric = copy.deepcopy(shirt)
    del no_fabric["fabric"]
    lengths = copy.deepcopy(mature)
    measurements = lengths["body"]["measurements"]
    lengths["body"]["measurements"] = {
        key: measurements[key] for key in ("shoulder_width", "arm_length")
    }
    assert _assumed(recommend(lengths, no_fabric).to_json()) == []
    lengths["body"]["measurements"]["chest_circumference"] = measurements["chest_circumference"]
    assert _assumed(recommend(lengths, no_fabric).to_json()) == [STRETCH_ASSUMED]


def test_an_assumption_is_said_where_a_cap_hides_what_it_costs(mature, shirt):
    """Held to the cold start ceiling, an answer about a shirt it calls too tight at the chest
    is at 0.40 whatever the garment declares, so the 0.06 of two assumptions does not show. The
    two are said all the same, at every level."""
    import copy

    broad = copy.deepcopy(mature)
    broad["body"]["measurements"]["chest_circumference"]["value"] = 120
    neither = copy.deepcopy(shirt)
    del neither["fabric"], neither["production_tolerance"]

    assert recommend(broad, shirt).confidence == 0.40
    assert recommend(broad, neither).confidence == 0.40
    for level in ("result_only", "explained", "scoped", "full"):
        out = recommend(broad, neither, disclosure_level=level).to_json()
        assert _assumed(out) == [STRETCH_ASSUMED, TOLERANCE_ASSUMED], level


SHIRT_KEYS = (
    "neck_circumference",
    "shoulder_width",
    "chest_width",
    "waist_width",
    "sleeve_length",
)


def _as_its_owner_measures_it(shirt, *keys, sizes=("41",), category="shirts"):
    """The example shirt as the builder writes one for its owner: no ease bands, no critical
    zones, no production tolerance, and only the measurements and the sizes named."""
    import copy

    garment = copy.deepcopy(shirt)
    del garment["intended_ease"], garment["critical_zones"], garment["production_tolerance"]
    garment["category"] = category
    garment["sizes"] = [size for size in garment["sizes"] if size["size_label"] in sizes]
    for size in garment["sizes"]:
        size["finished_measurements"] = {
            key: value for key, value in size["finished_measurements"].items() if key in keys
        }
    return garment


def test_a_garment_that_measures_less_is_not_surer_for_it(mature, shirt):
    """It used to be. A zone the garment did not publish, unless critical, left every
    denominator, and each zone compared against a category default cost 0.03: the one shirt its
    owner measured at five places came out at 0.70, at the collar, the shoulders and the chest
    at 0.77, and at the collar and the shoulders alone at 0.80. A zone a garment of its kind has
    is now a line of the explanation whether it was published or not, named at every level and
    never put down to the profile. No absolute number is asserted: the direction is the point."""
    every_size = ("39", "40", "41", "42")
    for sizes in (("41",), every_size):
        five, three, two = (
            recommend(mature, _as_its_owner_measures_it(shirt, *keys, sizes=sizes)).confidence
            for keys in (SHIRT_KEYS, SHIRT_KEYS[:3], SHIRT_KEYS[:2])
        )
        assert five > three > two, sizes

    # A sweater cut raglan leaves its shoulders and its sleeve out, as spec/02 asks: the answer
    # says nothing of either, and is less sure than one about a sweater measured at four places.
    # The three give their ease: without it they are all held at the same ceiling.
    girth, line = {"min": 8, "max": 24, "unit": "cm"}, {"min": 0, "max": 3, "unit": "cm"}
    ease = {"chest": girth, "waist": girth, "shoulders": line, "sleeve_length": line}
    knit = SHIRT_KEYS[1:]
    four, raglan, chest_only = (
        recommend(
            mature,
            dict(_as_its_owner_measures_it(shirt, *keys, category="knitwear"), intended_ease=ease),
        ).confidence
        for keys in (knit, ("chest_width", "waist_width"), ("chest_width",))
    )
    assert four > raglan > chest_only

    partial = _as_its_owner_measures_it(shirt, *SHIRT_KEYS[:3])
    for level in ("result_only", "explained", "scoped", "full"):
        caveats = recommend(mature, partial, disclosure_level=level).to_json()["caveats"]
        assert {"code": "zones_not_published", "zones": ["sleeve_length", "waist"]} in caveats
        assert "critical_zones_not_published" not in _codes(caveats), level
        assert "profile_measurements_missing" not in _codes(caveats), level

    out = recommend(mature, partial, disclosure_level="explained").to_json()
    unknown = {
        line["zone"]: line for line in out["explanation"] if line["assessment"] == "unknown"
    }
    assert set(unknown) == {"waist", "sleeve_length"}
    assert not any(line["critical"] for line in unknown.values())

    # A critical zone left out keeps the code of its own, and the two are not mixed.
    no_shoulders = _as_its_owner_measures_it(shirt, "neck_circumference", "chest_width")
    caveats = recommend(mature, no_shoulders).to_json()["caveats"]
    assert {"code": "critical_zones_not_published", "zones": ["shoulders"]} in caveats
    assert {"code": "zones_not_published", "zones": ["sleeve_length", "waist"]} in caveats


def test_an_ease_band_left_out_costs_once_whatever_the_sizes(mature, shirt):
    """Judging a zone against a category default used to cost 0.03 for every size it was judged
    on, up to 0.15: on the four sizes of the example the first band left out cost 0.12, the
    second the rest, and the other three nothing. It is a share of the zones compared, so each
    band costs what the one before did, on one size as on four. The bands declared here are the
    category defaults themselves, so that leaving one out changes no judgement, only the cost."""
    import copy

    from agiofit.mapping import DEFAULT_EASE

    declared = copy.deepcopy(shirt)
    declared["intended_ease"] = {
        zone: {"min": lo, "max": hi, "unit": "cm"}
        for (category, zone), (lo, hi) in DEFAULT_EASE.items()
        if category == "shirts"
    }
    assert set(declared["intended_ease"]) == set(shirt["intended_ease"])
    zones = sorted(declared["intended_ease"])

    for sizes in (("41",), ("39", "40", "41", "42")):
        garment = copy.deepcopy(declared)
        garment["sizes"] = [size for size in garment["sizes"] if size["size_label"] in sizes]
        base = recommend(mature, garment)
        for left_out, zone in enumerate(zones, start=1):
            del garment["intended_ease"][zone]
            report = recommend(mature, garment)
            assert report.explanation == base.explanation, "the judgement is the one of before"
            assert report.confidence == pytest.approx(base.confidence - 0.03 * left_out), (
                sizes,
                left_out,
            )

    # Nor is a band cheaper to leave out on a garment that publishes less: with no band at all,
    # the shirt measured at the collar and the shoulders alone pays what the whole shirt pays.
    for keys in (SHIRT_KEYS, SHIRT_KEYS[:2]):
        bare = _as_its_owner_measures_it(shirt, *keys)
        banded = copy.deepcopy(bare)
        banded["intended_ease"] = copy.deepcopy(declared["intended_ease"])
        cost = recommend(mature, banded).confidence - recommend(mature, bare).confidence
        assert cost == pytest.approx(0.15), keys


def test_a_zone_the_category_does_not_have_is_not_expected(mature, shirt):
    """A zone left out counts only where something named it: the category, through the zones a
    garment of its kind has, its critical zones or its default bands, or the garment itself. A
    shirt is not marked down for its inseam, a top for a sleeve that may be short, and a
    category with no list of its own for anything but what was named."""
    import copy

    from agiofit.mapping import expected_zones

    def lines(garment):
        # The report as the person has it: the example profile keeps its hips to itself, and a
        # zone judged on them does not leave, published or not.
        return {line.zone: line.assessment for line in recommend(mature, garment).explanation}

    whole = lines(_as_its_owner_measures_it(shirt, *SHIRT_KEYS))
    assert set(whole) == {"neck", "shoulders", "chest", "waist", "sleeve_length"}
    assert "unknown" not in whole.values()

    tee = lines(_as_its_owner_measures_it(shirt, "chest_width", "waist_width", category="tops"))
    assert tee["hip"] == tee["shoulders"] == "unknown"
    assert "sleeve_length" not in tee and "neck" not in tee

    for category in ("jeans", "trousers"):
        legs = lines(dict(_jeans(), category=category))
        assert legs["thigh"] == legs["inseam"] == "unknown", category
        assert not {"neck", "chest", "shoulders", "sleeve_length"} & set(legs), category

    # Outerwear has no list of its own: only its critical zones are expected, and what the
    # garment names. An ease band declared for a zone is a zone named.
    coat = _as_its_owner_measures_it(shirt, "chest_width", category="outerwear")
    assert lines(coat) == {"chest": "as_cut", "shoulders": "unknown"}
    assert expected_zones("outerwear", coat) == {"chest", "shoulders"}
    assert expected_zones("outerwear", dict(coat, critical_zones=["hip"])) == {"hip"}
    # Its chest says how it is meant to fit, or the generic band would hold both at one ceiling.
    coat["intended_ease"] = {"chest": {"min": 10, "max": 30, "unit": "cm"}}
    lined = copy.deepcopy(coat)
    lined["intended_ease"]["waist"] = {"min": 10, "max": 30, "unit": "cm"}
    assert lines(lined)["waist"] == "unknown"
    caveats = recommend(mature, lined).to_json()["caveats"]
    assert {"code": "zones_not_published", "zones": ["waist"]} in caveats
    assert recommend(mature, lined).confidence < recommend(mature, coat).confidence


def test_what_a_category_is_expected_to_publish_is_what_it_can_be_judged_on():
    """The third table of category defaults, held to the other two. A zone expected of a category
    has a mapping, or leaving it out would cost a document for something nothing here reads; and
    a zone the category calls critical, or has a default band for, is one it is expected to
    have."""
    from agiofit.mapping import CRITICAL_ZONES, DEFAULT_EASE, EXPECTED_ZONES, MAPPED_ZONES

    categories = set(
        json.loads((SCHEMAS / "cut-profile.schema.json").read_text())["properties"]["category"]["enum"]
    )
    assert set(EXPECTED_ZONES) <= categories
    for category, zones in EXPECTED_ZONES.items():
        assert len(set(zones)) == len(zones), category
        assert set(zones) <= MAPPED_ZONES, category
        assert set(CRITICAL_ZONES.get(category, ())) & MAPPED_ZONES <= set(zones), category
        assert {zone for (cat, zone) in DEFAULT_EASE if cat == category} <= set(zones), category


def test_two_garments_that_name_no_brand_are_not_of_one_brand(cold, shirt):
    """Without measurements only purchases of the garment's own brand say anything about its
    sizes. With no brand on either side the two missing names were read as one brand, and a 41 of
    some other maker, "Derived from 1 past None purchase(s)", named a size. What can still speak
    is a purchase of this very garment, and that needs no brand."""
    import copy

    nameless = copy.deepcopy(shirt)
    del nameless["brand"]
    profile = copy.deepcopy(cold)
    ref = profile["history"][0]["garment_ref"]
    del ref["brand"]

    out = recommend(profile, nameless, disclosure_level="explained").to_json()
    assert out["recommended_size"] is None and out["confidence"] == 0
    assert "no_history_for_garment" in _codes(out["caveats"])
    assert "None" not in json.dumps(out)
    assert recommend(profile, shirt).recommended_size is None
    assert recommend(cold, nameless).recommended_size is None

    ref["cut_profile_id"] = shirt["cut_profile_id"]
    for garment in (nameless, shirt):
        report = recommend(profile, garment, disclosure_level="explained")
        assert report.recommended_size == "41"
        assert 0 < report.confidence <= 0.40
        assert "None" not in json.dumps(report.to_json())


def test_two_missing_style_ids_are_not_one_model(cold, shirt):
    """The same slip, one field over: a purchase with no style_id counted half as much again as
    one of a known other model, for a garment that has no style_id either."""
    import copy

    garment = copy.deepcopy(shirt)
    del garment["style_id"]
    profile = copy.deepcopy(cold)
    latest = profile["history"][0]
    latest["garment_ref"].update(style_id="ANOTHER-MODEL", size_label="42")
    older = copy.deepcopy(latest)
    older["occurred_at"] = "2025-05-05T00:00:00Z"
    older["garment_ref"]["size_label"] = "41"
    del older["garment_ref"]["style_id"]
    profile["history"].append(older)

    assert recommend(profile, garment).recommended_size == "42"


def test_a_size_already_returned_is_not_guessed_again_without_measurements(cold, shirt):
    """The exclusion held only where there were measurements to compare. With none, a 41 of this
    shirt sent back as too small and a 42 sent back as too large answered 42."""
    import copy

    profile = copy.deepcopy(cold)
    profile["history"] = [
        _returned(shirt, "41", "returned_too_small"),
        _returned(shirt, "42", "returned_too_large"),
    ]
    for entry in profile["history"]:
        entry["garment_ref"].update(brand=shirt["brand"], category=shirt["category"])
    out = recommend(profile, shirt, disclosure_level="result_only").to_json()
    assert out["recommended_size"] is None
    assert "no_size_history_returned" in _codes(out["caveats"])

    # Where a purchase points to a size that did not come back, that one is named, and the
    # answer says what was left out. The kept 41 of another model points to a returned size.
    profile["history"] = [_returned(shirt, "41", "returned_too_small"), cold["history"][0]]
    out = recommend(profile, shirt, disclosure_level="result_only").to_json()
    assert out["recommended_size"] == "42"
    assert {"code": "returned_sizes_removed", "size_labels": ["41"]} in out["caveats"]

    # Which sizes came back is history, and stays where the history does.
    profile["disclosure_defaults"]["never_share"] = ["history"]
    for level in ("result_only", "explained", "scoped", "full"):
        out = recommend(profile, shirt, disclosure_level=level).to_json()
        assert out["recommended_size"] == "42"
        assert "41" not in json.dumps(_said(out)) and "returned" not in json.dumps(_said(out)), level


def test_a_size_set_aside_for_a_private_reason_is_not_listed_as_an_alternative(mature, shirt):
    """Two ways round never_share, both open from explained up. With the history private and every
    size sent back, the sizes were still listed, scores and all, without the reason. With the
    chest private, each size of a sweater, whose only critical zone is the chest, came with "Too
    tight where it cannot be let out.": a judgement of the chest, size by size."""
    import copy

    sent_back = copy.deepcopy(mature)
    for size in shirt["sizes"]:
        sent_back["history"].append(_returned(shirt, size["size_label"]))
    plain = recommend(sent_back, shirt, disclosure_level="explained").to_json()
    assert {alt["size_label"] for alt in plain["alternatives"]} == {"39", "40", "41", "42"}
    assert {alt["reason"] for alt in plain["alternatives"]} == {"already_returned"}
    sent_back["disclosure_defaults"]["never_share"] = ["history"]
    for level in ("explained", "scoped", "full"):
        out = recommend(sent_back, shirt, disclosure_level=level).to_json()
        assert out["recommended_size"] is None and out["alternatives"] == [], level

    sweater = _as_its_owner_measures_it(
        shirt, *SHIRT_KEYS[1:], sizes=("39", "40", "41", "42"), category="knitwear"
    )
    # A sweater that gives no ease rules no size out: there would be nothing to hide.
    sweater["intended_ease"] = {"chest": {"min": 8, "max": 24, "unit": "cm"}}
    for chest, named in ((108, True), (125, False)):
        profile = copy.deepcopy(mature)
        profile["body"]["measurements"]["chest_circumference"]["value"] = chest
        profile["disclosure_defaults"]["never_share"] = []
        plain = recommend(profile, sweater, disclosure_level="explained")
        assert (plain.recommended_size is not None) == named
        assert "too_tight_to_alter" in {alt.get("reason") for alt in plain.alternatives}

        profile["disclosure_defaults"]["never_share"] = ["chest_circumference"]
        for level in ("result_only", "explained", "scoped", "full"):
            report = recommend(profile, sweater, disclosure_level=level)
            out = report.to_json()
            assert out["recommended_size"] == plain.recommended_size, "the answer is the same"
            told = json.dumps(_said(out))
            assert "too_tight_to_alter" not in told and "closest_size_only" not in told, level
            # The person still has every size and its reason.
            assert len(report.alternatives) == len(plain.alternatives)

    # A size that does not fit at a zone the person does share is still told, reason and all.
    profile = copy.deepcopy(mature)
    profile["body"]["measurements"]["neck_circumference"]["value"] = 43
    profile["disclosure_defaults"]["never_share"] = ["chest_circumference"]
    out = recommend(profile, shirt, disclosure_level="explained").to_json()
    assert {a["size_label"] for a in out["alternatives"] if a.get("reason") == "too_tight_to_alter"} == {
        "39", "40", "41",
    }


def test_a_fabric_that_stretches_never_makes_a_garment_too_large(mature, shirt):
    """Stretch widened every girth, so the shirt that fits Luca in a rigid cloth was roomy at the
    collar in one with a little stretch, too loose in one with more, and a size smaller in one
    that stretches a lot. The garment is measured without stretching it: what the fabric gives is
    room for one that is tighter than it was meant to be, and nothing for one that is not."""
    import copy

    def in_fabric(garment, fabric):
        return dict(copy.deepcopy(garment), fabric=fabric)

    fabrics = [{"stretch_class": c} for c in ("none", "low", "medium", "high")]
    fabrics.append({"stretch_pct": {"horizontal": 30}})
    rigid = recommend(mature, in_fabric(shirt, fabrics[0]), disclosure_level="scoped")
    for fabric in fabrics:
        report = recommend(mature, in_fabric(shirt, fabric), disclosure_level="scoped")
        assert report.recommended_size == rigid.recommended_size == "41", fabric
        assert report.explanation == rigid.explanation, "the ease is the one of the garment at rest"

    # On a chest too broad for every size, the more the fabric gives the better the largest does.
    broad = copy.deepcopy(mature)
    broad["body"]["measurements"]["chest_circumference"]["value"] = 113
    chests = [
        next(
            line.assessment
            for line in recommend(broad, in_fabric(shirt, fabric)).explanation
            if line.zone == "chest"
        )
        for fabric in fabrics[:4]
    ]
    assert chests[0] == "too_tight" and chests[3] == "snug"
    assert chests == sorted(chests, key=("too_tight", "snug").index), chests

    # A collar is closed by a button and does not give, whatever the cloth.
    thick = copy.deepcopy(mature)
    thick["body"]["measurements"]["neck_circumference"]["value"] = 46
    assert recommend(thick, in_fabric(shirt, fabrics[4])).recommended_size is None


def test_a_size_measured_at_less_is_not_named_over_one_measured_at_more(mature, shirt):
    """A score is a mean over the zones compared, so a size measured at one easy place scored
    better than one measured at five. With an XXL measured only at the sleeve beside the four
    sizes of the shirt, the XXL was the answer. A size that leaves out a critical zone the others
    publish is no longer a candidate, and the answer says so at every level."""
    import copy

    broad = copy.deepcopy(mature)
    for key in ("chest_circumference", "waist_circumference"):
        broad["body"]["measurements"][key]["value"] += 6
    without = recommend(broad, shirt)
    sleeve = copy.deepcopy(shirt)
    sleeve["sizes"].append(
        {
            "size_label": "XXL",
            "finished_measurements": {"sleeve_length": {"value": 65, "unit": "cm"}},
        }
    )
    for level in ("result_only", "explained", "scoped", "full"):
        report = recommend(broad, sleeve, disclosure_level=level)
        assert report.recommended_size == without.recommended_size == "41"
        # The one left out might have been the better: that is no reason to be surer.
        assert report.confidence <= without.confidence
        out = report.to_json()
        assert {"code": "sizes_incomplete", "size_labels": ["XXL"]} in out["caveats"], level
        if level != "result_only":
            (left_out,) = [a for a in out["alternatives"] if a["size_label"] == "XXL"]
            assert left_out["reason"] == "not_measured"

    # The best size with its collar left out is set aside too, and the answer is less sure than
    # one that could compare it.
    no_collar = copy.deepcopy(shirt)
    (best,) = [s for s in no_collar["sizes"] if s["size_label"] == "41"]
    del best["finished_measurements"]["neck_circumference"]
    report = recommend(mature, no_collar)
    assert report.recommended_size != "41"
    assert report.confidence < recommend(mature, shirt).confidence

    # A critical zone left out by every size, or another zone left out by one, sets none aside.
    for without_it, key in (("39 40 41 42", "shoulder_width"), ("41", "waist_width")):
        garment = dict(shirt, sizes=copy.deepcopy(shirt["sizes"]))
        for size in garment["sizes"]:
            if size["size_label"] in without_it.split():
                del size["finished_measurements"][key]
        report = recommend(mature, garment)
        assert report.recommended_size is not None, key
        assert "sizes_incomplete" not in _codes(report.caveats), key
    assert report.recommended_size == "41"

    # Two sizes that each leave out what the other has cannot be told apart this way.
    crossed = dict(shirt, sizes=copy.deepcopy(shirt["sizes"][2:]))
    del crossed["sizes"][0]["finished_measurements"]["neck_circumference"]
    del crossed["sizes"][1]["finished_measurements"]["shoulder_width"]
    report = recommend(mature, crossed)
    assert report.recommended_size and "sizes_incomplete" not in _codes(report.caveats)


def test_a_leg_that_is_too_long_is_not_a_reason_against_a_size(mature):
    """Trousers are sold long and hemmed. A leg nine centimetres too long, on jeans that fitted
    everywhere else, brought the answer down to 0.40 with "it is the closest size, not one that
    fits". The explanation still says it; a leg too short, which nobody can lengthen, still
    counts."""
    import copy

    def with_leg(cm, **fields):
        garment = dict(copy.deepcopy(_jeans()), **fields)
        for size in garment["sizes"]:
            size["finished_measurements"]["inseam"] = {"value": cm, "unit": "cm"}
        return garment

    profile = _worn_low(mature)
    right, long, short = (recommend(profile, with_leg(cm)) for cm in (82, 90, 72))
    assert long.recommended_size == right.recommended_size
    assert long.confidence == right.confidence
    assert "long" in {l.assessment for l in long.explanation if l.zone == "inseam"}
    assert not {"closest_size_only", "outside_generic_ease"} & set(_codes(long.caveats))
    assert short.confidence <= 0.40
    assert "closest_size_only" in _codes(short.caveats)

    # The same where the garment says how long it is meant to be, and the judgement is a full one.
    band = {"inseam": {"min": -1, "max": 2, "unit": "cm"}}
    right, long = (recommend(profile, with_leg(cm, intended_ease=band)) for cm in (82, 90))
    assert "too_long" in {l.assessment for l in long.explanation if l.zone == "inseam"}
    assert long.confidence == right.confidence > 0.40

    # Someone who has ruled out anything loose has not ruled out a hem.
    fitted = copy.deepcopy(profile)
    fitted["preferences"] = [
        {"category": "jeans", "zone": "overall", "preference": "regular", "strength": 1.0,
         "source": "declared"}
    ]
    assert recommend(fitted, with_leg(90, intended_ease=band)).recommended_size is not None


def test_a_measurement_with_no_confidence_counts_for_its_source(mature, shirt):
    """A measurement that said nothing about its confidence counted for half, without a word: the
    same tape measurements were worth less for leaving the field out than for declaring 0.6. Left
    out, the source alone says how far a measurement is trusted, which is what its weight is."""
    import copy

    def declaring(confidence):
        profile = copy.deepcopy(mature)
        for measurement in profile["body"]["measurements"].values():
            measurement.pop("confidence", None)
            if confidence is not None:
                measurement["confidence"] = confidence
        return recommend(profile, shirt).confidence

    assert declaring(None) == declaring(1.0) > declaring(0.6) > declaring(0.5)

    # The source still tells: remembered measurements that say nothing more stay behind.
    remembered = copy.deepcopy(mature)
    for measurement in remembered["body"]["measurements"].values():
        measurement["source"] = "self_reported"
        measurement.pop("confidence", None)
        measurement.pop("tolerance", None)
    assert recommend(remembered, shirt).confidence < declaring(None)


def test_a_garment_of_the_wrong_shape_teaches_where_it_was_wrong(mature, shirt):
    """An outcome that carries zone_feedback moves the zones it names (spec/03). One returned as
    too small did; the same shirt, with the same words about its shoulders, returned for its
    shape or for another reason, moved nothing. Without those words neither gives a way to push,
    and a garment that was kept still moves nothing."""
    import copy

    def shoulders(outcome, feedback=({"zone": "shoulders", "verdict": "too_tight"},)):
        profile = copy.deepcopy(mature)
        entry = copy.deepcopy(profile["history"][0])
        entry.pop("kept_despite", None)
        entry.update(outcome=outcome, zone_feedback=list(feedback))
        profile["history"] = [entry]
        bands = _bands(profile, shirt)
        return bands["shoulders"], bands["chest"]

    declared = shoulders("kept")
    taught = shoulders("returned_too_small")
    assert taught[0][0] > declared[0][0] and taught[1] == declared[1]
    assert shoulders("returned_wrong_shape") == taught
    assert shoulders("returned_other") == taught
    assert shoulders("returned_wrong_shape", ()) == shoulders("returned_other", ()) == declared


def _close_at(category, zone, ease, **fields):
    """One size of a garment that leaves this much ease at one zone of the mature profile, in a
    rigid fabric, with no ease band declared."""
    key, body = {
        "chest": ("chest_width", 100),
        "waist": ("waist_width", 88),
        "hip": ("hip_width", 98),
    }[zone]
    garment = {
        "schema_version": "0.3.0",
        "cut_profile_id": "test-close-fit",
        "category": category,
        "measurement_method": "flat_laid",
        "provenance": {"published_by": "third_party"},
        "fabric": {"stretch_class": "none"},
        "production_tolerance": {"value": 1.0, "unit": "cm"},
        "sizes": [
            {
                "size_label": "one",
                "finished_measurements": {key: {"value": (body + ease) / 2, "unit": "cm"}},
            }
        ],
    }
    garment.update(fields)
    return garment


def test_the_example_jacket_is_compared_where_a_jacket_is_measured(mature):
    """Chest and shoulders decide it, and waist and sleeve are expected with them: a jacket that
    leaves one of the two out says so. The length of its back is for the reader, not for the size."""
    jacket = load_cut_profile(EXAMPLES / "cut-jacket.json")
    report = recommend(mature, jacket, disclosure_level="explained")
    assert report.recommended_size == "50"
    assert report.confidence > 0.40
    lines = {line.zone: line for line in report.explanation}
    assert set(lines) == {"chest", "waist", "shoulders", "sleeve_length"}
    assert {zone for zone, line in lines.items() if line.critical} == {"chest", "shoulders"}
    assert {line.assessment for line in lines.values()} == {"as_cut"}
    named = {"code": "garment_measurements_not_used", "measurements": ["back_length"]}
    assert named in report.to_json()["caveats"]

    del jacket["intended_ease"]
    for size in jacket["sizes"]:
        del size["finished_measurements"]["waist_width"]
    caveats = recommend(mature, jacket).to_json()["caveats"]
    assert {"code": "zones_not_published", "zones": ["waist"]} in caveats


def test_a_close_jacket_or_sweater_is_not_refused_to_the_person_it_is_cut_for(mature):
    """The default bands started at 10 cm of ease at the chest for a jacket and at 8 for a sweater.
    Half of the jackets whose makers publish it have from 4 to 10, and many sweaters under 5: named
    a size or two too large, and refused when only one size was there to judge, as any second-hand
    garment is."""
    jacket = load_cut_profile(EXAMPLES / "cut-jacket.json")
    del jacket["intended_ease"]
    assert recommend(mature, jacket).recommended_size == "50"

    for ease in (2, 4, 8, 14):
        report = recommend(mature, _close_at("tailoring", "chest", ease))
        assert report.recommended_size == "one", ease

    # Sweaters are cut with anything from 1 to 22 cm, so theirs is a guess: it refuses none, and
    # none is sure.
    for ease in (1, 4, 10, 22):
        report = recommend(mature, _close_at("knitwear", "chest", ease))
        assert report.recommended_size == "one" and report.confidence <= 0.40, ease
    assert "outside_generic_ease" in _codes(
        recommend(mature, _close_at("knitwear", "chest", 1), disclosure_level="explained").caveats
    )

    # Neither is lent to a garment smaller than the body.
    for category in ("tailoring", "knitwear"):
        assert recommend(mature, _close_at(category, "chest", -4)).recommended_size is None


def test_the_example_tshirt_is_taken_for_one_unless_its_fabric_does_not_stretch(mature):
    """Half of the T-shirts whose makers publish the garment and the chest it is cut for have from
    1 to 10 cm of ease there. The generic band of a girth starts at 6, and the example with no ease
    of its own came out a size too large. A top that does not stretch is a blouse, cut wider."""
    import copy

    tee = load_cut_profile(EXAMPLES / "cut-tshirt.json")
    told = recommend(mature, tee, disclosure_level="explained")
    assert told.recommended_size == "M" and told.confidence > 0.40
    assert {(x.zone, x.critical, x.assessment) for x in told.explanation} == {
        ("chest", True, "as_cut"), ("waist", False, "as_cut"),
        ("hip", False, "as_cut"), ("shoulders", False, "as_cut"),
    }

    # Its own ease left out, the band is a guess: a better placed one, and no surer.
    del tee["intended_ease"]
    assert recommend(mature, tee).recommended_size == "M"
    assert recommend(mature, tee).confidence <= 0.40
    # Nothing said about the fabric, it is still a T-shirt before it is a blouse.
    unsaid = copy.deepcopy(tee)
    del unsaid["fabric"]
    assert recommend(mature, unsaid).recommended_size == "M"
    blouse = dict(copy.deepcopy(tee), fabric={"stretch_class": "none"})
    assert recommend(mature, blouse).recommended_size == "L"


def test_the_example_sweatshirt_is_judged_as_a_sweater_and_not_as_a_tshirt(mature):
    """Half of the sweatshirts whose makers publish the garment and the chest it is cut for have from
    9 to 21 cm of ease there, and T-shirts from 1 to 10. Filed with T-shirts, the one that does not
    say its own comes out a size too small."""
    hoodie = load_cut_profile(EXAMPLES / "cut-sweatshirt.json")
    assert hoodie["category"] == "knitwear"
    told = recommend(mature, hoodie, disclosure_level="explained")
    assert told.recommended_size == "M" and told.confidence > 0.40
    assert {line.zone: line.assessment for line in told.explanation} == {
        "chest": "as_cut", "waist": "as_cut", "shoulders": "as_cut", "sleeve_length": "as_cut",
    }

    del hoodie["intended_ease"]
    unsaid = recommend(mature, hoodie)
    assert unsaid.recommended_size == "M" and unsaid.confidence <= 0.40
    hoodie["category"] = "tops"
    assert recommend(mature, hoodie).recommended_size == "S"


def test_jeans_are_not_called_too_large_for_the_person_they_are_cut_for(mature):
    """The waist of jeans was given from 0 to 3 cm of ease and their hips no band of their own.
    One pair in four, among those whose makers publish both, was named only as the closest there
    is for the very person it is cut for, and the hips held every answer down."""
    jeans = load_cut_profile(EXAMPLES / "cut-jeans.json")
    told = recommend(mature, jeans, disclosure_level="explained")
    assert told.recommended_size == "36/32" and told.confidence > 0.40
    lines = {line.zone: line.assessment for line in told.explanation}
    assert lines == {"waist": "as_cut", "hip": "as_cut", "thigh": "unknown", "inseam": "as_cut"}
    del jeans["intended_ease"]
    assert recommend(mature, jeans).recommended_size == "36/32"

    person = _measured(trouser_waist_circumference=80, hip_circumference=100)
    for waist, hip in ((0, 5), (1, 3), (5, 2), (7, 4), (8, 8)):
        pair = _close_at("jeans", "waist", 0)
        pair["sizes"][0]["finished_measurements"] = {
            "waist_width": {"value": (80 + waist) / 2, "unit": "cm"},
            "hip_width": {"value": (100 + hip) / 2, "unit": "cm"},
        }
        report = recommend(person, pair, now=TODAY)
        assert report.recommended_size == "one" and report.confidence > 0.40, (waist, hip)
        assert "closest_size_only" not in _codes(report.caveats), (waist, hip)

    # Rigid and narrower than the hips they have to pass, a pair does not close.
    pair["sizes"][0]["finished_measurements"]["hip_width"]["value"] = 48
    assert recommend(person, pair, now=TODAY).recommended_size is None


def test_a_shirt_sold_by_letters_has_a_collar_for_a_whole_size(shirt):
    """A collar sold by its own number follows one neck. The one of a shirt sold S to XL closes the
    widest neck of the size and is looser on the others: five such shirts had from 3.5 to 5 cm for
    the neck in the middle of theirs, and 17 of their 40 sizes were called too loose for it."""
    del shirt["intended_ease"]
    size = next(s for s in shirt["sizes"] if s["size_label"] == "41")
    shirt["sizes"] = [size]
    person = _measured(neck_circumference=37, chest_circumference=101, shoulder_width=46)

    numbered = recommend(person, shirt, "explained", now=TODAY)
    assert "closest_size_only" in _codes(numbered.caveats) and numbered.confidence <= 0.40
    size["size_label"], shirt["size_system"] = "M", "alpha"
    lettered = recommend(person, shirt, "explained", now=TODAY)
    assert "closest_size_only" not in _codes(lettered.caveats) and lettered.confidence > 0.40
    # Too tight is too tight whatever the label.
    person["body"]["measurements"]["neck_circumference"]["value"] = 44
    assert recommend(person, shirt, now=TODAY).recommended_size is None


def test_a_shirt_with_eight_centimetres_at_the_chest_is_as_it_was_cut(shirt):
    """The band of a shirt started at 10 cm of ease, and whoever stood at the upper end of a size
    was named the next one: of a shirt meant to leave 10 to the middle of the size, they have 8."""
    del shirt["intended_ease"]
    person = _measured(chest_circumference=104, neck_circumference=39.5, shoulder_width=45.5)
    report = recommend(person, shirt, "explained", now=TODAY)
    assert report.recommended_size == "40"
    assert {x.assessment for x in report.explanation if x.zone == "chest"} == {"as_cut"}


def test_a_waistband_is_judged_on_the_ease_real_ones_are_cut_with():
    """Most trousers and skirts whose makers publish the waistband have 5 cm or more over the waist
    they are cut for, and their sizes are 5 cm apart. With a band of 1 to 4 the size below, with
    nothing to spare at the waist, was as close as the right one, and being smaller it was named."""
    for category, key in (("trousers", "trouser_waist"), ("skirts", "waist")):
        person = _measured(**{key + "_circumference": 84, "hip_circumference": 100})
        garment = dict(
            _trousers(),
            category=category,
            measurement_method="flat_laid",
            fabric={"stretch_class": "none"},
            sizes=[
                {
                    "size_label": label,
                    "finished_measurements": {
                        "waist_width": {"value": waist / 2, "unit": "cm"},
                        "hip_width": {"value": hip / 2, "unit": "cm"},
                    },
                }
                for label, waist, hip in (("S", 84, 105), ("M", 89, 110), ("L", 94, 115))
            ],
        )
        report = recommend(person, garment, "explained", now=TODAY)
        assert report.recommended_size == "M", category
        assert {x.assessment for x in report.explanation if x.critical} == {"as_cut"}, category

        # Cut closer, with 2 cm to spare, it is still as cut, and not a size too small.
        for size in garment["sizes"]:
            size["finished_measurements"]["waist_width"]["value"] -= 1.5
        assert recommend(person, garment, now=TODAY).recommended_size == "M", category


def test_the_example_skirt_is_decided_at_the_waist_and_at_the_hips():
    """A skirt is held up by the natural waist and has to pass the hips. Judged on the waist alone,
    a person with fuller hips was named a skirt four centimetres narrower than they are, with
    nothing said about it."""
    skirt = load_cut_profile(EXAMPLES / "cut-skirt.json")
    even = _measured(waist_circumference=74, hip_circumference=100)
    # Where they wear their trousers is not where a skirt sits.
    even["body"]["measurements"]["trouser_waist_circumference"] = dict(
        even["body"]["measurements"]["waist_circumference"], value=82
    )
    report = recommend(even, skirt, "explained", now=TODAY)
    assert report.recommended_size == "42" and report.confidence > 0.40
    assert {(x.zone, x.critical, x.assessment) for x in report.explanation} == {
        ("waist", True, "as_cut"), ("hip", True, "as_cut")
    }
    named = {"code": "garment_measurements_not_used", "measurements": ["hem_width"]}
    assert named in report.to_json()["caveats"]

    # The ease of the category names the same size when the garment gives none.
    del skirt["intended_ease"]
    report = recommend(even, skirt, "explained", now=TODAY)
    assert report.recommended_size == "42" and report.confidence > 0.40

    fuller = _measured(waist_circumference=74, hip_circumference=108)
    report = recommend(fuller, skirt, "explained", now=TODAY)
    assert report.recommended_size == "46"
    assert "closest_size_only" in _codes(report.caveats) and report.confidence <= 0.40

    # Left out, as on a full skirt, the hips are missed and the waist still decides.
    for size in skirt["sizes"]:
        del size["finished_measurements"]["hip_width"]
    report = recommend(even, skirt, "explained", now=TODAY)
    assert report.recommended_size == "42"
    assert "critical_zones_not_published" in _codes(report.caveats)


def test_a_skirt_made_to_sit_low_is_judged_right_when_it_says_so():
    """Nothing in a Cut Profile says where a waistband sits, and a skirt is compared with the
    natural waist. One that sits lower is wider there by design, and the ease it gives says it."""
    skirt = load_cut_profile(EXAMPLES / "cut-skirt.json")
    for size in skirt["sizes"]:
        size["finished_measurements"]["waist_width"]["value"] += 4
    even = _measured(waist_circumference=74, hip_circumference=100)
    skirt["intended_ease"]["waist"] = {"min": 8, "max": 12, "unit": "cm"}
    told = recommend(even, skirt, "explained", now=TODAY)
    assert told.recommended_size == "42" and told.confidence > 0.40

    del skirt["intended_ease"]
    unsaid = recommend(even, skirt, "explained", now=TODAY)
    assert unsaid.confidence <= 0.40
    assert "closest_size_only" in _codes(unsaid.caveats)


def test_the_example_coat_is_sure_only_of_the_ease_it_gives(mature):
    """Coats are cut with anything from 10 to 34 cm of ease at the chest. The one that says how much
    gets an answer like any other garment. The one that does not is judged on a guess, better placed
    than the generic one and no surer: it names a size and rules none out."""
    coat = load_cut_profile(EXAMPLES / "cut-coat.json")
    told = recommend(mature, coat, disclosure_level="explained")
    assert told.recommended_size == "50" and told.confidence > 0.40
    lines = {line.zone: line for line in told.explanation}
    assert set(lines) == {"chest", "shoulders", "sleeve_length"}
    assert {line.assessment for line in lines.values()} == {"as_cut"}
    named = {"code": "garment_measurements_not_used",
             "measurements": ["back_length", "front_length"]}
    assert named in told.to_json()["caveats"]

    del coat["intended_ease"]
    unsaid = recommend(mature, coat, disclosure_level="explained")
    assert unsaid.recommended_size == "50" and unsaid.confidence <= 0.40

    # A parka with 34 cm is a doubt, and not a reason to refuse it.
    parka = recommend(mature, _close_at("outerwear", "chest", 34), disclosure_level="explained")
    assert parka.recommended_size == "one" and parka.confidence <= 0.40
    assert "outside_generic_ease" in _codes(parka.caveats)


def test_a_generic_ease_band_makes_no_answer_sure(mature):
    """A coat cut with 19 cm of ease at the chest, an ordinary one, came out two sizes too small
    at 0.55, because the small one fell inside a band chosen for no garment in particular. The
    more of an answer rests on that band, critical zones counting triple, the lower its ceiling:
    0.40 with nothing else behind it. An ease the garment gives, or its category has, lifts it."""
    import copy

    profile = copy.deepcopy(mature)
    profile["preferences"], profile["history"] = [], []
    measurements = profile["body"]["measurements"]
    for measurement in measurements.values():
        measurement.update(source="tape_measured", confidence=0.9)

    def garment(category, **centimetres):
        whole = _close_at(category, "chest", 0)
        whole["sizes"][0]["finished_measurements"] = {
            key: {"value": value, "unit": "cm"} for key, value in centimetres.items()
        }
        return whole

    coat = garment("outerwear", chest_width=57, shoulder_width=47)
    assert recommend(profile, coat).confidence == 0.40
    band = {"chest": {"min": 8, "max": 20, "unit": "cm"}}
    half = recommend(profile, dict(coat, intended_ease=band)).confidence
    band = dict(band, shoulders={"min": 0, "max": 2, "unit": "cm"})
    whole = recommend(profile, dict(coat, intended_ease=band)).confidence
    assert 0.40 < half < whole

    # The same two measurements on a blazer, whose category has a band for both.
    assert recommend(profile, dict(coat, category="tailoring")).confidence > 0.40

    # The generic band on a zone that is not critical holds an answer less than on one that is.
    pair = garment("outerwear", chest_width=57, shoulder_width=47)
    pair["intended_ease"] = {"chest": {"min": 8, "max": 20, "unit": "cm"}}
    assert recommend(profile, dict(pair, critical_zones=["chest"])).confidence > half


def test_what_is_short_by_design_is_not_compared_with_a_whole_limb(mature, shirt):
    """Shorts with an inseam of 22 cm came out too short by 59, and a short-sleeved shirt too
    short by 39: both were named only as the closest there was, for a person they fitted. Such a
    length is left out and said to be, unless the garment says how long it is meant to be. A
    trouser leg that is only too short still counts."""
    import copy

    def with_length(garment, key, *centimetres):
        short = copy.deepcopy(garment)
        for size, cm in zip(short["sizes"], centimetres * len(short["sizes"])):
            size["finished_measurements"][key] = {"value": cm, "unit": "cm"}
        return short

    worn = _worn_low(mature)
    for profile, garment, key, zone, asked in (
        (worn, _jeans(), "inseam", "inseam", "inseam"),
        (mature, shirt, "sleeve_length", "sleeve_length", "arm_length"),
    ):
        # The shirt gives an ease for its sleeve, and is then taken at its word.
        garment = copy.deepcopy(garment)
        garment.get("intended_ease", {}).pop(zone, None)

        report = recommend(profile, with_length(garment, key, 22), disclosure_level="explained")
        assert zone not in {line.zone for line in report.explanation}, zone
        assert report.recommended_size is not None
        assert "closest_size_only" not in _codes(report.caveats)
        for caveat in report.to_json()["caveats"]:
            assert zone not in caveat.get("zones", ()), caveat["code"]
        named = {"code": "garment_measurements_not_used", "measurements": [key]}
        assert named in report.to_json()["caveats"]

        # Nor is the person asked for the arm or the leg that would not be read.
        bare = copy.deepcopy(profile)
        bare["body"]["measurements"].pop(asked, None)
        for suggestion in recommend(bare, with_length(garment, key, 22)).improve_by:
            assert asked not in suggestion.detail

        # The longest size decides for all of them, and a full length is compared as it was.
        assert zone in {
            line.zone for line in recommend(profile, with_length(garment, key, 49, 52)).explanation
        }
        band = {zone: {"min": -60, "max": -30, "unit": "cm"}}
        told = recommend(profile, with_length(dict(garment, intended_ease=band), key, 22))
        assert zone in {line.zone for line in told.explanation}
        named_critical = dict(garment, critical_zones=[zone])
        told = recommend(profile, with_length(named_critical, key, 22))
        assert zone in {line.zone for line in told.explanation}

    cropped = recommend(worn, with_length(_jeans(), "inseam", 60))
    assert "closest_size_only" in _codes(cropped.caveats)


def test_a_generic_ease_band_rules_no_size_out(mature):
    """Where neither the garment nor the category has an ease of its own, a girth is judged on a
    generic 6 to 20 cm. A top with 2 cm at the chest and a pair of shorts with 2 at the hips,
    both ordinary, got no size at all, "too tight where it cannot be let out". What rests on that
    band alone is now a doubt: the size is named, no surer than a cold start, and the answer says
    why. A garment smaller than the body needs no band to be judged."""
    import copy

    profile = copy.deepcopy(mature)
    profile["preferences"], profile["history"] = [], []
    profile["disclosure_defaults"]["never_share"] = []
    for key, value in (("chest", 100), ("waist", 88), ("hip", 98)):
        profile["body"]["measurements"][key + "_circumference"] = {
            "value": value, "unit": "cm", "source": "tape_measured", "tolerance": 1.0,
            "confidence": 0.9, "observed_at": "2026-09-01T00:00:00Z",
        }

    def close(category, zone, ease, **fields):
        return _close_at(category, zone, ease, critical_zones=[zone], **fields)

    for category, zone in (("tops", "chest"), ("activewear", "hip")):
        report = recommend(profile, close(category, zone, 2), disclosure_level="explained")
        assert report.recommended_size == "one", category
        assert report.confidence <= 0.40, category
        assert "outside_generic_ease" in _codes(report.caveats), category
        assert "closest_size_only" not in _codes(report.caveats), category
        (line,) = [l for l in report.explanation if l.zone == zone]
        assert line.assessment == "snug", category

        # Inside the band nothing is in doubt, and nothing is surer: the band is a guess there too.
        inside = recommend(profile, close(category, zone, 10))
        assert inside.confidence <= 0.40, category
        assert "outside_generic_ease" not in _codes(inside.caveats)
        assert "intended_ease_missing" in _codes(inside.caveats)

        # Declared, the same two centimetres are the ease the garment was meant to have.
        band = {zone: {"min": 0, "max": 3, "unit": "cm"}}
        told = recommend(profile, close(category, zone, 2, intended_ease=band))
        assert told.recommended_size == "one" and told.confidence > inside.confidence

        # Ten centimetres short of the body, a rigid garment does not close.
        small = recommend(profile, close(category, zone, -10))
        assert small.recommended_size is None, category
        assert "no_size_fits" in _codes(small.caveats)
        # Nobody said this one is rigid: it is named only as the closest there is.
        unsaid = close(category, zone, -10)
        del unsaid["fabric"]
        closest = recommend(profile, unsaid)
        assert closest.recommended_size == "one" and closest.confidence <= 0.40
        assert "closest_size_only" in _codes(closest.caveats)

    # Too wide for the band is a doubt as well, and the band still tells two sizes apart.
    wide = recommend(profile, _close_at("tops", "chest", 40), disclosure_level="explained")
    assert wide.confidence <= 0.40 and "outside_generic_ease" in _codes(wide.caveats)
    assert "too_loose" not in {line.assessment for line in wide.explanation}
    pair = _close_at("tops", "chest", 0)
    pair["sizes"].append(dict(_close_at("tops", "chest", 8)["sizes"][0], size_label="two"))
    assert recommend(profile, pair).recommended_size == "two"

    # The person's own constraint is not a generic one: with it, the same two centimetres are out.
    held = _constraint(profile, "chest", "relaxed", category="tops")
    assert recommend(held, _close_at("tops", "chest", 2)).recommended_size is None


def test_an_answer_too_unsure_to_name_a_size_lists_the_closest_first(mature, shirt):
    """Below 0.25 no size is named and the alternatives are the answer, but the best size was
    left out of them: it was the one that would have been named."""
    import copy

    vague = copy.deepcopy(mature)
    vague["history"] = []
    measurements = vague["body"]["measurements"]
    vague["body"]["measurements"] = {
        "arm_length": dict(
            measurements["arm_length"], source="estimated_from_size_labels", confidence=0.1
        )
    }
    two_sizes = dict(shirt, sizes=shirt["sizes"][1:3])
    out = recommend(vague, two_sizes, disclosure_level="explained").to_json()
    assert out["recommended_size"] is None and out["confidence"] < 0.25
    assert "no_size_low_signal" in _codes(out["caveats"])
    assert {alt["size_label"] for alt in out["alternatives"]} == {"40", "41"}
    scoped = recommend(vague, two_sizes, disclosure_level="scoped").to_json()["alternatives"]
    assert [alt["size_label"] for alt in scoped] == [a["size_label"] for a in out["alternatives"]]
    scores = [alt["score"] for alt in scoped]
    assert scores == sorted(scores, reverse=True)


# -------------------------------------------------------------------------------- codes
# What a report says about itself is a code and, for some, names. The list is in three places, the
# schema, the specification and the package, and these tests keep it one list.


def _spec_codes():
    """Every code spec/03 gives a meaning to: the first cell of the rows of its tables of codes."""
    text = (ROOT / "spec" / "03-matching.md").read_text(encoding="utf-8")
    text = text[text.index("## Caveats and reasons"):]
    return re.findall(r"(?m)^\| `([a-z_]+)` \|", text)


def test_the_codes_are_the_same_in_the_schema_the_specification_and_the_package():
    schema = json.loads((SCHEMAS / "match-report.schema.json").read_text(encoding="utf-8"))
    defs, props = schema["$defs"], schema["properties"]
    alternative = props["alternatives"]["items"]["properties"]["reason"]["anyOf"][0]["enum"]
    line = props["explanation"]["items"]["properties"]["reason"]["anyOf"][0]["enum"]

    assert list(CAVEATS) == defs["caveat"]["properties"]["code"]["anyOf"][0]["enum"]
    assert list(SUGGESTIONS) == defs["suggestion"]["properties"]["code"]["anyOf"][0]["enum"]
    assert ZONES == set(defs["zone"]["enum"])
    told = _spec_codes()
    assert sorted(told) == sorted([*CAVEATS, *SUGGESTIONS, *alternative, *line])

    # The detail a code carries is the one the schema asks for.
    for codes, name in ((CAVEATS, "caveat"), (SUGGESTIONS, "suggestion")):
        asked = {
            code: rule["then"]["required"]
            for rule in defs[name]["allOf"]
            for code in rule["if"]["properties"]["code"]["enum"]
        }
        assert asked == {code: [detail] for code, detail in codes.items() if detail}


def test_a_report_says_codes_and_not_sentences(mature, shirt):
    """A sentence was valid whatever it said. A code outside the list is refused unless it is under
    x_, a detail goes only with the codes that have it, a line without a judgement says which side
    is missing, and one with a judgement has nothing to excuse."""
    import copy

    valid = _schema_validator("match-report")

    def changed(level, change):
        out = recommend(mature, shirt, level, now=TODAY).to_json()
        change(out)
        return valid(out)

    def saying(*caveats, level="explained"):
        return changed(level, lambda out: out.update(caveats=list(caveats)))

    assert saying({"code": "low_confidence"}, {"code": "x_shop_note", "zones": ["neck"]})
    assert saying({"code": "zones_not_published", "zones": ["waist", "x_yoke"]})
    assert not saying("The collar has 2 cm of ease.")
    assert not saying({"code": "collar_is_tight"})
    assert not saying({"code": "low_confidence", "text": "The collar has 2 cm of ease."})
    assert not saying({"code": "low_confidence", "zones": ["neck"]}), "it would say where"
    assert not saying({"code": "zones_not_published"})
    assert not saying({"code": "zones_not_published", "zones": ["collar"]})
    assert not saying({"code": "no_size_fits", "reasons": ["already_returned"]})

    # What tells the verifier that something is kept from it waits for an explanation.
    for code in ("zones_kept_private", "reasons_kept_private"):
        assert saying({"code": code}) and not saying({"code": code}, level="result_only")
    unknown = {"code": "profile_measurements_unknown", "measurements": ["chest"]}
    assert saying(unknown) and not saying(unknown, level="result_only")

    def line(**fields):
        return changed("explained", lambda out: out["explanation"][0].update(fields))

    assert line(assessment="unknown", reason="body_not_measured")
    assert line(assessment="unknown", reason="x_not_asked")
    assert not line(assessment="unknown")
    assert not line(assessment="as_cut", reason="body_not_measured")
    assert not line(assessment="unknown", reason="no matching body measurement")

    asked = {"code": "add_measurements", "measurements": ["neck_circumference"]}
    assert changed("explained", lambda out: out.update(improve_by=[asked]))
    assert not changed("explained", lambda out: out.update(improve_by=["Measure your neck."]))


def test_every_code_is_said_by_some_answer_the_schema_accepts(mature, cold, shirt):
    """A code nobody can meet is one nobody checks. Each of these answers is there for the codes
    beside it, together they say all of them, and each is valid at every level."""
    import copy

    valid = _schema_validator("match-report")

    def with_body(profile=mature, **values):
        changed = copy.deepcopy(profile)
        for key, value in values.items():
            changed["body"]["measurements"][key]["value"] = value
        return changed

    def with_garment(change, garment=shirt):
        changed = copy.deepcopy(garment)
        change(changed)
        return changed

    def without(*keys):
        return with_garment(lambda g: [g.pop(key) for key in keys])

    def every_size(change):
        return with_garment(lambda g: [change(size) for size in g["sizes"]])

    def sent_back(profile, *labels):
        changed = copy.deepcopy(profile)
        changed["history"] += [_returned(shirt, label) for label in labels]
        return changed

    in_us_sizes = copy.deepcopy(cold)
    in_us_sizes["history"][0]["garment_ref"]["size_system"] = "US"
    both_sides = copy.deepcopy(cold)
    both_sides["history"] = [
        _returned(shirt, "41", "returned_too_small"), _returned(shirt, "42", "returned_too_large"),
    ]
    nothing_known = dict(copy.deepcopy(cold), history=[])
    vague = dict(copy.deepcopy(mature), history=[])
    arm = dict(mature["body"]["measurements"]["arm_length"], confidence=0.1)
    vague["body"]["measurements"] = {"arm_length": dict(arm, source="estimated_from_size_labels")}
    estimated = copy.deepcopy(mature)
    for key in ("shoulder_width", "neck_circumference"):
        estimated["body"]["measurements"][key]["source"] = "estimated_from_size_labels"
    misnamed = copy.deepcopy(mature)
    measurements = misnamed["body"]["measurements"]
    measurements["chest"] = measurements.pop("chest_circumference")
    newer = dict(copy.deepcopy(mature), schema_version="0.3.9")
    private = dict(copy.deepcopy(mature), disclosure_defaults={"never_share": ["history"]})
    private["disclosure_defaults"]["never_share"].append("chest_circumference")
    twin = with_garment(lambda g: g["sizes"].append(
        dict(g["sizes"][2], finished_measurements={"chest_width": {"value": 70, "unit": "cm"}})
    ))
    declared = with_garment(lambda g: (
        g["critical_zones"].append("bust"),
        g["intended_ease"].update(calf={"min": 1, "max": 3, "unit": "cm"}),
        g["intended_ease"].update(waist={"min": 9, "max": 3, "unit": "cm"}),
        g["sizes"][0]["finished_measurements"].update(x_yoke={"value": 40, "unit": "cm"}),
    ))
    tee = _close_at("tops", "chest", 2)
    swimwear = with_garment(lambda g: (g.pop("critical_zones"), g.update(category="swimwear")))

    answers = [
        (vague, shirt, "no_size_low_signal low_confidence"),
        (vague, shirt, "profile_measurements_missing body_not_measured record_outcomes"),
        (estimated, shirt, "measurements_estimated remeasure"),
        (sent_back(mature, "39", "40", "41", "42"), shirt, "no_size_all_returned"),
        (sent_back(mature, "41"), shirt, "returned_sizes_removed already_returned"),
        (both_sides, shirt, "no_size_history_returned"),
        (with_body(neck_circumference=46), shirt, "no_size_fits too_tight_to_alter"),
        (_constraint(mature, "chest", "relaxed"), shirt, "outside_person_limit"),
        (nothing_known, shirt, "no_history_for_brand profile_without_usable_measurements"),
        (nothing_known, shirt, "add_measurements"),
        (nothing_known, without("brand"), "no_history_for_garment"),
        (in_us_sizes, shirt, "history_other_size_system"),
        (cold, shirt, "history_only from_history"),
        (with_body(chest_circumference=120), shirt, "closest_size_only"),
        (mature, tee, "outside_generic_ease"),
        (_measured(**SLIGHT), shirt, "critical_zone_off"),
        (mature, every_size(lambda s: s.update(availability="out_of_stock")), "size_out_of_stock"),
        (mature, every_size(lambda s: s.update(finished_measurements={})),
         "garment_without_measurements"),
        (mature, every_size(lambda s: [s["finished_measurements"].pop(k) for k in
                                       ("shoulder_width", "waist_width")]),
         "critical_zones_not_published zones_not_published garment_not_measured"),
        (mature, twin, "sizes_incomplete not_measured duplicate_size_labels"),
        (mature, without("intended_ease", "fabric", "production_tolerance"),
         "intended_ease_missing stretch_missing tolerance_missing"),
        (mature, declared, "intended_ease_reversed intended_ease_not_used"),
        (mature, declared, "garment_measurements_not_used critical_zones_not_supported"),
        (misnamed, shirt, "profile_measurements_unknown"),
        (private, shirt, "zones_kept_private reasons_kept_private"),
        (mature, swimwear, "no_critical_zones_for_category"),
        (newer, dict(shirt, schema_version="0.3.9"), "profile_version_newer garment_version_newer"),
    ]
    met = set()
    for profile, garment, codes in answers:
        for level in EVERY_LEVEL:
            out = recommend(profile, garment, level, now=TODAY).to_json()
            assert valid(out), (codes, level)
        said = set(_said(recommend(profile, garment, "full", now=TODAY).to_json()))
        assert set(codes.split()) <= said, (codes, said)
        met |= said
    assert met == set(_spec_codes())


def test_a_size_out_of_stock_is_named_and_said(mature, cold, shirt):
    """The score of a size out of stock used to be halved, so the answer named the second best. A
    garment sent twice, once with the 41 sold out, then told the shop the best size and the next,
    which places a body closer than either: two answers that differ only by what the shop itself
    wrote are now the same answer, and the second says that the size is out of stock. Nothing is
    said of a size not named, nor of one whose availability is low or not known."""
    import copy

    def with_stock(availability, *labels):
        garment = copy.deepcopy(shirt)
        for size in garment["sizes"]:
            if size["size_label"] in labels:
                size["availability"] = availability
        return garment

    said = {"code": "size_out_of_stock"}
    for profile in (mature, cold):
        for level in EVERY_LEVEL:
            plain = recommend(profile, shirt, level, now=TODAY).to_json()
            assert plain["recommended_size"] == "41"
            sold_out = recommend(profile, with_stock("out_of_stock", "41"), level, now=TODAY)
            out = sold_out.to_json()
            assert said in out["caveats"], level
            assert dict(out, caveats=[c for c in out["caveats"] if c != said]) == plain, level
            for garment in (
                with_stock("out_of_stock", "39", "40", "42"),
                with_stock("low_stock", "41"),
                with_stock("unknown", "41"),
            ):
                assert recommend(profile, garment, level, now=TODAY).to_json() == plain, level

    # With no size named there is nothing to be out of stock.
    wide_neck = copy.deepcopy(mature)
    wide_neck["body"]["measurements"]["neck_circumference"]["value"] = 46
    every = with_stock("out_of_stock", "39", "40", "41", "42")
    assert said not in recommend(wide_neck, every, now=TODAY).to_json()["caveats"]


def test_a_band_no_value_can_satisfy_is_named_whatever_the_profile_has(mature, shirt):
    """Two bands written backwards, and only the one the profile could be compared at was named:
    at result_only the other, left out, told the shop that the profile has no neck."""
    import copy

    garment = copy.deepcopy(shirt)
    for zone in ("neck", "waist"):
        garment["intended_ease"][zone] = {"min": 9, "max": 3, "unit": "cm"}
    no_neck = copy.deepcopy(mature)
    del no_neck["body"]["measurements"]["neck_circumference"]
    for profile in (mature, no_neck):
        caveats = recommend(profile, garment, "result_only", now=TODAY).to_json()["caveats"]
        assert {"code": "intended_ease_reversed", "zones": ["neck", "waist"]} in caveats


def test_a_name_no_report_can_carry_is_left_out_and_told_to_who_holds_the_file(mature, shirt):
    """A garment nobody validated can call a zone "collar" or a measurement "Chest width". The
    report stays one the schema accepts, and the names are among those the command says it did not
    read."""
    import copy

    garment = copy.deepcopy(shirt)
    garment["critical_zones"].append("collar")
    garment["intended_ease"]["cuff"] = {"min": 1, "max": 3, "unit": "cm"}
    garment["sizes"][0]["finished_measurements"]["Chest width"] = {"value": 50, "unit": "cm"}
    for level in EVERY_LEVEL:
        out = recommend(mature, garment, level, now=TODAY).to_json()
        assert _schema_validator("match-report")(out), level
    assert ignored_keys(mature, garment) == [
        "cut profile: critical_zones: collar",
        "cut profile: intended_ease.cuff",
        "cut profile: sizes[0].finished_measurements.Chest width",
    ]


# --------------------------------------------------------------------------- custody
# What 04-privacy.md asks of a vault, as far as an implementation that holds nothing can show
# it: the match is computed here, the profile is left alone, and one report leaves.

EVERY_LEVEL = ("result_only", "explained", "scoped", "full")


def test_matching_needs_no_network(mature, cold, shirt, monkeypatch, capsys):
    """A match is computed where the profile is. The package imports nothing that reaches a
    network or starts another program, and the whole path, the command line included, runs with
    the network taken away."""
    import ast
    import socket

    from agiofit.cli import main

    reaching_out = {
        "asyncio", "ftplib", "http", "imaplib", "multiprocessing", "poplib", "smtplib",
        "socket", "socketserver", "ssl", "subprocess", "telnetlib", "urllib", "webbrowser",
        "xmlrpc", "httpx", "requests",
    }
    package = ROOT / "reference" / "agiofit"
    sources = sorted(package.glob("*.py"))
    assert sources, "the package was not found"
    for source in sources:
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module]
            else:
                continue
            for name in names:
                assert name.split(".")[0] not in reaching_out, (source.name, name)

    def no_network(*args, **kwargs):
        raise AssertionError("matching opened a socket")

    monkeypatch.setattr(socket, "socket", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    for profile in (mature, cold):
        for level in EVERY_LEVEL:
            assert recommend(profile, shirt, disclosure_level=level).to_json()
    assert main([str(EXAMPLES / "profile-mature.json"), str(EXAMPLES / "cut-shirt.json")]) == 0
    assert json.loads(capsys.readouterr().out)["recommended_size"] == "41"


def test_a_report_names_neither_the_profile_nor_the_person(mature, cold, shirt):
    """A report reaches a verifier, and the same identifier reaching two of them would let them
    recognise one person. Nothing that identifies the profile is in it, at any level: not its
    id, not the moment it was last written, not the name of an import."""
    for profile in (mature, cold):
        marks = {profile["profile_id"], profile["updated_at"]}
        history = profile.get("history", [])
        marks |= {entry["import_ref"] for entry in history if "import_ref" in entry}
        assert len(marks) >= 2
        for level in EVERY_LEVEL:
            sent = json.dumps(recommend(profile, shirt, disclosure_level=level).to_json())
            for mark in marks:
                assert mark not in sent, (level, mark)
    assert any("import_ref" in entry for entry in mature["history"]), "the example lost its import"


def test_what_leaves_is_one_match_report(capsys):
    """In answer to a request one document leaves, a Match Report at one level, and nothing with
    it. The command line prints exactly that: one JSON document, valid against the schema, with
    no key the schema does not name."""
    import jsonschema

    from agiofit.cli import main

    schema = json.loads((SCHEMAS / "match-report.schema.json").read_text(encoding="utf-8"))
    for example in ("profile-mature.json", "profile-cold-start.json"):
        for level in EVERY_LEVEL:
            assert main([str(EXAMPLES / example), str(EXAMPLES / "cut-shirt.json"), level]) == 0
            printed = capsys.readouterr()
            assert printed.err == ""
            report = json.loads(printed.out)
            assert isinstance(report, dict)
            jsonschema.validate(report, schema)
            assert set(report) <= set(schema["properties"]), (example, level)
            assert report["disclosure_level"] == level
            profile = json.loads((EXAMPLES / example).read_text(encoding="utf-8"))
            assert profile["profile_id"] not in printed.out, (example, level)
            assert profile["updated_at"] not in printed.out, (example, level)


def test_a_match_leaves_the_profile_as_it_was(mature, cold, shirt, tmp_path, monkeypatch):
    """The profile is the person's, and answering a request is not a reason to change it.
    Neither document is altered by a match, at any level, and nothing is written to disk."""
    import copy

    monkeypatch.chdir(tmp_path)
    for profile in (mature, cold):
        for level in EVERY_LEVEL:
            before = copy.deepcopy(profile), copy.deepcopy(shirt)
            recommend(profile, shirt, disclosure_level=level).to_json()
            assert (profile, shirt) == before, level
    assert list(tmp_path.iterdir()) == []


# ----------------------------------------------------------------------- match request
# The document a verifier sends to ask for a report, and what the reference implementation does
# with one. The authorisation these tests pass is an input, as it is to the implementation: they
# show what is done with an authorisation, not that a person gave it.

MARK = "zq7-told-apart"


@pytest.fixture
def request_for_shirt():
    return json.loads((EXAMPLES / "match-request.json").read_text(encoding="utf-8"))


def _request_schema():
    return json.loads((SCHEMAS / "match-request.schema.json").read_text(encoding="utf-8"))


def _asking(request, level, justification="A tailor is altering this shirt."):
    """The example request asking for a level, or for none; with its justification at full."""
    import copy

    asked = copy.deepcopy(request)
    asked.pop("disclosure_level", None)
    asked.pop("justification", None)
    if level is not None:
        asked["disclosure_level"] = level
    if level == "full":
        asked["justification"] = justification
    return asked


def _level_shown(sent):
    """The highest level a serialised report gives away, from what it carries (spec/04)."""
    lines = sent.get("explanation", [])
    if any("intended_ease_cm" in line for line in lines):
        return "full"
    if any("ease_cm" in line for line in lines):
        return "scoped"
    if {"explanation", "alternatives", "based_on", "improve_by"} & set(sent):
        return "explained"
    return "result_only"


def test_the_example_request_is_a_match_request(request_for_shirt, shirt):
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(request_for_shirt, _request_schema(), format_checker=_formats(jsonschema))
    assert request_problems(request_for_shirt, shirt) == []
    assert request_for_shirt["cut_profile_id"] == shirt["cut_profile_id"]


def test_the_schema_and_the_reference_agree_on_what_a_request_is(request_for_shirt):
    """The shape of a request is checked twice: by the schema, for anyone, and by hand in the
    reference implementation, which keeps no dependency. Each request here gets the same verdict
    from both. This is the structural check, and all of it: that a verifier sends the same
    request to everyone is a fact about the verifier, and no schema shows it."""
    import copy

    jsonschema = pytest.importorskip("jsonschema")
    validator = jsonschema.Draft202012Validator(
        _request_schema(), format_checker=_formats(jsonschema)
    )

    def changed(**fields):
        request = copy.deepcopy(request_for_shirt)
        for key, value in fields.items():
            if value is None:
                request.pop(key, None)
            else:
                request[key] = value
        return request

    good = [
        request_for_shirt,
        changed(disclosure_level=None),
        changed(cut_profile_uri=None),
        changed(verifier={"name": "Sartoria Esempio"}),
        changed(disclosure_level="full", justification="A tailor is altering this shirt."),
        changed(justification="Shown with the fit notes on the product page."),
        changed(cut_profile_uri="https://shop.example"),
        changed(cut_profile_uri="https://shop.example/a/b@c.json"),
        changed(verifier={"name": "x" * 120}),
        changed(disclosure_level="scoped", justification="j" * 500),
    ]
    bad = [
        changed(customer_id="C-10442"),
        changed(request_id="r-1"),
        changed(schema_version="0.1.0"),
        changed(schema_version="0.2.0"),
        changed(schema_version="0.3.1"),
        changed(schema_version=2),
        changed(schema_version=None),
        changed(cut_profile_id=None),
        changed(cut_profile_id="short"),
        changed(cut_profile_id="has a space in it"),
        changed(cut_profile_uri="http://shop.example/cut.json"),
        changed(cut_profile_uri="https://shop.example/cut.json?customer=10442"),
        changed(cut_profile_uri="https://shop.example/cut.json#10442"),
        changed(cut_profile_uri="https://user:secret@shop.example/cut.json"),
        changed(cut_profile_uri="https://shop.example/cut .json"),
        changed(cut_profile_uri="shop.example/cut.json"),
        changed(cut_profile_uri=12),
        changed(verifier=None),
        changed(verifier="Sartoria Esempio"),
        changed(verifier={}),
        changed(verifier={"name": ""}),
        changed(verifier={"name": "   "}),
        changed(verifier={"name": "x" * 121}),
        changed(verifier={"name": "Sartoria Esempio", "account": "10442"}),
        changed(verifier={"name": "Sartoria Esempio", "uri": "https://shop.example/?u=10442"}),
        changed(disclosure_level="everything"),
        changed(disclosure_level="full"),
        changed(justification=""),
        changed(justification="j" * 501),
        changed(justification=7),
    ]
    for request in good:
        assert validator.is_valid(request), request
        assert request_problems(request) == [], request
    for request in bad:
        assert not validator.is_valid(request), request
        assert request_problems(request), request
    assert request_problems(["not", "an", "object"]) and not validator.is_valid([])


def test_the_request_schema_stands_alone_and_is_closed():
    """Validating a request takes one file, as for the other three schemas: nothing in it points
    to another. And it is closed at both levels, so a field about the person has nowhere to go."""
    schema = _request_schema()

    def refs(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "$ref":
                    yield value
                else:
                    yield from refs(value)
        elif isinstance(node, list):
            for item in node:
                yield from refs(item)

    found = list(refs(schema))
    assert found and all(ref.startswith("#/") for ref in found)
    assert schema["additionalProperties"] is False
    assert schema["properties"]["verifier"]["additionalProperties"] is False


def test_the_levels_are_the_same_in_every_schema():
    """Three schemas and the reference implementation name the disclosure levels, by copy rather
    than by reference. The lists are the same, in the same order, least to most."""
    from agiofit.match import DISCLOSURE_LEVELS

    fit = json.loads((SCHEMAS / "fit-profile.schema.json").read_text(encoding="utf-8"))
    report = json.loads((SCHEMAS / "match-report.schema.json").read_text(encoding="utf-8"))
    lists = (
        fit["$defs"]["disclosure_level"]["enum"],
        report["properties"]["disclosure_level"]["enum"],
        _request_schema()["properties"]["disclosure_level"]["enum"],
    )
    for levels in lists:
        assert tuple(levels) == DISCLOSURE_LEVELS == EVERY_LEVEL


def test_a_report_is_at_the_lower_of_the_level_asked_and_the_level_authorised(
    mature, shirt, request_for_shirt
):
    """spec/04, AC3, in every combination: the level asked (none, or each of the four), the level
    authorised (none in particular, or each of the four), and the person's default (none, or each
    of the four). 125 cases. Where the request names no level the level asked is the default;
    where the person authorised without naming one, the level authorised is the default; the
    report is at the lower of the two, says so, and carries nothing a higher level would."""
    import copy

    order = EVERY_LEVEL.index
    cases = 0
    for default in (None,) + EVERY_LEVEL:
        profile = copy.deepcopy(mature)
        if default is None:
            profile.pop("disclosure_defaults", None)
        else:
            profile["disclosure_defaults"] = {"default_level": default}
        fallback = default or "result_only"
        for asked in (None,) + EVERY_LEVEL:
            request = _asking(request_for_shirt, asked)
            for authorised in (True,) + EVERY_LEVEL:
                granted = fallback if authorised is True else authorised
                expected = min(asked or fallback, granted, key=order)
                case = (default, asked, authorised)

                assert effective_level(profile, asked, authorised) == expected, case
                report = answer(profile, shirt, request, authorised=authorised)
                assert report is not None, case
                sent = report.to_json()
                assert sent["disclosure_level"] == expected, case
                assert order(_level_shown(sent)) <= order(expected), case
                assert order(expected) <= order(asked or fallback), case
                assert order(expected) <= order(granted), case
                cases += 1
    assert cases == 125

    with pytest.raises(UnknownDisclosureLevel):
        answer(mature, shirt, request_for_shirt, authorised="everything")
    with pytest.raises(UnknownDisclosureLevel):
        effective_level(mature, "everything", True)


def test_without_an_authorisation_there_is_no_report(
    mature, cold, shirt, request_for_shirt, capsys
):
    """Declining is sending no report: not an empty one, not one with a reason in it. A request
    that was not authorised gets nothing, whatever it asks, and the command line prints nothing
    where a report would go."""
    from agiofit.cli import main

    for profile in (mature, cold):
        for asked in (None,) + EVERY_LEVEL:
            request = _asking(request_for_shirt, asked)
            assert answer(profile, shirt, request) is None
            assert answer(profile, shirt, request, authorised=None) is None
            assert answer(profile, shirt, request, authorised=False) is None

    files = [str(EXAMPLES / "profile-mature.json"), str(EXAMPLES / "cut-shirt.json")]
    assert main(files + ["--request", str(EXAMPLES / "match-request.json")]) != 0
    printed = capsys.readouterr()
    assert printed.out == ""
    assert "No report" in printed.err

    # An authorisation with no request to authorise, or a level beside a request, is a misuse.
    assert main(files + ["--authorise"]) == 2
    assert main(files + ["explained", "--request", str(EXAMPLES / "match-request.json")]) == 2
    assert capsys.readouterr().out == ""


def test_a_request_for_full_says_why_or_gets_nothing(mature, shirt, request_for_shirt):
    """full is for a tailor and for exceptional cases, and the person is shown the reason before
    they authorise it. A request for full with no justification is declined, even with full
    authorised; with one, it is answered at full; and a request that asked for less is never
    answered at full, whatever was authorised."""
    silent = _asking(request_for_shirt, "full")
    del silent["justification"]
    assert answer(mature, shirt, silent, authorised="full") is None
    assert answer(mature, shirt, silent, authorised=True) is None

    said = _asking(request_for_shirt, "full")
    assert answer(mature, shirt, said, authorised="full").to_json()["disclosure_level"] == "full"

    for asked in (None, "result_only", "explained", "scoped"):
        report = answer(mature, shirt, _asking(request_for_shirt, asked), authorised="full")
        assert report.to_json()["disclosure_level"] != "full", asked


def test_a_request_is_answered_about_the_cut_profile_it_names(mature, shirt, request_for_shirt):
    """A request names one Cut Profile. Handed another, the reference implementation declines
    rather than answer about a garment nobody asked about."""
    import copy

    other = copy.deepcopy(shirt)
    other["cut_profile_id"] = "sartoria-esempio:OXF-SLIM:2026"
    assert answer(mature, other, request_for_shirt, authorised=True) is None
    assert request_problems(request_for_shirt, other)
    assert answer(mature, shirt, request_for_shirt, authorised=True) is not None

    elsewhere = copy.deepcopy(request_for_shirt)
    elsewhere["cut_profile_id"] = other["cut_profile_id"]
    assert answer(mature, shirt, elsewhere, authorised=True) is None
    assert answer(mature, other, elsewhere, authorised=True) is not None


def test_a_request_that_is_not_one_gets_nothing(mature, shirt, request_for_shirt):
    """A request with a field it should not have, an address that could carry something about
    the person, or no word on who is asking, is declined whatever was authorised."""
    import copy

    for change in (
        {"customer_id": "C-10442"},
        {"cut_profile_uri": "https://shop.example/cut.json?customer=10442"},
        {"verifier": {"name": "Sartoria Esempio", "account": "10442"}},
        {"verifier": {"name": ""}},
        {"schema_version": "0.1.0"},
        {"disclosure_level": "everything"},
    ):
        request = copy.deepcopy(request_for_shirt)
        request.update(change)
        assert answer(mature, shirt, request, authorised="full") is None, change
    assert answer(mature, shirt, "not a request", authorised=True) is None


def test_nothing_a_request_says_ends_up_in_the_report(mature, cold, shirt, request_for_shirt):
    """A vault treats what a request says as something to show the person and nothing more. A
    mark written into every text and address of a request is in no report, at any level: what a
    report repeats is the identifier of the Cut Profile, which is the garment's and not the
    request's."""
    request = _asking(request_for_shirt, "full", justification=f"For the tailor, {MARK}.")
    request["verifier"] = {"name": f"Atelier {MARK}", "uri": f"https://{MARK}.example"}
    request["cut_profile_uri"] = f"https://shop.example/{MARK}/cut.json"
    assert request_problems(request, shirt) == []

    for profile in (mature, cold):
        for authorised in (True,) + EVERY_LEVEL:
            sent = json.dumps(answer(profile, shirt, request, authorised=authorised).to_json())
            assert MARK not in sent, authorised
            for said in ("Atelier", "tailor", "shop.example"):
                assert said not in sent, (authorised, said)


def test_the_whole_path_runs_on_one_machine_with_no_network(tmp_path, monkeypatch, capsys):
    """What ROADMAP.md asks of this version: a profile in a file the person keeps, a request, an
    authorisation given as input, and a report at the lower of the level asked and the level
    authorised, with the network taken away and nothing else written or changed."""
    import shutil
    import socket

    from agiofit.cli import main

    def no_network(*args, **kwargs):
        raise AssertionError("answering a request opened a socket")

    monkeypatch.setattr(socket, "socket", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)

    kept = tmp_path / "kept"
    kept.mkdir()
    names = ("profile-mature.json", "cut-shirt.json", "match-request.json")
    for name in names:
        shutil.copy(EXAMPLES / name, kept / name)
    before = {name: (kept / name).read_bytes() for name in names}
    files = [str(kept / "profile-mature.json"), str(kept / "cut-shirt.json")]
    asking = ["--request", str(kept / "match-request.json")]
    monkeypatch.chdir(tmp_path)

    # The example asks for explained; the person's default is result_only.
    for flag, expected in (
        ("--authorise", "result_only"),
        ("--authorise=result_only", "result_only"),
        ("--authorise=explained", "explained"),
        ("--authorise=full", "explained"),
    ):
        assert main(files + asking + [flag]) == 0
        printed = capsys.readouterr()
        assert printed.err == ""
        report = json.loads(printed.out)
        assert report["disclosure_level"] == expected, flag
        assert report["recommended_size"] == "41"
        assert "verifier" not in printed.out and "sartoria-esempio.example" not in printed.out

    assert {name: (kept / name).read_bytes() for name in names} == before
    assert sorted(path.name for path in tmp_path.iterdir()) == ["kept"]
    assert sorted(path.name for path in kept.iterdir()) == sorted(names)


def test_the_cli_writes_its_report_in_utf8_whatever_the_console(tmp_path, monkeypatch):
    """On Windows, a report sent to a file with > was written in the console's code page,
    cp1252, so an id or a size label with an accent made a JSON file that whoever opens it as
    UTF-8 cannot read. The report is UTF-8 whatever the console."""
    import io
    import sys

    from agiofit.cli import main

    garment = json.loads((EXAMPLES / "cut-shirt.json").read_text(encoding="utf-8"))
    garment["cut_profile_id"] = "maglificio-città:camicia:2026"
    accented = tmp_path / "cut-shirt.json"
    accented.write_text(json.dumps(garment, ensure_ascii=False), encoding="utf-8")
    console = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", console)

    assert main([str(EXAMPLES / "profile-cold-start.json"), str(accented), "explained"]) == 0
    console.flush()
    report = json.loads(console.buffer.getvalue().decode("utf-8"))
    assert report["cut_profile_id"] == "maglificio-città:camicia:2026"


def test_the_order_a_garment_lists_its_sizes_in_changes_no_answer(mature):
    """Two or three sizes can fall inside the bands and score the same. The first in the file used
    to win, so a coat listed from the largest size was answered with the largest that fitted."""
    mature["disclosure_defaults"]["never_share"] = []
    mature["history"] = []
    for path in sorted(EXAMPLES.glob("cut-*.json")):
        given = load_cut_profile(path)
        silent = {key: value for key, value in given.items() if key != "intended_ease"}
        for garment in (given, silent):
            sizes = garment["sizes"]
            answer = _answer(mature, garment)
            for listed in (sizes[::-1], sizes[1::2] + sizes[::2]):
                assert _answer(mature, {**garment, "sizes": listed}) == answer, path.name


def test_the_smaller_of_two_sizes_that_fit_alike_is_named():
    """Listed from the largest, with 20, 12, 4 and -4 cm of ease in a band from 0 to 14."""
    garment = _chest_only("tops", [60, 56, 52, 48], (0, 14))
    size, _, _, alternatives = _answer(_chest(100, never=()), garment)
    assert size == "2"
    assert (alternatives[0]["size_label"], alternatives[0]["score"]) == ("1", 1.0)


def test_the_ucp_extension_draft_agrees_with_itself_and_with_the_cut_profile():
    """extensions/ucp/check.py needs the UCP schemas and a tool this suite does not install. What
    can drift without them is checked here: the name, version and address the draft gives in three
    places, and the reference in its examples, which has to be one a Cut Profile could carry.
    """
    jsonschema = pytest.importorskip("jsonschema")
    here = ROOT / "extensions" / "ucp"
    schema = json.loads((here / "cut-profile.schema.json").read_text(encoding="utf-8"))
    text = (here / "cut-profile.md").read_text(encoding="utf-8")
    name, version = schema["name"], schema["version"]
    assert f"`{name}`" in text and f"`{version}`" in text
    assert schema["$id"] == f"https://agiofit.org/ucp/{version}/cut-profile.schema.json"

    profile = json.loads((here / "examples" / "profile.json").read_text(encoding="utf-8"))
    (declared,) = profile["ucp"]["capabilities"][name]
    assert (declared["version"], declared["schema"]) == (version, schema["$id"])

    reference = schema["$defs"]["cut_profile_reference"]
    in_cut_profile = json.loads(
        (SCHEMAS / "cut-profile.schema.json").read_text(encoding="utf-8")
    )["properties"]["cut_profile_id"]
    for keyword in ("type", "pattern", "minLength"):
        assert reference["properties"]["cut_profile_id"].get(keyword) == in_cut_profile[keyword]

    examples = here / "examples"
    found = json.loads((examples / "get-product-response.json").read_text(encoding="utf-8"))
    listed = json.loads((examples / "search-response.json").read_text(encoding="utf-8"))
    for product in (found["product"], *listed["products"]):
        jsonschema.validate(product["agiofit_cut_profile"], reference)
        assert product["agiofit_cut_profile"]["cut_profile_id"] in text
