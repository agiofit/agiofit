# Matching and explanation

Schemas: `schemas/match-report.schema.json`, `schemas/match-request.schema.json` · Reference:
`reference/agiofit/match.py`

The algorithm is **not normative**. Any implementer is free to do better, and most will. What is
normative is the *shape of the answer*.

## Normative requirements

1. A match report MUST expose a `confidence`.
2. `recommended_size` MAY be `null`. "I do not know enough" is a valid and sometimes correct
   answer, and the schema makes it expressible so implementations are not forced to guess.
3. A report MUST be correctable, and the correction SHOULD flow back into the profile as a
   new `wear_outcome`.
4. When a consumer falls back on defaults instead of published garment data, it MUST say so in
   `caveats` and MUST lower `confidence`.
5. `improve_by` SHOULD be populated whenever confidence is below the implementation's own
   threshold. A person who is told what is missing can fix it; a person given a bare low number
   cannot. The suggestions are for the person, and at `result_only` they stay with them
   (`04-privacy.md`).
6. A consumer MUST NOT produce a match report from a document written to a schema version it
   cannot read. Refusing is the only honest response: across such a version fields move and
   disappear, so reading the document anyway means looking for values where they no longer are and
   answering from whatever happens to be found, which produces a confident answer built on the
   wrong numbers. Which versions can be read across is decided by the version itself: while the
   major version is `0`, a change of minor version is free to break and MUST be treated as
   unreadable; from `1.0` onwards the major version is the line. A newer patch MAY be read, and
   the consumer SHOULD say in `caveats` that part of the document was ignored.
7. When a consumer cannot evaluate a zone that has been named — by the garment in
   `critical_zones` or `intended_ease`, or by the consumer's own category defaults — it MUST name
   that zone in `caveats`, and the absence MUST NOT raise `confidence`. A consumer that has no
   critical zones for a category MUST say so rather than treat the empty set as coverage of
   everything. A zone that was never looked at is not a zone that fitted, and an answer that
   skipped the most important measurement must not score like one that checked it. When what is
   missing is a measurement of the person's, the zone MAY be named only where an explanation is
   sent: at `result_only` its name would tell the verifier what the profile lacks.

## The Match Request

A Match Request is what a verifier sends to ask for a Match Report: which garment, at what level,
and who is asking. It is a document, not a protocol. How it reaches a vault, and how the report
gets back, is not said here.

| Field | Required | What it says |
|---|---|---|
| `schema_version` | yes | The version the request is written for. |
| `cut_profile_id` | yes | The Cut Profile to match against, by its own identifier. |
| `cut_profile_uri` | no | Where the Cut Profile can be fetched, when it does not travel with the request. |
| `verifier.name` | yes | Who is asking, in words the person is shown. At most 120 characters. |
| `verifier.uri` | no | The verifier's own address. |
| `disclosure_level` | no | The level asked. When absent, the person's default (`04-privacy.md`, `AC3`). |
| `justification` | for `full` | Why that level is needed, in words the person is shown. At most 500 characters. |

Both addresses are `https`, with no credentials, no query and no fragment. The schema is closed:
a request carries these fields and no others. It has no identifier of its own, because a report
would have to repeat it and pairing an answer with its request is the channel's business; and it
carries no Cut Profile, which is fetched or handed over beside it.

**MR1.** A Match Request names one Cut Profile by its `cut_profile_id`. A vault MUST answer about
a document that carries that identifier, and MUST decline when the one it was given or fetched
carries another.

**MR2.** A request for `full` MUST carry a `justification`. A vault MUST decline one that does
not, and MUST NOT answer at `full` a request that asked for less.

**MR3.** This one binds the verifier. A verifier MUST send the same Match Request to every person
it asks about one garment, at one level, with one justification, and MUST NOT put into any field,
text or address, a customer, account or session identifier, or anything else that differs from
one person to the next. A vault cannot tell whether a request it received is the one others
received, and is not asked to: it is bound by `MR6` instead.

**MR4.** `verifier` is what the verifier says of itself, not proof of who it is. A vault MUST show
it to the person as a claim.

