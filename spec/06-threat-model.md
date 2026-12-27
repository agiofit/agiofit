# Threat model

A portable profile is also a portable target. This document answers open question 7 far enough to
design a format: who attacks a fit profile, what they can infer, what the data model already
blocks, and what it honestly does not. It is a threat model of the *data model* — not a security
audit of any particular vault, wallet or transport, which are out of scope here as everywhere else
in this specification.

## The asset

The dangerous part of a Fit Profile is not today's measurements. It is the history. A time series
of body measurements, correction events and `kept_despite` records reads like a diary written in
centimetres: pregnancy, rapid weight change, illness, treatment, an eating disorder. The same
history layer this specification treats as its most valuable signal is also its most sensitive
content, and both facts have to be designed for at once.

The format keeps only the latest value of each measurement (`01-fit-profile.md`), so a series of
earlier values exists only where someone keeps one: a vault, or anyone who has received the profile
or its reports over time. The outcomes, correction events and `kept_despite` records of the history
layer do travel with the profile, because matching needs them.

A related legal note extends `04-privacy.md`: measurements captured by tape are ordinary personal
data, but *inferences drawn from their trajectory* can land in special categories — health,
pregnancy — regardless of how innocently each individual value was collected. Aggregation changes
the legal character of the data, not only the privacy risk.

## Adversaries

**The curious verifier.** A shop that receives match reports and wants more than a size. The
subtraction is closed (`04-privacy.md`), but it is not the only attack:

- *Crafted garments.* A verifier can write the Cut Profile it asks about, and the size that comes
  back places the body on one step of its size run. With sizes one centimetre of chest apart and
  an ease band as narrow, one answer at `result_only` is a tape measure, and the document is
  valid. A measurement the person lists in `never_share` counts only to a step about as wide as an
  ordinary size, so no garment reads it finer than that (`04-privacy.md`, What a size gives away).
  For the others no serialisation rule prevents this: only the vault's right to refuse can, and it
  has to be used on the garment, not only on the number of questions.
- *Triangulation by repeated queries.* With garments whose sizes look ordinary it takes more
  answers. Each one narrows the interval the one before left: two garments in 4 cm steps, offset
  by half a step, place a chest within 2 cm, and four within 1 cm.
- *Scores.* The `score` of an alternative is computed from the same distances as the ease. Where a
  garment is compared at a single zone, the scores can give the body measurement back, or its step
  when it is in `never_share`. They travel only where the ease does, from `scoped` up.
- *Reports from another implementation.* A rule that lives in prose protects only the people whose
  software was written by someone who read it. What each level may carry is in the schema of the
  Match Report, so that a vault, or whoever checks one, can refuse a report that says too much
  before it leaves, and a report says what it has to say in codes, where a sentence could have held
  a measurement no schema would see. What a producer writes into a name of its own, under `x_`, is
  still out of its reach.
- *Metadata side channels.* `based_on` and `improve_by` describe the profile. A non-zero
  `brand_specific_history_signals` tells the verifier the person has bought this brand before, an
  `improve_by` entry naming `arm_length` reveals which measurements exist and how good they are,
  and the same counts and suggestions reaching several verifiers let them recognise one person.
  Neither field travels at `result_only` (`04-privacy.md`); from `explained` up both do, and a
  person choosing that level is choosing to say this much.

**The vault operator.** Whoever runs the vault sees everything, always. No disclosure level
protects against the party doing the computing. This is open question 1 viewed from the security
side, and it is the strongest argument for vaults the person controls directly. A local vault has
no operator at all. For a hosted one, `04-privacy.md` says what the operator may do with a profile
(`HV2`), what deleting it means (`HV3`), and keeps profiles trivially exportable (`CU1`), so that
leaving a bad operator is an afternoon, not a hostage negotiation.

**The report aggregator.** Match reports are individually innocuous and collectively a trajectory.
A party that collects reports across shops and time — an analytics SDK, an advertising broker, a
marketplace — can reconstruct the trend the profile never disclosed. Consequence for v0.2: reports
MUST NOT carry identifiers that are stable across verifiers, and SHOULD NOT carry any identifier
the verifier does not need for correction handling.

**The person with the device.** A partner, parent or employer with access to the phone reads the
profile with no attack at all. This is the least technical adversary and the most common one.
Mitigation is almost entirely outside a data model's reach — device security, wallet
authentication — but the model can refuse to make it worse: nothing in the format should require
keeping history that the person wants deleted, and per-source deletion via `import_ref` exists
precisely so that removal is one action, not an audit. The builder on agiofit.org that helps a
person write a profile keeps no draft for this reason: measurements left in a browser are read
by whoever uses it next. It sends nothing, and the file it gives is the person's to keep where
they choose.

**The over-permissioned consumer.** `full` disclosure exists for tailors and exceptional cases,
and every incentive pushes consumers to ask for it routinely — the same pressure that made "allow
all cookies" a reflex. v0.2 gives the requirement teeth: a request for `full` carries its
justification as a field, a vault declines one that does not, and the person is shown it before
they authorise (`03-matching.md`, `MR2`; `04-privacy.md`, `AC4`).

## What the model already blocks

Ease in centimetres at `result_only` and `explained`, left out in serialisation and covered by a
test, so that the body measurement is not one subtraction away. Minimum disclosure as the default,
declared in the report itself. Computation where the profile lives, so custody never transfers for a
size to come back. Provenance and confidence on every value, so downstream systems cannot silently
launder guesses into facts. Per-source deletion.

## What it does not block, stated plainly

What the answer itself says. A size narrows the body to what that size fits, and the author of the
Cut Profile chooses how narrow that is, so a single answer can be enough, except for what the
person lists in `never_share`. Query-rate abuse: a data model has no opinion about how often it is
asked. Resistance to both depends on the vault's right to decline (`04-privacy.md`, `AC2`) and on
how a vault chooses to use it, and this version does not say which garments to refuse
(`05-open-questions.md`, question 12). The operator of a hosted vault. Anyone with legitimate
access to the device. Coercion — portability means handing the profile over under pressure is easy,
and a format cannot tell consent from duress. And signing (open question 6) cuts both ways: a
signature that proves a profile came from a scanner also makes the stolen copy more valuable,
because it is now authenticated.

## Requirements carried into v0.2

Each is listed with where v0.2 answers it.

1. The request shape MUST allow the vault to refuse or limit queries without breaking conformance;
   the protocol must not assume unlimited answers. *Answered in `04-privacy.md`, `AC2`:* a vault
   may decline any request or answer at a lower level, declining is sending no report, and a
   verifier may read nothing into it. That is a right to refuse, not a rule for when to.
2. At `result_only` neither `based_on` nor `improve_by` travels (`04-privacy.md`). What they
   disclose from `explained` up, history depth and measurement inventory, MUST be weighed again
   when the request shape is designed. *Answered in `AC3`:* they travel only at a level the person
   authorised for that request.
3. Reports MUST NOT be linkable across verifiers through their identifiers. *Answered in `DI2`.*
   `computed_at` used to be given to the second, the same value in reports produced together for
   two verifiers. Since v0.3 it is a day, which many people share.
4. A `full` disclosure request SHOULD carry its justification as data, not as documentation.
   *Answered in `03-matching.md`, `MR2`:* it MUST, and a vault declines one that does not.
