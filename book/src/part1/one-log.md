# One kind of log, many semantics

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 2 lines here rest on the mechanism it replaces. Also felix #3360 (a consumer group's claim becomes leader-held with a visibility lease, not an entry in the log; a failover redelivers claimed records): about 3 lines here rest on claim entries. Both are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> How can a stream, a cache and a queue all be built from the same kind of log?

*Terms used here:* [offset](../appendices/glossary.md#offset), [shard](../appendices/glossary.md#shard), [durable stream](../appendices/glossary.md#durable-stream), [consumer group](../appendices/glossary.md#consumer-group).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). Felix 0.8.0 will have a shard's leader hold a consumer group's claims itself, under a visibility lease, where today each claim is an entry in the log. A change of leader will then hand claimed records out again ([#3360](https://github.com/GetFelix/felix/issues/3360)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

Felix stores one kind of thing: an append-only log of records.
Every stream shard is one of these logs, and so is every cache shard.
A semantic is a way of reading a log.
A stream reads its log forward, and a consumer group reads the same stream log through a shared cursor.
A cache reads a log of its own, by folding it into a table of each key's latest value.

## How it works

Suppose a cache were a separate storage system, with a format and code of its own.
It would need its own durability, recovery and replication, each a second implementation of something the log engine already gets right, with its own bugs.
We didn't build it that way.
A cache shard is a log of the same kind as a stream shard.

Picture a log as a row of numbered records.
Each record has an offset, and offsets only grow.
Felix keeps many such logs: each stream shard has one, holding the records published to it, and each cache shard has another, holding only that cache's puts, deletes and counter adds.
A reader is a marker pointing into one of these rows.

```mermaid
flowchart LR
    S0["0: order 17"] --> S1["1: order 18"] --> S2["2: order 19"] --> S3["3: order 20"]
    SUB(["stream subscriber"]) -.-> S3
    QC(["queue cursor"]) -.-> S1
```

<p class="figure-caption">A stream shard's log. A subscriber and a consumer group's cursor read the same records, each at its own position.</p>

A stream subscriber holds one offset and moves through every record in order.
A queue cursor marks where a consumer group has finished, so it moves only as records are acknowledged.
Both read the same records, which is why a stream can be fanned out to subscribers and worked through by a group at once.

```mermaid
flowchart LR
    C0["0: put a=1"] --> C1["1: put b=7"] --> C2["2: put a=2"] --> C3["3: delete b"]
    CA(["cache: a"]) -.-> C2
    W(["cache watcher"]) -.-> C3
```

<p class="figure-caption">A cache shard's log, a separate log of the same kind. The cache holds what each key's newest record wrote, and a watcher follows the log forward.</p>

A cache keeps one entry per key, the value that key's newest record wrote, so in the picture `b` has no entry: its newest record is a delete.
A watcher is told every put and delete, in the order the log holds them.

### What logs share, and what they do not

Every log, whatever reads it, is kept by the same log engine, as [What Felix is for](what-felix-is-for.md) said.
The engine provides durability, recovery after a crash, placement of shards on brokers, and replication, so a cache shard is as durable and as replicated as a stream shard.

Order is the one thing logs don't share.
Each log is ordered on its own, and stream shards and cache shards are routed independently.
So a publish to a stream and a put to a cache land in different logs with no order between them.
A stream subscriber never sees a cache put, and a cache watcher never sees a publish.

The same boundary limits atomic commits.
A commit writes one record to one stream shard's log, together with that shard's own keyed state, and that state is not a Felix cache.
So a cache put cannot be part of a commit.

### Streams: a stream's log, read forward

A stream is the plainest reading: the log holds the records as published, and a subscriber holds an offset while the broker keeps a bounded queue for it.
Nothing needs rebuilding after a restart, because a subscriber's position comes from the client.
Two records in one shard arrive in the order they were written.
Records in different shards have no order between them.

### Caches: a log of their own, folded into a table

<div class="in-production">

**In production:** create caches with `--consistency quorum --replication 3`, on brokers started with `FELIX_DURABLE_STORAGE_DIR`. See [Replicated cache](https://docs.getfelix.dev/deployment/choosing-a-configuration/#replicated-cache).

**Why:** A cache is kept in a log only on brokers with a storage directory. A `Quorum` put is acknowledged once a majority holds it. A read confirms with a majority that its broker still leads the shard before it answers, which rules out a stale read from a leader that has been replaced.

</div>

A cache write is an append to the cache shard's own log.
A put appends a record carrying the key and value, a delete one carrying the key, and a counter add one carrying the key and a signed delta.
The log is replicated by a Raft group, as a stream shard's is, so a write is acknowledged once its record is committed.

Every broker that holds a copy of the shard then **applies** the committed record to a table it keeps in memory.
The table maps each key to its value, a version and an expiry time.
The version is the offset of the put that wrote the value.
A read is answered from the leader's table, once a round with a majority has confirmed that it still leads.

```mermaid
sequenceDiagram
    participant C as Client
    participant L as Cache shard's log
    participant T as Table, in memory
    C->>L: put a = 2
    L-->>T: committed at offset 2, so apply it: a = 2, version 2
    C->>T: get a
    T-->>C: a = 2, version 2
```

<p class="figure-caption">A put is appended to the log, and applied to the table once it commits. A get reads the table.</p>

The table is derived state, which means the log is the only thing that has to be durable.
A broker that restarts rebuilds the table by applying the log again.

Applying a long log from its first record would be slow, and the log would grow without bound.
So each member writes a **snapshot** of its table from time to time and drops the part of the log the snapshot covers.
A snapshot writes nothing to the log, so a record's offset is the same on every member.

Two members that apply the same records must end with the same table, and a clock would break that, so applying a record never reads one.
Instead the leader stamps each record with a time when it writes it, and every member judges expiry by that stamp.

Because every member holds the table in memory, a cache shard's state has a fixed bound, a little under 1 GiB.
A put or a counter add that would pass it is refused with `cache_full`.

### Queues: a stream's log, read through a shared cursor

<div class="in-production">

**In production:** run a consumer group on a stream created with the production default: `Quorum`, a replication factor of 3, `on_commit`. Set the visibility timeout and the attempt bound to fit your jobs, and write handlers that are safe to run twice. See [Work queue](https://docs.getfelix.dev/deployment/choosing-a-configuration/#work-queue).

**Why:** A group inherits its stream's durability, so the stream's settings are the queue's. Delivery is at least once, and a record comes back when its worker does not answer in time, or when the answer to its acknowledgement is lost. The stream's shard count sets how many workers make progress in parallel.

</div>

A consumer group is a position in a stream shard's log, shared by all the group's consumers, plus bookkeeping for what is currently handed out.
That shared position is the group's **cursor**, and the records themselves are the stream's.

The group's own state is small: its cursor, the offsets currently out with a consumer, the offsets finished out of order above the cursor, and the offsets it gave up on, called **dead letters**.
Each change to that state is itself an entry in the stream shard's log, beside the published records.
Every copy of the shard reads those entries in the same order and computes the same state, so a new leader knows where the group had got to.
Subscribers are never shown these entries.

A consumer claims a record, works on it, and acknowledges it.
A claim that is not answered within the group's visibility timeout lapses, and the record is handed out again.
One bad record could otherwise stop the group, so a record that has been tried too many times is set aside as a dead letter.
The cursor moves forward only over a run of acknowledged records with no gaps, and that rule is what makes the queue at-least-once: nothing below the cursor is unfinished.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Owed: appended to the stream
    Owed --> Claimed: handed to a worker
    Claimed --> Done: acknowledged
    Claimed --> Owed: handed back, or the claim lapses
    Claimed --> DeadLetter: attempts reach the bound
    DeadLetter --> Owed: an operator redrives it
    Done --> [*]
```

<p class="figure-caption">The life of one record in a consumer group.</p>

A record that is never acknowledged never reaches `Done`, so the cursor cannot pass it.

## Try it

Start a one-broker cluster and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows.
`orders` is one stream shard, so it is one log.
Publish three records to it:

```sh
{{#include ../../labs/1.4-one-log-three-readings/steps.sh:publish}}
```

You should see something like:

```text
{{#include ../../labs/1.4-one-log-three-readings/sample/publish.txt}}
```

Each publish prints the offset its record landed at.
Your offsets may differ, because some entries in the log hold no record.

Now read the log as a stream subscriber does:

```sh
{{#include ../../labs/1.4-one-log-three-readings/steps.sh:subscribe}}
```

You should see something like:

```text
{{#include ../../labs/1.4-one-log-three-readings/sample/subscribe.txt}}
```

The subscriber sees every record, from `felix-cluster`'s own probe record to your three, in order.
It holds one offset, and each record moves it forward.

Now read the same log as a consumer group.
Polling a group that does not exist yet creates it, and its cursor starts at the beginning of the log.
Save the output, because you will acknowledge from it:

```sh
{{#include ../../labs/1.4-one-log-three-readings/steps.sh:poll}}
```

You should see something like:

```text
{{#include ../../labs/1.4-one-log-three-readings/sample/poll.txt}}
```

The group was handed the same four records the subscriber saw.
Each line is a claim, `shard:offset:attempts`, and the record beside it.
The subscriber's reading did not use anything up, so both readings got everything.

Ask the group where it stands:

```sh
{{#include ../../labs/1.4-one-log-three-readings/steps.sh:describe-claimed}}
```

You should see something like:

```text
{{#include ../../labs/1.4-one-log-three-readings/sample/describe-claimed.txt}}
```

`IN_FLIGHT` counts four records handed out and not yet finished.
`COMMITTED` is the group's cursor, and it has not moved.
The cursor moves only as records are acknowledged.
Acknowledge all four claims, then look again:

```sh
{{#include ../../labs/1.4-one-log-three-readings/steps.sh:ack}}
```

You should see something like:

```text
{{#include ../../labs/1.4-one-log-three-readings/sample/ack.txt}}
```

```sh
{{#include ../../labs/1.4-one-log-three-readings/steps.sh:describe-acked}}
```

You should see something like:

```text
{{#include ../../labs/1.4-one-log-three-readings/sample/describe-acked.txt}}
```

Every claim is finished with no gap, so the cursor has reached the tail and `LAG` is zero.
This lab leaves a file, `claims.txt`, in your directory, so remove it when you are done.

A cache is a separate log, read as a table.
Put the same key twice, then read it:

```sh
{{#include ../../labs/1.4-one-log-three-readings/steps.sh:put}}
```

You should see something like:

```text
{{#include ../../labs/1.4-one-log-three-readings/sample/put.txt}}
```

```sh
{{#include ../../labs/1.4-one-log-three-readings/steps.sh:get}}
```

You should see something like:

```text
{{#include ../../labs/1.4-one-log-three-readings/sample/get.txt}}
```

Both puts went into the cache shard's log, and the table holds only the newest.
`felixctl` cannot show the cache's log, so you see the table and not the first put.
The subscriber and the group read one log in two ways, and the cache read a second log by folding it into a table, as the chapter described.

## The code

### A cache write is a change to the table

This is where a committed put is applied.
It is the put arm of `CacheState::write`, in `crates/server/felix-replication/src/raft/cache/state.rs`:

<!-- expect-end: Answer::Written { version: index } -->
<!-- expect: let here = self.live_version(key, stamp); -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/cache/state.rs:397:418}}
```

Listing: A committed put applied to the cache's table.

What to notice:

- `index` is the record's offset in the log, and `stamp` is the time the leader gave it. Nothing here reads a clock, so every member reaches the same answer.
- `here` is the version the key holds now, if its value has not expired at `stamp`. A conditional put is judged against it, and a refusal names it.
- `version: index` makes the put's own offset the version of the value it wrote. A later put always has a higher version.
- `full` is the bound on the table's size. A put that would pass it is answered `Full` and changes nothing.
- The entry holds the value itself. A put replaces the entry, and the older record stays in the log until a snapshot covers it.

And this is a read.
It is the body of `CacheState::read`, in the same file:

<!-- expect-end: } -->
<!-- expect: let Some(entry) = self.entry(key) else { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/cache/state.rs:644:658}}
```

Listing: The body of `CacheState::read`: a cache read.

A read looks the key up and returns the value from the table.
It judges expiry at the later of the broker's clock and `self.time`, the stamp of the last record applied.
`Read::Expire` is the case where the clock says a value has expired and the log does not yet.
The leader then commits a delete of that version first, and answers after applying it.
So a read never returns an expired value, and every member still agrees on when it went.

### A queue cursor moves only over a contiguous run

This is the core of `GroupTracker::ack` in `crates/server/felix-broker/src/queue/tracker.rs`:

<!-- expect-end: (self.committed != before).then_some(self.committed) -->
<!-- expect: let before = self.committed; -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/queue/tracker.rs:302:310}}
```

Listing: The core of `GroupTracker::ack`: the cursor moves only over a run with no gaps.

Just above these lines, the acknowledged offset goes into `acked_ahead`, a set of offsets finished out of order.
The `while` loop then moves `committed` forward one offset at a time, but only while the next offset is in that set.
If offset 0 is still out with a consumer, acknowledging 1, 2 and 3 moves nothing.
When 0 is acknowledged, the loop runs through all four at once.

```mermaid
flowchart LR
    cb(["cursor"]) --> b0["0<br/>claimed"]
    b0 ~~~ b1["1<br/>acked"] ~~~ b2["2<br/>acked"] ~~~ b3["3<br/>acked"] ~~~ b4["4<br/>owed"]
```

<p class="figure-caption">Before: 1, 2 and 3 are acknowledged, but 0 is still out, so the cursor stays at 0.</p>

```mermaid
flowchart LR
    a0["0"] ~~~ a1["1"] ~~~ a2["2"] ~~~ a3["3"] ~~~ a4["4<br/>owed"]
    ca(["cursor"]) --> a4
```

<p class="figure-caption">After 0 is acknowledged, the run is closed and the cursor moves to 4 in one step.</p>

The function returns the new position only if it moved, so the caller records a new cursor only when there is one to record.

## What goes wrong if you get this wrong

A separate storage system for caches would have meant a second implementation of durability, recovery and replication, each with its own bugs, as described at the start of this chapter.
Because a cache shard is a log of the same kind as a stream shard, the same machinery replicates it, and for the same reason it survives losing the broker that leads it.

A cursor that skipped a gap would lose work.
Suppose the cursor jumped to the highest acknowledged offset.
Consumer A holds record 0 and consumer B acknowledges record 1, so the cursor moves to 2.
Then A crashes before answering.
Record 0 is below the cursor and counts as finished, so it is never handed out again, and the queue has lost work without any error.

## Proving it

`crates/server/felix-broker/src/queue/tracker/tests.rs` exercises each rule of the shared cursor on its own.
The one for this chapter is `the_cursor_does_not_advance_over_a_gap`:

```sh
cargo test -p felix-broker --lib queue::tracker::
```

Try breaking it.
In `GroupTracker::ack`, replace the `while` loop with a jump to the highest offset seen:

```rust,broken
self.committed = self.committed.max(offset + 1);
```

Before you run it, predict which offset the cursor will now skip over.
Run the tracker tests again.
Three fail: `the_cursor_does_not_advance_over_a_gap`, `every_offset_is_finished_exactly_once`, and `a_dead_letter_above_the_cursor_can_be_redriven`.
The first stops at its first assertion, `"1 is acked but 0 is not"`.
That is the lost record from the previous section, caught in a unit test.
Revert the change when you are done.

The cache's table has tests of its own in `crates/server/felix-replication/src/raft/cache/tests.rs`.
`members_agree_at_every_index` applies random writes to two tables, one of them restored from a snapshot part way through.
It checks that both give the same answer to every write and hold the same state after it.
`apply_and_snapshot_read_no_clock` fails if the code that applies a record ever names a clock.

```sh
cargo test -p felix-replication --features raft --lib raft::cache::
```

## Operating notes

### Durable streams and retention

<div class="in-production">

**In production:** make a stream durable when its records must survive a restart, and set retention on every durable stream. See the [hardening checklist](https://docs.getfelix.dev/deployment/production/#hardening-checklist).

**Why:** An in-memory stream keeps nothing across a broker restart. A durable stream with no retention keeps every record for ever, so its disk use grows without bound.

</div>

## Further reading

- Part 6, [Projections](../part6/index.md): each of these readings in depth, from the broker's side.
- [One core log, many semantics](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/projections.md): what each reading promises, with the test for each claim. Parts of this page are out of date at this release.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Cache and counters": the cache's table, snapshots, expiry and the size bound.
- [Cache](https://docs.getfelix.dev/features/cache/): TTLs, conditional writes and keyed watches.
- [Queues](https://docs.getfelix.dev/features/queues/): claims, acknowledgements, redelivery and dead letters.
- [Semantics](https://docs.getfelix.dev/architecture/semantics/): ordering and delivery guarantees.

## What comes next

[A map of the code](code-map.md) shows where these logs and their readers live in the source.
It also shows why the broker's logic is kept apart from the process that runs it.