**MR5.** The answer to a Match Request is a Match Report or nothing (`04-privacy.md`, `AC2`).

**MR6.** A vault treats what a request says as something to show the person and nothing more. It
MUST NOT copy any text or address from a request into a report, and MUST NOT fetch
`cut_profile_uri`, or contact any address a request names, before the person has authorised that
request.

`MR3` is checked in two ways that should not be mistaken for each other. The schema says whether
a request has the right shape: no field it does not name, addresses in the form allowed, text
within its length. Any validator can do that, and a valid request has passed nothing more.
Whether a verifier sends the same request to everyone is a fact about the verifier, and shows
only when requests received by different people for the same garment are compared. A request can
pass the first check and break the requirement.

The reference implementation answers a request with `answer()`. The authorisation it takes is an
input: it applies it, and does not show that a person gave it (`00-overview.md`).

## The reference approach, in outline

Per candidate size, per zone where both sides have data:

    garment = published_measurement
              × 2 if flat-laid and the zone is a girth
    ease    = garment − body_measurement
    give    = garment × usable_stretch, for girths other than the collar
    band    = intended_ease (or a category default)
              + preference shift
              + learned offset from history

Ease outside the band is penalised in proportion to the distance, divided by a scale derived from
the measurement and production tolerances — so a garment with sloppy tolerances is judged more
loosely, which is the honest outcome. Critical zones carry triple weight, and being too tight in a
critical zone is penalised more heavily than being too loose, because a shoulder seam cannot be let
out.

A garment is measured without stretching it (`02-cut-profile.md`), and its ease is taken the same
way. What the fabric gives is room for a garment tighter than it was meant to be, so it is added to
the tolerances on the tight side only, and it never makes a garment looser: the same shirt in a
stretch cloth and in a rigid one is the same size on the person it fits. A collar, closed by a
button on a band made not to give, takes nothing from the fabric.

A score is a mean over the zones a size was compared on, so a size measured at fewer places could
score better for it. A size that publishes only some of the critical zones another size of the same
garment publishes is not a candidate, and `caveats` names it, at every level, because what it
leaves out is the garment's and not the person's. Where no size publishes a critical zone, every
zone counts. The size set aside might have been the better one, so beside it the margin between the
best size and the next adds nothing to the confidence.

An entry of `sizes` whose label reads like another's, spaces and capitals aside, and whose
measurements are the same is the same size written twice, and counts once. With other measurements
it is another garment under the same label, and `caveats` says that the label does not identify a
single size.

Every tolerance is read in the unit of its own measurement, and on the same girth: the tolerance
of a flat-laid width is doubled with the width. A body measurement that declares none is not taken
as exact: the reference assumes the wide end of what its kind of measurement usually carries,
1.5 cm for a tape or a scan and 3 cm for anything else, so that leaving the field out never makes a
measurement look more precise than the usual one of its kind.

Eight details worth stealing:

- **Learned offsets go where the history says the garment was wrong.** An outcome that carries
  `zone_feedback` moves only the zones it names, each in the direction of its verdict, and a
  verdict on `overall` covers the zones not named one by one. That holds whatever the garment was
  returned for: one of the wrong shape says which way it was wrong only there. Only an outcome
  that says too small or too large and does not say where moves every zone, by the scale below. A
  kept garment moves nothing: it records what was accepted.
- **What was accepted counts for less next time.** When a kept garment lists a zone in
  `kept_despite` and the same entry's `zone_feedback` says which way that zone was off, a later
  miss in that direction, on that zone, in the same category, counts half as much when sizes are
  compared, whatever the brand: the compromise is the person's, not the brand's. The judgement in
  the report is not softened, so a waist that is too loose is still reported as too loose. A zone
  listed without a verdict of its own says what was tolerated but not which way, and teaches
  nothing.
- **Learned offsets and preferences are scaled per zone.** A brand that runs small runs small in
  the torso. Shifting a collar by the same number of centimetres turns a useful correction into a
  wrong answer, since a centimetre at the neck is an entire size, and a stated preference is no
  different: a relaxed collar is about a size larger, not four.
