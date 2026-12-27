# Changes between versions

This file answers one question: you hold a document written for an earlier version, what do you
have to do about it.

It lists only changes that make a previously valid document invalid. New optional fields are not
listed, because nothing needs to be done about them. For the full history of what changed and
when, read the commits.

## From 0.2 to 0.3

This version changes what the schemas can refuse, so that two privacy rules hold for whoever
implements from the schemas alone, and does together the other changes to the format that had been
put off. A Cut Profile and a Match Request that were valid change only in the version they name,
unless a date in them was not one.

### Every document names the version it was written for

**What changed.** `schema_version` is `0.3.0`, and the schemas are served under
`https://agiofit.org/schemas/v0.3/`.

**What breaks.** Every document written for 0.2, which a consumer written for 0.3 refuses, as
`03-matching.md` asks (requirement 6).

**What to do.** In a Cut Profile or a Match Request, set `schema_version` to `0.3.0`. In a Fit
Profile, apply the changes below that concern it first. A Match Report is not migrated:
ask for a new one. The 0.2 schemas stay where they were, unchanged.

### The names of body measurements are now a closed list

**What changed.** The keys of `body.measurements` used to accept any lowercase word. They are now
the nine names defined in `01-fit-profile.md`, or a name beginning with `x_`.

**What breaks.** A Fit Profile carrying a measurement under any other key, `chest` or `hips` or
`wrist_circumference`, is no longer valid.

**What to do.** If the key was a spelling of a listed name, rename it. If the measurement has no
listed name, prefix it with `x_`, and change it in `never_share` too if it is there.

### `never_share` names measurements and layers, and nothing else

**What changed.** The entries of `disclosure_defaults.never_share` used to be any text. They are
now the names above, `x_` ones included, or one of the layers `body`, `preferences` and `history`.

**What breaks.** A Fit Profile whose list holds anything else. `chest` is the usual one: it is the
name of a zone, and the measurement is `chest_circumference`.

**What to do.** Write the name of the measurement. Check it rather than delete it: the entry was
keeping nothing back, and the person meant it to.

### A length is short or long

**What changed.** The verdicts of `zone_feedback` and the assessments of an explanation line had one
set of words, those of a girth. For `sleeve_length`, `inseam`, `rise`, `total_length` and
`foot_length` they are now `too_short`, `short`, `long` and `too_long`, with `right` or `as_cut` in
the middle as before. Every other zone keeps its words, the shoulders included.

**What to do.** In the history of a Fit Profile, on those five zones, `too_tight` becomes
`too_short`, `snug` becomes `short`, `roomy` becomes `long` and `too_loose` becomes `too_long`. If you
read reports, expect the new words there.

### Three smaller corrections to the Fit Profile

**What changed.** `units.mass` is gone: no value has a mass. A trait under `morphology` needs its
`source`, which the text already asked for, and it cannot be `tape_measured` or
`estimated_from_size_labels`. A `garment_ref.cut_profile_id` has the shape the identifier has in the
Cut Profile: at least eight characters, and no spaces.

**What to do.** Delete `units.mass`. Give each trait a `source`, `self_reported` if the person said
it. Correct the reference, or delete it if it is empty.

### A date is checked by its pattern

**What changed.** The dates of a Fit Profile, and `published_at` in a Cut Profile, always had to be a
date and a time as RFC 3339 writes them. A validator may read `format` as an annotation and check
nothing, so the schemas now say it with a pattern too.

**What to do.** Write the date in full, with the time and `Z` or an offset: `2026-03-14T18:00:00Z`.

### A Match Report carries only what its level allows

**What changed.** The schema now checks what `04-privacy.md` says of each level. At `result_only`
there is no `explanation`, `alternatives`, `based_on` or `improve_by`; at `explained` no `ease_cm`
and no `intended_ease_cm`; at `scoped` no `intended_ease_cm`. The `score` of an alternative, which
was always required, is required at `scoped` and `full` and refused at `explained`.

**What breaks.** A report that said more than its level, which was valid and unsafe. And every
report at `explained` with alternatives, because of the score.

**What to do.** If you produce reports, leave those fields out below the level that allows them. If
you read them, do not expect a `score` at `explained`: the alternatives are still in order, best
first, with those set aside at the end.

### Caveats, suggestions and reasons are codes

**What changed.** `caveats` and `improve_by` were lists of sentences. They are now lists of objects
with a `code` and, for some codes, the names it is about, all listed in `03-matching.md`. The `note` of
an alternative and of an explanation line is gone: in its place there is a `reason`, a code too. A
line whose `assessment` is `unknown` must have one, which says whether the garment or the profile
lacks the measurement, and no other line has it. At `result_only` a report can no longer say that
something was kept private.

**What breaks.** Every report with a caveat, a suggestion, a note or an `unknown`.

**What to do.** If you produce reports, write the codes, and put a code of your own under `x_`. If you
show them, keep a table from code to words in each language you serve.

### The zones of a Match Report are the shared list

**What changed.** `zone`, on an explanation line, used to accept any text. It now takes the sixteen
zone names, or a name beginning with `x_`, as in the other documents.

**What to do.** If you produce reports, write the zone name and nothing else in that field.

### `computed_at` is a day

**What changed.** `computed_at` used to be a date and a time. It is now a date, in UTC, such as
`2026-12-27`. Reports computed together for two verifiers used to carry the same second, by which
the two could tell that they were about one person.

**What to do.** If you produce reports, write the day and leave the time out. If you read them, do
not expect to put two reports of the same day in order.

