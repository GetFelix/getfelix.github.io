# Claiming a place in line

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 15 lines here rest on the mechanism it replaces. Both are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> How does a publish get its offsets, and what happens to one whose publisher gives up?

*Terms used here:* [Raft](../appendices/glossary.md#raft), [lane](../appendices/glossary.md#lane), [offset](../appendices/glossary.md#offset), [term](../appendices/glossary.md#term), [committed](../appendices/glossary.md#committed), [openraft](../appendices/glossary.md#openraft), [proposal order](../appendices/glossary.md#proposal-order), [turn](../appendices/glossary.md#turn), [commit hold](../appendices/glossary.md#commit-hold), [replay ring](../appendices/glossary.md#replay-ring), [gap](../appendices/glossary.md#gap).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

A batch takes its place in the shard's order the moment it is handed to the shard's Raft group.
Raft gives each record the next log index, and that index is the record's offset.
From then on the place is the batch's, whatever happens to its publisher.
A batch whose publisher times out or goes away still finishes, and is delivered in its place if it commits.
A batch the group gives up on leaves a marked gap, so nothing behind it waits for ever.

*Following one record:* on broker C, shard 2's lane proposes the `device-42` record to the shard's Raft group in term 7. It takes its place in line, and with it offset 41.

## How it works

<div class="in-production">

**In production:** publish through an idempotent producer, and resend a write whose outcome is unknown only through it. Keep `FELIX_PUBLISH_QUORUM_TIMEOUT_MS` at its default of 5 seconds unless you have measured a reason to change it. See [Writes whose outcome is unknown](https://docs.getfelix.dev/clients/resilient-clients/#writes-whose-outcome-is-unknown).

**Why:** A batch keeps its place after its publisher stops waiting, so a timeout means the outcome is unknown, not that the write failed. A plain resend could then land twice. An idempotent producer's resend carries the same sequence number, so it lands once, across reconnects and leader changes.

</div>

The previous chapter ended with a publish on its shard's lane.
A publish carries one or more records, and the lane may run several queued publishes together.
So what reaches the Raft group is a **batch** of records.
From here on the chapters follow the batch.
When its turn on the lane comes, the broker hands the batch to the shard's Raft group.
This chapter is about that hand-over.

### Two orders that must agree

If delivery and offsets ever disagree, readers see a different history from the log.
A live subscriber might get offset 5 before offset 4, and a reader that later resumes from the log would see 4 before 5.
Every batch on a shard passes through both orders.
The first is the order of **offsets**, the positions the records take in the log.
The second is the order of **delivery**, the order in which subscribers and the replay ring receive the batches.
The **replay ring** is the shard's in-memory buffer of recent records, which a new subscriber catches up from.
Our rule is that delivery always follows offsets.

The offsets come from Raft.
openraft, the Raft library Felix uses, gives each entry the next index in its log, and the index is the record's offset, so delivery has to follow the order in which the batches reached openraft.

### Taking the place

Two batches must never reach openraft in one order and take places in the other.
So each stream shard has a **proposal order**, guarded by a lock.
To hand a batch over, the broker takes the lock, takes the next place in line, queues the batch with openraft, and only then releases the lock.
Because the queueing happens under the lock, the order of places is the order of indexes.

The place comes with a **turn**, a ticket that says "you join the delivery queue after the batch before you".
That queue is the stream's **commit hold**: committed batches wait in it until they are released to subscribers, which [Fanout](fanout.md) covers.

Nothing about the place waits for the disk or for the followers.
The batch is queued, the lock is released, and the next batch can be handed over at once, so many batches can be waiting for their commits together.
That is what keeps a shard busy.

```mermaid
sequenceDiagram
    participant A as Publish a
    participant B as Publish b
    participant O as Proposal order
    participant R as Raft group
    participant S as Subscribers
    A->>O: hand over
    O->>R: queue a, place 0
    B->>O: hand over
    O->>R: queue b, place 1
    R-->>B: b committed
    Note over B,S: b waits: place 0 has not joined yet
    R-->>A: a committed
    A->>S: a, at offset 0
    B->>S: b, at offset 1
```

<p class="figure-caption">Batches commit in any order, and join delivery in the order of their places.</p>

### Waiting for the turn

A commit alone isn't enough to deliver a batch.
After the hand-over, each batch waits first for Raft to say it is committed, under the term that wrote it.
Then it waits for its turn, which comes when the batch before it has joined the delivery queue.
Only then does it join, and the stream fans it out.

The turns are kept by a `CommitSequencer`, in felix-storage.
It tracks the next place whose turn it is.
A batch that finishes while an earlier one is still out is noted, and waits.
When the earlier one finishes, the sequencer moves forward over every finished place in a row.
That is the same rule as the queue cursor in [One kind of log, many semantics](../part1/one-log.md): move only over a run with no gaps.

### What happens to a publish that gives up

A batch that has taken a place can't be forgotten, because the batches behind it wait on its turn.
So its turn is always released, whichever way its publish ends.

```mermaid
flowchart TD
    H["batch handed over,<br/>place taken"] --> C{"what happens next?"}
    C -->|"commits"| D["joins delivery in its place"]
    C -->|"publisher times out"| T["publisher told: outcome unknown.<br/>The batch keeps waiting"]
    C -->|"publisher goes away"| G["the rest runs on a task of its own"]
    C -->|"group gives up on it"| X["a gap takes its place"]
    T --> D
    G --> D
    X --> N["never delivered live.<br/>Readers resuming below it read the log"]
```

<p class="figure-caption">The four ways a handed-over batch can end. In every one, the batches behind it go on.</p>

**The publisher times out.**
The publisher is answered with a timeout, which its client reports as an unknown outcome.
The batch itself keeps waiting for its commit, and if it commits, it is delivered in its place, before the batches behind it.

**The publisher goes away.**
A client can disconnect, or the task serving it can be cancelled, while its batch is in flight.
The batch was already queued with Raft, so it may still commit, and the rest of its work moves to a task of its own, which waits for the commit and the turn as before.

**The group gives up on the batch.**
This happens when the broker stops leading the shard before the batch commits.
A later leader may have replaced the record, so the batch must not be delivered from memory.
It may also have committed, so it can't be skipped without a trace.
The batch takes its turn as a **gap**.
Live subscribers see its offsets as a drop, and the replay ring restarts above it.
A reader resuming below the gap is sent to the log, which holds the record if it did commit.

One case is simpler.
The group can refuse a batch before writing any of it, so the batch can never commit.
Its publisher is told at once, without waiting for the turn.
The turn is still taken so the order behind it is unchanged, and nothing is delivered for it.

**The group cannot commit anything.**
A leader cut off from its majority is not deposed, and its batches wait with their records in memory.
That cannot pile up without limit: a hand-over is refused while the oldest unsettled batch has waited longer than the publish timeout, `FELIX_PUBLISH_QUORUM_TIMEOUT_MS`.
That refusal comes before any place is taken, so nothing was written and the client may retry.
It reaches the client as `shard_unavailable`.

### Not every entry holds a record

Offsets are Raft indexes, so every entry uses one up, including entries that hold no record.
Raft writes some of its own: a new leader writes a blank entry when its term opens, and a membership change is an entry too.
Felix writes two more kinds.
A conditional publish is written only if it lands at the offset its publisher expects, and one that is refused is written as a blank entry.
A trim is an entry of its own.
Each takes an index, so it takes an offset, and none holds a record a subscriber receives.

A batch that comes just after such entries carries a count of them, `skipped_before`.
Subscribers are told those offsets were skipped, so they don't mistake the jump for a drop.

## The code

### The hand-over

This is the body of `ProposalOrder::hand_over`, in `crates/server/felix-broker/src/stream/committed.rs`.
The `hand_over` closure is what queues the batch with openraft:

<!-- expect-end: answer_early, -->
<!-- expect: let mut order = self.order.lock(); -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/stream/committed.rs:530:551}}
```

Listing: The body of `ProposalOrder::hand_over`: a place taken and the batch queued, under one lock.

The stall check comes first, and a refused hand-over takes no place, so nothing is owed to anyone.
`place` is taken and the turn reserved before `hand_over()` runs, all under `order`, which is what makes the order of places the order of indexes.

`answer_early` decides whether a `Leader` stream's publisher may be answered before its commit.
Once 256 batches are unsettled (`ANSWERED_AHEAD`), or the oldest has waited more than a quarter of the stall time, it waits for the commit instead.
So a fast publisher is slowed to the group's pace before it is refused.
`pending` records when each batch was handed over, and its front is the oldest unsettled batch, which is what the stall check reads.

### Moving over a run of finished places

When a turn is released, the sequencer records it and walks forward.
This is `SequenceState::resolve` in `crates/server/felix-storage/src/commit_order.rs`:

<!-- expect-end: self.next = self.next.max(end); -->
<!-- expect: fn resolve(&mut self, first_offset: Offset, next_offset: Offset) { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/commit_order.rs:168:177}}
```