- **Same-brand history counts double.** Sizing drift is overwhelmingly brand-specific.
- **The same outcome counts once.** An entry identical to another in everything but `source` and
  `import_ref`, with its date read as a moment, is the same event written twice, and counts once.
- **On a girth, a recent outcome outweighs an old one.** Next to the others, an outcome weighs
  1.5 / (1.5 + 1 cm for every full year since it happened), the drift the measurements are aged
  by. On a length, which an adult does not grow out of, every outcome weighs the same.
- **The same model needs no category.** A history entry without a category still counts when its
  `brand` and `style_id` match the garment's, which makes it the same model; any other entry
  without one is left out rather than guessed.
- **One preference decides each zone.** A preference about the zone itself wins over one about
  the garment overall; between two at the same level the declared one wins over the inferred
  one, and then the more recent. Preferences are never added together, so a repeated import
  counts once.

## Cold start

With no body measurements, the reference implementation falls back to same-brand purchase history
and derives a size from labels and outcomes, capped at 0.40 confidence.

It deliberately refuses to do this across brands. A size label from one brand says close to nothing
about another's, and pretending otherwise is precisely how size charts earned their reputation. A
garment that names no brand shares it with nothing: two missing brands are not one brand. What can
still be used is a past purchase of the same Cut Profile, joined by its `cut_profile_id`, whose
labels are the garment's own.

A size already returned for this very garment is left out here as it is where there are
measurements. When past purchases point to nothing else, no size is named.

The same ceiling holds when the evidence is the same. A body measurement whose `source` is
`estimated_from_size_labels` is a size label written down as a measurement, and if it could lift
an answer past 0.40, the refusal above would be undone one step removed. Above the ceiling, the
reference implementation earns confidence only through the measurements used that are not label
estimates, critical zones weighing three times as much, as they do when a size is chosen, and it
says so in `caveats` whenever the ceiling lowers an answer. Other sources are left as they are: a
measurement inferred from history can come from the finished measurements of garments that were
kept, which are centimetres, not labels.

## Confidence

Confidence is a producer's own estimate, not a probability. The reference implementation combines
zone coverage, coverage of *critical* zones specifically, the quality of the measurement sources,
the margin between the best size and the runner-up, and the volume of relevant history, under a
ceiling when the measurements used were estimated from size labels (see *Cold start*), and under
the same ceiling when the size it names does not fit somewhere (see below).

Critical zone coverage counts every critical zone the consumer knows about, including the ones it
could not reach: a zone with no mapping, and a zone whose measurement the garment never published,
both stay in the denominator. Leaving them out is what lets a document score better for saying
less, and requirement 7 exists to forbid it.

Zone coverage is counted the same way, over the zones the garment was expected to publish: the
ones the garment names, the ones the category defaults name, and, for the categories the reference
implementation has a list for, the zones a garment of that kind has. A zone the garment does not
publish stays in the denominator and is named in `caveats` at every level, critical or not. A
zone the category does not have is not expected: a shirt is not marked down for its inseam.

Falling back on a category default costs a share, not a count: 0.15 when every zone compared was
judged against a default band, and in proportion when only some were, whatever the number of
sizes. A band belongs to the document, so the same missing band costs a garment of four sizes what
it costs a garment of one, and publishing fewer measurements does not make it cheaper.

Where the category has no default of its own for a zone either, the reference implementation falls
back on a generic band, chosen for no garment in particular. It helps to tell two sizes apart, and
it is a guess about how the garment is meant to fit, so it rules nothing out by itself: a skirt with
2 cm of ease at the waist is an ordinary skirt, and the generic band of a girth starts at 6. A size
outside such a band is named with no more confidence than a cold start may claim, `caveats` says
why, and the zone is called snug or roomy, not too tight or too loose. The exception needs no band:
a garment smaller than the body, beyond the tolerances and what the fabric gives, is too tight, and
at a critical zone it is ruled out where the garment says how its fabric gives.

