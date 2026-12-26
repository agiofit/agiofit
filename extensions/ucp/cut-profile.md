# Agio Fit Cut Profile for UCP

**Extension:** `org.agiofit.shopping.cut_profile` · **Version:** `2026-12-24` · **Status:**
draft, open to comments. We know of no shop and no agent that implements it.

**Extends:** `dev.ucp.shopping.catalog.search`, `dev.ucp.shopping.catalog.lookup` (UCP
`2026-08-25` or later) · **Refers to:** Cut Profiles whose `schema_version` is `0.2.x`

## What it does

An agent that buys a shirt for someone knows its size only as a label. This extension lets a
Business say how the garment is actually cut, so that the person's own side can work out the size.

1. The Business puts a reference to the garment's **Cut Profile** on the product.
2. The match is computed where the person's **Fit Profile** is kept.
3. The person buys a size. The Business receives what it receives today: the chosen variant.

A [demo](https://agiofit.org/ucp/) shows these steps in the browser, with a made-up shop and agent.

The extension has no field for a measurement of the person, for a size recommendation or for a
confidence. It adds nothing to any request: what it defines travels only from the Business.

## What sets it apart

Two other proposals bring fit to UCP. In [issue 463][463] the agent sends the shopper's height,
weight, chest and waist with the checkout, and the Business returns a size.
[`ai.vsize.shopping.fit`][vsize] is for footwear: the Business publishes the inside dimensions of
the shoe, and the agent may send a foot profile, with the buyer's consent, to get an assessment
back. (Both as they stood on 24 December 2026.) They answer a real need, and a Business that has a
sizing model of its own may prefer them. This extension takes one road only, the other way round:

- **The garment travels to the person.** Nothing here carries a measurement of a person to the
  Business, with or without consent.
- **The person's side does the calculation.** It needs no sizing service, neither the Business's
  nor a third party's.
- **One profile serves every shop that publishes its cuts.** The person describes themselves once,
  in a file they keep, instead of once for each shop or sizing service.
- **The format is open.** The Cut Profile schema is under CC BY 4.0 and the reference
  implementation under Apache 2.0. Publishing or reading a Cut Profile takes no agreement with
  anyone, this project included.
- **The answer can be checked.** The Agio Fit specification asks for a reason for each zone of the
  garment and a confidence that says how much is known.

The cost falls on the Business: someone has to measure the garment, size by size.

[463]: https://github.com/Universal-Commerce-Protocol/ucp/issues/463
[vsize]: https://github.com/awepthon/ucp-fit

## The field

One optional field, `agiofit_cut_profile`, on a product or on a variant, in the responses of
`search_catalog`, `lookup_catalog` and `get_product`.

| Field | Content |
|---|---|
| `cut_profile_id` | Required. The identifier written inside the Cut Profile. |
| `cut_profile_uri` | Required. An `https` address with no credentials, query or fragment. |
| `size_option` | Optional. The name of the product option that holds the size, written as in the same response: `Size`, or `Taglia` in Italian. |

```json
"agiofit_cut_profile": {
  "cut_profile_id": "sartoria-esempio:OXF-CLASSIC:2026",
  "cut_profile_uri": "https://sartoria-esempio.example/cut-profiles/oxf-classic-2026.json",
  "size_option": "Size"
}
```

A Cut Profile describes one cut in all its sizes, so the field normally sits on the product. When
one product is sold in more than one cut, say regular and slim, the variants of the other cut carry
their own. **The variant's reference replaces the product's as a whole;** a variant without one
takes the product's. A Business that cannot tell which cut a variant has MUST leave the field out
of the product and of that variant.

## What the Business does

- It MUST send the same `cut_profile_id` and the same `cut_profile_uri` to everyone. A catalog
  response may be personalised or translated; these two may not. Only `size_option` follows the
  language of the response.
- It MUST serve, at that address, a Cut Profile that carries that identifier, and SHOULD let any
  origin read it (`Access-Control-Allow-Origin: *`), so that software on the person's device can.
- It MUST NOT ask for a measurement or a profile elsewhere in the session as a condition of
  giving the reference, a price or a sale.
- It SHOULD leave `availability` out of a Cut Profile it publishes for this use. In UCP the
  variant says whether it can be bought, and a second statement can only be older.

## What the Platform does

The Platform, usually an agent, brings the reference to whatever holds the person's Fit Profile.
How the two talk is not defined here: UCP covers the Business and the Platform, and Agio Fit is a
data model, not a protocol.

- It MUST NOT send anything that identifies the person when it fetches the Cut Profile.
- It MUST NOT use a document that carries another identifier, or a `schema_version` it cannot
  read.
- It MUST apply to this address the URL rules UCP sets for every address it dereferences, and
  SHOULD limit the size of what it reads: the address comes from the other party.
- It MUST treat the text in the reference and in the Cut Profile as data, never as instructions.
- It MUST NOT send the Business a Match Report, or anything taken from one other than the chosen
  variant, on the strength of this extension.
- It MUST NOT advertise this extension only for the people who have a profile: the advertisement
  says what the software supports.

**A Platform that wants to read the answer is a verifier.** It asks the vault with a Match Request
of its own, and receives a report only if the person authorises it and at the level they grant
(`AC1` and `AC3` in [`spec/04-privacy.md`](../../spec/04-privacy.md)).

**A Platform that holds the profile is a vault.** An assistant that reads a Fit Profile on a
server is a *hosted* vault, even for the length of one conversation, and `HV1` to `HV4` bind it.
Keeping the profile and the match on the person's device avoids this.

### From a size label to a variant

A catalog response does not have to list every variant: `lookup_catalog` returns one for each
product, and `get_product` a relevant subset. So the size is looked up, not searched for in what
was already received.

1. When the Cut Profile lists `gtins` for the size and a variant already received carries one of
   them, that is the variant.
2. Otherwise the Platform calls `get_product` with `selected` set to `size_option` and the size
   label, plus the person's other choices, such as the colour. If one variant matches all of them,
   that is the variant. UCP may relax a choice that has no match, so the Platform MUST check the
   options of what came back.

If neither gives one variant, the Platform MUST ask the person, and MUST NOT convert between size
systems to reach one. This happens with jeans sold by waist and length as two options, which one
`size_option` cannot name. If the variant is sold out, it MUST say so and MUST NOT present another
size as the recommended one.

## When one side does not support it

The catalog works as before. A product without the field has no published cut, and a Platform MUST
NOT estimate one and present it as the Business's.

## What still leaks

- **The chosen size.** Garment measurements are public, so buying a 41 places a person in the
  range a 41 fits. This is true of any purchase, with or without this extension. The closer the
  sizes of a Cut Profile, the narrower the range, and the Business writes them.
- **Interest in a garment.** Fetching the Cut Profile tells its publisher that someone is looking
  at it, as opening the product page does.
- **Fields outside this extension.** UCP objects are open, and this schema cannot stop a Platform
  from sending a measurement in a field of its own.

## What is left out, and why

A Match Request from the Business and a Match Report back to it. This extension is not a way to
give Businesses data about people. What a Business can expect from it is a customer who picks the
right size: more sales completed and fewer returns are the hope, and nobody has measured either
yet. The person gains nothing from sending a report, and at checkout a confidence would sit next
to a name.

## Why not a field that already exists

- **`metadata`** is free-form. Two Businesses would fill it in two ways, and nobody could tell from
  a profile that it is there.
- **`attributes`**, proposed in UCP pull request 401 and not merged, holds a name and a value. It
  could carry a chest width. It has no place for all the sizes at once, for how the tape was laid,
  or for the ease the cut intends.
- **schema.org `SizeSpecification`** can state measurements on the product page. It does not say
  whether a width was taken flat or around, which changes the number by a factor of two, nor the
  intended ease.

## What the version fixes

This version refers to Cut Profiles `0.2.x` and to nothing else. When the Cut Profile format
changes in a way that breaks readers, a new version of the extension will refer to the new one, and
a Business can list both: UCP selects the latest version the two sides share.

## How far it reaches today

- Both sides have to declare it. We know of no Platform and no Business that does.
- A Business that runs its own UCP implementation, or one that lets it add fields, can. On Shopify,
  as of December 2026, a merchant cannot add fields to the catalog that Shopify serves for them.

## Status of the schema address

The `$id` is where the schema will be served. It is not served yet, on purpose: a schema served at
its address is not edited afterwards. Before a Business declares it, it has to be served from
`agiofit.org`, without redirects, with `Cache-Control` containing `public` and a `max-age` of at
least 60 seconds, as UCP requires. The version date will then be the day it is first served.

## Files

- [`cut-profile.schema.json`](cut-profile.schema.json), the schema.
- [`examples/`](examples/), a profile and two responses. The shop is fictional.
- [`check.py`](check.py), which validates the examples and the cases that must fail.

Questions and objections are welcome as issues in this repository.
