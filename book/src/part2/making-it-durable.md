# Making it durable

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 1 lines here rest on the mechanism it replaces. Both are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> When is a record safe, and how does one fsync serve many publishers?

*Terms used here:* [Raft](../appendices/glossary.md#raft), [committed](../appendices/glossary.md#committed), [quorum consistency](../appendices/glossary.md#quorum-consistency), [leader consistency](../appendices/glossary.md#leader-consistency), [lease](../appendices/glossary.md#lease), [fleet feature](../appendices/glossary.md#fleet-feature), [finalize](../appendices/glossary.md#finalize), [relaxed broker](../appendices/glossary.md#relaxed-broker), [storage identity](../appendices/glossary.md#storage-identity), [copy id](../appendices/glossary.md#copy-id), [learner](../appendices/glossary.md#learner), [segment](../appendices/glossary.md#segment), [sealed segment](../appendices/glossary.md#sealed-segment), [group commit](../appendices/glossary.md#group-commit), [durable bound](../appendices/glossary.md#durable-bound), [poisoned log](../appendices/glossary.md#poisoned-log).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

A record is safe once it is on the storage device of enough brokers to outlive the failures you plan for.
Getting it there takes an fsync, which is slow, so Felix shares it: one flush covers every append written before it, and every publisher waiting on it is answered together, which is **group commit**.
Under Felix's production default, a publish is answered once its shard's Raft group commits it, and on brokers that fsync on commit that means a majority of the shard's copies have it on their devices.

*Following one record:* on a `Quorum` stream with brokers on `on_commit`, offset 41 is answered once two of shard 2's three copies have fsynced it. Its fsync on broker C is shared with every other append waiting at that moment.

## How it works

### Three places a record can be

Writing a record to a file does not put it on the disk.
It passes through three places on the way, and each survives less than the next.

```mermaid
flowchart LR
    M["the broker's memory"] -->|"write"| P["the kernel's page cache"]
    P -->|"fsync"| D["the device"]
```

<p class="figure-caption">A write moves a record into the page cache. Only an fsync moves it to the device.</p>

| Where the record is | Survives a broker process crash | Survives a machine crash or power cut |
| --- | --- | --- |
| The broker's memory | No | No |
| The page cache | Yes, because the cache belongs to the kernel | No |
| The device | Yes | Yes |

The fsync mode, `FELIX_DURABLE_FSYNC_MODE`, sets when a broker's logs move records from the page cache to the device:

| Mode | When the log flushes | What a crash of the machine can take |
| --- | --- | --- |
| `none` | When a segment is sealed, and at shutdown | Anything not yet flushed, with no bound |
| `periodic` (the default) | On a timer, every 250 ms by default | Up to one interval of records |
| `on_commit` | As part of every append | Nothing that was acknowledged |

A shard's Raft log follows these modes only once the fleet feature `raft_written_commit` is finalized; without it, a Raft log fsyncs on every commit, whatever the mode.
You do not have to arrange that yourself, because every 0.8 cluster starts as a new cluster and finalizes the feature by itself when its first broker registers.
Under `none`, a Raft log flushes once a second instead of only at a seal, because nothing else would move its flushed position.

A `periodic` log with nothing new to flush skips its tick, so a broker with hundreds of idle shards issues no fsyncs for them.

### When the publisher is answered

<div class="in-production">

**In production:** run durable streams as `Quorum`, with a replication factor of 3 across 3 zones, on brokers started with `FELIX_DURABLE_FSYNC_MODE=on_commit`. See [Choosing durability](https://docs.getfelix.dev/deployment/production/#choosing-durability).

**Why:** A `Quorum` acknowledgement then means fsynced on at least two brokers, so it survives losing a broker, its machine or its disk. `on_commit` makes every acknowledged record reach the device before the answer, so a power cut loses nothing acknowledged.

</div>

Two settings decide when a publisher hears back: the stream's consistency and the broker's fsync mode.

| Stream | Broker | The publisher is answered when |
| --- | --- | --- |
| `Quorum` | `on_commit` | Raft commits the batch: a majority of copies, the leader's included, have fsynced it |
| `Quorum` | `periodic` | A majority of copies have written it, or it is committed, whichever comes first |
| `Leader` | `on_commit` | The leader has fsynced it, while the leader's lease holds |
| `Leader` | `periodic` | The leader has written it, while the leader's lease holds |

The last three rows answer before the commit is known, and they come with two limits.
A `Leader` answer needs the lease, and without one the publisher is answered where a `Quorum` publisher on the same broker would be.
And a stream answers early only while it is keeping up: once 256 of its batches are waiting for their commits, or the oldest has waited a quarter of the quorum timeout (`FELIX_PUBLISH_QUORUM_TIMEOUT_MS`, 5 s by default), a new publish is answered at its commit.
That slows the publishers to the pace at which the group commits.

The answer can come early.
Delivery can't.
In every row of that table, a subscriber sees the batch only once it is committed.

### What Raft counts

Raft commits an entry once a majority of the group's members have it.
What "have it" means is up to each member's log, through the callback it gives openraft after an append.

On a broker that fsyncs on commit, the callback waits for the fsync.
So a commit means a majority of copies have the entry on their devices.
So does every follower's answer to the leader.

A broker on `periodic` or `none` is a **relaxed** broker.
With `raft_written_commit` finalized, as it is in every 0.8 cluster, a relaxed broker's Raft logs report an entry as soon as it is written, before the fsync.
That makes commits faster, but on its own it would be unsafe: a power cut could take an entry the group counted.
It is made safe by giving a relaxed broker that comes back from a machine crash a new storage identity.
Each of its copies then comes back under a new copy id that has never voted, and rejoins its group as a learner.
The old copy id never votes again, which means a copy that may have lost counted entries cannot vote with them.
With the feature finalized, an acknowledged record is lost only if a majority of a shard's copies lose power before their next flush.

### Group commit

<div class="in-production">

**In production:** check that group commit is working with the dashboard's group-commit panel. Under concurrent publishers, `felix_storage_sync_batch_appends` should be well above 1. See [Fsync mode](https://docs.getfelix.dev/deployment/production/#fsync-mode).

**Why:** `on_commit` costs one device flush per commit, and how long that takes depends on the device and the OS ([Measuring performance honestly](../part9/measuring-performance.md#the-numbers-this-book-has-quoted) gives the measured figures). Shared by many publishers, that cost is paid once per flush, not once per publish. A value near 1 means appends are waiting on the device one at a time.

</div>

With one publisher waiting on every fsync, Felix's storage docs measured 253 durable appends a second on one machine.
With 64 concurrent publishers on the same code path, they measured 14,387 a second.
Group commit is the difference.
An fsync flushes the whole file, not one caller's bytes, so one flush can make every waiting append durable at once.
Felix shares flushes at two levels: in the Raft log, and in the log underneath it.

The first level is the Raft log.
openraft hands the log a run of entries at a time, one per record.
Appends that must wait for a flush go to one task per log, which waits for the flush that covers the newest append it holds and then answers every append before it, in order.
It can answer them all because a flush covers a prefix of the file, so the newest one being durable means all the others are too.

Under the Raft log, every caller that needs the log durable up to some offset goes through the same rule.
The log keeps a **durable bound**, and every offset below it is on the device.
A caller whose offset is already below the bound returns at once; otherwise it competes for the flush lock while also watching the bound.
The winner flushes, publishes the new bound, and lets the lock go.
Everyone the flush covered sees the bound move and returns together, without taking the lock at all.

```mermaid
sequenceDiagram
    participant A as append A
    participant B as append B
    participant C as append C
    participant L as flush lock
    participant D as device
    A->>L: take the lock
    B->>L: wait for the lock, and watch the bound
    C->>L: wait for the lock, and watch the bound
    A->>D: fsync
    D-->>A: durable through C
    A->>A: publish the new bound
    Note over B,C: both covered: they return together, without the lock
```

<p class="figure-caption">Group commit. One fsync covers three appends, and the two that did not flush are woken by the bound, not by the lock.</p>

Watching the bound matters as much as sharing the flush.
If covered callers waited only for the lock, they would pass it down the queue one at a time, each checking and releasing in turn.
The last one would wait for every other one although its bytes were on the device all along.

The winner does not run the fsync itself.
It hands the flush to a thread owned by that log and awaits the answer.
So no thread that serves network traffic blocks on the device.
And because that thread runs only its own log's flushes, a flush never waits behind another shard's reads or flushes.

## Try it

Start a one-broker cluster and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows, with one more setting in the terminal that starts the cluster, before `felix-cluster up`: `export FELIX_DURABLE_FSYNC_MODE=on_commit`.
That makes the broker flush on every append, the mode whose cost group commit shares.

First, publish from one publisher that keeps one record in flight.
Each publish waits for its answer before the next starts, so each flush has one append to cover.
Then read the broker's metrics: `felix_storage_sync_batch_appends` is a histogram of how many records each flush made durable.

```sh
{{#include ../../labs/2.3-group-commit-at-work/steps.sh:alone}}
```

You should see something like:

```text
{{#include ../../labs/2.3-group-commit-at-work/sample/alone.txt}}
```

The sum is the records the flushes covered and the count is the flushes, so when they are equal, as here, each flush covered one record.
Your numbers differ a little, because the run includes a short warmup.
This is the "one flush per publisher" case from [What goes wrong](#what-goes-wrong-if-you-get-this-wrong).

Now publish 6,000 records from 32 publishers, each on its own connection and each with one record in flight:

```sh
{{#include ../../labs/2.3-group-commit-at-work/steps.sh:crowd}}
```

You should see something like:

```text
{{#include ../../labs/2.3-group-commit-at-work/sample/crowd.txt}}
```

The metrics are cumulative, so these totals include the first run.
The sum grew by about 6,000, the records you published, but the count grew by far less.
Subtract the first run's totals from the second's:

```sh
{{#include ../../labs/2.3-group-commit-at-work/steps.sh:compare}}
```

You should see something like:

```text
{{#include ../../labs/2.3-group-commit-at-work/sample/compare.txt}}
```

Your rates and ratio depend on your device and your machine, but the lone publisher gets 1.0 and the crowd gets well above 1.

While one fsync ran, the other publishers' appends arrived and waited.
When the flush finished, the durable bound moved past all of them, and every covered append returned together, as in the sequence diagram under "Group commit".
That is the same check the dashboard's group-commit panel makes: a value near 1 under concurrent publishers would mean appends were waiting on the device one at a time.

## The code

### Waiting for a flush

This is the main wait in `Durability::flush_until`, in `crates/server/felix-storage/src/disk_log/sync.rs`:

<!-- expect-end: return Ok(()); -->
<!-- expect: let guard = tokio::select! { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/disk_log/sync.rs:225:242}}
```

Listing: Competing for the flush, while watching for someone else's to cover this caller.

`receiver` watches the durable bound, and `target` is the offset this caller needs it to reach.
`select!` runs two waits at once, one for the bound to reach `target` and one for the flush lock, and whichever finishes first decides.
`biased` makes the bound win a tie, so a caller that is already covered never takes the lock.
Once the lock is held, the bound is read again, because a flush that finished just before the lock was granted may already cover this caller.
Only past both checks does the caller flush, in the lines that follow, and under load that is the uncommon case.

### When an append waits at all

This is `DiskLog::commit`, in `crates/server/felix-storage/src/disk_log.rs`:

<!-- expect-end: self.inner.check_not_poisoned() -->
<!-- expect: pub async fn commit(&self, pending: &PendingAppend) -> Result<()> { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/disk_log.rs:763:774}}
```

Listing: Only an `on_commit` log waits for the device before an append returns.

`acknowledges_before_sync` is true for every mode but `on_commit`.
A batch holding a head trim is the exception: it always waits, because the trim's new floor applies only once its record is durable.
After `ensure_durable` the log checks that it has not been poisoned, which is what a failed flush or rollover does to a log.
The check is there because a caller that was already covered skipped the flush, and with it the flush's own check, so a failure since then must still be reported.
A log that was only closed in the meantime is not a failure here: the record is on the device, and a reopen will serve it.
[When a flush fails](../part3/when-a-flush-fails.md) covers poisoning.

### Choosing when to answer

This is where a broker picks the answer point for a publish to a Raft shard.
It is in `services/felix-broker-service/src/shards/engine.rs`:

<!-- expect-end: }; -->
<!-- expect: let answer = match (handle.consistency(), ack) { -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/shards/engine.rs:533:537}}
```

Listing: The stream's consistency and the broker's fsync mode give the answer point.

`ack` is an `AckAt`, worked out just above these lines from the broker's fsync mode: `Flushed` under `on_commit`, `Written` otherwise.
A broker with no durable storage has no mode, and is treated as `Flushed`.
The three `AnswerAt` values are the rows of the table above.
`Lease` answers on the leader's own log while the lease holds, as far as `AckAt` asks: written, or fsynced.
`Majority` answers once a majority has written the batch, and `Commit` waits for Raft.

## What goes wrong if you get this wrong

The first failure is acknowledging before the device has the record.
On an `on_commit` broker, the acknowledgement is a promise that a power cut cannot take the record.
If the publisher were answered after the write but before the fsync, a power cut in between would lose an acknowledged record.
The client would go on believing the record was stored because nothing would tell it otherwise.

The second is one flush per publisher.
Without group commit, each publish would wait for its own fsync, and the gap is the one measured above, 253 appends a second instead of 14,387.
At that cost we could not recommend `on_commit`.

The third is votes that count only flushed entries.
Comparing only fsynced entries looks like the safe choice when a member votes.
It isn't, as Felix's Raft design shows.
A follower that had written an acknowledged entry but not yet fsynced it would vote for a candidate without it, and that candidate's first append would then cut the entry from the follower.
An acknowledged record would be lost with no crash at all.
So a vote compares everything a member has written, fsynced or not.

## Proving it

`crates/server/felix-storage/src/disk_log/sync/tests.rs` tests the group-commit rule directly, with a fake flush that counts its calls:

```sh
cargo test -p felix-storage --lib disk_log::sync::
```

`concurrent_appends_share_one_flush` checks that 32 concurrent appends cost fewer than 32 flushes.
`a_covered_waiter_returns_without_the_flush_lock` holds the flush lock, moves the durable bound past a waiter, and checks the waiter returns while the lock is still held.

**Try breaking it.**
In `Durability::flush_until`, replace the whole `let guard = tokio::select! { ... };` statement with a plain wait for the lock:

```rust,broken
let guard = self.flush_lock.lock().await;
```

Before you run the tests again, predict whether the change makes Felix flush more often.
`a_covered_waiter_returns_without_the_flush_lock` fails with `a covered waiter waited for the flush lock`.
Every other test passes, and no extra flush happens: the check after the lock still catches a covered caller, which is why the test's flush count stays at zero.
What is lost is only the wake-up: covered callers now leave one at a time, through the lock, which is a latency bug no correctness test would see.
Revert the change when you are done.

An operator would see nothing in the error rates.
Publish latency would rise under concurrent load, while `felix_storage_sync_batch_appends` still showed flushes being shared.

The Raft log's flush task has a test of its own, `one_flush_answers_every_waiting_append`.
It holds the flushes, makes five appends, and checks that one flush answers all five:

```sh
cargo test -p felix-storage --features raft --lib raft_log::tests::flush_queue
```

## Further reading

- [Durable storage](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/durable-storage.md), "Durability policies" and "Group commit": the guarantee, the modes and the lock protocol.
- [Choosing durability](https://docs.getfelix.dev/deployment/production/#choosing-durability): what each combination of settings survives.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Writing through openraft" and "Proposal: commit on a written majority on relaxed brokers": how Raft's flush and the publisher's answer relate.
- [Storage performance](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/storage-performance.md): the measurements behind group commit and the flush thread.

## What comes next

Once it is committed and its turn has come, a batch is released from the commit hold to its subscribers.
[Fanout](fanout.md) shows how one batch reaches all of them while being encoded once.