Listing: `SequenceState::resolve`: moving over a run of finished places.

A finished range is stored by its first place.
The `while` loop moves `next` forward only while the range at `next` has finished, so a range still out stops the walk, and the ranges behind it stay recorded until it finishes.

The turn is released in its `Drop`, a few lines further down the same file:

<!-- expect-end: let _ = waiter.send(()); -->
<!-- expect: impl Drop for CommitTurn<'_> { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/commit_order.rs:256:277}}
```

Listing: `CommitTurn`'s `Drop`: a turn is released however its publish ends.

Releasing on drop means a turn is released however its publish ends: success, error, or cancellation.
The wake-up is sent outside the lock because the woken task wants that lock at once.

### A dropped publish still finishes

`ProposedPublish` is what the broker hands back for a batch in flight.
Its `Drop`, in `crates/server/felix-broker/src/broker/publish/proposed.rs`, is the rule for a publisher that goes away:

<!-- expect-end: }); -->
<!-- expect: impl<E: Send + 'static> Drop for ProposedPublish<E> { -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/broker/publish/proposed.rs:747:771}}
```

Listing: `ProposedPublish`'s `Drop`: a dropped publish finishes on a task of its own.

`finishing` is the rest of the batch's work: waiting for the commit, waiting for the turn, and joining delivery.
`releasing` is the step after that, which appends the joined batches to the replay ring and fans them out.
If the publish is dropped before either is done, both are moved onto a task of their own, because without that task the work would be dropped too, and with it the batch's turn.

