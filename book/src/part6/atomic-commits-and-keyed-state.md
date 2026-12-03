# Atomic commits and keyed state

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 2 lines here rest on the mechanism it replaces. Also felix #3361 (an in-memory stream shard becomes a one-member Raft group over a log held in memory; its control-plane-assigned owner, lease and generation go): about 2 lines here rest on an in-memory shard having no log and one placed owner. The issue does not say whether such a stream gains offsets. All are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> How do an event and the state it changes land together or not at all?

*Terms used here:* [atomic commit](../appendices/glossary.md#atomic-commit), [projection](../appendices/glossary.md#projection), [shard](../appendices/glossary.md#shard), [routing key](../appendices/glossary.md#routing-key), [offset](../appendices/glossary.md#offset), [commit hold](../appendices/glossary.md#commit-hold), [replay ring](../appendices/glossary.md#replay-ring), [read index](../appendices/glossary.md#read-index), [conditional publish](../appendices/glossary.md#conditional-publish), [head trim](../appendices/glossary.md#head-trim), [fleet feature](../appendices/glossary.md#fleet-feature), [unknown outcome](../appendices/glossary.md#unknown-outcome).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). Felix 0.8.0 will run each shard of an in-memory stream as a Raft group of one member, over a log held in memory. Today such a shard has no log, and one owner placed by the control plane ([#3361](https://github.com/GetFelix/felix/issues/3361)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

An atomic commit is one record in one stream shard's log.
The record holds an event and a list of changes to the shard's **keyed state**, a small table of keys and values that belongs to that shard.
Everything in Felix already writes, replicates, commits and cuts a record whole, which means we need no extra protocol to keep an event and its state together.
They are one append.

A stream reader sees the record as its event, at the record's offset.
A state reader sees the values the record wrote, with that offset as their version.
Because the broker makes both visible in one step, no reader on any broker finds one without the other.

## How it works

### The problem: two writes that should be one

When an order service takes an order, it has to publish an `order placed` event, and it also has to record that order 42 now has the status `placed`.
Those are two writes to two places, called a **dual write**, and either one can fail after the other has succeeded.

If the event is published and the status write fails, consumers act on an order the service has no record of.
In the other direction, a failed publish after a successful status write leaves an order that exists and that nobody downstream ever hears about.

The usual repairs, an outbox table or change data capture, have a second process publish the event from the database.
That works, but you now own another moving part, along with its lag and its failures.

The atomic commit, which [What Felix is for](../part1/what-felix-is-for.md) listed among Felix's projections, removes the second place.

### One record

Split a commit into an event record and a state record, and a leader can stop with the first replicated and the second not.
So we put both in one record.

A commit names one stream and carries an entity key, which picks the shard the way a publish's routing key does.
It carries exactly one event, the payload stream readers will see.
It also carries any number of state changes, each a put of a key and value or a delete of a key, applied in order.

The broker encodes the event and the changes into one payload and writes it as one record with the **commit** kind.
[Segments and the byte format](../part3/segments-and-the-byte-format.md#the-record) showed the kind bits in a record's header; a commit is bit 28.
On a Raft shard the record is one log entry, with an entry tag of its own.

```mermaid
flowchart LR
    C["commit:<br/>event + put order-42 + delete cart-42"] --> R["one record, kind: commit<br/>offset 57"]
    R --> E["stream readers:<br/>the event, at offset 57"]
    R --> S["keyed state:<br/>order-42 = placed, version 57<br/>cart-42 removed"]
```

<p class="figure-caption">One commit is one record. Each kind of reader takes its own part of it, at the same offset.</p>

That single record is the whole design, and it is enough because every layer below already promises all-or-nothing for a record:

| Layer | What it already does with a record |
| --- | --- |
| Storage | One header, one checksum, one offset. A torn write loses the whole record at [recovery](../part3/recovery.md). |
| Raft | One entry. A member's log holds it or does not, and a new leader cuts an uncommitted tail at an entry boundary. |
| Acknowledgement | An entry is committed or it is not. There is no half-committed entry to acknowledge. |

We give a commit exactly one event because a record has exactly one offset.
A client refuses a commit with no event, or with two, before it sends anything.

And since a queue is a stream read through a consumer group, a commit can enqueue a job along with its state change, just as it can publish an event.

### The keyed state

Each stream shard has a keyed state, a table from string keys to byte values that is a projection of that shard's own log.
Every member of the shard's Raft group folds the commit records in its log into the table, in offset order.
A put sets the key's value and stamps it with the commit's offset as its **version**.
A delete removes the key.

This table is never stored, since it can be derived: no file holds it and no snapshot carries it.
A broker builds it from its own log the first time it is asked for, and after that keeps it current as commits are delivered.
Whenever the in-memory view of the shard is reset, the broker throws the table away and builds it again on the next read.

Don't mistake this state for a Felix cache.
A cache is a different log, with its own shards and its own Raft groups, as [Caches](caches.md) covers.
A stream shard's state, by contrast, has no time to live, no watches and no conditional writes on a key.

### Both parts become visible in one step

One record makes the commit atomic in the log, but your readers don't read the log directly, and the two reading paths could still drift apart.
There are three places where the broker has to keep them together.

**On the leader.**
Like a publish, a commit joins the shard's commit hold and waits for Raft to commit its entry.
When it is released, its event is appended to the replay ring and its changes are applied to the state table under the same lock.
Every subscriber registers under that lock too, as [Subscribing](../part2/subscribing.md#register-first-then-read) showed, which is why a reader sees the ring and the table both before the commit or both after it.
The client can be answered before that step: its answer waits for the commit, and for the batch to be queued behind earlier ones.
Even then, a writer's next state read finds what it just wrote, because a state read waits for the table, as [Reading state](#reading-state) shows.

**On a follower.**
A follower delivers from its own log. It reads the commit record whole, then hands the event to its subscribers and applies the changes to its table, at the same offset.

**On a rebuild.**
A member's log can hold entries past the commit that a later leader may cut, as [Reading safely](../part5/reading-safely.md#the-read-bound) explained.
For that reason a table built from the log reads only what is committed.
A state read that would need those entries is refused as not ready, and the client retries.

Stream readers never see the stored record, because on its way out a commit record's payload is replaced by the event it carries.
To a subscriber, a history read, a consumer group or a Kafka client, a commit's event looks no different from a plain publish.

### Reading state

A state read, `state_get`, names the stream, the entity key and the state key, and the shard's leader answers it with three things:

| Field | What it holds |
| --- | --- |
| `value` | The key's value, or nothing if the key was never written or was deleted |
| `version` | The offset of the commit that wrote the value |
| `as_of` | The offset of the last commit the answer reflects |

Every commit at or below `as_of` is reflected and no later one is, and you can read the events of all of them from the stream.

```mermaid
sequenceDiagram
    participant C as Client
    participant L as Shard's leader
    participant G as Raft group
    C->>L: state_get order-42
    L->>G: read-index round: do I still lead?
    G-->>L: yes, and the commit index is 57
    Note over L: wait until the table holds every record up to 57
    L-->>C: value placed, version 57, as_of 57
```

<p class="figure-caption">A state read. The leader confirms its term, then waits for its own table before it answers.</p>

A deposed leader that has not noticed yet could answer from an old table.
To rule that out, the leader confirms that it still leads before it takes the value, with the read-index round of [Reading safely](../part5/reading-safely.md#the-read-index).

The table can also trail the log.
A history read stops at the commit index.
The table, though, moves only when the leader releases a commit from the hold, and under the `Block` overflow policy one full subscriber queue can delay that release.
You could then fetch an event from history and read state that does not show it yet, so the leader also waits until the table holds every record committed at the point it confirmed.
A read that waits past the publish timeout is refused as not ready.

### A commit at an expected offset

A writer that reads state and computes from it can find that someone else wrote in the meantime, and a plain commit says "write this" regardless.
A conditional commit, `commit_if`, says "write this only if it lands at offset `n`", where `n` is the shard's next offset as the writer last saw it.
This is the conditional publish of [Claiming a place in line](../part2/claiming-a-place-in-line.md#not-every-entry-holds-a-record) with state attached.

It gives you optimistic concurrency without a lock:

1. Read the state, and note `as_of`.
2. Compute the next event and the new state.
3. Commit at the shard's next offset.
4. If refused, someone else wrote first. Read the state again, compute again, and commit at the next offset the refusal named.

You might expect the next offset to be `as_of + 1`.
That holds only when nothing but commits has been written since `as_of`, because `as_of` is the offset of the last commit and does not count a plain publish, a blank entry or a refused commit.
A refused commit is itself written, as a blank that takes the next offset and leaves `as_of` where it was.
So if you retry at `as_of + 1` after a refusal, you are refused again, take another offset, and never catch up.
Retry at the offset in the refusal, which is the log's own next offset, and the commit lands unless another writer got there first.
Before any refusal a writer can only guess, and the first one corrects the guess.

The condition covers the whole shard and counts every entry, including other writers' publishes and a new leader's blank entry.
That makes it a fence for a single writer per shard.
It also means that two writers updating different keys on one shard refuse each other, and we have not built a condition on one key's version.

The leader's log decides the condition at the entry's final index.
A commit that misses its offset is stored as a blank entry, which takes one offset and holds no record.
So none of the commit is written and the answer names the offset after the blank.

A conditional publish makes the same check but carries no state, so when a change to state must land with its event, you need a commit.

### Where a commit goes

The stream's own mapping hashes the entity key to a shard, so every commit for one entity lands on that shard and is ordered there.
If you own your partitioning, you can name the shard instead.
The entity key still travels with the commit but no longer picks the shard, which means your state reads have to name that same shard.

A commit is never forwarded between brokers.
A broker that does not lead the shard answers `not_leader`, and the [cluster client](../part7/the-cluster-client.md#forwarding-and-redirects) goes to the leader it names.

A `Quorum` commit is answered when Raft commits its entry, under every fsync mode.
On a relaxed broker a plain publish can be answered on a written majority, as [Making it durable](../part2/making-it-durable.md#when-the-publisher-is-answered) showed, but a commit never is.
Its answer has to wait for the state table anyway.

### What atomic does not cover

A commit writes one log, and two streams, two shards of one stream, or a stream and a cache are separate logs.
A client refuses a commit whose operations name different streams before it sends anything.
Felix never splits a commit, and atomicity across logs would need two-phase commit between Raft groups.
Felix has a written design for it, `docs/cross-shard-commit.md`, and none of it is built.

Resending isn't covered either, because a commit is not idempotent.
A commit record and an idempotent producer's record are different record kinds, so a commit cannot carry a producer's sequence.
If you lose the answer to a plain commit and send it again, you may write it twice.
The safe way to resend is a conditional commit, since a second copy cannot land at an offset the first already took.
[Unknown outcomes and retries](../part7/unknown-outcomes.md#conditional-publishes-and-other-requests) covers the client's side.

Nor can you commit to an in-memory stream.
A commit needs the shard's log, so a stream without one refuses it.

### State lives as long as its records

A trim that hid a commit record would remove the state that record wrote, with no error, because the table is rebuilt from the retained log and nothing else holds it.

So a stream that holds any commit takes no head trim.
A client's `trim_before` on it is refused with `stream_has_commits`.
Retention's own trim is refused the same way, and as [Retention and trimming](../part3/retention-and-trimming.md#the-trim-hides-and-every-member-agrees) noted, the shard's leader counts the refusal and writes nothing.

You pay for this in two ways, and both costs grow with the stream's history.
Since the shard's log is never shortened, its disk use only rises.
A rebuild also reads the whole log, which makes the first state read after a restart take time in proportion to it.

### Turning it on

A broker built before the commit entry existed refuses that kind of entry.
We therefore have a cluster take commits only once its fleet has finalized two fleet features, `atomic_commit` and `raft_atomic_commit`.
A new cluster starts with both, and a lone broker needs neither.
Until then a commit is refused with `invalid_request`, and nothing is proposed.

## Try it

Start a one-broker cluster and point `felixctl` at it as [Running the labs](../introduction.md#running-the-labs) shows.

`felixctl` has no command that commits or reads state, so this lab uses a short program built on the client.
Its `place` verb makes one commit on `orders`, with the entity key `order-42`: the event `order-42 placed`, a put of the order's status, and a delete of `cart-42`.
The cart was never written, so the delete changes nothing here.
`read` is a `state_get`, and `race` makes two `commit_if` calls from one read.

Make a crate named `commit-an-event-with-state` with these dependencies, and `src/main.rs` below:

```toml
[dependencies]
felix-client = { git = "https://github.com/GetFelix/felix", tag = "{{felix_ref}}" }
tokio = { version = "1", features = ["macros", "rt-multi-thread"] }
anyhow = "1"
```

```rust
{{#include ../../labs/rust/src/bin/commit-an-event-with-state.rs}}
```

Build it with `cargo build --release`, and put its `target/release` directory on your `PATH`.
Run the commands from the directory that holds `token.jwt` and `brokers.pem`.

Place the order:

```sh
{{#include ../../labs/6.6-commit-an-event-with-state/steps.sh:place}}
```

You should see something like:

```text
{{#include ../../labs/6.6-commit-an-event-with-state/sample/place.txt}}
```

That one offset is the whole commit, a single record in the shard's log.
Your offsets may differ.

Read the order's state:

```sh
{{#include ../../labs/6.6-commit-an-event-with-state/steps.sh:read}}
```

You should see something like:

```text
{{#include ../../labs/6.6-commit-an-event-with-state/sample/read.txt}}
```

The `version` is the commit's offset because that commit wrote the value, and `as_of` matches it since this is also the last commit the answer reflects.

Now read the stream:

```sh
{{#include ../../labs/6.6-commit-an-event-with-state/steps.sh:subscribe}}
```

You should see something like:

```text
{{#include ../../labs/6.6-commit-an-event-with-state/sample/subscribe.txt}}
```

After the record `felix-cluster` published itself comes the event, at the offset the state calls its version.
The subscriber gets the event alone, not the stored record with its state changes.

Next, two writers act on the same read.
Both expect their commit to land at `as_of + 1`.
One tries to mark the order paid, then the other tries to cancel it:

```sh
{{#include ../../labs/6.6-commit-an-event-with-state/steps.sh:race}}
```

You should see something like:

```text
{{#include ../../labs/6.6-commit-an-event-with-state/sample/race.txt}}
```

The first lands at the expected offset, which leaves the second naming a stale one, and it is refused.
The next offset in the refusal is two past the first writer's, because the refused commit was stored as a blank entry.

Check what the refused commit left in the state:

```sh
{{#include ../../labs/6.6-commit-an-event-with-state/steps.sh:read-after}}
```

You should see something like:

```text
{{#include ../../labs/6.6-commit-an-event-with-state/sample/read-after.txt}}
```

The order is `paid`, and `as_of` has not moved past the first writer's commit.
A blank entry is not a commit, so `as_of` does not count it, and your next commit has to expect the offset after the blank, which `as_of + 1` is not.

Publish a plain record, so there is something after the blank:

```sh
{{#include ../../labs/6.6-commit-an-event-with-state/steps.sh:publish}}
```

You should see something like:

```text
{{#include ../../labs/6.6-commit-an-event-with-state/sample/publish.txt}}
```

Then read the stream again:

```sh
{{#include ../../labs/6.6-commit-an-event-with-state/steps.sh:subscribe-after}}
```

You should see something like:

```text
{{#include ../../labs/6.6-commit-an-event-with-state/sample/subscribe-after.txt}}
```

There is no `cancelled` event.
The offset between `order-42 paid` and `order-43 placed` is the blank entry: it holds no record, so the subscriber receives nothing for it.

Now retry as the chapter's advice first says, at `as_of + 1`, and then at the offset the refusal names:

```sh
{{#include ../../labs/6.6-commit-an-event-with-state/steps.sh:retry}}
```

You should see something like:

```text
{{#include ../../labs/6.6-commit-an-event-with-state/sample/retry.txt}}
```

The first attempt is refused, and its refusal takes a second blank.
The offset the refusal names is the one that lands.

Each successful commit gave you an event and a state value at one offset, because they are one record, released into the replay ring and the state table together.
The refused commit gave you neither, because the leader's log decided its condition at the entry's final index and stored a blank in its place.
The lab cannot show a failover, so it does not show a new leader's blank entry, which the condition counts in the same way.

## The code

### Applying a commit to the table

This is the body of `StateView::apply`, in `crates/server/felix-broker/src/commit/view.rs`:

<!-- expect-end: self.version = Some(offset); -->
<!-- expect: for op in ops { -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/commit/view.rs:39:55}}
```

Listing: One commit's changes applied to a shard's keyed state.

What to notice:

- Every put is stamped with `offset`, the commit's own offset. That is the version a state read returns.
- A delete removes the entry. Nothing marks the key as deleted, because the log still holds the commit that deleted it.
- `self.version` moves once, after every change. It becomes the `as_of` of later reads, so a read never reports a commit as reflected when only some of its changes are.
- The function takes all of a commit's changes in one call, and there is no call that applies just one.

### The same lock as the ring

This is the end of the ring append, `StreamState::append_batch_at`, in `crates/server/felix-broker/src/stream/state.rs`.
[Subscribing](../part2/subscribing.md#registering-and-copying-the-backlog-together) quoted the lines just after it:

<!-- expect-end: } -->
<!-- expect: state.forget_view_across(start, skipped_before); -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/stream/state.rs:668:673}}
```

Listing: A commit's changes reach the state table where its event reaches the ring.

What to notice:

- `state` is the ring's lock, still held. The event was pushed into the ring a few lines above, and nothing can read either structure in between.
- `commit` is `Some` only for a commit's batch. A plain publish passes through this `if` untouched.
- The table is updated only if it exists, since one that has not been built yet will read this record from the log when it is.
- `first` is the batch's first offset, and a commit's batch holds one record. So the version is the offset subscribers see on the event.

### What a stream reader gets

This is `client_record`, in `crates/server/felix-broker/src/commit.rs`:

<!-- expect-end: record -->
<!-- expect: if record.mark.is_commit() -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/commit.rs:31:36}}
```

Listing: A commit record is handed to a stream reader as its event.

Every reading path passes a record through this function before a client sees it, and a record that is not a commit comes back as it was.
When a commit record does not decode, it is returned unchanged and never dropped, because its checksums passed, and hiding its offset would read to a subscriber as a lost record.

### A rebuild reads only what is committed

This is the check in `Broker::state_get`, in `crates/server/felix-broker/src/broker/commit.rs`, before a table is built from the log:

<!-- expect-end: } -->
<!-- expect: match handle.read_bound() { -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/broker/commit.rs:220:226}}
```

Listing: A state table is built only when the read bound covers everything it would read.

`end` is how far the rebuild would read, and `read_bound` is how far this member may serve.
If the bound does not cover `end`, the read is refused as `Settling`, or as `Refused` when this member may serve nothing, and the client tries again.
After the rebuild, the table is installed only if nothing reached the ring meanwhile.
Otherwise it has missed a commit, and the read builds it again, up to eight times.

## What goes wrong if you get this wrong

Suppose a commit were written as an event record followed by a state record.
A leader can stop with the first replicated and the second not.
The next leader holds an event whose state never arrives, and nothing marks it as half of something.
Felix's TLA+ model has a variant written this way, and the model checker finds the partial commit.

One record is not enough if its parts are applied at different moments.
Suppose the event went into the ring, and the state was applied a moment later under another lock.
A reader that subscribed and read state in that moment would hold the event and the old state.
The model has a variant for this too, and it fails the same way.

The last mistake is to build state from entries that are not committed.
A table built from a member's whole log can include a commit that a new leader then cuts.
A reader would have been told an order was placed, by a broker whose group never agreed that it was.

## Proving it

The broker's tests for commits are in `crates/server/felix-broker/src/commit/tests.rs`:

```sh
cargo test -p felix-broker --lib commit::tests::
```

`a_commit_is_one_offset_seen_by_every_reader` makes two commits, then checks a subscriber, a history read and a state read.
The subscriber and the history get the events, and the state carries the second commit's offset as its version.
`a_held_commit_releases_its_state_with_its_event` holds a commit past the read bound, and checks that a state read shows nothing of it until the event is released.
`state_survives_a_restart_by_replaying_the_log` reopens the broker and reads the state back.

On a Raft group, `an_atomic_commit_applies_whole_on_every_member` commits through a leader and reads the event and the state on the leader and on a follower:

```sh
cargo test -p felix-replication --features raft --lib raft::tests::deliver::an_atomic_commit
```

The design has a TLA+ model, `docs/formal/FelixAtomicCommit.tla`.
Across a failover and a second change of leader, it checks that no view on any broker shows part of a commit.
[TLA+ models](../part9/tla-models.md), in Part 9, explains what such a model checks.

**Try breaking it.**
In `Broker::state_get`, replace the whole `match handle.read_bound() { ... }` statement with a line that ignores the bound:

```rust,broken
let _ = handle.read_bound();
```

Before you run it, predict what a state read returns on a broker whose log holds a commit its group has not committed.

Run the broker's commit tests again.
`a_rebuild_waits_for_the_mark_to_cover_the_log` fails at its first assertion:

```text
assertion failed: matches!(broker.state_get(&handle, "order/1").await,
```

The test restarts a broker whose log holds one commit, and sets the read bound below it.
It expects the read to be refused as `Settling`.
With the check gone, the read builds a table from the whole log and answers `placed`.
That is state from an entry a new leader could still cut.
Revert the change when you are done.

**What an operator would see.** Nothing on the broker. After a change of leader, a client could read a value, and a moment later find the key absent and no event for it anywhere in the stream.

## Operating notes

### Check that both commit features are finalized

<div class="in-production">

**In production:** after the first broker registers, check with `felixctl features ls` that `atomic_commit` and `raft_atomic_commit` are finalized. Every 0.8 cluster starts as a new cluster and finalizes them by itself. If the control plane logs "new cluster: gave up finalizing fleet features" instead, finalize `atomic_commit` and then `raft_atomic_commit` with `felixctl features finalize`. See [Fleet features](https://docs.getfelix.dev/deployment/upgrades/#fleet-features-on-only-when-an-operator-finalizes-them).

**Why:** A commit is an entry of its own kind, which a broker built before it refuses, and replication to that broker would stop there. That is why we have a cluster refuse commits until the whole fleet can read them.

</div>

## Further reading

- [Atomic commits](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/atomic-commit.md): the client API, what atomic covers and does not, and why the state lives in the stream shard. Parts of it are out of date at this release.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Atomic commits": the commit as one entry, the state table on a leader and a follower, and the state read.
- [Atomic commits](https://docs.getfelix.dev/features/atomic-commits/): the feature from an application's side.
- [Cross-shard atomic commits](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/cross-shard-commit.md): the design for commits across logs, which is not built.

## What comes next

A commit's event reaches every reader of the stream, whatever protocol that reader speaks.
[Kafka over the same log](kafka.md) shows a Kafka client producing to and fetching from the same shards.
