# Fanout

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 2 lines here rest on the mechanism it replaces. Both are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> How is one publish delivered to many subscribers, but encoded once?

*Terms used here:* [commit hold](../appendices/glossary.md#commit-hold), [replay ring](../appendices/glossary.md#replay-ring), [turn](../appendices/glossary.md#turn), [gap](../appendices/glossary.md#gap), [durable stream](../appendices/glossary.md#durable-stream), [delivery envelope](../appendices/glossary.md#delivery-envelope), [frame shape](../appendices/glossary.md#frame-shape), [overflow policy](../appendices/glossary.md#overflow-policy).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

Encoding a publish once per subscriber would make every new subscriber cost more, and one slow subscriber could hold up all the others.
So Felix wraps a committed batch once, in a shared **delivery envelope**, and every subscriber's queue gets a pointer to it, not a copy.
The envelope encodes itself into a wire frame the first time a subscriber needs one, and keeps the frame for the rest.
Each queue is bounded, and by default a full queue drops the batch for that subscriber alone, so a slow subscriber never slows the publisher, or anyone else.

*Following one record:* once offset 41 is committed and its turn comes, it leaves the hold on broker C. It is appended to the replay ring and placed, as one shared envelope, in each subscriber's queue.

## How it works

The previous chapters left a batch with its place in line.
When Raft commits it and its turn comes, the batch joins the stream's **commit hold**, and a **release** takes batches from the hold in offset order.
For each, the release appends the batch to the replay ring, then fans it out.
A stream has at most one release running at a time.
When nothing else is held, the publish that just committed runs the release itself, which saves a task wake-up.
After a few passes, or under the `Block` policy below, it hands the release to a task of its own.

Each subscriber has a queue in the broker, and a task of its own, its **feeder**, that drains the queue and writes frames to the subscriber's connection.

```mermaid
flowchart LR
    H["commit hold"] --> R["the release,<br/>one at a time per stream"]
    R --> RING["replay ring"]
    R --> E(["one envelope"])
    E -.-> QA["queue: subscriber A"]
    E -.-> QB["queue: subscriber B"]
    E -.-> QC["queue: subscriber C"]
    QA --> FA["A's feeder"] --> WA["frame to A"]
    QB --> FB["B's feeder"] --> WB["frame to B"]
    QC --> FC["C's feeder"] --> WC["frame to C"]
```

<p class="figure-caption">One batch's fanout. The dotted arrows are pointers to the same envelope. Each feeder asks it for a frame, and subscribers that agreed on the same frame shape get the same bytes.</p>

The release is the only writer of a stream's deliveries, and a stream never has two at once. That is why batches reach every subscriber, and the ring, in offset order.

### One envelope, encoded once

<div class="in-production">

**In production:** measure your real fanout before sizing CPU and network. Compare `felix_tenant_published_messages_total` with `felix_tenant_delivered_messages_total`. Felix has benchmarked fanout up to 10 subscribers, so treat hundreds or thousands as unmeasured until you have measured them. See [CPU and network](https://docs.getfelix.dev/deployment/production/#cpu-and-network).

**Why:** Encoding follows the publish rate, because each batch is encoded once. Writing the frames does not: it follows delivered messages, and TLS encrypts every byte once per subscriber on the way out.

</div>

The envelope holds the batch's records as the publisher sent them, and nothing is copied: the record bytes are the ones the publish brought in, shared by reference.
Alongside them it holds what every subscriber might want to know: the first offset, the publisher, the append time and any record headers.

Sharing one frame only works if subscribers agree on what is in it, and they don't all want the same thing.
An event frame has five optional fields. Every 0.8 client takes the first two, and when a subscriber authenticates it says which of the other three it wants.
The set of fields a subscriber takes is its **frame shape**:

| Field | What it holds | Carried for |
| --- | --- | --- |
| Offsets | The batch's first offset. An in-memory stream has none. | Every subscriber |
| Skips | How many offsets just below the batch hold no record, such as a new leader's blank entry. | Every subscriber |
| Publisher | The principal, the authenticated identity, that published the batch, when the stream records it. | A subscriber that asked |
| Times | The append time. An in-memory stream has none. | A subscriber that asked |
| Headers | Each record's headers block, when any record has one. | A subscriber that asked |

The envelope keeps one cached frame per shape that someone has asked for.
A field the batch has nothing for is left off, so most batches collapse to only a few distinct frames.
The first subscriber to ask for a shape pays for the encoding while every later one gets the same bytes.
The cache has room for 24 frames per batch, however many subscribers there are.

Three cases do encode per subscriber:

- A batch larger than a subscriber's frame limits is split into pieces, each encoded for that subscriber.
- A feeder may gather several one-record batches from its queue into a single frame, which is built for that subscriber. A lone record still goes out in the shared frame.
- The history and backlog a resuming subscriber reads are built for that one subscriber, as [Subscribing](subscribing.md) shows.

### Bounded queues, and who pays for a slow subscriber

<div class="in-production">

**In production:** keep the default overflow policy, `DropNew`. Set the broker-wide totals `FELIX_SUB_QUEUE_MAX_BYTES_TOTAL` and `FELIX_REPLAY_RING_MAX_BYTES_TOTAL`. Give a reader that must not miss records a durable stream, so it can resume from the log. See [Isolation and backpressure](https://docs.getfelix.dev/features/pubsub/#isolation-and-backpressure) and the [hardening checklist](https://docs.getfelix.dev/deployment/production/#hardening-checklist).

**Why:** Under `Block`, one subscriber that stops reading without disconnecting holds every publisher on the shard, with no timeout. Under `DropNew` it costs itself records and nothing else, and on a durable stream it can see the gap and replay it. The totals turn a memory spike into counted drops, never an out-of-memory kill.

</div>

When a subscriber reads more slowly than batches arrive, its queue fills and something has to give: either that subscriber loses records, or everyone waits for it.
Each subscriber has its own queue in the broker, bounded twice, by how many batches it holds and by how many bytes of records.
The fanout loop goes through the subscribers in turn and tries to place the envelope in each queue without waiting.

What happens at a full queue is the stream's **overflow policy**:

```mermaid
flowchart TD
    T{"room in this<br/>subscriber's queue?"} -->|"yes"| S["queued"]
    T -->|"no, DropNew"| D["dropped for this subscriber.<br/>Counted, and noted as a gap"]
    T -->|"no, Block"| W["passed over for now,<br/>waited on after the rest"]
    T -->|"subscriber gone"| C["removed after the pass"]
```

<p class="figure-caption">One subscriber, one batch. Under the default, the loop never waits for a subscriber.</p>

Under `DropNew` a full queue costs the subscriber that batch, and the loop moves on.
The drop is counted, and the batch's first offset is noted against that subscriber, so a subscriber of a durable stream can be told what it missed.
[Subscribing](subscribing.md), the next chapter, covers what it does about it.

Under `Block`, a full queue is passed over first, so subscribers with room never wait behind it.
Then the loop waits for room in every full queue together, with no timeout.
That still holds the stream, because the next batch is released only after this one is placed everywhere, so over time every subscriber moves at the slowest one's pace, and so does the publisher.

A bounded channel cannot evict what it already holds, so `DropOld` is accepted but behaves as `DropNew`: the arriving batch is the one dropped.
`felix_sub_queue_drop_old_emulated_total` counts each time that happens.

We let a subscriber ask for a larger or smaller queue when it subscribes, up to a broker maximum, but we don't let it choose the policy.
If any subscriber could pick `Block`, anyone allowed to subscribe could stall every publisher on the shard by reading slowly.

### On followers too

A subscriber does not have to be connected to the shard's leader.
A broker holding a follower copy delivers to its own subscribers from its copy of the log, and only the records its Raft member knows are committed.
Those records go through the same ring append and the same fanout as a leader's.
The offsets are the same, though a follower may group records into batches differently.
A follower serves readers only while it hears from its leader, and [Subscribing across brokers](../part7/subscribing-across-brokers.md) covers which broker a subscription ends up on.

## Try it

Start a one-broker cluster and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows.

`felixctl` cannot make a subscriber slow, so this lab uses a short program.
It opens three subscriptions to `orders`, shard 0.
Two read as fast as records arrive.
The third asks the broker for a queue of one batch, and its connection is set to push back after a few kilobytes.
It reads nothing until the burst is over.
The program then publishes 300 records of 16 KiB, each acknowledged before the next, and reports what each subscriber got.

Make a crate named `one-publish-many-subscribers` with these dependencies, and `src/main.rs` below:

```toml
[dependencies]
felix-client = { git = "https://github.com/GetFelix/felix", tag = "{{felix_ref}}" }
tokio = { version = "1", features = ["macros", "rt-multi-thread", "time"] }
anyhow = "1"
```

```rust
{{#include ../../labs/rust/src/bin/one-publish-many-subscribers.rs}}
```

Build it with `cargo build --release`, put its `target/release` directory on your `PATH`, and run it from the directory that holds `token.jwt` and `brokers.pem`:

```sh
{{#include ../../labs/2.4-one-publish-many-subscribers/steps.sh:burst}}
```

You should see something like:

```text
{{#include ../../labs/2.4-one-publish-many-subscribers/sample/burst.txt}}
```

Every publish was acknowledged, and none waited a second for the slow subscriber.
Both fast subscribers got all 300 records.
The slow one got the records that were queued or already on the wire, and then the broker ended its subscription.
The offset in the last line is the first record it missed, so it can resume there.
Your counts and offset will differ.
This is the forward from earlier in the chapter, seen from outside: each batch went to every queue without waiting, and the full queue lost its batch alone.

The broker counted the drop.
Read its counter from the broker's metrics listener:

```sh
{{#include ../../labs/2.4-one-publish-many-subscribers/steps.sh:drops}}
```

You should see something like:

```text
{{#include ../../labs/2.4-one-publish-many-subscribers/sample/drops.txt}}
```

The number is the records dropped for all subscribers, here one batch of one record.
It is small because a durable stream's drop ends the subscription at once, with the offset to resume from, instead of dropping batch after batch.
The slow subscriber paid for its own slowness, and nobody else noticed.

## The code

### The envelope

<!-- expect-end: inner: Arc<DeliveryBatch>, -->
<!-- expect: /// One published batch, shared by every subscriber it is delivered to. -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/stream/delivery.rs:19:23}}
```

Listing: `DeliveryEnvelope` is a pointer to one shared batch.

That is the whole type.
Cloning an envelope clones the `Arc`, so handing a batch to a thousand queues is a thousand reference-count increments.
The batch behind it, `DeliveryBatch`, is in the same file, in `crates/server/felix-broker/src/stream/delivery.rs`.
Its `encoded` field holds the cached frames.

### Choosing and caching the frame

This is the middle of `DeliveryEnvelope::shared_event_frame_as`.
By this point, each field the subscriber did not ask for, or the batch does not have, has been set to `None`:

<!-- expect-end: return Ok(frame.clone()); -->
<!-- expect: let slot = match (base_offset, skipped_before) { -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/stream/delivery.rs:218:234}}
```

Listing: The frame shape becomes a slot in the batch's cache.

What to notice:

- The slot is computed from the fields that will actually be in the frame, not from what the subscriber asked for. Two subscribers with different agreements share a slot whenever the batch gives them the same frame.
- Frames with headers live in a second set of slots, created only when a subscriber asks for headers on a batch that has some. A stream that never uses headers never allocates it.
- The lock is per slot. Two subscribers asking for different shapes encode at the same time, and two asking for the same one encode it once.

A few lines further down, the new frame is stored in the slot before it is returned.
The next subscriber to ask takes the early return.

### The fanout loop, under the default policy

`Completion::fan_out`, in `crates/server/felix-broker/src/broker/publish/completion.rs`, offers the batch to 64 subscribers at a time through `offer_run`.
Between runs it lets other tasks on its thread run, so a stream with thousands of subscribers does not hold the thread for a whole pass.
This is the `DropNew` branch of `offer_run`:

<!-- expect-end: delivery.closed.push(subscriber.id); -->
<!-- expect: SubQueuePolicy::DropNew | SubQueuePolicy::DropOld => { -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/broker/publish/completion.rs:481:505}}
```

Listing: Under `DropNew`, each subscriber gets the envelope or a counted drop, and nothing waits.

What to notice:

- `try_reserve` takes a slot in the queue without waiting. There is no `.await` anywhere in this branch, and `offer_run` is not an `async` function at all.
- The queue's byte bound is checked separately, with `try_hold`. A batch can fit by count and still be dropped for its size, which `felix_sub_queue_byte_dropped_total` counts as well.
- `record_drop` does more than count. It notes the batch's offset as a gap for that subscriber, which is how the drop becomes visible on a durable stream.
- A closed queue means the subscriber went away. It is collected and removed after the pass, not in the middle of it.

## What goes wrong if you get this wrong

**Encoding per subscriber.**
If each subscriber encoded its own frame, the encoding cost would grow with the publish rate times the number of subscribers.
Adding a subscriber would slow the release, and every subscriber on the stream would receive later.
Felix's docs state the opposite as a sizing rule: encoding follows the publish rate.
That rule is only true while the cache works.

**Letting a subscriber block the fanout.**
If the loop awaited each queue in turn, one full queue would stop the batch from reaching everyone after it.
`Block` does exactly that on purpose, which is why we don't make it the default.
Felix's test of the default, from [What Felix is for](../part1/what-felix-is-for.md), shows the opposite.
A subscriber whose queue is full loses records, while the publisher and a fast subscriber carry on.

**Two releases for one stream.**
If two tasks could release the same stream's batches at once, two subscribers could receive them in different orders.
The hold allows one release per stream at a time, and that is what keeps every subscriber's order the log's order.

## Proving it

Four tests in `felix-broker` check the encode-once rule from different sides.
The widest, `every_subscriber_shares_one_envelope_of_the_publishers_bytes`, in `crates/server/felix-broker/src/broker/publish/proposed/tests.rs`, publishes through a stand-in for the Raft engine to three subscribers.
It checks that they hold the same envelope, that the records are the publisher's own bytes, and that each frame shape was encoded once.

```sh
cargo test -p felix-broker --lib
```

**Try breaking it.**
In `shared_event_frame_as`, find the line that stores the new frame, `*cached = Some(frame.clone());`, and replace it with a line that throws the frame away:

```rust,broken
let _ = &mut cached;
```

Before you run it, predict whether any subscriber will receive a wrong record, and which kind of test can still see the change.
Run the tests again.
Four fail:

- `every_subscriber_shares_one_envelope_of_the_publishers_bytes`
- `publish_batch_shares_one_encoded_frame_across_subscribers`
- `each_shape_with_headers_is_encoded_once`
- `the_publisher_rides_only_the_frames_that_asked_for_it`

The first stops the first time it asks an envelope for a frame the envelope has already encoded.
The bytes are equal, but they are not the same bytes: each ask encoded its own.
Everything is still delivered correctly, which is why this regression could only be caught by a test that counts.
Revert the change when you are done.

The overflow policy's test is the one from [What Felix is for](../part1/what-felix-is-for.md), `slow_subscriber_drops_messages_without_blocking_publish`.

## Further reading

- [Pub/Sub](https://docs.getfelix.dev/features/pubsub/): fanout, isolation and backpressure, choosing a queue size, and delivery semantics.
- [Sizing a broker](https://docs.getfelix.dev/deployment/production/#sizing-a-broker): what holds memory, and the bound for each.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Delivering committed records": how a leader and a follower each feed their subscribers.

## What comes next

A batch is now in every subscriber's queue, or counted as dropped for it.
[Subscribing](subscribing.md) takes the subscriber's side: how it joins a stream without missing a record, and how it knows when it has.
