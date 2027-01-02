# Matching and explanation

Schemas: `schemas/match-report.schema.json`, `schemas/match-request.schema.json` · Reference:
`reference/agiofit/match.py`

The algorithm is **not normative**. Any implementer is free to do better, and most will. What is
normative is the *shape of the answer*.

## Normative requirements

1. A match report MUST expose a `confidence`.
2. `recommended_size` MAY be `null`. "I do not know enough" is a valid and sometimes correct
   answer, and the schema makes it expressible so implementations are not forced to guess.
3. A report MUST be correctable and MUST carry `correctable: true`, so that whoever shows it is
   told. The correction SHOULD flow back into the profile as a new `wear_outcome`.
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

Whether a size is in stock is not weighed. An implementation SHOULD name the size that fits best and
say, with `size_out_of_stock`, that it cannot be bought now, rather than name the next one: a garment
that says one size after another is out of stock would otherwise read from the answers which size
is best and which comes second, and know the body closer than either tells (`04-privacy.md`, What a
size gives away). The person sees the alternatives and can choose.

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
ceiling when the measurements used were estimated from size labels (see *Cold start*), under the
same ceiling when the zones compared had only a generic ease band, and under it again when the size
it names does not fit somewhere (see below for both).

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
it is a guess about how the garment is meant to fit, so it rules nothing out by itself: a dress with
2 cm of ease at the hips is an ordinary dress, and the generic band of a girth starts at 6. A size
outside such a band is named with no more confidence than a cold start may claim, `caveats` says
why, and the zone is called snug or roomy, or short or long, and not too much of either. The
exception needs no band: a garment smaller than the body, beyond the tolerances and what the fabric
gives, is too tight, and at a critical zone it is ruled out where the garment says how its fabric
gives.

A size inside such a band is no better known. The band of a girth is 14 cm wide, about three
sizes, so more than one can fall inside it, and the one named is not always the one the designer
meant: a coat cut with 19 cm of ease at the chest, an ordinary coat, came out two sizes too small.
The ceiling of a cold start therefore holds here in the same proportion as for measurements
estimated from labels. An answer judged on generic bands alone claims at most 0.40, and one goes
above it only through the zones judged on an ease the garment gives or its category has, critical
zones weighing three times as much. A garment that gives an `intended_ease` for every zone compared
is never held to it.

Sizes inside every band score the same, whatever the band. The reference implementation names the
smallest of them, and lists the others after it from the smaller to the larger. The order in which
a garment lists its sizes says nothing about how they fit, and does not change the answer.

The chest of outerwear has a guess of its own, 12 to 24 cm, under the same ceiling. Nine coats,
parkas and down jackets whose makers publish both the garment and the chest it is cut for had from
10 to 34 cm of ease there, and the middle half of them from 11 to 23. No band names the right size
for all of them: on their middle sizes the generic one was two or more sizes off one time in three,
this one one time in eight.

So has the chest of knitwear, 8 to 24 cm. Twenty sweaters and cardigans had from 1 to 22 cm there,
and no other band named their sizes reliably better. It used to be a band of the category, which
can rule a size out: with a fabric that does not stretch, eight of the twenty were refused to the
very person they are cut for when only one size was there to judge. A coat or a sweater says how
much ease it is meant to have, or its answer stays a weak one.

A sweatshirt is judged with them, not with T-shirts. Twenty-two sweatshirts and hoodies had from 2.5
to 28 cm at the chest, and the middle half of them from 9 to 21. On this guess they are named right
45 times in 100. On that of T-shirts they would be 10 times in 100, and too small nearly all the
others.

And so has the chest of tops, 0 to 8 cm. Eighteen T-shirts and tank tops had from 10 cm less than
the body to 14 more, and the middle half of them from 1 to 10. The generic band named the right size
one time in five, and mostly too large a one when it did not; this one does so one time in two. It
is the guess of a knitted fabric. A top whose fabric is said not to stretch is a blouse before it is
a T-shirt, cut with the ease of a shirt, and is judged on the generic band. One that says nothing of
its fabric is taken for a T-shirt. Seven polo shirts had from 2.5 to 10.5 cm, and this guess names
them right one time in two as well.

A jacket has a band of its category, 4 to 16 cm at the chest. Nineteen jackets and blazers had from
2 to 26 cm, and the middle half of them from 4 to 10. The band used to start at 10, and named the
right size one time in seven; from 4 it does so in more than half the cases, and nine times in ten
within one size.