The quality of the measurements is judged on the ones this garment uses, critical zones weighing
three times as much, as they do when a size is chosen: a measurement no garment of this kind reads
cannot raise or lower the answer. Each counts for its source, the producer's own confidence and its
precision. One that declares no `confidence` counts for its source alone, whose weight already says
how far that kind of measurement is trusted. A tolerance wider than the usual one for its source
lowers that precision in proportion, so a tape measurement declared within 3 cm counts like a
remembered one within 3, and a girth loses 1 cm of precision for every full year since it was taken,
while the lengths of an adult do not. Age changes how far an answer can be trusted, not the
judgement of any zone. The reference implementation reads a date as RFC 3339 writes it, and one it
reads and cannot read stops the answer, with an error naming the field: an age of none would be the
most favourable guess, and still a guess.

The volume of history is judged the same way, zone by zone with critical zones triple, and an
outcome counts for less on a girth as it ages, as a measurement does. Outcomes of one age keep
the judgement they gave: only next to a more recent one does an old outcome say less.

An answer is held to its own explanation. A size the reference implementation judges too tight at
a critical zone, where a seam cannot be let out, is not a candidate: like a size already returned,
it comes back among the alternatives with the reason, and when every size is, no size is named and
`caveats` says why. A size it does name while judging it too tight or too loose somewhere is named
as the closest there is, with no more confidence than a cold start may claim, and `caveats` says so
at every level, without naming the zone. A flaw the person has already kept a garment despite, in
that direction, counts against neither. Nor does an inseam that is too long, which a hem shortens:
the explanation says so, and the answer is no less sure. One that is too short counts, since there
is nothing to let down.

A constraint the person declared, a preference at `strength` 1 with `source` `declared`, is held
the same way: a size the reference implementation judges too tight where the preference rules out
tight, or too loose where it rules out loose, is not a candidate either. A relaxed or oversized fit
rules out tight, a fitted or very fitted one loose, and a regular fit both. A garment the person
kept despite such a flaw does not excuse it: the constraint is what they say now. Inferred from
history, or with no `strength` written, a preference is a taste, and only moves the ease band.

A size judged only snug or roomy is no less sure either, but the person may be at the end of what
the garment is made in, and the choice among its sizes is then at its surest. Where that happens at
a critical zone, and no other size of the garment comes closer there, `caveats` says so at every
level, without naming the zone. A flaw the person has kept a garment despite and a leg that is too
long are left out here too, and so is a zone judged on a generic band.

Each of these reasons is kept back from a report when it speaks about a layer the person lists in
`never_share` (`04-privacy.md`): the sizes are judged against the body, a constraint is a
preference, and a size already returned is history. The same holds when it rests only on a
measurement the person lists there. Keeping the reason back does not change the answer, and the
verifier is not told why.

With no size named, `confidence` says how sure the producer is of the comparison that led there,
not of a size, and `caveats` says why, unless the reason speaks about something the person keeps to
themselves. The reference implementation keeps the confidence it computed for the closest size: no
size at 0.83 is a confident "none of these fits", where not enough signal is a confidence below
0.25.

`score`, on an alternative, says how well that size meets its ease bands, from 0 to 1. It is not a
confidence, and a consumer MUST NOT present it as one: next to a recommended 41 at 0.84, a 42 shown
at 0.95 reads as the better size, while the 41, whose own score the report does not carry, scored
1.00.

A consumer MUST NOT present a confidence from another implementation as comparable to its own.

## What an answer rests on

`based_on` counts what an answer used, not what the profile holds. A count of the profile would tell
the verifier how full it is, at every level, and not what the answer rests on: for a shirt compared
on five measurements and decided by two preferences, the example profile holds eight and four, among
them the inseam and a preference about trousers. The reference implementation counts the body
measurements a garment was compared on, the preferences that decided a zone it compared, and the
past purchases it read, each event once. A cold start rests on the purchases it was derived from,
all of the garment's brand or of the garment itself, and counts only those. Nothing the person lists
in `never_share` is counted (`04-privacy.md`).

## Caveats and notes

`caveats` and the notes on alternatives and explanation lines are written for people. Their wording
is not part of the shape of the answer and changes between implementations and versions, so a
consumer SHOULD NOT read them as codes.
