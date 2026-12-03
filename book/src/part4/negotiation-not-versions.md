# Negotiation, not versions

> How do a client and a broker agree on what they may send each other, without a version number?

*Terms used here:* [frame](../appendices/glossary.md#frame), [flags](../appendices/glossary.md#flags), [control stream](../appendices/glossary.md#control-stream), [frame shape](../appendices/glossary.md#frame-shape), [fleet feature](../appendices/glossary.md#fleet-feature), [feature bit](../appendices/glossary.md#feature-bit), [baseline](../appendices/glossary.md#baseline).

## The short answer

Felix's protocol has no version to bump.
Each capability is one bit, and the two ends trade their bits in the first exchange on every stream, the one that authenticates it.
A sender uses a capability only if the other end said it has it.
Every 0.8 client and broker must offer a fixed set of bits, the **baseline**, and a peer that offers less is refused before anything else happens.
Whatever is added after 0.8 is a new bit, agreed one connection at a time.
A peer that never offers the bit sends and receives exactly the bytes it did before the bit existed.

## How it works

### Why not a version number

A version number promises more than a peer can keep.
A client in another language may implement record headers and not consumer groups, and a broker with no disk has nothing to offer a consumer group, whatever release it is.
Yet a version orders releases in one line, so a peer at version 7 is taken to have everything in versions 1 to 6.
That is a strong promise, and it is easy to break.

A version also turns every addition into a question about every peer.
When the number goes up, each client has to decide what it does with an older broker, and each broker with an older client.

We chose a smaller question: do you have this one thing?
Each thing is a bit in a bitset, and a peer sets the bits for what it has.
The frame header's version field stays at 1, as [Frames and flags](frames-and-flags.md) showed.

### Two kinds of bit

There are two bitsets, numbered separately, because they answer different questions.

A **flag** says how a frame's body is laid out.
It is the same 16-bit word that travels in every frame header.
Offering a flag means "I can read a body laid out this way".

A **feature** says that a request or a message exists.
It never appears on a frame.
Offering a feature means "I serve this request", or "I can read this message if you send it".

We keep them apart on purpose.
If they shared one numbering, a client that offered "I know about cache deletes" would also be offering to receive some frame layout it has no decoder for.

Both sets have outgrown their first word, and we grew them the same way.
The last bit of the flag word, `FLAG_EXTENDED`, marks a second word of **extension flags**.
The last bit of the feature word, `FEATURE_EXTENDED`, marks a second word of features.
A second word is sent in a field of its own, and only when it holds something.

### The exchange

Negotiation rides on authentication.
`Auth` is already the first message on every control stream, so the agreement costs no extra round trip.

```mermaid
sequenceDiagram
    participant C as Client
    participant B as Broker
    C->>B: auth: token, client_flags, client_features, and the second words
    Note over B: every baseline bit offered?
    B-->>C: no: error below_baseline, and the stream closes
    Note over B: token valid?
    B-->>C: yes: auth_ok with server_flags, server_features, and the second words
    Note over C: every broker baseline bit advertised?
    Note over C,B: from here on, each side sends only what the other offered
```

<p class="figure-caption">The exchange on one control stream. The baseline is checked before the token, in both directions.</p>

The client's `Auth` carries four optional fields beside the tenant and the token:

| Field | What it offers |
| --- | --- |
| `client_flags` | The frame layouts this client can read and may send. |
| `client_flags_ext` | The extension flags, sent only with `FLAG_EXTENDED` set in `client_flags`. |
| `client_features` | The messages this client can read. |
| `client_features_hi` | The second word of features, sent only with `FEATURE_EXTENDED` set. |

The broker's `AuthOk` mirrors them as `server_flags`, `server_flags_ext`, `server_features` and `server_features_hi`.

Each side then keeps what the other said.
The broker stores the client's four words on the stream's session.
The client stores the broker's in what its code calls `Negotiated`.
Every later decision reads those stored words, never the sender's own set.

Offers are made per stream, not per connection, because each stream authenticates for itself.
A one-way publish stream sends `Auth` too.
It has no way to hear an answer, so a broker that refuses it closes the stream without a reply.

### Which way a bit runs

A bit protects whichever side would otherwise receive something it cannot read, so the side that reads is the side that offers.

A request runs client to broker, so the broker advertises it.
`FEATURE_CACHE_DELETE` says the broker has a handler for `cache_delete`, and a client sends that request only to a broker that set the bit.
A message runs broker to client, so the client offers it.
`FEATURE_REDIRECT` says the client can read `not_leader`, the message that names another broker, and a broker sends it only to a client that set the bit.
A frame layout can run either way, so both sides state it.
A subscriber that wants each record's append time offers `FLAG_EVENT_BATCH_TIMESTAMPS`, and the broker gives it that [frame shape](../part2/fanout.md#one-envelope-encoded-once).
A subscriber that did not offer the flag gets the frame without the field.

A broker also advertises only what it can really serve.
One with no durable storage does not offer consumer groups, because a group's position would be lost at every restart.
One that is not in a cluster does not offer `topology`, the request that lists a cluster's brokers.

A request type the broker did not know used to end its read loop, and the connection with it.
`FEATURE_UNSUPPORTED` changed that: a broker that sets it answers an unknown request with an `unsupported` message and reads on.
Every 0.8 broker sets it, so a request added from here on does not always need a bit of its own.

### The baseline

Felix 0.8 starts fresh, with no upgrade path from 0.7.
So we made the bits that existed when 0.8 was cut mandatory.
They are the **baseline**:

- A client must offer 13 of the 15 flags other than `FLAG_EXTENDED`, and all but three of the features.
- A broker must advertise all 15 of those flags, and every feature that does not depend on how it is configured.

The broker checks the client's offer first, before it looks at the token.
An `Auth` that lacks any baseline bit, or carries no `client_flags` at all, is answered with the error `below_baseline`, and the stream is closed.
The error's message names the missing bits.
A client checks the broker's `AuthOk` the same way, and refuses a broker that falls short.

```mermaid
flowchart TD
    A["auth arrives"] --> B{"offers every<br/>baseline bit?"}
    B -->|"no"| R["error: below_baseline,<br/>naming the missing bits.<br/>Stream closed"]
    B -->|"yes"| T{"token valid?"}
    T -->|"no"| U["error: unauthenticated"]
    T -->|"yes"| S["remember the client's bits,<br/>answer auth_ok with the broker's"]
```

<p class="figure-caption">The broker's side. A client below the baseline hears about the baseline, whatever its token.</p>

The baseline buys a simpler protocol, because neither side keeps a fallback for a peer without a baseline bit and those branches are gone from the code.
A broker always sends error codes, and a binary acknowledgement always carries its code on a failure and its offset on a success that has one.
[Subscribing](../part2/subscribing.md) relied on this: every 0.8 client reads offsets and the lag report, because both are baseline bits.

What stays optional are the bits a client asks for only when its application wants them, because each costs something on every frame it changes.
There are six: the publisher and the append time on delivered events, acknowledgement only after the write, the same publisher and time on consumer group records, and record headers.

We froze the baseline, and a bit added after 0.8 never joins it.
If one did, a newer broker would refuse a 0.8 client for lacking a bit that did not exist when the client was built.

### After the baseline

A new capability gets a new bit, and we hold to three rules so that older peers are undisturbed.

The offer itself must not change an old peer's bytes.
A second word travels in its own JSON field, and only when it is not zero.
A client with no extension to offer sends the `Auth` it always did.
A broker gives its second word only to a client that set the marker bit, because any other client could not read it.

A sender uses a layout only where it was agreed.
The broker serves an extension only if the client offered it and the broker has it.
A frame that sets `FLAG_EXTENDED` on a stream that agreed nothing is refused, as [Frames and flags](frames-and-flags.md#why-an-unknown-flag-is-refused) showed.

An optional field's absence means the old behaviour.
Most control messages are JSON, so a new field is added as optional and left out of the message unless it says something new.
For example, a broker tells a client how a stream maps keys to shards in a `routing` field.
It sends the field only for a jump-hash stream, and absent means modulo, the only mapping that existed before the field did.
So for a modulo stream the answer is byte for byte what it was before.

Together these give the property in the chapter's title: between two peers that have not agreed a feature, every frame is identical to the one they exchanged before the feature existed.

Unknown bits are treated by kind.
An unknown feature bit in an offer is ignored, since it names a request the reader will never use.
An unknown flag on a frame is refused, because it changes where the fields are.

### What `ORIGINAL_V1_FLAGS` was for

Before negotiation existed, a broker answered `Auth` with a plain `ok` and no bits, and a client had to read that silence somehow.
The only safe reading was the three flags that existed at the time, named `ORIGINAL_V1_FLAGS`.
We froze the constant so that no later bit could be assumed of a broker that never mentioned it.

In 0.8 no broker sends a plain `ok`, and a peer that does not negotiate is refused.
The constant is still in felix-wire, still frozen, and no longer stands for anything a peer can send.
The baseline constants follow the same rule for the same reason.

### Not the same as a fleet feature

[Keys and shards](../part1/keys-and-shards.md) introduced fleet features, which a cluster turns on once every broker has them.
The two mechanisms answer different questions.
A flag or feature bit is agreed between one client and one broker, for one stream, and says what those two may send each other.
A fleet feature is agreed among all the brokers, once, and says what they may write to disk or to each other.
A broker can advertise a request to a client and still refuse it until its fleet finalizes the matching feature.
A head trim is one such request.

## The code

### The baseline is a literal

The client's flag baseline, from `crates/protocol/felix-wire/src/client/baseline.rs`:

<!-- expect-end: | FLAG_BINARY_PUBLISH_ACK_OFFSET; -->
<!-- expect: pub const CLIENT_BASELINE_FLAGS: u16 = FLAG_BINARY_PUBLISH_BATCH -->
```rust
{{#include ../../../felix-src/crates/protocol/felix-wire/src/client/baseline.rs:21:33}}
```

Listing: The flags every 0.8 client must offer.

What to notice:

- The list is written out bit by bit. It is not derived from `KNOWN_FLAGS`, the set of every flag this build understands, so adding a flag to felix-wire does not add it here.
- `FLAG_EVENT_BATCH_PUBLISHER` and `FLAG_EVENT_BATCH_TIMESTAMPS` are missing. Those are the two flags a client offers only when its application asks.
- `FLAG_EXTENDED` is missing too. The baseline needs no extension, so a baseline client's `Auth` carries no second flag word.

### Refusing a client below it

This is the first check in the broker's `authenticate`, in `services/felix-broker-service/src/serving/quic/streams/control/session.rs`:

<!-- expect-end: } -->
<!-- expect: let missing = -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/quic/streams/control/session.rs:63:77}}
```

Listing: The baseline is checked before the credential.

What to notice:

- `client_missing_baseline` returns the missing bits as three words: flags, features, and the second feature word. All zero means the offer is complete.
- The three arguments are `Option`s. A client that sent no `client_flags` at all still decodes, counts as offering nothing, and gets this answer.
- The token has not been looked at yet. The call to `authenticate_peer` comes after this block.
- `Step::Close` ends the stream. There is no older shape of answer to fall back to.

### Answering only what the client can read

This is `answer_flags`, in `crates/protocol/felix-wire/src/client/flags.rs`.
The broker calls it to build `server_flags` and `server_flags_ext`:

<!-- expect-end: } -->
<!-- expect: pub fn answer_flags(flags: u16, ext: u32, peer_flags: u16) -> (u16, Option<u32>) { -->
```rust
{{#include ../../../felix-src/crates/protocol/felix-wire/src/client/flags.rs:255:261}}
```

Listing: The second flag word goes only to a client that offered its marker.

What to notice:

- `peer_flags` is what the client offered. Without `FLAG_EXTENDED` in it, the answer has the marker cleared and no second word.
- `offer_flags`, just above it in the file, drops the marker when the word is zero. A marker with nothing behind it is never sent.
- The second word is an `Option`, and the message leaves the field out when it is `None`. That is what makes the answer to an older client the same bytes as before.

### A field whose absence means the old behaviour

From the `StreamShardsView` message, in `crates/protocol/felix-wire/src/client/message.rs`:

<!-- expect-end: routing: Option<crate::routing::ShardRouting>, -->
<!-- expect: /// How the stream maps routing keys to shards. Absent is `modulo`, -->
```rust
{{#include ../../../felix-src/crates/protocol/felix-wire/src/client/message.rs:256:260}}
```

Listing: An optional JSON field that is left out unless it says something new.

What to notice:

- `default` lets a reader decode a message that has no such field. `skip_serializing_if` makes a writer leave it out when it is `None`.
- The doc comment states what absence means. That sentence is part of the protocol: it is the promise that lets an old message keep its meaning.

## What goes wrong if you get this wrong

Assuming a bit the other side never offered goes wrong in both directions.
A client that sent a new request to a broker without the feature would send a message type the broker cannot decode.
A broker that sent a new field layout to a client without the flag would have its frame misread, field by field.
Neither fails cleanly, which is why the stored words are consulted every time.

Letting the baseline grow is just as bad.
Suppose a release after 0.8 added its new flag to the client baseline.
Every 0.8 client would then be refused by the newer broker, for lacking a bit that did not exist when it shipped.
A rolling upgrade of the brokers would cut off every client that had not been upgraded first.
The exercise below makes this mistake with a flag that already exists.

Always sending the second word changes bytes an old peer never agreed to.
A broker that sent `server_flags_ext` to every client would change the `AuthOk` an older client receives.
Worse, a marker bit set for a client that cannot read the word behind it invites a layout that client never asked for.

A new field that is always written does the same to every message.
A field that is written even when it holds the old default changes the frames for every peer.
Then "old peers are unaffected" becomes something to test for each field instead of something true by construction.

## Proving it

The baseline's tests are in `crates/protocol/felix-wire/src/client/baseline/tests.rs`:

```sh
cargo test -p felix-wire --lib baseline::
```

`the_baselines_are_frozen` pins all six baseline words to literal values, so any change to one fails it.
`the_opt_in_bits_stay_out_of_the_client_baseline` checks that none of the bits a client offers only on request is required.
`bits_past_the_baseline_are_still_negotiated` offers a feature bit this build does not know, and checks that the offer is neither refused nor required.

The rules for the second flag word are tested beside the flags, in `crates/protocol/felix-wire/src/client/flags/tests.rs`.
`an_extension_word_goes_only_to_a_peer_that_offered_the_flag` covers each case of `answer_flags`.

**Try breaking it.**
In `baseline.rs`, add one of the opt-in flags to the client's baseline, as a release that got this wrong might:

```rust,broken
    | FLAG_BINARY_PUBLISH_ACK_OFFSET
    | FLAG_EVENT_BATCH_PUBLISHER;
```

Before you run it, predict what happens to a 0.8 client that connects with its default settings.
Run the baseline tests again.
Two fail.
`the_baselines_are_frozen` reports the changed word:

```text
  left: 16383
 right: 8191
```

That is `0x3FFF` against the frozen `0x1FFF`.
`the_opt_in_bits_stay_out_of_the_client_baseline` fails on the flag itself, with the message `0x2000`.
A broker built this way would answer every default client with `below_baseline`, because a default client does not ask for the publisher.
Revert the change when you are done.

**What an operator would see.** Every client that had not asked for publishers would fail to connect, with a `below_baseline` error naming `missing flags 0x2000`.
The broker would log `auth refused: client below the 0.8 baseline` for each attempt.

The refusal itself is checked from outside the broker by Felix's conformance runner.
Its `a_peer_below_the_baseline_is_refused` case sends one `Auth` that lacks a single baseline flag and one that offers nothing.
It expects `below_baseline` for both, never an `auth_ok`.

## Operating notes

### A client refused with `below_baseline`

<div class="in-production">

**In production:** run 0.8 clients against 0.8 brokers. When a client is refused with `below_baseline`, upgrade the client. See the [error codes reference](https://docs.getfelix.dev/reference/error-codes/).

**Why:** The refusal is `fatal`: the same client fails the same way on every broker, so retrying does not help. It means a client or SDK built for 0.7 or earlier, or one that offers no capabilities. The error's message names the bits it lacked.

</div>

## Further reading

- [Wire protocol](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/protocol.md), "Capability negotiation", "0.8 baseline" and "Feature negotiation": every bit, which side offers it, and what the baseline removed.
- [Wire protocol overview](https://docs.getfelix.dev/architecture/wire-protocol/#capability-negotiation): the same exchange, in brief.
- [Error codes](https://docs.getfelix.dev/reference/error-codes/): `below_baseline` and what a client should do about it.

## What comes next

Clients are not the only peers a broker talks to.
[Brokers talking to brokers](brokers-talking-to-brokers.md) covers the brokers' own connections: what travels on them, and how a forwarded publish keeps its guarantees.