The waist of trousers and skirts has one too, 2 to 6 cm. Ten pairs of trousers had from 3 to 8 cm
over the waist they are cut for, and six skirts from 2.5 to 6. At 1 to 4, as the band used to be,
the trousers were named right one time in four, and mostly too small when they were not; now one
time in two. The skirts go from two times in three to three in four. The band stays under what most
makers publish on purpose: their waist is often the natural one, and trousers are compared with the
waist where the person wears them, which can be wider.

Jeans stay close to trousers and start a centimetre lower, with 1 to 5 cm at the waist and 3 to 12
at the hips. Of sixteen pairs, the rigid ones and those with little elastane had from 1 cm less than
the waist they are sold for to 8 more, and from 2 to 8 at the hips. The waist used to go from 0 to
3, and one pair in four was called too large for the very person it is cut for; the hips had no band
but the generic one. Jeans meant to stretch over the body, with hips up to 10 cm narrower, are only
judged right when they give their `intended_ease`.

A shirt has 8 to 22 cm at the chest. Twelve of fifteen had from 10 to 18, for the middle of the
size; the band used to start at 10, and at the upper end of a size it named the next one. Extra slim
shirts have about 3 and are refused unless they give their `intended_ease`. The collar has 1 to
2.5 cm, or 1 to 5 where `size_system` is `alpha`: a collar sold by its own number follows one neck,
and that of a shirt sold S to XL closes every neck of its size. Five of those had from 3.5 to 5 cm.

A sleeve or a leg that is short by design is not compared at all. Against a whole arm or a whole
leg it could only come out too short, by the length its designer left off: shorts with an inseam of
22 cm were too short by 59, and named only as the closest there was, for a person they fitted.
The reference implementation leaves out a `sleeve_length` or an `inseam` that stays under 50 cm in
every size, a limit chosen and not measured, and says so in `garment_measurements_not_used`. A
garment that gives an `intended_ease` for the zone, or names it critical, has said how long it is
meant to be there, and is compared as any other.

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
at 0.95 reads as the better size, while the 41, whose own score is in `recommended_score`, scored
1.00. It travels at `scoped` and `full` only: it is computed from the same distances as the ease, and
below those levels it would give them back (`04-privacy.md`). At `explained` an alternative is a
label, with a `reason` when it was not a candidate.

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

## Caveats and reasons

What a report says about itself, beyond its numbers and its judgements, it says in codes: the
`caveats`, the suggestions of `improve_by`, the `reason` a size was set aside, and the `reason` a line
of the explanation has no judgement. The shape is an object with a `code` and, for some codes, one
list of names:

```json
{ "code": "zones_not_published", "zones": ["sleeve_length", "waist"] }
```

There is no sentence in a report, not even beside a code. Whoever shows a report to a person MUST
say in words what its codes mean, in a language the person reads. A sentence could be shown in one
language only, could not be told from another except by reading it, and could say what the level
leaves out of the fields, "the collar has 2 cm of ease", with no schema to notice.

A code that is not in these tables goes under the `x_` prefix, and may carry `zones`, `measurements`
or `size_labels`. A consumer that meets one it does not know SHOULD say that the report has a caveat
it cannot read, rather than drop it. A producer MUST NOT write into the name of a code, or into the
names it carries, anything the level leaves out: a measurement of the person, an ease or a score
below `scoped`, the band of a zone below `full`.

In the tables, *the size* is the one in `recommended_size`.

### Caveats: why no size is named, or where it comes from

| Code | What it says | Names |
|---|---|---|
| `no_size_low_signal` | What is known is not enough to name a size. | |
| `no_size_all_returned` | The person has sent back every size of this garment. | |
| `no_size_history_returned` | Past purchases point only to sizes of this garment that the person has sent back. | |
| `no_size_fits` | No size fits, for the reasons given: those of the table of sizes set aside, `already_returned` excluded. | `reasons` |
| `no_history_for_brand` | There is nothing to compare, and no past purchase of this brand and category to go by. | |
| `no_history_for_garment` | The same for a garment that names no brand, where only a purchase of this very garment would count. | |
| `history_other_size_system` | There are past purchases, labelled in another size system, and they were not used. | |

