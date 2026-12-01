# Publishing from a client

> What happens between a publish call and the frame on the wire?

*Terms used here:* [binary batch](../appendices/glossary.md#binary-batch), [publish ack](../appendices/glossary.md#publish-ack), [request id](../appendices/glossary.md#request-id), [routing key](../appendices/glossary.md#routing-key), [shard count](../appendices/glossary.md#shard-count), [record headers](../appendices/glossary.md#record-headers), [cluster client](../appendices/glossary.md#cluster-client), [idempotent producer](../appendices/glossary.md#idempotent-producer).

## The short answer

A publish call becomes one frame, and the client does three things to it before it is written.
It picks a **writer**, the one task that owns a publish stream, so that a shard's publishes all leave through the same stream in the order they were made.
It waits for room in a byte budget shared by the whole client, so a slow broker makes callers wait instead of filling the client's memory.
Then it queues the frame for the writer, which writes frames back to back without waiting for each answer.

The client does not gather records into batches by itself.
A batch is what the application passes in one call.

## How it works

[A publish arrives](../part2/a-publish-arrives.md) followed a publish from the broker's socket inward.
This chapter is the other side of that socket.
It describes the Rust client, which the other bindings are built on.

```mermaid
flowchart LR
    C["publish call"] --> R["pick the writer:<br/>the shard's own stream,<br/>or one from the pool"]
    R --> E["encode one frame"]
    E --> A{"room in the<br/>byte budget?"}
    A -->|"no"| W["the call waits"]
    W --> A
    A -->|"yes"| Q["the writer's queue"]
    Q --> X["writer task:<br/>writes the frame,<br/>remembers the request id"]
    X --> S["publish stream"]
    S -.->|"publish ack"| X
    X -.->|"answer"| C
```

<p class="figure-caption">One publish inside the client. The dotted arrows are the answer coming back.</p>

### What a publish call promises

Every publish call says three things: where the records go, what goes with them, and whether to wait for an answer.

| The call | What it sends |
| --- | --- |
| `publish`, `publish_batch` | One record, or a batch, with no routing key. It goes to shard 0. |
| `publish_keyed`, `publish_batch_keyed` | The same, under one routing key. The key picks the shard, so the whole batch lands on one shard. |
| `publish_with_headers`, `publish_batch_with_headers` | Records that each carry their own key and headers. |
| `publish_on_shard`, `publish_batch_on_shard` | Records for a shard the caller names. |

A single publish is a batch of one.
There is no separate frame for one record, so everything below applies to both.

The **ack mode** says whether the call waits:

- **`AckMode::None`** is fire-and-forget. The call returns once the frame has been written to the stream. The broker sends nothing back, so the call cannot report a refusal.
- **`AckMode::PerMessage`** and **`AckMode::PerBatch`** ask for an acknowledgement. The call returns when the broker's publish ack arrives, with the offset of the batch's first record when the broker reports one.

What an acknowledgement means is the stream's business, not the call's.
[Making it durable](../part2/making-it-durable.md#when-the-publisher-is-answered) has the table.

All of these go out as binary batches.
The one exception is a publish that names its shard: the binary layout has no field for a shard, so the client sends that one as JSON.

Record headers ride an extension, as [Event and ack frames](../part4/event-and-ack-frames.md#the-extension-word) showed.
A stream whose broker did not agree to the extension cannot carry them.
The client then fails the call before anything is queued.
It never sends the records with their headers left off, because that would lose data the caller asked to keep.
It also refuses an empty header name, and any name starting with `felix.`, which the broker keeps for itself.

### No batching behind your back

Some clients collect single publishes for a few milliseconds and send them together.
Felix's client does not.
There is no linger time and no batch size setting: one call is one frame, written as soon as its writer reaches it.

That keeps two things simple.
A record is never waiting in the client for a timer.
And a batch is acknowledged as one unit, so the application always knows which records an answer covers, because it chose them.

Batching is still the largest throughput lever on the publish path.
It is the application's to pull, by passing many records in one call.

### One writer per stream

The client opens several QUIC streams for publishing, spread over a few connections.
Each stream has exactly one **writer**: a task that owns the stream, fed by a bounded queue.
A publish call never writes to a stream itself.
It queues its frame with a writer and waits for the writer to report back.

One writer per stream means frames on a stream are written in the order they were queued.
So the client keeps order by sending everything that must stay ordered to the same writer.
The publisher's `publish_sharding` setting decides how:

- **`HashStream`**, the default, picks the writer by hashing the stream's name. Every publish to one stream shares a writer.
- **`RoundRobin`** rotates through the writers. It spreads load, and publishes to one stream can reach the broker out of order.

The hash is seeded per client.
Each connection lands on one of the broker's listeners, so a seed shared by every client in a process would send all of them through the same listener for a given stream.

A writer whose stream breaks fails everything it held and exits.
Publishes hashed to it then move to the next live writer, together, so a stream is still on one writer.

### A stream per shard

<div class="in-production">

**In production:** leave `FELIX_PUB_SHARD_STREAMS` at its default of 4 for streams of up to four shards. For a wide replicated stream that needs every shard isolated, raise it to the number of shards the client publishes to on one broker. See [Publisher sharding](https://docs.getfelix.dev/clients/rust/publishing/#publisher-sharding).

**Why:** A shard with a stream of its own cannot be held up by another shard's stalled publishes. The cap is first come, first served, so on a wide stream a low cap protects only the first shards seen. Each extra stream also costs throughput when keys spread over many shards: on a 48-shard stream Felix measured about 97 MB/s with 16 shard streams, 125 MB/s with 4 and 162 MB/s with none.

</div>

Hashing by stream name puts all of a stream's shards on one writer.
That keeps order, and it couples shards that have nothing to do with each other.
The broker limits how many acknowledged publishes one stream may have unanswered, as the next section shows.
A shard that is waiting for its majority can use up that limit and stop the stream for every other shard on it.

So under `HashStream` the client narrows the rule from "one writer per stream" to "one writer per shard".
The first time it publishes to a shard, it opens a publish stream for that shard alone, on the least loaded of its connections.
The shard keeps that stream for as long as its writer lives.

To do that, the client has to know the shard before it picks the writer.
A publish with no key is shard 0.
For a keyed publish the client needs the stream's shard count and mapping, which its code calls the stream's **width**.
It asks the broker once per stream, on the first keyed publish, and keeps the answer.
It then computes the shard with the same routing function the broker uses, from [Keys and shards](../part1/keys-and-shards.md).

Every keyed publish through one client is routed by that one kept width, whoever made it.
Two callers that disagreed about a stream's width could otherwise put one key on two writers.

A kept width can go stale: a stream can be deleted and created again with another shard count.
So the client tells the broker which width it routed by, in a small `publish_width` message written ahead of the batch.
A broker refuses a batch routed by a width the stream no longer has, with the error code `stale_width`, and writes none of it.
The client then forgets the width and asks again.

The streams are capped, at 4 per broker by default.
Shards past the cap share the hashed pool, permanently.
A slot is never given back, so a shard is never moved from the pool to a stream of its own while its publishes are in flight on the other.

### The byte budget

A publish holds memory in the client from the moment it is encoded until the broker answers.
The client bounds that with one number, `publish_inflight_bytes`, 4 MiB by default.

Every publish takes its frame's size from that budget before it is queued.
An unacknowledged publish gives the bytes back once its frame is written.
An acknowledged one keeps them until the broker's ack arrives.
A call that finds no room waits for it.

This is the client's whole answer to a slow broker.
Nothing is dropped and nothing is refused: the publish call simply takes longer to return, and the application slows to the broker's pace.
The budget is shared by every publisher made from one client, so they slow together.

A publish larger than the whole budget is not refused either.
It waits until nothing else is in flight, takes the entire budget, and goes out alone.

Behind the budget, each writer's queue holds at most `publish_queue_depth` frames, 64 by default.
A call whose writer's queue is full waits there too.

The broker's own overload is a different thing.
A publish the broker cannot queue is answered with the code `overloaded` and the retry class `retry_after`, as [Event and ack frames](../part4/event-and-ack-frames.md#codes-and-retry-classes) showed.
A plain publisher hands that error to the caller.
The cluster client retries it, which [Unknown outcomes and retries](unknown-outcomes.md) covers.

### Pipelining and the publish window

A writer does not wait for one answer before writing the next frame.
While frames are waiting in its queue it writes them back to back, and remembers each one's request id.
This is **pipelining**.
Without it, concurrent callers sharing a stream would each pay a full round trip in turn.

```mermaid
sequenceDiagram
    participant A as Call a
    participant B as Call b
    participant W as Writer
    participant K as Broker
    A->>W: frame, request id 1
    B->>W: frame, request id 2
    W->>K: frame 1
    W->>K: frame 2
    Note over W: both unanswered, both remembered by request id
    K-->>W: ack, request id 2
    W-->>B: answered
    K-->>W: ack, request id 1
    W-->>A: answered
```

<p class="figure-caption">Two acknowledged publishes on one stream. The writer sends both before either is answered, and gives each ack to the call whose request id it names.</p>

The same task that writes also reads the answers.
An ack names a request id, and the writer hands it to the call that is waiting on that id.
An ack that names no outstanding request means the stream cannot be trusted.
The writer then fails everything it holds, and exits.

The broker bounds the pipeline.
When a publish stream authenticates, the broker grants it a **publish window**, 256 by default: the most acknowledged publishes the stream may have unanswered.
The writer takes a slot in the window before each acknowledged frame, and gives it back with the answer.
With no slot free, it stops writing and reads answers until one is.

Answers do not have to come back in order.
A 0.8 broker answers a plain acknowledged publish as soon as it completes, so a publish to a healthy shard is not held behind one that is waiting.
An idempotent producer's publishes are the exception: their answers keep the order they were sent in, because the producer depends on it.

Order of answers is not order of records.
The broker takes each shard's publishes in the order it read them from a stream, whatever order it answers them in.

### A call that goes away

A publish call that is dropped after its frame was queued does not stop the publish.
A timeout around the call, or a `select!` that takes another branch, drops the caller's future.
The writer still holds the frame, sends it, and the record very probably lands.
What is lost is the answer.

So a cancelled publish has an unknown outcome, the same as a lost acknowledgement.
The client cannot tell a caller that is no longer there, so it counts these in `felix_client_publish_cancelled_after_enqueue_total`.

### What the cluster client adds

Everything so far is one publisher talking to one broker.
[The cluster client](the-cluster-client.md) holds one such publisher per broker, and decides which one a publish goes to.

It adds one call a single broker has no need for.
`publish_records` takes records that each carry their own routing key.
The cluster client splits them by shard, and sends each shard's records as one batch to the broker that leads the shard.
The pieces go out at the same time, each on its shard's own stream while there is one.

Within a shard, records keep the order they were passed in.
Between shards there is no order.
Each piece is acknowledged or fails as a unit, and the call's report names which records each piece held, so a failure in one shard does not hide the success of another.

One more thing belongs here, though it is not this chapter's subject.
An **idempotent producer** numbers its batches so that a resend lands once.
It publishes through the same writers and the same budget.
[Idempotent producers](../part4/idempotent-producers.md) covers the broker's side, and [Unknown outcomes and retries](unknown-outcomes.md) the client's.

## The code

### Waiting for room

This is the body of `PublishAdmission::acquire`, in `crates/sdk/felix-client/src/publish/admission.rs`:

<!-- expect-end: .map_err(|_| anyhow::anyhow!("publish admission closed")) -->
<!-- expect: // A publish bigger than the whole budget takes all of it: it waits -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/publish/admission.rs:29:37}}
```

Listing: A publish takes its bytes from the client's budget, and waits when there are not enough.

What to notice:

- The budget is a semaphore with one permit per byte. `acquire_many_owned` waits until that many are free, which is the whole backpressure mechanism.
- `clamp` is what lets an oversized publish through. It asks for the entire budget, so it waits for everything else to finish and then holds all of it.
- The permit is returned to the caller, not released here. It travels with the publish, and is dropped when the publish is written or answered.

### A slot in the window

This is where the writer takes a slot in the publish window, in `run_publisher_writer_with_limit`, in `crates/sdk/felix-client/src/publish/writer.rs`:

<!-- expect-end: }; -->
<!-- expect: let mut window_permit = match window.as_ref().filter(|_| needs_ack) { -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/publish/writer.rs:302:311}}
```

Listing: Before an acknowledged frame goes out, the writer takes a slot, reading answers while none is free.

What to notice:

- `filter(|_| needs_ack)` leaves fire-and-forget frames out. They are never answered, so they take no slot.
- With no slot free and answers outstanding, the writer runs `resolve_one!`, which reads one answer. Those answers are what hold the slots, so waiting without reading them would wait for ever.
- The last arm is for a window that other streams share. There the writer has nothing of its own to read, and simply waits.

### One shard, one slot

This is the body of `ShardStreams::claim`, in `crates/sdk/felix-client/src/publish/shard_streams.rs`.
It decides whether a shard gets a stream of its own:

<!-- expect-end: Some(slot) -->
<!-- expect: if self.closed.load(Ordering::Acquire) { -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/publish/shard_streams.rs:146:166}}
```

Listing: A shard gets a slot once, and a shard turned away at the cap stays on the pool.

What to notice:

- A slot that already exists is returned, whoever asks. Two callers racing to make a shard's first publish get the same slot, and so the same stream.
- `previous` is a slot whose writer has exited. It is replaced only if it is still the one in the map, so two callers cannot both replace it.
- Past the cap the answer is `None`, and the caller uses the pool. The comment gives the reason slots are never freed: a shard must not be on two writers at once.

### Splitting a batch by shard

This is the split in `Client::send_pieces`, in `crates/sdk/felix-client/src/cluster/batch.rs`:

<!-- expect-end: } -->
<!-- expect: let mut pieces: Vec<(u32, Vec<usize>)> = Vec::new(); -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/cluster/batch.rs:342:353}}
```

Listing: Each record goes into its shard's piece, in the order the caller passed it.

`shard_for_routing` is felix-wire's routing function, the one the broker runs.
`width` was fetched once, just above, so every record in the call is split by the same mapping.
A piece holds positions in the caller's list, which is how the report can say which records a failed piece held.

## What goes wrong if you get this wrong

**Two writers for one shard.**
Suppose a shard's publishes were spread over two streams.
Two QUIC streams have no order between them, so the broker could read the second publish first.
Records with one key would be in the log in an order no caller chose.
Every rule in this chapter that says "stays on one writer" exists to prevent that.

**No byte budget.**
A client that queued every publish at once would grow without limit against a slow broker.
The process would be killed for memory, taking with it every record it had accepted and not yet sent.
Making the caller wait keeps the records where the application can still account for them.

**Waiting for each answer before the next write.**
Every publish on a stream would cost a full round trip.
Thirty-two tasks publishing through one stream would get the throughput of one.

**Sending headers without their extension.**
A broker that did not agree to the extension would refuse the frame.
Stripping the headers to make the frame acceptable would deliver records that are missing data, with an acknowledgement that says all is well.

## Proving it

The publish path's tests are in `crates/sdk/felix-client/src/publish/tests/`.
Most run against a stub broker inside the test, or against no broker at all:

```sh
cargo test -p felix-client --lib publish::tests::
```

`acked_publishes_pipeline_without_waiting_per_ack` runs a stub broker that answers nothing until three frames have arrived.
A writer that waited for each ack would never send the second frame, and the test would time out.
`acks_answered_out_of_order_reach_their_own_requests` answers three publishes in another order, and checks that each call gets its own answer.
`one_shard_keeps_one_writer_and_shards_do_not_share` and `past_the_cap_shards_fall_back_to_the_pool` cover the per-shard streams.
`a_stream_that_did_not_answer_the_extension_queues_nothing` checks that a publish with headers is refused before it is queued.

The budget's tests are the shortest:

```sh
cargo test -p felix-client --lib publish::tests::admission::
```

`publish_admission_bounds_shared_inflight_bytes` fills a budget of 4 bytes and checks that a fifth byte waits.
`an_oversized_publish_goes_out_alone` checks both halves of the oversized rule.

**Try breaking it.**
In `PublishAdmission::acquire`, count every publish as one byte, whatever its size:

```rust,broken
let wire_bytes = wire_bytes.clamp(1, self.limit).min(1);
```

Before you run it, predict what the budget now limits.
Run the admission tests again.
Both fail.
`publish_admission_bounds_shared_inflight_bytes` fails where it expects a publish to wait: a 4-byte publish took one permit of four, so the next one got in.
`an_oversized_publish_goes_out_alone` fails with:

```text
the oversized publish did not wait for the one in flight
```

The budget still exists, and it now counts publishes instead of bytes.
A client built this way would let four million publishes of any size be in flight at once.
Revert the change when you are done.

**What an operator would see.** Nothing on the broker. A client publishing large batches to a slow broker would grow in memory until the process was killed.

## Operating notes

Felix's production advice on this chapter's topics, kept here so it does not interrupt the explanation.

### Batch in the application

<div class="in-production">

**In production:** publish in batches where throughput matters, by passing many records in one call. See [Batching](https://docs.getfelix.dev/features/pubsub/#batching).

**Why:** A batch shares one frame, one write and one acknowledgement among its records. Felix's docs call it the single biggest throughput lever on the publish path. The client never forms batches for you.

</div>

### Await an answer where order across calls matters

<div class="in-production">

**In production:** when two publishes to one shard must land in order, wait for the first call's answer before making the second. See [Batches through a Client](https://docs.getfelix.dev/clients/rust/publishing/#batches-through-a-client).

**Why:** Within one call a shard's records keep their order. Across calls, a retried publish can land after one made later. With `AckMode::None`, two calls can also travel on different connections if the shard's leader changes between them.

</div>

## Further reading

- [Publishing](https://docs.getfelix.dev/clients/rust/publishing/): every publish call in the Rust client, with examples.
- [Pub/Sub](https://docs.getfelix.dev/features/pubsub/#batching): batching, pipelining and the publish window.
- [Wire protocol](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/protocol.md), "Pipelined publishes": the window, the order of answers, and answers on completion.
- [Environment variables](https://docs.getfelix.dev/reference/environment-variables/): `FELIX_PUBLISH_INFLIGHT_BYTES`, `FELIX_PUBLISH_QUEUE_DEPTH` and `FELIX_PUB_SHARD_STREAMS`.

## What comes next

A publish that was written and never answered leaves the client not knowing whether the record is in the log.
[Unknown outcomes and retries](unknown-outcomes.md) covers what the client retries by itself, and the one case it leaves to the application.