### A size out of stock is named and said to be so

**What changed.** Nothing in the schemas, but `availability` in a Cut Profile was described as a way
to avoid proposing a size nobody can buy. The size that fits best is now named whether it is in
stock or not, with the caveat `size_out_of_stock` (`03-matching.md` says why).

**What to do.** If you show reports, show that caveat next to the size, with the alternatives.

### Every Match Report says that it is correctable

**What changed.** `correctable` was optional in the schema, while the text asked it of every
report. It is now required, and its only value is still `true`.

**What to do.** If you produce reports, always write it.

## From 0.1 to 0.2

The Match Request (`03-matching.md`) is new in this version, so there is no document of that kind
to migrate.

### Every document names the version it was written for

**What changed.** `schema_version` is `0.2.0`, and the schemas are served under
`https://agiofit.org/schemas/v0.2/`.

**What breaks.** Every document written for 0.1. While the major version is zero a change of minor
version is free to break (`03-matching.md`, requirement 6), so a consumer written for 0.2 refuses
a document that says `0.1.0` instead of reading it as if nothing had moved.

**What to do.** Apply the changes below that concern the document, then set `schema_version` to
`0.2.0`. In that order: the number says the rest has been done. The 0.1 schemas stay where they
were, unchanged, for documents that are not migrated.

### Measurement names are now a closed list

**What changed.** The keys of `finished_measurements` used to accept any lowercase word. They are
now the sixteen names defined in the specification, or a name beginning with `x_`.

**What breaks.** A profile carrying a measurement under any other key, `chest` or `torace` or
`chestWidth`, is no longer valid.

**What to do.** If the key was a spelling of a standard name, rename it. If the measurement has no
standard name, prefix it with `x_` and it stays valid. Do not drop the measurement: a consumer
that cannot use it will now say so, which is more useful than its absence.

### Zone names are now a closed list

**What changed.** `critical_zones` and the keys of `intended_ease` used to accept any lowercase
word. They now accept the sixteen zone names, or a name beginning with `x_`.

**What breaks.** `shoulder` instead of `shoulders` is no longer valid. So is an `intended_ease`
keyed by garment measurement names: the field is keyed by zone, so `chest` and not `chest_width`.

**What to do.** Correct the spelling, or move to the zone name. The two vocabularies are separate
on purpose: zones are where fit is judged, measurement names are what was physically measured.

### `provenance.verified` is gone

**What changed.** The boolean is removed. `verification_method` stays, and now carries the whole
of what is being claimed.

**What breaks.** A profile with `verified` in its provenance is no longer valid.

**What to do.** Delete the flag and say in `verification_method` what was actually done, if
anything was. A remeasure by a second person, a sample of units checked against the production
tolerance, and a claim that the file really comes from the brand are three different things, and
one true or false could not tell them apart. Nothing in this version can confirm any of them
either, so a sentence a reader can judge is worth more than a flag a reader has to trust.

### `gtin` moved into the size, and became `gtins`

**What changed.** The optional `gtin` at the root is gone. Each size may instead carry `gtins`, a
list of trade item numbers, each 8, 12, 13 or 14 digits.

**What breaks.** A profile with a root-level `gtin` is no longer valid.

**What to do.** Move each number to the size it belongs to. A single number at the root could not
say which of the sizes it identified, because GS1 requires a distinct GTIN for every sellable
combination of style, colour and size, while one Cut Profile describes several sizes at once and
normally holds for every colour the cut is made in. That is also why the field is a list: one cut
in three colours has three trade item numbers for the same size.

The check digit is not verified. The constraint here is on length and on digits only.

### `cut_profile_id` must look like an identifier

**What changed.** The field used to accept any string, including an empty one. It now has to be
at least eight characters long and carry no whitespace at all. The same applies to the
`cut_profile_id` inside `derived_from`, which is a reference to nothing if it is empty.

**What to do.** Give the document a real identifier. A readable key, a UUID and a URL are all
fine; what is rejected is an empty string, a placeholder of one or two characters, and anything
with a space or a line break in it, because an identifier travels through URLs, logs and command
lines where those do not survive.

Changing the identifier of a document that is already published breaks the link from any Match
Report that cites it. If that has happened, the new document supersedes the old one, and
`derived_from` is the field that says so.

### A size must carry at least one measurement

**What changed.** `finished_measurements` used to accept an empty object.

**What breaks.** A size listed with no measurements at all is no longer valid.

**What to do.** Remove the size from the document. There is nothing in it to correct: a size with
no measurements cannot be recommended by anyone, and listing it only asserts that the size exists,
which the document is not for. Add it back when it has been measured.

### `measurement_method` has two values instead of four

**What changed.** `iso_8559` and `brand_defined` were removed. Only `flat_laid` and
`circumference` remain.

**What breaks.** A profile declaring either of the removed values is no longer valid.

**What to do.** If you know where the tape went, say so: it was either taken flat across the
garment or all the way round, and there is no third thing it could have been. If you do not know,
measure again. This is deliberately the only case in this file where the answer is to redo work
rather than to edit a file, and the reason is that no correct edit exists: a number that may or
may not be half a circumference cannot be used by anyone, and guessing between the two is the one
mistake this field exists to prevent.

`iso_8559` was removed because it is a standard for measuring bodies rather than garments. It
remains a legitimate value for the `method` of a body measurement in a Fit Profile, where it says
which definition was followed. `brand_defined` was removed because it named a method no reader
could ever learn, which made it indistinguishable from not knowing.
