# Frames and flags

> How is a frame laid out, and why does a broker refuse a layout bit it has not agreed to, instead of ignoring it?

*Terms used here:* [frame](../appendices/glossary.md#frame), [flags](../appendices/glossary.md#flags), [control stream](../appendices/glossary.md#control-stream), [binary batch](../appendices/glossary.md#binary-batch), [baseline](../appendices/glossary.md#baseline), [extension word](../appendices/glossary.md#extension-word).

## The short answer

Every message between a client and a broker is a frame: a 12-byte header, then a body.
The header's 16 flags say how the body is laid out, and each flag that is set moves the fields after it.
So a reader that ignored a flag would read the body at the wrong positions.
All 16 bits are defined at this release, and the last, `FLAG_EXTENDED`, opens a 32-bit word of further layout bits.
A broker refuses that bit on a connection that did not agree to extensions, and refuses an extension bit it does not know, with an error.

## How it works

### The frame header

Part 3 ended with the bytes of one copy on disk, and this part moves to the bytes between a client and a broker, and between brokers.
A client sends its publishes, and most of its other requests, on a bidirectional QUIC stream called the **control stream**.
Whoever reads that stream has to know where each message ends and how to read it.
So every message on it is a **frame**, with a fixed header in front of the body.
[A publish arrives](../part2/a-publish-arrives.md) showed where the frame enters the broker; here we take the frame itself apart.

```mermaid
packet-beta
0-31: "magic: FLX1"
32-47: "version: 1"
48-63: "flags"
64-95: "length of the body"
96-127: "body: length bytes"
```

<p class="figure-caption">The 12-byte frame header. Each row is 32 bits.</p>

A connection that is not speaking Felix could otherwise be misread, so the first of the header's four fields is there to make it fail on its first frame.
The magic is the bytes `FLX1`.
After it come the version, which is the frame format's version, 1, and then the flags, 16 bits that say how the body is laid out.
The length says how many bytes of body follow, so you always know where the next frame starts.

### What the flags mean

One header has to introduce bodies of quite different shapes, and you can't parse a body until you know which shape you are holding.
With no flags set, the body is a JSON message, such as a `Subscribe` or a cache request.
Each flag that is set changes that layout, either by naming the kind of body or, for most of them, by adding a field to it.
A publish uses these:

| Flag | What it changes |
| --- | --- |
| `FLAG_BINARY_PUBLISH_BATCH` | The body is a binary batch of records, not JSON. This is the fast path. |
| `FLAG_BINARY_PUBLISH_ACKED` | The batch starts with a request id and an ack mode, and the broker owes the client an acknowledgement. |
| `FLAG_BINARY_PUBLISH_KEYED` | A routing key follows, and it picks the batch's shard. |
| `FLAG_BINARY_PUBLISH_IDEMPOTENT` | A producer id and a sequence number follow, so a re-sent batch lands only once. |

Most of the other flags are for frames going the other way, where they mark batches of delivered events and the broker's acknowledgements, and say which extra fields those carry, such as offsets or times.

```mermaid
flowchart LR
    H["header<br/>flags: BATCH, ACKED, KEYED"] --> A["request id<br/>and ack mode"]
    A --> K["routing key"]
    K --> B["tenant, namespace, stream,<br/>then the records"]
```

<p class="figure-caption">How three flags shape one body. ACKED adds the first field and KEYED the second. The request id comes before the key and the records, so even a batch the broker cannot decode can be answered by its request id.</p>

### Why an unknown flag is refused

An older broker that ignored `FLAG_BINARY_PUBLISH_ACKED` would read the request id as the length of the tenant name.
You might expect an ignored flag to cost only a missed feature.
But each flag changes where the fields are.
So that broker would read the body at the wrong positions and decode the wrong values without noticing.
That is why our rule is to refuse a layout the reader has not agreed to, and never to read past it.

At this release the flag word itself gives the rule nothing to catch.
All 16 bits of the flag word are defined.
With the word full, any later layout bit has to go one level down, which is what the last one is for.
The last one, `FLAG_EXTENDED`, adds a further 32-bit word of extension flags at the start of the body, for features that need more layout bits.
A broker reads that word only if this connection agreed to use extensions when it authenticated.
So the refusals it can make are all about that word.
They are `FLAG_EXTENDED` without the agreement, `FLAG_EXTENDED` on a frame that carries no extension word, and an extension word of zero or with a bit the broker does not know.

Refusing what was not agreed only works if both ends know what was agreed, and for the flags a client may send, that is settled when the stream authenticates.
The client offers the flags it supports, and the broker answers with the ones it accepts.
In 0.8 most of that offer is fixed: the four publish flags above belong to a baseline that every 0.8 client and broker must offer, and a broker refuses a client that leaves one out.
`FLAG_EXTENDED` is outside the baseline, so it is still agreed connection by connection, as any flag added after 0.8 will be.
[Negotiation, not versions](negotiation-not-versions.md), later in this part, covers how that agreement works.

Because the flags decide how the body reads, the read loop checks them first, before it looks at the body.
It answers a refused frame on the stream and goes on to the next one.

## The code

### Refusing unknown flags in the read loop

Before it does anything else with a frame, the read loop runs this check, in `services/felix-broker-service/src/serving/quic/streams/control.rs`:

<!-- expect-end: continue; -->
<!-- expect: if crate::serving::quic::codec::refuses_flags(frame.header.flags, session.peer_flags_ext) { -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/quic/streams/control.rs:197:208}}
```

Listing: The read loop's first check: flags it does not understand.

What to notice:

- `refuses_flags` refuses a bit that felix-wire does not define, which keeps the rule in force if the flag word grows. It also refuses `FLAG_EXTENDED` unless this connection negotiated extensions (`peer_flags_ext`), and allows it only on a binary publish batch.
- The loop answers with an error and `continue`s. It can safely carry on because the header said how long the body was and the loop has already consumed it, which leaves the stream at a frame boundary.

### The rule for the extension bit

This is `refuses_flags`, in `services/felix-broker-service/src/serving/quic/codec.rs`:

<!-- expect-end: && (negotiated_ext == 0 || flags & felix_wire::FLAG_BINARY_PUBLISH_BATCH == 0)) -->
<!-- expect: pub(crate) fn refuses_flags(flags: u16, negotiated_ext: u32) -> bool { -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/quic/codec.rs:22:26}}
```

