"""Mapping tables between garment measurements, body measurements and fit zones.

Everything in this module is a *default*. A Cut Profile that declares its own
``intended_ease`` or ``critical_zones`` overrides what is here, and the implementation lowers
confidence whenever it has to fall back on these values instead.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ZoneMapping:
    zone: str
    garment_key: str
    body_key: str  # the usual one; body_key() below says which one a category reads
    doubles_when_flat_laid: bool
    linear: bool  # linear zones (shoulder, sleeve) tolerate far less ease than girths
    offset_scale: float  # how much of any shift applies here, learned or stated

    # A brand that "runs small" runs small in the torso. Applying the same centimetre shift to a
    # collar, where 1 cm is a whole size, turns a useful correction into a wrong answer. A stated
    # preference is no different: a relaxed collar is about a size larger, not four.


ZONE_MAPPINGS: tuple[ZoneMapping, ...] = (
    ZoneMapping("chest", "chest_width", "chest_circumference", True, False, 1.0),
    ZoneMapping("waist", "waist_width", "waist_circumference", True, False, 1.0),
    ZoneMapping("hip", "hip_width", "hip_circumference", True, False, 1.0),
    ZoneMapping("thigh", "thigh_width", "thigh_circumference", True, False, 0.5),
    ZoneMapping("neck", "neck_circumference", "neck_circumference", False, False, 0.2),
    ZoneMapping("shoulders", "shoulder_width", "shoulder_width", False, True, 0.25),
    ZoneMapping("sleeve_length", "sleeve_length", "arm_length", False, True, 0.25),
    ZoneMapping("inseam", "inseam", "inseam", False, True, 0.25),
)

# The zones this implementation can actually evaluate. Derived, never written by hand: a zone is
# usable exactly when a row above reaches it, so the two can never drift apart. Half the zone
# vocabulary is missing from here, and that is not a defect in itself - the vocabulary belongs to
# the specification, the ability to use it belongs to the implementation. Saying nothing about the
# difference is the defect.
MAPPED_ZONES: frozenset[str] = frozenset(m.zone for m in ZONE_MAPPINGS)

# The zones whose body measurement depends on the garment, by category. The waistband of a pair of
# trousers sits where the person wears their trousers, for most people below the natural waist a
# shirt is cut for, and judging a waistband against the natural waist credited it with ease it
# does not have where it is worn. A skirt is not listed: it is drafted from the natural waist, and
# nothing in a Cut Profile tells the one made to sit lower. Every zone not listed here reads the
# body_key of its row above.
BODY_KEY_BY_CATEGORY: dict[tuple[str, str], str] = {
    ("trousers", "waist"): "trouser_waist_circumference",
    ("jeans", "waist"): "trouser_waist_circumference",
}

# The girths a fabric that stretches does not widen: a collar is closed by a button, on a band made
# not to give.
RIGID_GIRTHS: frozenset[str] = frozenset({"neck"})

# The lengths a hem shortens: too long there is not a reason against a size.
HEMMED_ZONES: frozenset[str] = frozenset({"inseam"})

# Below these, in centimetres, a sleeve or a leg is short by design: a T-shirt, a pair of shorts.
# Compared with a whole arm or a whole leg it could only come out too short, by the length its
# designer left off. Chosen, not measured, well under the long sleeve and the long leg of an adult.
SHORT_BY_DESIGN_CM: dict[str, float] = {"sleeve_length": 50.0, "inseam": 50.0}

# The zones that are lengths. Too little of one is short and too much is long, where any other zone
# is tight or loose; the specification gives each kind its own words (spec/03-matching.md).
LENGTH_ZONES: frozenset[str] = frozenset(
    {"sleeve_length", "inseam", "rise", "total_length", "foot_length"}
)

_MAPPING_BY_ZONE: dict[str, ZoneMapping] = {m.zone: m for m in ZONE_MAPPINGS}


def body_key(category: str, zone: str) -> str:
    """The body measurement a zone of a garment of this category is compared against.

    The only way to the body side of a zone: there is no fallback from one measurement to the
    other. A pair of trousers whose profile has no trouser waist leaves the waist unjudged, as any
    missing measurement does; reading the natural waist instead would bring back the error the
    table above corrects, without a word.
    """
    return BODY_KEY_BY_CATEGORY.get((category, zone), _MAPPING_BY_ZONE[zone].body_key)


# Every body measurement name this implementation reads, for one category or another. Derived
# from the two tables above, never written by hand, so a name added to either is known at once.
KNOWN_BODY_KEYS: frozenset[str] = frozenset(m.body_key for m in ZONE_MAPPINGS) | frozenset(
    BODY_KEY_BY_CATEGORY.values()
)

# Zones that cannot be altered or tolerated when wrong, per category.
CRITICAL_ZONES: dict[str, tuple[str, ...]] = {
    "shirts": ("shoulders", "neck"),
    "tailoring": ("shoulders", "chest"),
    "outerwear": ("shoulders", "chest"),
    "knitwear": ("chest",),
    "tops": ("chest",),
    "trousers": ("waist", "hip"),
    "jeans": ("waist", "hip"),
    "dresses": ("bust", "waist"),
    "skirts": ("waist", "hip"),
    "footwear": ("foot_length", "foot_width"),
}

# Used only when the garment publishes no intended_ease for a zone.
DEFAULT_EASE: dict[tuple[str, str], tuple[float, float]] = {
    # Twelve of fifteen shirts whose makers publish the garment and the chest it is cut for had
    # from 10 to 18 cm of ease. From 10, as it used to start, whoever stood at the upper end of a
    # size was named the next one. Two extra slim shirts had 3, and only a garment can say that.
    ("shirts", "chest"): (8.0, 22.0),
    ("shirts", "waist"): (10.0, 28.0),
    ("shirts", "shoulders"): (0.0, 2.0),
    ("shirts", "neck"): (1.0, 2.5),
    ("shirts", "sleeve_length"): (-1.0, 2.5),
    # From 19 jackets and blazers whose makers publish the garment and the chest it is cut for:
    # half of them had from 4 to 10 cm of ease. From 10, as it used to start, most were named a
    # size or two too large, and ten, sold on their own, refused to the person they are cut for.
    ("tailoring", "chest"): (4.0, 16.0),
    ("tailoring", "shoulders"): (0.0, 1.5),
    # Ten pairs of trousers whose makers publish the waistband and the waist it is cut for had from
    # 3 to 8 cm of ease. At 1 to 4, as it used to be, most were named a size too small. The low end
    # stays under theirs: a published waist is often the natural one, and the waist where trousers
    # are worn can be wider.
    ("trousers", "waist"): (2.0, 6.0),
    ("trousers", "hip"): (4.0, 12.0),
    # Those of trousers, from a centimetre lower. Fourteen pairs of jeans had from -1 to 8 cm at the
    # waist, and ten rigid or nearly rigid ones from 2 to 8 at the hips. The waist used to stop at
    # 3, and one pair in four was called too large for the person it is cut for.
    ("jeans", "waist"): (1.0, 5.0),
    ("jeans", "hip"): (3.0, 12.0),
    # Those of trousers. On the waist alone, a skirt that does not pass the hips was the size named.
    ("skirts", "waist"): (2.0, 6.0),
    ("skirts", "hip"): (4.0, 12.0),
}

GENERIC_EASE: dict[bool, tuple[float, float]] = {
    False: (6.0, 20.0),  # girths
    True: (0.0, 3.0),    # linear
}

# A guess of its own for a zone that no band can be more than a guess for. has_default_ease says no
# to it: it rules no size out, and holds the confidence as the generic band does. Nine coats,
# parkas and down jackets whose makers publish the garment and the chest it is cut for had from 10
# to 34 cm of ease. Twenty sweaters and cardigans had from 1 to 22: no other band named their sizes
# reliably better than this one, and as a band of the category it refused the close-fitting ones.
# Eighteen T-shirts and tank tops had from -10 to 14, half of them from 1 to 10: on the generic
# band most were named a size or two too large.
GUESSED_EASE: dict[tuple[str, str], tuple[float, float]] = {
    ("knitwear", "chest"): (8.0, 24.0),
    ("outerwear", "chest"): (12.0, 24.0),
    ("tops", "chest"): (0.0, 8.0),
}

# Categories whose guess is that of a knitted fabric, and is not used where the garment says that
# its own does not stretch. A top is most often a T-shirt. One that does not stretch is a blouse,
# with the ease of a shirt, and goes back to the generic band.
KNITTED_GUESSES: frozenset[str] = frozenset({"tops"})

# The band of a garment sold by letters, S to XL, where the letters change it. A collar sold by
# its own size follows one neck; that of a shirt sold by letters serves the necks of a whole size
# and closes the widest of them. Five such shirts had from 3.5 to 5 cm.
LETTERED_EASE: dict[tuple[str, str], tuple[float, float]] = {
    ("shirts", "neck"): (1.0, 5.0),
}

# How far a stated preference shifts the acceptable ease band, in cm, before the zone's own
# scale. Each zone takes it at its offset_scale, as it takes a learned offset: whole at the
# chest, waist and hip, half at the thigh, a quarter on the lengths, a fifth at the collar.
PREFERENCE_SHIFT: dict[str, float] = {
    "very_fitted": -7.0,
    "fitted": -3.5,
    "regular": 0.0,
    "relaxed": 4.0,
    "oversized": 10.0,
}

# Comfortable extension usable for fit, by declared stretch class.
STRETCH_CLASS_FRACTION: dict[str, float] = {
    "none": 0.0,
    "low": 0.02,
    "medium": 0.05,
    "high": 0.10,
}


# Categories for which this implementation has no critical zones to offer. Not the same as a
# category that has none: `underwear` covers briefs, where the waist and the hip decide the fit,
# and bras, where the bust does and `underbust` is not even in the zone vocabulary. One default
# would be wrong for half of each of these, so there is no default. A garment may still name its
# own, and then the document decides instead of this table.
CATEGORIES_WITHOUT_CRITICAL_DEFAULTS: frozenset[str] = frozenset(
    {"activewear", "underwear", "swimwear", "accessories"}
)


# The zones a garment of a category has, for the categories this implementation can say it of:
# where a garment of that kind is measured, as far as the mappings above reach. Not a judgement
# about fit, and not a default a garment can override: a statement of what to expect, so that a
# zone left out of a document can be told from a zone the category does not have. A short sleeve
# is why a top is not expected to publish a sleeve length.
EXPECTED_ZONES: dict[str, tuple[str, ...]] = {
    "shirts": ("chest", "waist", "shoulders", "neck", "sleeve_length"),
    "tops": ("chest", "waist", "hip", "shoulders"),
    "knitwear": ("chest", "waist", "shoulders", "sleeve_length"),
    "tailoring": ("chest", "waist", "shoulders", "sleeve_length"),
    "trousers": ("waist", "hip", "thigh", "inseam"),
    "jeans": ("waist", "hip", "thigh", "inseam"),
}


def critical_zones(category: str, garment: dict) -> set[str]:
    declared = garment.get("critical_zones")
    if declared:
        return set(declared)
    return set(CRITICAL_ZONES.get(category, ()))


def expected_zones(category: str, garment: dict) -> set[str]:
    """The zones an answer about this garment is expected to cover, among those it can reach.

    Every zone something has named: the category, through the table above, its critical zones or
    its default ease bands, and the garment itself, through critical_zones or intended_ease. A
    zone outside this set is one the category does not have here, and a shirt is not marked down
    for having no inseam.
    """
    named = set(EXPECTED_ZONES.get(category, ()))
    named |= {zone for (cat, zone) in DEFAULT_EASE if cat == category}
    named |= critical_zones(category, garment)
    named |= set(garment.get("intended_ease") or {})
    return named & MAPPED_ZONES


def has_default_ease(category: str, zone: str) -> bool:
    """Whether a zone has a default band of its own, or falls back on the generic one.

    The generic band was chosen for no garment in particular, so what is judged on it alone is a
    guess: it helps to compare sizes, and rules none out.
    """
    return (category, zone) in DEFAULT_EASE


def default_ease(
    category: str, zone: str, linear: bool, *, rigid: bool = False, lettered: bool = False
) -> tuple[float, float]:
    """The band a zone is judged on when the garment gives none.

    `rigid` is for a garment that says its fabric does not stretch, not for one that says nothing,
    and `lettered` for one sold by letters, S to XL.
    """
    if lettered and (category, zone) in LETTERED_EASE:
        return LETTERED_EASE[(category, zone)]
    if (category, zone) in DEFAULT_EASE:
        return DEFAULT_EASE[(category, zone)]
    if rigid and category in KNITTED_GUESSES:
        return GENERIC_EASE[linear]
    return GUESSED_EASE.get((category, zone), GENERIC_EASE[linear])