## What goes wrong if you get this wrong

**Releasing a place too early.**
Suppose a cancelled publish dropped all its work.
Its turn would be released at once, and the batch behind it would be delivered.
But the cancelled batch was already queued with Raft, and it commits a moment later.
Live subscribers have now seen offset 1 and never offset 0, with no gap to tell them, while a reader of the log sees offset 0 there.
Two readers of one shard disagree about its history, and neither got an error.

**Never releasing a place.**
The opposite mistake is worse.
If a place were claimed only after its write succeeded, a failed write would leave offsets that no turn ever covers, and every later publish on the shard would wait for that turn for ever.
`CommitSequencer::reserve` documents this bug: an abandoned range was never released, and it stranded the stream.

**Joining delivery in the order publishers hear back.**
Commits are announced in any order, so this would deliver later offsets first.
The turn exists to stop that.

## Proving it

`crates/server/felix-broker/src/broker/publish/proposed/tests.rs` drives the proposal order with a fake engine.
The engine gives out offsets in hand-over order and commits a batch only when the test says so.
The one for this chapter is `batches_go_out_in_hand_over_order_whoever_hears_first`.
It hands over three batches, drops the first one's publisher, and commits them in reverse.

```sh
cargo test -p felix-broker --lib broker::publish::proposed::
```

**Try breaking it.**
In `ProposedPublish`'s `Drop`, change the line that takes `finishing`, so that the unfinished work is dropped instead of moved onto the task:

```rust,broken
let finishing = self.finishing.take().filter(|_| false);
```

Before you run it, predict what happens to the publishes queued behind one whose publisher gave up.
Run the tests again.
Ten fail, `batches_go_out_in_hand_over_order_whoever_hears_first` among them.
It fails with `delivered before it was committed`, holding the record `b` at offset 1.
That is the first failure from the previous section: the dropped batch's turn was released, and the batch behind it went out first.
Revert the change when you are done.

The sequencer has tests of its own:

```sh
cargo test -p felix-storage --lib commit_order::
```

`a_dropped_turn_never_strands_the_stream` guards the second failure above.
`a_cancelled_range_does_not_let_later_ranges_overtake_an_unfinished_one` guards the first.

## Further reading

- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Writing through openraft" and "Delivering committed records": the full design, with the test behind each rule.
- [Writes whose outcome is unknown](https://docs.getfelix.dev/clients/resilient-clients/#writes-whose-outcome-is-unknown): idempotent producers and conditional publishes.
- [Errors](https://docs.getfelix.dev/clients/errors/): which errors mean "unknown outcome", and what each client calls them.

## What comes next

A batch now has its place, but a place is not yet safe.
[Making it durable](making-it-durable.md) covers when a record is safe, and how one fsync serves many publishers.
