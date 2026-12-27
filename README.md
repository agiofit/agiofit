# Agio Fit — an open, portable fit profile

[![CI](https://github.com/agiofit/agiofit/actions/workflows/ci.yml/badge.svg)](https://github.com/agiofit/agiofit/actions/workflows/ci.yml) [![DOI](https://zenodo.org/badge/1331850704.svg)](https://doi.org/10.5281/zenodo.21922898)

> **Status: v0.3 draft.** Nothing here is stable. Breaking changes are expected until v1.0.

Specification, schemas and tools: **[agiofit.org](https://agiofit.org/)**. The schema `$id` URLs
resolve there, and the [interactive guide](https://agiofit.org/guide/) walks through the model
without reading a line of JSON.

## The problem

Size recommendation already works — the market has proven that much. The question is where the
profile lives: usually on the provider's servers, whatever is said about who owns it. At a shop that
uses another service, you start again. This project does not attack recommendation quality; it
attacks the profile's address.

There is also an asymmetry hiding in plain sight: to tell you a size, today's services want data
about you, such as your measurements or what you bought and sent back. A shop does not need your
chest circumference to sell you a shirt — it needs a size. This model is built so the computation
can happen where the profile lives and only the result leaves it, and its disclosure rules are
enforced in serialisation, not by goodwill.

Meanwhile the agentic commerce protocols (UCP, ACP, A2UI) are standardising catalogue, checkout
and interface, and none of them has a place to put fit. If that stays true, the assistant that
buys clothes on your behalf will ask you for a size, guess one, or turn to a service that keeps your
profile on its own servers. The cost of guessing is familiar to anyone who has ordered three sizes
to keep one.

## What this project is

An open data model for a **portable fit profile**, plus the garment-side counterpart it has to be
matched against, plus a reference implementation that reads the two and produces an *explained*,
correctable answer.

Four documents, that's all:

| Artefact | File | What it describes |
|---|---|---|
| Fit Profile | `schemas/fit-profile.schema.json` | Body measurements, fit preferences, and real wear history — each value carrying its source and confidence |
| Cut Profile | `schemas/cut-profile.schema.json` | Finished garment measurements, intended ease, stretch, production tolerance, and who published it |
| Match Report | `schemas/match-report.schema.json` | The output: a size, alternatives, per-zone reasoning, and an honest confidence |
| Match Request | `schemas/match-request.schema.json` | What a shop sends to ask for a Match Report: which garment, at what level, and who is asking. Nothing about the person |

## What this project is **not**

- **Not a size-recommendation vendor.** The argument is ownership and portability, and it
  is lost the moment this turns into another silo.
- **Not an identity system.** The profile is kept in a vault the person chooses, and a report
  names neither the profile nor the person. The specification says what a vault has to guarantee
  (`spec/04-privacy.md`), not who the person is or how they sign in.
- **Not an application.** Nothing here is a vault, a wallet or an app a person is meant to use.
  The command line tool is a reference for checking the specification.
- **Not a body-scanning technology.** Measurements can come from a tape, a scan, an import, or an
  inference. The schema records *which*, and does not care how you got there.
- **Not a protocol.** A draft extension (`extensions/ucp/`) lets a shop point to a Cut Profile
  from an existing agentic commerce protocol. The data model does not depend on it, and works
  perfectly well over a plain HTTP API.
- **Not a size chart aggregator.** Those exist and they are the wrong abstraction: they describe
  what a brand calls a size, not how a garment is actually cut.

## Design commitments

1. **Every value declares its provenance.** A measurement taken with a tape, one typed in from
   memory, and one inferred from three returns are not the same fact, and the schema refuses to
   let them look the same. Same on the garment side: a profile published by the brand, by a
   marketplace seller, or by the community is marked as such.
2. **Cold start is a first-class case.** A profile with two declared preferences and no
   measurements must still produce something, with a confidence that says so out loud.
3. **The answer is explained and correctable.** "Take the 42" is not the deliverable.
   "The 42 is right at the chest, tight across the shoulders by about 1 cm, and you have kept two
   jackets in the past that were tight in the same place" is the deliverable.
4. **History is recorded as outcomes, not intentions.** What you kept, what you returned — and,
   through `kept_despite`, what was imperfect on a garment you kept anyway. The profile keeps
   that signal, in portable form.
5. **Minimum disclosure by default.** Sharing a profile is the exception. Sharing only the result
   of a computation is the norm, and the schema has a `disclosure_level` so the difference is
   explicit rather than a matter of good intentions.

## Quickstart

**Without Python.** Two builders write and validate a document in the browser, from tape
measurements: the [Cut Profile builder](https://agiofit.org/builder/cut-profile/) for a garment
laid flat, and the [Fit Profile builder](https://agiofit.org/builder/fit-profile/) for your own
body, which keeps nothing, not even a draft. [Try a comparison](https://agiofit.org/try/) then runs
the reference implementation, as published on PyPI, on those two files or on the examples, and
shows the exact report a shop would receive. Nothing is uploaded.

**With Python,** 3.10 or later. Install the package, download an example profile and an example
shirt, and compare them:

```bash
pip install agiofit
curl -O https://raw.githubusercontent.com/agiofit/agiofit/main/examples/profile-mature.json
curl -O https://raw.githubusercontent.com/agiofit/agiofit/main/examples/cut-shirt.json
python -m agiofit.cli profile-mature.json cut-shirt.json explained
```

What is printed is a Match Report: it recommends size 41 and gives a judgement for each zone. The
example profile asks for `result_only` unless told otherwise, so the command names `explained` to
show the per-zone reasoning.

With files made in the builders the command is the same:
`python -m agiofit.cli fit-profile.json shirts.cut-profile.json explained`.

In Windows PowerShell, write `curl.exe` instead of `curl`. If `pip` refuses to install outside a
virtual environment, make one first: `python3 -m venv .venv`, then `. .venv/bin/activate`.

The same from Python, in the folder with the two files:

```python
from agiofit import load_fit_profile, load_cut_profile, recommend

profile = load_fit_profile("profile-mature.json")
garment = load_cut_profile("cut-shirt.json")
report = recommend(profile, garment)

print(report.recommended_size, report.confidence)
for line in report.explanation:
    ease = "" if line.ease_cm is None else f" (ease {line.ease_cm:+.1f} cm)"
    print(f"  {line.zone}: {line.assessment}{ease}")
```

**To work on the code** or run the tests, install it from a clone of the repository instead:

```bash
git clone https://github.com/agiofit/agiofit
cd agiofit/reference
pip install -e ".[dev]"
pytest
```

## Repository layout

```
spec/        the normative prose — read 00-overview.md first
schemas/     JSON Schema 2020-12 definitions
examples/    valid documents, including a deliberately cold-start profile
reference/   Python reference implementation and tests
extensions/  drafts that connect the model to existing protocols
```

## Licensing

- Specification, schemas, examples and extension drafts: **CC BY 4.0** (`LICENSE-SPEC`)
- Reference implementation and scripts: **Apache License 2.0** (`LICENSE`, `NOTICE`)

Apache 2.0 is chosen deliberately: size recommendation is a patent-dense field, and the express
patent grant matters more here than it would elsewhere. Publishing the specification openly is
also intended as defensive prior art. This is not legal advice, and the licensing has not yet
been reviewed by a lawyer.

`LICENSING.md` explains both choices in full.

## Governance

See `GOVERNANCE.md`. Short version: a personal project today, with a stated intention to move to a
neutral home (a W3C Community Group is the likely candidate) once there is more than one
implementer.
