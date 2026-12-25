"""Validate the draft extension and its examples, including the cases that must fail.

Needs ucp-schema (cargo install ucp-schema) and a clone of the UCP repository at tag v2026-08-25.
The schemas are laid out in a temporary folder the way they are served, so every payload is
validated through the schemas it declares, as a Platform would, with no network.

    python check.py <path-to-ucp-clone>
"""

import copy
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
SCHEMA = HERE / "cut-profile.schema.json"
UCP = "2026-08-25"


def load(name):
    return json.loads((HERE / "examples" / name).read_text(encoding="utf-8"))


def mirror(root, ucp):
    shutil.copytree(ucp / "source", root / "ucp.dev" / UCP)
    served = root / json.loads(SCHEMA.read_text(encoding="utf-8"))["$id"].removeprefix("https://")
    served.parent.mkdir(parents=True)
    shutil.copy(SCHEMA, served)


def declared(payload, profile, *names):
    """Put the full declarations in a payload, so that ucp-schema composes from them."""
    doc = copy.deepcopy(payload)
    known = profile["ucp"]["capabilities"]
    doc["ucp"]["capabilities"] = {n: known[n] for n in names}
    return doc


def valid(root, payload, args):
    with tempfile.TemporaryDirectory() as d:
        p = pathlib.Path(d) / "payload.json"
        p.write_text(json.dumps(payload), encoding="utf-8")
        run = subprocess.run(
            ["ucp-schema", "validate", str(p), *args, "--json",
             "--schema-local-base", str(root), "--schema-remote-base", "https://"],
            capture_output=True, text=True)
    out = json.loads(run.stdout)
    if "valid" not in out or (not out["valid"] and not out.get("errors")):
        raise SystemExit(f"ucp-schema could not run: {run.stdout} {run.stderr}")
    if "schema has no $defs entry" in json.dumps(out):
        raise SystemExit(f"Not a verdict on the payload: {run.stdout}")
    return out["valid"], out.get("errors")


def main():
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    with tempfile.TemporaryDirectory() as d:
        root = pathlib.Path(d)
        mirror(root, pathlib.Path(sys.argv[1]).resolve())
        return run(root)


def run(root):
    product = ["--op", "get_product", "--response"]
    lookup = ["--op", "lookup", "--response"]
    search = ["--op", "search", "--response"]
    prof = ["--schema", str(root / "ucp.dev" / UCP / "schemas/profile.json"),
            "--op", "read", "--response"]

    profile = load("profile.json")
    found = declared(load("get-product-response.json"), profile,
                     "dev.ucp.shopping.catalog.lookup", "org.agiofit.shopping.cut_profile")
    listed = declared(load("search-response.json"), profile,
                      "dev.ucp.shopping.catalog.search", "org.agiofit.shopping.cut_profile")

    looked_up = copy.deepcopy(found)
    looked_up["products"] = [looked_up.pop("product")]
    for v in looked_up["products"][0]["variants"]:
        v["inputs"] = [{"id": v["id"], "match": "exact"}]
    looked_up_bad = copy.deepcopy(looked_up)
    looked_up_bad["products"][0]["agiofit_cut_profile"].pop("cut_profile_uri")
    listed_bad = copy.deepcopy(listed)
    listed_bad["products"][0]["agiofit_cut_profile"].pop("cut_profile_id")

    def product_with(change):
        doc = copy.deepcopy(found)
        change(doc["product"])
        return doc

    def two_cuts(without=None):
        slim = {"cut_profile_id": "sartoria-esempio:OXF-SLIM:2026",
                "cut_profile_uri": "https://sartoria-esempio.example/cut-profiles/oxf-slim.json",
                "size_option": "Size"}
        slim.pop(without, None)
        return product_with(lambda p: p["variants"][1].update(agiofit_cut_profile=slim))

    def reference_with(**fields):
        return product_with(lambda p: p["agiofit_cut_profile"].update(fields))

    where = "https://sartoria-esempio.example/c.json"
    cases = [
        ("business profile", True, profile, [*prof, "--def", "business_schema"]),
        ("platform profile", True, profile, [*prof, "--def", "platform_schema"]),
        ("get_product response", True, found, product),
        ("search response", True, listed, search),
        ("lookup_catalog response", True, looked_up, lookup),
        ("product without the extension", True, product_with(
            lambda p: p.pop("agiofit_cut_profile")), product),
        ("two cuts, a reference on a variant", True, two_cuts(), product),
        ("search, two cuts", True, {**listed, "products": [two_cuts()["product"]]}, search),
        ("reference only on a variant", True, product_with(lambda p: p["variants"][0].update(
            agiofit_cut_profile=p.pop("agiofit_cut_profile"))), product),
        ("variant reference without an address", False, two_cuts("cut_profile_uri"), product),
        ("reference without a size option", True, product_with(
            lambda p: p["agiofit_cut_profile"].pop("size_option")), product),
        ("lookup_catalog, reference without an address", False, looked_up_bad, lookup),
        ("search, reference without an identifier", False, listed_bad, search),
        ("identifier with a space", False, reference_with(cut_profile_id="OXF CLASSIC"), product),
        ("address with a query", False, reference_with(cut_profile_uri=where + "?s=1"), product),
        ("address with credentials", False, reference_with(
            cut_profile_uri="https://u:p@sartoria-esempio.example/c.json"), product),
        ("address over http", False, reference_with(
            cut_profile_uri=where.replace("https", "http")), product),
    ]
    failed = 0
    for name, expected, payload, args in cases:
        got, errors = valid(root, payload, args)
        ok = got is expected
        failed += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {name}: {'valid' if got else 'invalid'}"
              + ("" if got else f" ({errors[0].get('message', errors[0])[:110]})"))
    print(f"{len(cases) - failed} of {len(cases)} as expected")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
