# Subscribing

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 8 lines here rest on the mechanism it replaces. Also felix #3361 (an in-memory stream shard becomes a one-member Raft group over a log held in memory; its control-plane-assigned owner, lease and generation go): about 3 lines here rest on an in-memory shard having no log and one placed owner. The issue does not say whether such a stream gains offsets. All are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> Why register before reading history, and how does a subscriber know it missed something?

*Terms used here:* [replay ring](../appendices/glossary.md#replay-ring), [overflow policy](../appendices/glossary.md#overflow-policy), [delivery envelope](../appendices/glossary.md#delivery-envelope), [cluster client](../appendices/glossary.md#cluster-client).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). Felix 0.8.0 will run each shard of an in-memory stream as a Raft group of one member, over a log held in memory. Today such a shard has no log, and one owner placed by the control plane ([#3361](https://github.com/GetFelix/felix/issues/3361)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

A subscriber that starts in the past has two places to read: the stored log for older records, and live delivery for new ones.
Read the log first and register after, and any record published in between reaches neither.
So Felix registers the subscriber for live delivery first and only then reads the older records, which closes the range left to read.
On a durable stream every delivered record carries its offset, so a jump in offsets is a drop.
The broker doesn't wait for the subscriber to notice: it ends the subscription at the first drop and says which offset to resume from.

*Following one record:* a subscriber that last handled offset 30 resumes shard 2 at 31. Offsets 31 to 40 come from history and the ring's backlog, and offset 41 arrives live.

## How it works

### Where a subscriber starts

<div class="in-production">

**In production:** give a reader that must not miss records a durable stream, and use the cluster client. Save the offset of each record you have handled, after handling it, and resume at the next one. See [Reading without losing your place](https://docs.getfelix.dev/clients/resilient-clients/#reading-without-losing-your-place).

**Why:** Only a durable stream has offsets, so only there can a drop be seen and replayed. The cluster client resubscribes by itself after a drop or a lost connection. Saving after handling means a crash repeats one record instead of losing it.

</div>

A subscribe names where to start:

| Start | Where the subscriber begins |
| --- | --- |
| `Latest` | After the last committed record. It sees only what is published from now on. |
| `Earliest` | At the oldest record the stream still keeps. |
| `Offset(n)` | At offset `n`, the first record the subscriber has not seen. |

A stream shard keeps its recent records in memory, in its **replay ring**: 1024 records by default, within a byte bound.
Older records are only in the log on disk, so a subscriber that starts in the past may need three sources, in this order:

```mermaid
flowchart LR
    H["history,<br/>paged from the log"] --> B["backlog,<br/>copied from the ring"] --> L["live delivery,<br/>through its queue"]
```

<p class="figure-caption">The three sources of a resumed subscription. Each one ends exactly where the next one starts.</p>

An in-memory stream has no log, so it can be resumed only from what its ring still holds, and a start older than that is refused.
The error says the oldest offset the ring has.

### Register first, then read

Reading history first and registering after looks like the natural order.
It loses records, which is why the order of these steps is the whole design.

```mermaid
sequenceDiagram
    participant S as Subscriber
    participant L as Log
    participant P as Publisher
    participant R as Live delivery
    S->>L: read history up to the tail
    P->>R: publish offset 7
    Note over R: fanned out to the subscribers registered now, which do not include S
    S->>R: register
    Note over S: offset 7 is in neither the history S read nor its live feed
```

<p class="figure-caption">The natural order, and the record it loses. Offset 7 arrived after the read and before the registration.</p>

We do it the other way round.
Under the ring's lock, Felix copies the ring's records from the start position and registers the subscriber, in one step.
The ring append in [Fanout](fanout.md) takes the same lock and reads its list of subscribers while it holds it, so every publish lands on one side of the registration:

- It was appended before, so it is in the backlog the subscriber was given.
- Or it was appended after, so the subscriber was already on the list it was fanned out to.

Whatever is older than the ring is left to read from the log.
That range ends where the backlog starts and can no longer grow, because every newer record is already captured.
The subscriber's connection then pages through it from disk, at its own pace.

Registering under the lock can still produce a duplicate.
A publish can take its offset before the ring sees it, and then arrive live below the start the subscriber asked for.
So each subscription remembers its start and skips any live record below it, whether that is a whole batch or the front of one.

Entries past the commit can still be cut by a later leader, so on a Raft shard a reader never reads past what is committed.
`Latest` means after the last committed record, not after the log's tail.

### How a subscriber knows it missed something

<div class="in-production">

**In production:** resume after the last record you received, not at the offset a lag report names. Ask for a larger broker queue (`broker_sub_queue_capacity` in the Rust client) for a reader with bursty processing. See [Drops, lag and moves](https://docs.getfelix.dev/clients/resilient-clients/#drops-lag-and-moves).

**Why:** A frame can also be dropped after the queue, on its way out of the broker to a slow connection, and that frame can sit below an offset reported earlier. Resuming after the last record you received is right wherever the drop happened. A larger queue makes drops rarer, but it does not change what a drop is. [Slow consumers](../part7/slow-consumers.md) follows every place a record can wait.

</div>

Under the default overflow policy, a subscriber's queue drops records when it is full, as [Fanout](fanout.md) showed.
A subscriber has three ways to learn about it.

The first is a jump in offsets.
On a durable stream, each delivered batch carries the offset of its first record.
Consecutive records have consecutive offsets, with one exception: Raft's own entries, such as a new leader's blank entry, take an offset and are never delivered.
The batch after them says how many offsets it skipped, in `skipped_before`.
So a jump in offsets, less the skipped count, is exactly a drop.

The second is a lag report, and it covers the case the jump can't.
A jump is only visible once a later record arrives, so a subscriber that dropped the newest records, on a stream that then goes quiet, would never see one.
The broker therefore doesn't rely on the jump: it ends a durable-stream subscription at the first record its queue dropped.
It delivers everything queued before the drop, then sends `subscription_lagged` with the offset to resume from.
It does this even if nothing more is ever published.
Nothing at or above the drop is delivered, so the report normally arrives before any jump could be seen.
Every 0.8 client can read the report: `FEATURE_SUBSCRIPTION_LAGGED` is one of the features a client must offer before a 0.8 broker lets it connect.

The third is counters only.
An in-memory stream has no offsets, so a subscriber of one cannot tell it missed anything, and only the broker's `felix_sub_queue_dropped_total` shows it.

```mermaid
flowchart TD
    D["the queue drops a batch"] --> Q{"durable stream?"}
    Q -->|"no"| C["counted on the broker only"]
    Q -->|"yes"| E["queued batches delivered,<br/>then subscription_lagged"]
    E --> RS["the cluster client resubscribes<br/>after its last event, and the log fills the gap"]
```

<p class="figure-caption">What a drop looks like on each kind of stream.</p>

The cluster client turns a lag report into a resume.
It resubscribes after the last record it delivered, and the gap is replayed from the log by the path above.
A reader of a durable stream therefore loses nothing to a slow moment: it pays in latency instead.

## Try it

Start a one-broker cluster and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows.
Run these steps in one directory: two of them keep a number in a file there.
Publish six records to `orders`:

```sh
{{#include ../../labs/2.5-resume-from-an-offset/steps.sh:publish}}
```

You should see something like:

```text
{{#include ../../labs/2.5-resume-from-an-offset/sample/publish.txt}}
```

Your offsets may differ.
They rise, and the log also holds a record `felix-cluster` published first.
A subscriber that starts "in the past" needs an offset in the middle, so find the offset of `r3`, the fourth record in the log, and keep it in a file:

```sh
{{#include ../../labs/2.5-resume-from-an-offset/steps.sh:pick-start}}
```

You should see something like:

```text
{{#include ../../labs/2.5-resume-from-an-offset/sample/pick-start.txt}}
```

Now subscribe from that offset, and ask for five records.
`tee` keeps a copy of what the subscriber prints in a file named `seen`:

```sh
{{#include ../../labs/2.5-resume-from-an-offset/steps.sh:subscribe}}
```

The subscriber prints `r3` to `r6` at once, because they were published before it started.
Then it waits: only four records are there and it asked for five.
In another terminal, in the same directory, publish a record:

```sh
{{#include ../../labs/2.5-resume-from-an-offset/steps.sh:publish-live}}
```

You should see something like:

```text
{{#include ../../labs/2.5-resume-from-an-offset/sample/publish-live.txt}}
```

The subscriber prints it as it arrives, and exits with its fifth record:

```text
{{#include ../../labs/2.5-resume-from-an-offset/sample/subscribe.txt}}
```

The first four were already in the shard's replay ring when you subscribed, so the broker copied them as the backlog.
The last arrived live.
There is no seam between them: each offset follows the one before.
The shard holds far fewer than 1024 records, so this lab does not reach history paged from disk.

The subscriber has now stopped, as a crashed reader would.
Publish two more records while nobody is listening:

```sh
{{#include ../../labs/2.5-resume-from-an-offset/steps.sh:publish-away}}
```

You should see something like:

```text
{{#include ../../labs/2.5-resume-from-an-offset/sample/publish-away.txt}}
```

Resume after the last offset in `seen`, the one the reader handled last:

```sh
{{#include ../../labs/2.5-resume-from-an-offset/steps.sh:resume}}
```

You should see something like:

```text
{{#include ../../labs/2.5-resume-from-an-offset/sample/resume.txt}}
```

The subscriber prints `r8` and `r9` and nothing else.
It repeats no record and misses none, though the records it wanted were published while it was away.
Saving the offset after handling a record is what made the resume exact.

Last, ask for a start that is not in the log.
A start past the tail is refused, and the error names the tail, the next offset the shard will assign:

```sh
{{#include ../../labs/2.5-resume-from-an-offset/steps.sh:past-tail}}
```

You should see something like:

```text
{{#include ../../labs/2.5-resume-from-an-offset/sample/past-tail.txt}}
```

A start below the oldest record is not refused here, because nothing has been trimmed.
The subscriber begins at the oldest record the log holds, which is where `Earliest` begins:

```sh
{{#include ../../labs/2.5-resume-from-an-offset/steps.sh:below-start}}
```

You should see something like:

```text
{{#include ../../labs/2.5-resume-from-an-offset/sample/below-start.txt}}
```

The subscription you resumed took its backlog and its live records under one lock, so the two halves met at one offset, as in [Register first, then read](#register-first-then-read).
Resuming after the last offset you handled is the rule that makes a restart, or a drop, lose nothing.
This lab does not show a start below a trimmed log: `felixctl stream trim` needs a token with `stream.trim`, and the lab cluster's token does not have it.

## The code

### Registering and copying the backlog together

This is the body of `StreamState::register_clamped`, in `crates/server/felix-broker/src/stream/state.rs`:

<!-- expect-end: (backlog, backlog_start, subscriber_id, receiver) -->
<!-- expect: let state = self.log_state.lock(); -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/stream/state.rs:953:988}}
```

Listing: The backlog copy and the registration, under one lock.

`register_with_backlog`, just above it in the same file, is the same handoff without the clamp.
The test in [Proving it](#proving-it) drives that one.

What to notice:

- `state` is the ring's lock, taken on the first line and released by `drop(state)` only after `register_subscriber_sized`.
- The start is clamped to the oldest record the ring still holds. The caller learns `backlog_start`, and reads the log only below it.
- Each backlog record keeps its own offset. The comment explains why: the ring can have a hole, and numbering records by position would mislabel every one after it.

The other half of the handoff is at the end of the ring append, `StreamState::append_batch_at`, in the same file:

<!-- expect-end: Some((self.subscribers_snapshot.load_full(), skipped_before)) -->
<!-- expect: // Captured while the log lock is still held, so any subscriber that -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/stream/state.rs:679:681}}
```

Listing: The subscriber list a publish is fanned out to is read under the same lock.

### The range left to read

From `Broker::subscribe_from_sized`, in `crates/server/felix-broker/src/broker/subscribe.rs`, just after the registration:

<!-- expect-end: None -->
<!-- expect: // Anything older than the ring has to come from disk, and only a -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/broker/subscribe.rs:242:259}}
```

Listing: Whatever is older than the ring becomes a closed range to read from the log.

`HistoryRange` is half-open, `[from_offset, until_offset)`.
`until_offset` is where the backlog begins, so the three sources meet with no overlap and no gap.
An in-memory stream has nothing on disk, so a start older than the ring is refused.

### Stopping at the first drop

From `SubscriptionReceiver`, in `crates/server/felix-broker/src/stream/subscription.rs`:

<!-- expect-end: past -->
<!-- expect: fn past_lag(&mut self, envelope: &DeliveryEnvelope) -> bool { -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/stream/subscription.rs:313:323}}
```

Listing: Once a batch has been dropped, nothing at or above it is delivered.

The queue may have room again after a drop, and later batches may be in it.
Delivering them would leave a hole below them that the subscriber might not notice.
So once the subscription ends on lag, any batch at or past the first drop closes the queue instead of being delivered.

## What goes wrong if you get this wrong

Reading history before registering is the order in the first diagram, and it is the one that looks right.
A record published between the read and the registration reaches neither.
Felix's notes for contributors give it as an example of a past defect that came from doing things in the natural order.

Registering first is not enough without the ring's lock.
If the backlog were copied, the lock released, and the subscriber then registered, a publish could land in the moment between.
It would be appended after the copy, and fanned out to a list without the new subscriber.
The exercise below opens exactly that moment.

A queue that drops silently, on a stream that then goes quiet, leaves the subscriber sure it is up to date.
That is why the lag report exists, and why it is sent even with nothing more to deliver.

## Proving it

`crates/server/felix-broker/tests/durable_streams.rs` tests each seam of a resume.
The one for this chapter is `the_backlog_to_live_handoff_loses_nothing_under_concurrent_publishes`.
A publisher writes 400 records flat out while a subscriber joins part way through.
The subscriber must get every record from its start, once, in order.

```sh
cargo test -p felix-broker --test durable_streams the_backlog_to_live_handoff
```

**Try breaking it.**
In `StreamState::register_with_backlog`, in `crates/server/felix-broker/src/stream/state.rs`, release the lock before registering.
The window is very short, so add a sleep to make it wide enough to see:

```rust,broken
drop(state);
std::thread::sleep(std::time::Duration::from_millis(1));
let (subscriber_id, receiver) = self.register_subscriber();
```

Before you run it, predict what the subscriber will see: duplicates, missing records, or records out of order.
Run the test again.
It fails after about 30 seconds, with a message like `timed out after 210 of 276 records`.
The exact numbers vary from run to run.
The message blames a slow machine, but here it means lost records: the publisher had finished, so the missing ones were never coming.
They were published inside the window, after the backlog was copied and before the subscriber registered.
Without the sleep, the test usually still passes.
The window is too short for a test to hit reliably, so only the lock rules the loss out.
Revert the change when you are done.

An operator would see nothing on the broker: no drop is counted, because no queue was full. Only a subscriber that checks its offsets for jumps would notice, which is why this rule needs a lock and not a metric.

`a_subscription_ends_at_its_first_drop_and_says_where_to_resume`, in the same file, covers the lag report.
It gives a subscriber a queue of one batch and publishes three.
It then checks that the subscription ends after the first with `lagged() == Some(1)`, with nothing more published.

## Further reading

- [Reading without losing your place](https://docs.getfelix.dev/clients/resilient-clients/#reading-without-losing-your-place): checkpoints, resuming one shard or a sharded stream, and drops, lag and moves.
- [Slow consumers](https://docs.getfelix.dev/clients/resilient-clients/#slow-consumers): the broker's queue and the client's own.
- [Pub/Sub](https://docs.getfelix.dev/features/pubsub/): delivery semantics, and reading a range without subscribing.
- [Durable storage](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/durable-storage.md), "Resuming a subscription": the design of the history, backlog and live phases.

## What comes next

This ends the record's life inside one broker, told as logic.
[Tasks, threads and blocking](tasks-threads-and-blocking.md) walks the same path again, asking which task or thread runs each stage and where each one may wait.
