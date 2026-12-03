# Event and ack frames

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 7 lines here rest on the mechanism it replaces. Also felix #3361 (an in-memory stream shard becomes a one-member Raft group over a log held in memory; its control-plane-assigned owner, lease and generation go): about 1 lines here rest on an in-memory shard having no log and one placed owner. The issue does not say whether such a stream gains offsets. Also felix #3362 (a 0.8 baseline feature set; its remaining work removes the broker's JSON publish path): about 1 lines here rest on brokers accepting JSON publishes. All are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> What does each kind of frame carry, and where does a client's error come from?

*Terms used here:* [frame](../appendices/glossary.md#frame), [flags](../appendices/glossary.md#flags), [control stream](../appendices/glossary.md#control-stream), [binary batch](../appendices/glossary.md#binary-batch), [offset](../appendices/glossary.md#offset), [frame shape](../appendices/glossary.md#frame-shape), [lag report](../appendices/glossary.md#lag-report), [unknown outcome](../appendices/glossary.md#unknown-outcome), [event stream](../appendices/glossary.md#event-stream), [event batch](../appendices/glossary.md#event-batch), [base offset](../appendices/glossary.md#base-offset), [publish ack](../appendices/glossary.md#publish-ack), [request id](../appendices/glossary.md#request-id), [error code](../appendices/glossary.md#error-code), [retry class](../appendices/glossary.md#retry-class), [baseline](../appendices/glossary.md#baseline), [extension word](../appendices/glossary.md#extension-word), [golden vector](../appendices/glossary.md#golden-vector).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). Felix 0.8.0 will run each shard of an in-memory stream as a Raft group of one member, over a log held in memory. Today such a shard has no log, and one owner placed by the control plane ([#3361](https://github.com/GetFelix/felix/issues/3361)). Felix 0.8.0 is set to remove the broker's JSON publish path, as part of making a baseline set of features mandatory ([#3362](https://github.com/GetFelix/felix/issues/3362)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

A broker sends two binary frames back to a client.
An **event batch** carries delivered records to a subscriber, with one offset for the whole batch.
A **publish ack** answers one acknowledged publish, by the request id the publish carried.
Every other answer is a JSON message.

A failed request is answered with three things: a message for people, an **error code** that says what went wrong, and a **retry class** that says what the client may do next.
A client that meets a code it has never seen still has to decide whether sending the request again is safe.
The class is sent beside the code, not worked out from it, so it always can.

## How it works

[Frames and flags](frames-and-flags.md) covered the 12-byte header and the flags a publish sets.
This chapter covers the frames that travel the other way.
Each has its own flag, and its own modifier flags that add a field.

### Two streams, two kinds of answer

We keep events off the control stream, so a busy subscription never delays the answer to a publish.

A client's requests go out on its control stream, and the answers come back on the same stream, a publish ack among them.
Events don't.
For each subscription the broker opens a stream of its own, one-way from broker to client, called the **event stream**.
Its first frame is a JSON `event_stream_hello` that names the subscription.
Event batches follow, and the last frame, when there is one, is a JSON message that says why the stream ended.

```mermaid
sequenceDiagram
    participant C as Client
    participant B as Broker
    C->>B: control stream: subscribe
    B-->>C: control stream: subscribed, with a subscription id
    B->>C: event stream: event_stream_hello, the same id
    B->>C: event stream: event batch
    B->>C: event stream: event batch
    B->>C: event stream: a last JSON frame, then the stream ends
    C->>B: control stream: acked publish, request id 9
    B-->>C: control stream: publish ack, request id 9
```

<p class="figure-caption">Requests and their answers share the control stream. Each subscription's events arrive on a stream of their own.</p>

### The event batch

An event batch is a count, then that many payloads, each with a 4-byte length in front.
Optional fields sit in front of the count, and in front of each payload.
Each optional field has its own flag, so a batch with none of them is the plain frame.

There are two forms.
The **shared** form, `FLAG_BINARY_EVENT_BATCH_SHARED`, names no subscription.
The hello already said whose stream this is, so the same encoded bytes can go to every subscriber of the stream.
This is the frame [Fanout](../part2/fanout.md) encodes once.
The **per-subscription** form, `FLAG_BINARY_EVENT_BATCH`, starts with the subscription id.
A broker sends it when it reads a resumed subscriber's history and backlog, because those batches are built for that one subscriber.
A client decodes both.

| Field | Flag | Where it goes | Who gets it |
| --- | --- | --- | --- |
| Extension word, 4 bytes | `FLAG_EXTENDED` | First in the body | A client that agreed an extension |
| Subscription id, 8 bytes | `FLAG_BINARY_EVENT_BATCH` | Before the offset | The per-subscription form only |
| Base offset, 8 bytes | `FLAG_EVENT_BATCH_OFFSETS` | Before the count | Every client, on a durable stream |
| Skipped count, 8 bytes | `FLAG_EVENT_BATCH_SKIPPED` | After the base offset | Every client, only when it is not zero |
| Publisher, 1-byte length and bytes | `FLAG_EVENT_BATCH_PUBLISHER` | After the offsets | A client that asked |
| Append time, 8 bytes | `FLAG_EVENT_BATCH_TIMESTAMPS` | Before each payload | A client that asked |
| Record headers block, 4-byte length and bytes | `EXT_RECORD_HEADERS` | Before each payload's length | A client that agreed the extension |

The **base offset** is the offset of the batch's first record.
A batch's records are consecutive, so record `i` is at the base offset plus `i`, and one 8-byte field places the whole batch, however many records it holds.

The **skipped count** says how many offsets just below the base offset hold no event.
[Subscribing](../part2/subscribing.md) used it to tell a Raft entry of the log's own from a dropped record.
It is written only when it is not zero, so nearly every batch is the offsets-only frame.

The 0.8 **baseline**, from [Frames and flags](frames-and-flags.md), is the set of flags every client must offer when it authenticates, or the broker refuses it.
Offsets and the skipped count are in the baseline.
The publisher and the append times are not, and nor is the extension.
A client asks for those when its application wants them.
[Negotiation, not versions](negotiation-not-versions.md) covers how that agreement is made.

### The extension word

[Frames and flags](frames-and-flags.md) showed that the last flag, `FLAG_EXTENDED`, opens a second word.
A frame that sets it starts its body with a 32-bit **extension word**, ahead of every other field.
Each bit of that word changes the layout, the way a flag does.

One bit is defined, `EXT_RECORD_HEADERS`.
It puts a **record headers block** in front of each record: the record's own key, and named byte values such as a trace id.
A block length of zero means that record has none.

The word is read under the same rule as the flags.
A word of zero is refused, and so is a word with a bit the reader does not know.
A publish ack has no extension, so an ack that sets `FLAG_EXTENDED` is refused too.

### The publish ack

A publish that sets `FLAG_BINARY_PUBLISH_ACKED` starts with a **request id**, a number the client chose.
The ack repeats it, which is how a client with many publishes in flight matches each answer to its publish.

```mermaid
packet-beta
0-7: "status"
8-71: "request_id"
72-87: "message_len"
88-119: "message: message_len bytes"
```

<p class="figure-caption">The start of every publish ack. Status is 0 for success and 1 for failure, and a success has an empty message.</p>

After the message come up to four optional parts, each under its own flag, always in this order:

| Part | Flag | Sent on | What it holds |
| --- | --- | --- | --- |
| Code | `FLAG_BINARY_PUBLISH_ACK_CODE` | A failure | A 2-byte error code and a 1-byte retry class |
| Detail | `FLAG_BINARY_PUBLISH_ACK_DETAIL` | A failure with a code | A reason, with a 2-byte length, and 8 bytes of `retry_after_ms` |
| Owner | `FLAG_BINARY_PUBLISH_ACK_OWNER` | A forwarded publish | The node id and client address of the shard's leader, and a generation |
| Offset | `FLAG_BINARY_PUBLISH_ACK_OFFSET` | A success | The offset of the batch's first record, 8 bytes |

All four flags are in the 0.8 baseline, so every client can read every part.

The **owner** is a hint.
[A publish arrives](../part2/a-publish-arrives.md) showed a broker forwarding a publish to the shard's leader, which works but costs an extra hop for every batch.
So we have the ack of a forwarded publish name the leader, and the client sends its next batch for that shard straight there.

The **offset** is sent only when the broker answered after the batch was written.
An in-memory stream has no log, so its acks carry none.
A failure never carries one, and a decoder refuses a failed ack that claims to.

This is a failed ack, laid out by field:

```text
46 4C 58 31                  magic: FLX1
00 01                        version: 1
02 10                        flags: PUBLISH_ACK | PUBLISH_ACK_CODE
00 00 00 26                  length: 38
01                           status: error
00 00 00 00 00 00 00 0B      request_id: 11
00 18                        message_len: 24
64 69 64 20 6E 6F 74 ...     message: "did not reach a majority"
00 07                        code: 7, quorum_timeout
04                           retry: 4, outcome_unknown
```

### Codes and retry classes

An **error code** is a stable name, such as `shard_unavailable` or `quorum_timeout`.
Felix 0.8 defines twenty.
In JSON a code travels as its name, and in a binary ack as a number from 1 to 20.

A **retry class** is one of five answers to the question "may I send this again?":

| Class | Byte | Meaning |
| --- | --- | --- |
| `retry` | 1 | Nothing was applied. Send it again. |
| `retry_after` | 2 | Nothing was applied. Wait first, and `retry_after_ms` may say how long. |
| `redirect` | 3 | Nothing was applied. Send it to the broker that leads the shard. |
| `outcome_unknown` | 4 | It may have been applied. Only an idempotent request is safe to send again. |
| `fatal` | 5 | Sending it again fails the same way. |

We keep the code and the class separate on purpose.
A newer broker may send a code an older client has never seen, and the client keeps it as an unknown code and follows its class.
That is the opposite of the rule for flags.
Nothing about the frame's layout depends on a code, which is why not knowing one can't make a client misread the frame.

An unknown class has no such fallback.
A client reads it as `fatal`.
Not retrying is the one reading that can never write a record twice.

Each code has a usual class, but the broker may send another when it knows better.
`internal` is usually `outcome_unknown`, and the broker sends it as `retry` for a failure before any write.
So a client acts on the class it received, not on a table.

The **detail** adds a reason and a suggested wait, both optional.
`shard_unavailable` uses the reason to say why, with values such as `not_ready`, `fenced` and `moving`.
The reason is a string, so a new one reaches an old client as text and not as a decode failure.

### Where a client's error comes from

A client can learn that something failed in five ways.
A binary acked publish gets a publish ack with status 1, and a JSON publish gets a JSON `publish_error`.
Any other request gets a JSON `error` on the control stream, and a subscription gets a last JSON frame on its event stream.
The fifth is no answer at all: a stream just ends, when the broker went away.
The first three carry a code, a class and a detail.

The answer always matches the request.
A client that sent a binary acked publish is waiting for a binary ack, and a client that sent JSON is waiting for JSON.
The broker carries the request's encoding with the publish until it answers.

Some refusals end the stream, such as a forbidden request.
The broker writes the error first and then finishes the stream.
So a stream that ends with no answer means the broker went away, not that it refused.

An event stream ends in its own ways.
`subscription_lagged` is the lag report from [Subscribing](../part2/subscribing.md).
`shard_moved` says the shard is now served elsewhere, and where to resume.
`stream_deleted` says there is nowhere to resume.
`subscription_ended` says the subscription reached the end offset it asked for.
An `error` with the code `revoked` says its credential was revoked or expired.

An idempotent publish has one more answer, `publish_refused`, which [Idempotent producers](idempotent-producers.md) covers.

## The code

### The front of an event batch

This is the body of `BatchPlan::put_prefix`, in `crates/protocol/felix-wire/src/client/binary/event_batch.rs`.
It writes everything up to the payload count:

<!-- expect-end: buf.put_u32(count as u32); -->
<!-- expect: FrameHeader::new(self.flags, self.payload_len as u32).encode(buf); -->
```rust
{{#include ../../../felix-src/crates/protocol/felix-wire/src/client/binary/event_batch.rs:391:408}}
```

Listing: The fields of an event batch that come before its payloads, in their fixed order.

What to notice:

- The extension word is written first, before the subscription id. A reader that finds `FLAG_EXTENDED` knows where the word is without knowing anything else about the frame.
- `subscription_id` is `None` for the shared form. That is the only difference between the two forms.
- `skipped_before` is written only when it is above zero. The flag is set by the same test, so the flag and the field cannot disagree.
- Every `if` adds bytes only when its field is there. With every field absent, this writes only the header and the count: the plain frame.

### Writing a publish ack

This is the end of `encode_publish_ack_bytes_at`, in `crates/protocol/felix-wire/src/client/binary/publish_ack.rs`.
The flags were chosen just above it, from which parts are present:

<!-- expect-end: Ok(buf.freeze()) -->
<!-- expect: let mut buf = BytesMut::with_capacity(FrameHeader::LEN + payload_len); -->
```rust
{{#include ../../../felix-src/crates/protocol/felix-wire/src/client/binary/publish_ack.rs:211:240}}
```

Listing: The publish ack's fixed start, then each optional part in order.

What to notice:

- The status, the request id and the message are always written. The request id is at a fixed place, so a client can match the ack before it reads anything else.
- The order is code, detail, owner, offset. The decoder reads them in the same order, each only when its flag is set.
- Earlier in the function, a code is dropped on a success and an offset is dropped on a failure. A caller that passes both cannot produce an ack that says both.

### One error, two encodings

This is `AckEncoding::error`, in `services/felix-broker-service/src/serving/quic/handlers/publish/ack.rs`.
It turns a failure into the answer the client is waiting for:

<!-- expect-end: } -->
<!-- expect: pub(crate) fn error(self, request_id: u64, error: ClientError) -> Outgoing { -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/quic/handlers/publish/ack.rs:114:131}}
```

Listing: A failed publish becomes a JSON `publish_error` or a binary ack, by how the publish arrived.

What to notice:

- `ClientError` holds the code, the class, the detail and the message together. Every place in the broker that refuses a request builds one, so no refusal reaches a client without a class.
- Both arms carry the same four things. The encoding changes, and what the client is told does not.
- A failed ack never names an owner. The batch landed nowhere, so there is no better broker to learn from it.

## What goes wrong if you get this wrong

**Treating an unknown class as retryable.**
Suppose a newer broker adds a sixth class that means "this was applied, and something else went wrong".
An older client that read it as `retry` would send the write again, and the record would land twice.
Reading it as `fatal` loses nothing: the application is told, and decides.

**Tying the class to the code.**
If a client worked out the class from the code, a code it did not know would leave it guessing.
Every new code would then need every client upgraded first.
With the class sent beside the code, a broker can add a code at any time.

**Answering in the wrong encoding.**
A client that sent a binary acked publish reads the next frame as a binary ack.
Given a JSON `publish_error` instead, it could not decode the frame that told it what went wrong.

## Proving it

The codecs have their tests beside them, in `crates/protocol/felix-wire/src/client/`:

```sh
cargo test -p felix-wire --lib error_code::
cargo test -p felix-wire --lib binary::publish_ack::
cargo test -p felix-wire --lib binary::event_batch::
```

`an_unknown_code_decodes_with_its_retry_class` decodes an error whose code is `tenant_frozen`, which Felix does not define.
It checks that the code is kept as unknown and its class, `retry_after`, still applies.
It then decodes an error with the class `someday`, and checks that it reads as `fatal`.
`an_unknown_binary_code_keeps_its_retry_class` does the same for code number 999 in a binary ack.

`an_event_batch_with_offsets_timestamps_and_headers_is_these_bytes` pins an event batch byte for byte.
It is a **golden vector**: a frame written out by hand, which the encoder must reproduce exactly.
Felix also keeps vectors as files, in `crates/protocol/felix-wire/tests/vectors/`, for clients in other languages to check against:

```sh
cargo test -p felix-wire --test vectors
```

A vector copied from the encoder's own output would only prove the encoder agrees with itself, so those bytes are worked out from the protocol document by hand.

**Try breaking it.**
In `RetryClass::parse`, in `error_code.rs`, read a class this version does not know as `retry`:

```rust,broken
.unwrap_or(RetryClass::Retry)
```

Before you run it, predict which half of `an_unknown_code_decodes_with_its_retry_class` fails: the unknown code, or the unknown class.

Run the first command again.
One test fails, `an_unknown_code_decodes_with_its_retry_class`, at its last assertion:

```text
  left: Some(Retry)
 right: Some(Fatal)
