# Snapshots and catching up

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 4 lines here rest on the mechanism it replaces. Both are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> How does a member that is far behind, or brand new, get the log it missed?

*Terms used here:* [Raft group](../appendices/glossary.md#raft-group), [member](../appendices/glossary.md#member), [learner](../appendices/glossary.md#learner), [committed](../appendices/glossary.md#committed), [floor](../appendices/glossary.md#floor), [head trim](../appendices/glossary.md#head-trim), [purge](../appendices/glossary.md#purge), [durable bound](../appendices/glossary.md#durable-bound), [relaxed broker](../appendices/glossary.md#relaxed-broker), [producer state](../appendices/glossary.md#producer-state), [consumer group](../appendices/glossary.md#consumer-group).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

A member that is a little behind is sent the entries it lacks, in appends of bounded size, until it has them all.
That stops working once the leader has purged the entries the member needs.
The leader then sends a **snapshot**: a stand-in for everything up to one entry, so the member can start after it.

Felix has two kinds, because its two kinds of shard keep their data in different places.
A cache shard's data is a table, so its snapshot is the table.
A stream shard's data is its log, so its snapshot holds no records at all.
A stream member therefore installs a snapshot only when every record it would skip is already below the floor, where no reader is served.

## How it works

[The kind of system Felix is](../part1/distributed-systems-primer.md#raft-agreeing-on-the-order) said a Raft leader sends each new entry to its followers, which does nothing for a follower that was not there to receive them.
It may have been cut off for a minute, down for a day, or added to the group this morning with an empty log.

```mermaid
flowchart TD
    B["a member is behind its leader"] --> Q{"does the leader's log still<br/>hold the next entry it needs?"}
    Q -->|"yes"| A["sent entries, an append at a time"]
    Q -->|"no: purged"| K{"which kind of shard?"}
    K -->|"cache"| C["sent the leader's snapshot:<br/>the whole table"]
    K -->|"stream"| S["sent the leader's purge snapshot:<br/>the floor and a little state, no records"]
    C --> T["then entries above the snapshot"]
    S --> T
    A --> U["caught up"]
    T --> U
```

<p class="figure-caption">What a member that is behind is sent. A snapshot is used only when the entries are gone.</p>

### A little behind: entries

A leader keeps, for each other member, the highest entry that member is known to hold: its **match**.
Each member has a replication stream of its own on the leader, and a follower that is behind is sent what comes after its match.
Its answer moves the match forward.

An append to a member that is far behind is bounded twice, by count and by bytes.
One append carries at most 1,024 entries.
By bytes, one append carries at most what a 1 Gbit/s link moves in a quarter of the call's deadline, and never less than 256 KiB or more than 32 MiB.

We bound bytes because of the deadline: an append that cannot arrive in time fails, and the retry is cut the same way, so a follower would never get past it.
Instead the leader sends what fits, the follower answers for what it took, and the next append carries on from there.
An append always carries its first entry, however large, and gets a longer deadline when that entry needs one.

Catching one member up does not slow the others.
The reason is that an entry is committed once a majority holds it, and a group of three has its majority in the leader and the follower that kept up.
Publishers are answered at the same speed while the third copy reads history.
The cost to the leader is memory and disk reads: each lagging follower can hold one append's worth of entries in memory while it is sent.

### Far behind: the entries are gone

Logs do not keep everything, so a log cannot be the only way to catch up.

[Retention and trimming](../part3/retention-and-trimming.md#freeing-the-disk-is-a-purge) showed a stream shard's log losing its head: a trim sets a floor, and each member then purges its Raft log below it.
A cache shard purges for a different reason, because its log would otherwise grow with every put for ever.

A leader tries not to purge what a follower still needs.
On a stream shard it purges no further than the lowest match among the members that answered it lately.
A member that has stopped answering is not waited for, because a dead broker must not keep every other copy's disk full.
On a cache shard a member keeps the newest 1,024 entries under its snapshot for the same purpose.

So two members end up behind a purge: one that was away for long enough, and one that is new.
For both, the leader's log starts above the entry they need next.

### What a snapshot is

In Raft, a snapshot is the state as of one entry, and a member that holds it needs no entry at or below that one.
It continues from the next.
The snapshot also records the group's membership as of that entry, since the membership entries below it are gone too.

What "the state" is depends on the shard.

| | A cache shard | A stream shard |
| --- | --- | --- |
| Where the data lives | In the table every member keeps in memory | In the log |
| What the snapshot holds | The whole table | No records. The floor, and what cannot be read back from a log that starts after it |
| When a member builds one | Every 16,384 committed entries | Only as the first step of a purge |
| What it lets the member drop | The log below it, less the newest 1,024 entries | The log below it, which is already below the floor |
| Largest size | 1 GiB, which the table is held under | Small: it grows with groups and producers, not with records |

### A cache shard's snapshot

[One kind of log, many semantics](../part1/one-log.md#caches-a-log-of-their-own-folded-into-a-table) described the table: each key's value, version and expiry, and the counters.
The snapshot is that table as of one entry.
It also carries the time of the last stamped entry, and what the shard remembers of each producer, so a restored member gives the same answers as one that applied every entry.
Values that had already expired at that time are left out.

Each member builds its own and nothing coordinates them, which works because a snapshot is a function of the applied entries alone: two members that snapshot at the same entry hold the same bytes.
Building one writes nothing to the log, so a record's offset stays the same on every member.

A build must not stop the shard from serving, so the member freezes its maps between two entries, without copying them, and encodes the frozen maps on another thread.
Writes that arrive meanwhile go to an overlay, and reads look in the overlay first.
When the build ends, the overlay is folded back a few hundred changes at a time.
Across all the groups on a broker, at most half the cores encode or parse snapshots at once, so many groups snapshotting together do not take the threads that disk flushes need.

A table past 1 GiB could not be sent to a member that needs it.
That is why a cache shard's state has the fixed bound [One kind of log, many semantics](../part1/one-log.md#caches-a-log-of-their-own-folded-into-a-table) gave, a little under 1 GiB, and why a put past it is refused with `cache_full`.

### A stream shard's snapshot

A stream shard's records are in its log and nothing else holds them.
So a snapshot that carried them would be a second copy of the stream, one that would not fit in any size cap.
It carries none.
The snapshot holds only what a member whose log starts just after it could not work out from that log.
The floor is the first item, with the headers of the trim that set it, and it has to travel because the trim record itself is below the snapshot.
The consumer-group table comes next: each group's cursor and claims, folded from the group entries below the snapshot.
Then come the cut batches and producer tombstones from [Idempotent producers](../part4/idempotent-producers.md#how-long-a-producer-is-remembered), because a member that holds no record of a producer must still refuse that producer's resend.
The membership is last, in the snapshot's metadata.

A stream member never builds a snapshot on a schedule, because its records leave by retention and a snapshot taken for its own sake must never cause a purge.
It builds one only as the first step of a purge, at a point strictly below its floor, and then drops the log up to that point.
The order matters: the log never starts above the snapshot.

### Nothing above the durable bound

A snapshot is synced when it is stored, and a purge deletes the log below it.
On a relaxed broker, [Making it durable](../part2/making-it-durable.md#what-raft-counts) showed that an entry can be applied before it is fsynced.
A snapshot built then would be on the device while the entries it summarises were not.

So a member on a relaxed broker syncs its Raft log before it stores a snapshot.
The stored snapshot then covers nothing above the durable bound, and the purge that follows never drops an unsynced entry.
The cost is one extra fsync per build, which is rare next to the commits the relaxed mode saves.

### Sending and installing

```mermaid
sequenceDiagram
    participant L as Leader
    participant M as Member behind the purge
    L->>M: append after your match
    M-->>L: I hold nothing that far
    Note over L: the entries it needs are purged
    L->>M: snapshot, piece 1 of n, naming the whole size
    M-->>L: kept
    L->>M: snapshot, piece n
    Note over M: whole. Read it, check it may be installed
    Note over M: save what it carries, store it,<br/>drop the log below it
    M-->>L: installed, my match is the snapshot's last entry
    L->>M: entries above the snapshot
```

<p class="figure-caption">A member behind a purge. The snapshot moves its match to one entry, and ordinary appends take over from there.</p>

The snapshot travels in memory, as messages on the peer connection.
A few rules bound it on both sides:

| Rule | What it prevents |
| --- | --- |
| It goes in pieces of at most 32 MiB, each with its own 10-second deadline | One huge message that can never arrive in time |
| Every piece names the whole size, and one over 1 GiB is refused at its first piece | A member taking more than it can hold |
| The leader checks the size first, and does not send one over the cap | A send that fails the same way on every retry, with nothing to say why |
| A member holds one incoming snapshot. A sender with the same or a newer vote replaces it | A deposed leader holding off its successor |
| A piece that does not follow the last one kept is refused, and the sender starts again | A snapshot assembled from two attempts |
| Pieces held for 30 seconds with no next piece are dropped | Memory kept for a sender that went away |

A snapshot the leader cannot send is counted in `felix_broker_raft_snapshot_unsendable_total`, and logged once a minute with the group and the member.

At the last piece the member reads the whole snapshot before it installs anything.
A cache member that cannot read it, for example one sent a newer build's format, refuses it and stays behind but running.

A cache member replaces its table with the snapshot's, and drops its log below it.
A watch served by that member cannot be told what changed in the gap, so the member ends it as lagged.
A watch that resumes from before the snapshot is answered with each key's current value, which [Caches and watches from a client](../part7/cache-and-watches.md#watches) calls a resnapshot.

A stream member first checks that it may install the snapshot at all.
Installing drops the member's log up to the snapshot, and if the snapshot ended at or above the floor, the member would drop records that readers are still served, and that it was never sent.
So it applies this rule:

> A stream member installs a snapshot only if every entry the snapshot skips is below the floor the snapshot itself carries.

A snapshot that no purge wrote carries no floor, and is refused, except in the re-formed group's case below.
The member's own floor does not count: only the sender's says what the sender still serves.
A member that refuses is sent entries when the leader still has them.

Once it may install, the member saves what the snapshot carries before it stores the snapshot:

1. It raises its floor file to the higher of its own floor and the snapshot's, and syncs it. That file only ever goes up.
2. It saves the cut batches it must refuse.
3. It stores the snapshot, with the floor it now serves in place of the one it was sent.
4. Its log is reset to start just after the snapshot, and its group table is replaced.

A crash between any two steps is safe.
The floor is no lower than before, the old snapshot and log still hold what they held, and the member only refuses a little more than it must until the install is repeated.
A snapshot only partly received was in memory, and the leader sends it again.

The third step matters because a stream member sends as leader the snapshot it last stored.
If it stored a lower floor than it serves, a member installing from it later would come back with that lower floor.

A subscriber reading from a member that installs a snapshot is ended where it stood.
The records between its position and the log's new start are not there to deliver.
The cluster client resubscribes, as [Subscribing across brokers](../part7/subscribing-across-brokers.md) covers, and a position below the floor is refused as too old.

### A new copy of a stream shard

A new copy joins its group as a learner with an empty log, and [Leadership, membership and moves](leadership-membership-and-moves.md) covers how it becomes a voter.
What it is sent follows from the rules above.

If the leader has never purged, the learner is sent the whole log from its first entry, an append at a time.
If the leader has purged, the learner is sent the purge snapshot first.
It may install it, because everything it skips is below the floor, and it then takes the entries above.
Either way the learner ends with every record the group still serves, and none of the ones retention already dropped.

One case needs more.
After a group has been re-formed, its leader holds the old records, then a gap in the offsets, then the new entries, and its snapshot ends at the gap.
A blank learner that installed it would serve nothing below the gap.
So it refuses the snapshot, pulls those records from a voter in chunks of at most 4,096 entries or 8 MiB, and installs the snapshot over them.
[Re-forming a group](re-forming-a-group.md) covers the gap and that pull.

Freeing a stream shard's disk this way waits for the fleet feature `raft_stream_purge`, because a build older than it refuses every stream snapshot, as [Retention and trimming](../part3/retention-and-trimming.md#freeing-the-disk-is-a-purge) explained.

### How long it takes

Catching up from entries costs a read of the leader's disk, a trip over the network and a write on the follower, for every byte missed.
A member a few seconds behind is level within a few appends.
A new copy of a large stream shard reads the whole retained log and takes as long as copying that much data between two brokers.
The shard serves on its other copies throughout, with one fewer broker it can lose.

A cache member's catch-up has a known size: at most 1 GiB of snapshot, then at most about 17,000 entries.

## The code

### What a stream snapshot holds

This is the whole type, in `crates/server/felix-replication/src/raft/stream_snapshot.rs`:

<!-- expect-end: } -->
<!-- expect: #[derive(Debug, Default, PartialEq, Eq)] -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/stream_snapshot.rs:38:48}}
```

Listing: A stream shard's snapshot data: cut batches, the group table and a floor, and no records.

What to notice:

- There is no field for records. Everything here is small, and stays small however much the stream holds.
- `purge` is an `Option`. Only a snapshot written for a purge carries a floor, and outside a re-formed group's gap only such a snapshot can be installed by another member.
- The membership is not here. It travels in the snapshot's metadata, which openraft keeps beside this data.

### The rule for installing one

This is the end of `stream_installable`, in `crates/server/felix-replication/src/raft/group.rs`.
`last` is the snapshot's last entry:

<!-- expect-end: Ok(()) -->
<!-- expect: let Some(purge) = snapshot.purge else { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/group.rs:3662:3671}}
```

Listing: A stream snapshot installs only when everything it skips is below the floor it carries.

What to notice:

- Unless the gap case above these lines let it through, a snapshot with no floor is refused. Its message says what taking it would do.
- The test is `>=`, not `>`. The floor is the first offset still served, so a snapshot that ends exactly at the floor skips one record a reader may still ask for.
- `purge.floor` is the sender's floor, read from the snapshot. The member's own floor is not consulted anywhere in this function.

### Sync the log, then store

This is the end of `Builder::build_snapshot`, in `crates/server/felix-replication/src/raft/machine.rs`:

<!-- expect-end: store(&self.snapshots, &meta, data.clone()).await?; -->
<!-- expect: // A log that counts written entries can have applied one it has not -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/machine.rs:765:773}}
```

Listing: On a relaxed broker the Raft log is synced before the snapshot that covers it is stored.

What to notice:

- The check is on the log's fsync mode. An `on_commit` log has already synced every entry it applied, so it skips the extra flush.
- `store` comes last. The snapshot is the licence for a purge, so it must not exist until the entries it replaces are on the device.

### Sending it in pieces

This is the loop in `full_snapshot`, in `crates/server/felix-replication/src/raft/network.rs`:

<!-- expect-end: }; -->
<!-- expect: let sent = async { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/network.rs:645:668}}
```

Listing: A snapshot goes a piece at a time, and stops at an answer under a newer vote.

What to notice:

- Every piece carries `data_len`, the whole snapshot's size, and its own `offset`. The receiver can refuse one that is too large at the first piece, and one that does not follow the last.
- `piece` is the same byte budget an append gets, so a piece arrives inside its deadline for the same reason an append does.
- `response.vote != vote` ends the send. A member that has seen a newer vote takes no more from this leader.

## What goes wrong if you get this wrong

If a member installs a stream snapshot above the floor, it drops its log up to the snapshot, records included.
If it later leads, readers resuming in that range find nothing, although the records were acknowledged and are inside retention.
Felix's TLA+ model has a configuration that makes this change, and the model checker finds the lost record.

Giving a stream shard a snapshot schedule would be worse.
openraft's default keeps only the newest 1,000 entries under a snapshot and purges the rest, and on a stream shard those entries are the records.
So a stream shard has no snapshot policy, and keeps every entry under a snapshot until a purge below the floor removes it.

Storing a snapshot ahead of the log's fsync is the same kind of mistake.
A power cut would leave a snapshot that says "state as of entry 500" beside a log that ends at 480.
After a purge there would be no log below it at all, and the copy would vouch for entries it never had on disk.

Waiting for a dead member before purging fails slowly instead.
One broker that never comes back would pin the head of every log it had a copy of, on every other broker, until the disks filled.
The leader waits only for members that answered lately, and the snapshot is what makes that safe.

The last mistake is keeping the floor you were sent.
A member with a higher floor that stored a snapshot carrying a lower one would hand that lower floor to the next member it sent it to.
Offsets a client was told are gone would be readable again on one broker.

## Proving it

The install rule and the purge steps have unit tests in `crates/server/felix-replication/src/raft/tests/purge.rs`:

```sh
cargo test -p felix-replication --features raft --lib raft::tests::purge::
```

`a_snapshot_at_or_above_its_own_floor_is_refused` checks snapshots ending at 2, 3, 4 and 5 against a floor of 4.
The first two install and the last two are refused.
`a_snapshot_without_a_floor_is_refused` checks a snapshot no purge wrote.

The pieces have tests of their own, in `crates/server/felix-replication/src/raft/install/tests.rs`:

```sh
cargo test -p felix-replication --features raft --lib raft::install::
```

`a_state_at_its_bound_snapshots_and_installs` fills a cache table to its bound and checks the snapshot still fits under the cap.

The whole path runs in the broker service's tests, with three members in one process.
`a_member_behind_a_purge_installs_the_snapshot_and_keeps_the_floor` cuts a member off, trims and purges without it, and checks what it holds when it is back.
`a_leader_keeps_the_log_a_lagging_member_needs` and `a_leader_purges_past_a_member_that_stopped_answering` cover the leader's side.

```sh
cargo test -p felix-broker-service --features raft --lib shards::raft::tests::purge
```

The design also has a TLA+ model, `docs/formal/FelixRaftStreamPurge.tla`.
It checks that no reader is served below the floor, that no acknowledged record is lost, and that a member behind a purge can always catch up.
[TLA+ models](../part9/tla-models.md), in Part 9, explains what such a model checks.

**Try breaking it.**
In `stream_installable`, let a snapshot that ends exactly at its floor install:

```rust,broken
if last.index > purge.floor {
```

Before you run it, predict how many records a member installing such a snapshot would drop.

Run the first command again.
One test fails, `a_snapshot_at_or_above_its_own_floor_is_refused`, at its third assertion:

```text
assertion failed: stream_installable(&meta(4), &snapshot(4), None).is_err()
```

A snapshot ending at entry 4 with a floor of 4 now installs.
The member would drop the record at offset 4, the oldest one the stream still serves.
Revert the change when you are done.

**What an operator would see.** Nothing at the time. Later, a subscriber resuming at the oldest retained offset on that broker would be told the record is too old, while the same request on another broker returned it.

## Operating notes

### A member that stays behind

<div class="in-production">

**In production:** when `felix_shards_under_replicated` stays above zero, run `felixctl inspect shard` against the shard's leader and read each member's `STATE`. For a member that stays `stalled`, check that its broker is up and that its peer port is reachable. See [A follower is lagging or stopped](https://docs.getfelix.dev/deployment/diagnosing/#a-follower-is-lagging-or-stopped).

**Why:** A member that falls behind a log the leader has trimmed is sent the leader's snapshot, so it needs no rebuild. What is left to go wrong is the member not answering at all, or a snapshot the leader cannot send, which `felix_broker_raft_snapshot_unsendable_total` counts.

</div>

## Further reading

- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Purging below the floor" and "Group runtime": the purge's two steps, the install rule, and the cache shard's snapshot schedule.
- [The replication engine](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/replication-engine.md), "Sending a snapshot": the cap, the one install a member holds, and the idle rule. Parts of this page are out of date at this release.
- [Formal models](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/formal/README.md): `FelixRaftStreamPurge` and the configurations that break each rule on purpose.
- [A follower is lagging or stopped](https://docs.getfelix.dev/deployment/diagnosing/#a-follower-is-lagging-or-stopped): reading `felixctl inspect shard`.

## What comes next

A member that is behind has only missed entries, and can be sent them.
A copy that may have lost entries it once held is a different problem, because the group counted on them.
[Storage and copy identity](storage-and-copy-identity.md) covers how a broker tells the two apart, and why the second kind comes back as a new member.
