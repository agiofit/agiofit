"""Agio Fit — reference implementation of the portable fit profile (v0.3 draft).

Deliberately small. If this file grows past a few hundred lines, the specification is doing too
little and the code is doing too much.
"""

from .checks import UnreadableDisclosureDefaults, UnreadableNumber, ignored_keys
from .codes import Notice
from .match import (
    ExplanationLine,
    MatchReport,
    load_fit_profile,
    load_cut_profile,
    UnknownDisclosureLevel,
    UnreadableDate,
    UnsupportedSchemaVersion,
    answer,
    effective_level,
    recommend,
    request_problems,
)

__all__ = [
    "ExplanationLine",
    "MatchReport",
    "Notice",
    "load_fit_profile",
    "load_cut_profile",
    "UnknownDisclosureLevel",
    "UnreadableDate",
    "UnreadableDisclosureDefaults",
    "UnreadableNumber",
    "UnsupportedSchemaVersion",
    "answer",
    "effective_level",
    "ignored_keys",
    "recommend",
    "request_problems",
]
__version__ = "0.3.1"
