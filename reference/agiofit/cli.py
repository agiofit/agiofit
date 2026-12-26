"""Minimal CLI, in two forms.

    agiofit <fit-profile.json> <cut-profile.json> [disclosure_level]

With no level given, the profile's own default_level applies, and result_only if it has none.

    agiofit <fit-profile.json> <cut-profile.json> --request <match-request.json> [--authorise[=level]]

Answers a Match Request. --authorise says the person authorised the request, and
--authorise=level that they granted that level; the report is at the lower of the level asked and
the level granted. Without --authorise nothing is printed. The authorisation is an input, given by
whoever runs this: the tool applies it, and does not show that a person gave it.

What is printed on standard output is the report and nothing else. When there is no report, a
line on standard error says why, and the exit status is not 0. A key of either file that nothing
reads, such as a misspelled one, is named there too. Standard error is for whoever runs this and
not for the verifier.
"""

import json
import sys
from typing import Callable

from .checks import ignored_keys
from .match import (
    answer,
    load_cut_profile,
    load_fit_profile,
    load_match_request,
    recommend,
    request_problems,
)


class _NoReport(Exception):
    """Why there is no report, in a sentence for whoever runs the command."""


def _usage() -> int:
    print(__doc__.strip(), file=sys.stderr)
    return 2


def _read(load: Callable[[str], object], path: str) -> dict:
    try:
        document = load(path)
    except OSError as error:
        raise _NoReport(f"{path} cannot be opened: {error.strerror}.") from error
    except UnicodeDecodeError as error:
        raise _NoReport(f"{path} is not UTF-8 text.") from error
    except json.JSONDecodeError as error:
        where = f"line {error.lineno}, column {error.colno}"
        raise _NoReport(f"{path} is not valid JSON: {error.msg}, {where}.") from error
    if not isinstance(document, dict):
        raise _NoReport(f"{path} is not a JSON object.")
    return document


def _check_order(profile_path: str, profile: dict, garment_path: str, garment: dict) -> None:
    """Each file where the other goes used to print a report with no size and exit with 0."""
    order = "The Fit Profile goes first and the Cut Profile second."
    if "cut_profile_id" in profile:
        raise _NoReport(f"{profile_path} is not a Fit Profile. {order}")
    if "cut_profile_id" not in garment or "sizes" not in garment:
        raise _NoReport(f"{garment_path} is not a Cut Profile. {order}")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    request_path = None
    authorised: str | bool | None = None
    if "--request" in argv:
        at = argv.index("--request")
        if at + 1 >= len(argv):
            return _usage()
        request_path = argv[at + 1]
        del argv[at : at + 2]
    for arg in [a for a in argv if a == "--authorise" or a.startswith("--authorise=")]:
        authorised = True if arg == "--authorise" else arg.split("=", 1)[1]
        argv.remove(arg)
    if len(argv) < 2 or any(a.startswith("--") for a in argv):
        return _usage()
    if request_path is None and authorised is not None:
        return _usage()
    if request_path is not None and len(argv) > 2:
        return _usage()
    level = argv[2] if len(argv) > 2 else None
    try:
        profile = _read(load_fit_profile, argv[0])
        garment = _read(load_cut_profile, argv[1])
        _check_order(argv[0], profile, argv[1], garment)
        if request_path is None:
            report = recommend(profile, garment, disclosure_level=level)
        else:
            request = _read(load_match_request, request_path)
            report = answer(profile, garment, request, authorised=authorised)
            if report is None:
                why = request_problems(request, garment) or ["The request was not authorised."]
                raise _NoReport(" ".join(why))
    except (_NoReport, ValueError) as why:
        # What the package refuses to read is a ValueError that says which field.
        print(f"No report. {why}", file=sys.stderr)
        return 1
    except (AttributeError, KeyError, TypeError) as error:
        print(
            "No report. A file is not shaped as its schema has it "
            f"({type(error).__name__}: {error}). A JSON Schema validator says where.",
            file=sys.stderr,
        )
        return 1
    unread = ignored_keys(profile, garment)
    unread += [f"fit profile: body.measurements.{key}" for key in report.unknown_measurements]
    if unread:
        print("Not read, check the spelling: " + "; ".join(unread) + ".", file=sys.stderr)
    # sent to a file, the report would otherwise take the console's code page, cp1252 on Windows
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(report.to_json(), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