Listing: A frame is refused for an undefined bit, or for `FLAG_EXTENDED` where it was not agreed.

What to notice:

- We take `has_unknown_flags` from felix-wire, so that the broker and every client share one definition of a known bit.
- All 16 bits of the flag word are defined, so the first test only matters if the word ever grows. The second is the one that refuses frames.
- For `FLAG_EXTENDED` to pass, the connection must have agreed an extension, and the frame must be a binary publish batch, the one client frame that carries an extension word.

## What goes wrong if you get this wrong

If the older broker in the example above ignored the flag, it would read every field after the request id from the wrong place.
It might decode a different tenant or stream with no error at all.

Clearing the bits a reader does not know looks like a safe way to stay compatible.
It is the same mistake as ignoring them, because the fields those bits add are still in the body.

Trusting the extension word without agreement goes wrong too.
Suppose a frame set `FLAG_EXTENDED` on a connection that never agreed to extensions.
A broker that trusted it would read a 32-bit word that is not there, and the rest of the body would shift by four bytes.

## Proving it

The rule has three tests in `services/felix-broker-service/src/serving/quic/codec/tests.rs`:

```sh
cargo test -p felix-broker-service --lib codec::
```

`the_extended_flag_is_refused_until_an_extension_is_negotiated` checks that the bit is refused on a connection that agreed nothing.
`the_extended_flag_is_refused_off_a_binary_publish_batch` checks that it is refused on any other kind of frame, even once agreed.
`the_extended_flag_passes_on_a_negotiated_connection` checks that it passes on a binary publish batch once agreed.

**Try breaking it.**
In `refuses_flags`, refuse only undefined bits, so that `FLAG_EXTENDED` always passes:

```rust,broken
let _ = negotiated_ext;
felix_wire::has_unknown_flags(flags)
```

Before you run it, predict how many of the three tests fail, and which one still passes.

Run the tests again.
Two fail: `the_extended_flag_is_refused_until_an_extension_is_negotiated` and `the_extended_flag_is_refused_off_a_binary_publish_batch`.
The first stops at its first line, `assert!(refuses_flags(felix_wire::FLAG_EXTENDED, 0))`.
`the_extended_flag_passes_on_a_negotiated_connection` still passes, because the change only lets more frames through.
A broker built this way would read an extension word from a client that never agreed to send one.
Revert the change when you are done.

**What an operator would see.** Nothing on the broker.
A client that set the bit without agreeing would have its body read four bytes out of place, so its frame would fail to decode, or be misread.

## Further reading

- [Wire protocol](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/protocol.md), "Frame Envelope": the header and every flag.

## What comes next

So far the frames have gone one way, but a broker sends them back too, as events to subscribers and acknowledgements to publishers.
[Event and ack frames](event-and-ack-frames.md), the next chapter, covers their layouts and how an error reaches a client.