```

The unknown code still passed, because its class was one the client knew.
The error with the class `someday` is now read as safe to send again.
Its code was `internal`, which usually means the write may have been applied.
Revert the change when you are done.

**What an operator would see.** Nothing on the broker.
After a broker upgrade that added a class, clients built this way would resend writes they should have reported, and some records would appear twice.

## Operating notes

### Branch on the retry class

<div class="in-production">

**In production:** write error handling that branches on the retry class, not on the code. Resend a write that ended in `outcome_unknown` only through an idempotent producer. See [Errors across clients](https://docs.getfelix.dev/clients/errors/#act-on-the-retry-class-first).

**Why:** A client that does not know a newer code still knows the class. Felix's clients already retry `retry`, `retry_after` and `redirect` themselves, so an error that reaches the application is what was left after that.

</div>

## Further reading

- [Wire protocol](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/protocol.md), "Binary PublishAck", "Error codes", "Event batch offsets" and "Extended frames and record headers": every field, every code and when a broker sends it.
- [Error codes reference](https://docs.getfelix.dev/reference/error-codes/): each code, its cause and its detail reasons.
- [Errors across clients](https://docs.getfelix.dev/clients/errors/): the exception or status each client turns a code and a class into.
- [Test vectors](https://github.com/GetFelix/felix/blob/{{felix_ref}}/crates/protocol/felix-wire/tests/vectors/README.md): the shared vectors every client validates against.

## What comes next

Several fields in this chapter go only to a client that asked for them, and others to every client.
[Negotiation, not versions](negotiation-not-versions.md) covers how a client and a broker agree on that, and why a frame is byte for byte the same when a feature is not in use.