### Caveats: how far to trust the size

| Code | What it says | Names |
|---|---|---|
| `low_confidence` | The answer is a starting point. | |
| `history_only` | The size comes from past purchases alone. | |
| `measurements_estimated` | Some body measurements were estimated from size labels, and the confidence is capped for it. | |
| `closest_size_only` | The size is clearly too tight or too loose somewhere: it is the closest, not one that fits. | |
| `outside_generic_ease` | The size is outside a generic band at a zone nobody gave an ease for. It may be meant to fit that way. | |
| `critical_zone_off` | The size is a little tight or loose at a critical zone, and no other size comes closer there. | |
| `returned_sizes_removed` | The person has sent these sizes of this garment back, and they were not candidates. | `size_labels` |
| `size_out_of_stock` | The garment says that the size is out of stock. | |

### Caveats: what the garment leaves unsaid

| Code | What it says | Names |
|---|---|---|
| `garment_without_measurements` | The garment publishes no measurements. | |
| `critical_zones_not_published` | The garment does not publish the measurement of these critical zones, and they were not judged. | `zones` |
| `zones_not_published` | The same for zones that are not critical. | `zones` |
| `sizes_incomplete` | These sizes leave out a measurement that decides the fit and that others publish. They were not candidates. | `size_labels` |
| `intended_ease_missing` | The garment does not give an ease for every zone compared, and a default was used. | |
| `intended_ease_reversed` | The ease the garment gives for these zones has a minimum above its maximum, and was not used. | `zones` |
| `stretch_missing` | The garment does not say how its fabric stretches, and was judged as rigid. | |
| `tolerance_missing` | The garment gives no production tolerance, and 1 cm was assumed. | |
| `duplicate_size_labels` | The garment uses these labels for more than one size, so the label does not say which. | `size_labels` |

### Caveats: what the profile leaves unsaid, or keeps private

| Code | What it says | Names |
|---|---|---|
| `profile_without_usable_measurements` | The profile has no measurement this garment can be compared with. | |
| `profile_measurements_missing` | The profile lacks a measurement for some zone. Which one is said only by the explanation. | |
| `profile_measurements_unknown` | The profile has measurements under names the implementation does not know. From `explained` up. | `measurements` |
| `zones_kept_private` | Some zones are left out of the explanation at the person's request. From `explained` up. | |
| `reasons_kept_private` | Some of the reasoning is left out at the person's request. From `explained` up. | |

### Caveats: what the implementation cannot use

| Code | What it says | Names |
|---|---|---|
| `garment_measurements_not_used` | The garment publishes these measurements and the implementation does not use them. | `measurements` |
| `intended_ease_not_used` | The garment gives an ease for these zones and the implementation does not judge them. | `zones` |
| `critical_zones_not_supported` | These zones are critical here and the implementation cannot judge them. | `zones` |
| `no_critical_zones_for_category` | The implementation has no critical zones for this category, and weighed every zone the same. | |
| `profile_version_newer` | The Fit Profile is of a newer patch, and what was added since was ignored. | |
| `garment_version_newer` | The same for the Cut Profile. | |

### Suggestions

| Code | What it asks | Names |
|---|---|---|
| `add_measurements` | Add these body measurements to the profile. | `measurements` |
| `remeasure` | Take these again with a tape: the profile has them from memory or from size labels. | `measurements` |
| `record_outcomes` | Record how past garments fitted. | |

### Why a size was set aside

The `reason` of an alternative that was not a candidate. One that was has none.

| Code | What it says |
|---|---|
| `already_returned` | The person has sent this size of this garment back. |
| `too_tight_to_alter` | It is too tight at a critical zone, where a seam cannot be let out. |
| `outside_person_limit` | It is outside a limit the person has set. |
| `not_measured` | It leaves out a measurement that decides the fit and that other sizes publish. |

### Why a zone has no judgement

The `reason` of an explanation line whose `assessment` is `unknown`, which MUST have one. The three do
not ask the same thing of anyone: the first is the garment's to correct, the second the person's.

| Code | What it says |
|---|---|
| `garment_not_measured` | The garment does not publish this measurement. |
| `body_not_measured` | The profile does not have it. |
| `from_history` | No zone was compared: the size comes from past purchases. |

With no zone compared at all, the reference implementation gives one line for `overall`, with the
reason that holds.
