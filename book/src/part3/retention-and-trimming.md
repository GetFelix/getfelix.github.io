# Retention and trimming

> How do old records go away without breaking readers?

*Terms used here:* [Raft](../appendices/glossary.md#raft), [segment](../appendices/glossary.md#segment), [sealed segment](../appendices/glossary.md#sealed-segment), [active segment](../appendices/glossary.md#active-segment), [head trim](../appendices/glossary.md#head-trim), [floor](../appendices/glossary.md#floor), [purge](../appendices/glossary.md#purge), [fleet feature](../appendices/glossary.md#fleet-feature).

## The short answer

Old records leave a shard in two steps, and each step has its own rule.
First the records are hidden: a trim record in the log sets a floor, and every read below it is refused.
Then the disk is freed, by deleting whole sealed segments below the floor, oldest first.

On a Raft shard, the leader alone decides where retention cuts, and proposes the trim as one Raft entry.
Every member applies the floor at that entry, so all of them hide the same records.
Each member then frees its own disk through a Raft log purge, never by deleting segments itself.

*Following one record:* shard 2's stream keeps a bounded number of bytes.
Long after `device-42`'s record at offset 41 was written, its segment falls outside the bound.
The leader trims past it, and a subscriber resuming at 41 is told the oldest offset still readable.

## How it works

### Bounds, and where they cut

<div class="in-production">

**In production:** set retention on every durable stream, with `FELIX_DURABLE_RETENTION_BYTES` or `FELIX_DURABLE_RETENTION_SECONDS`, or the stream's own `retention`. See the [production checklist](https://docs.getfelix.dev/deployment/production/#hardening-checklist).

**Why:** Retention is off by default. Unset means unbounded, so a durable log grows until the disk is full.

</div>

A stream's retention has two optional bounds: a size and an age.
The control plane holds them per stream, as `max_size_bytes` and `max_age_seconds`.
A bound the stream leaves unset falls back to the broker's `FELIX_DURABLE_RETENTION_BYTES` or `FELIX_DURABLE_RETENTION_SECONDS`.

A bound never cuts inside a segment.
It chooses whole sealed segments, from the oldest, and stops at the first one it must keep.
The cut is one past the last record of the last segment chosen.
Three rules shape that choice:

- **The active segment is never chosen.** A log always keeps the records written since its last roll, however small the bound.
- **The newest record decides a segment's age.** A segment goes only once every record in it is older than the bound.
- **Age comes from the records, not the file system.** Each record carries a timestamp, so copying a directory does not reset the clock.

Records are never rewritten, which is what lets [recovery](recovery.md) trust that valid bytes end at the end of the file.
Cutting inside a segment would break that, so a segment is kept or dropped whole.

Retention runs on its own timer, every `FELIX_DURABLE_RETENTION_INTERVAL_SECONDS`, never on an append.
Deleting files is bulk work, and doing it on the publish path would make the publishes behind it wait for it.

### The trim hides, and every member agrees

```mermaid
flowchart TD
    T["the leader's retention timer"] --> C["bounds name a cut:<br/>one past a sealed segment"]
    C --> Q{"past the<br/>current floor?"}
    Q -->|"no"| N["nothing to do"]
    Q -->|"yes"| P["propose a head trim<br/>to the cut, as one Raft entry"]
    P --> K["the entry commits"]
    K --> F["every member applies the floor<br/>at that entry"]
    F --> R["reads below the floor<br/>are refused on every member"]
    F --> G["each member purges its<br/>Raft log below the floor"]
```

<p class="figure-caption">Retention on a Raft shard. Hiding is one agreed entry; freeing the disk is each member's own purge.</p>

Only the leader evaluates the bounds.
Followers never do, because their clocks and segment sizes differ.
Two members that hid different prefixes would serve different answers to the same read.

The leader's pass works out where the bounds would start the log.
When that is past the current floor, it proposes a head trim to that offset.
The trim is the same record a client's `trim_before` call writes, with the floor it sets.
Two things refuse it: a fleet that has not finalized the fleet feature `raft_head_trim`, and a stream that holds atomic commits, which takes no trim at all.
A pass that cannot trim counts `felix_broker_raft_retention_trims_refused_total`, and logs a warning when its reason changes.

A client's trim is conditional on the tail, like a conditional publish.
Retention's is not, because on a busy shard a publish would land first nearly every time, and a conditional trim would never succeed.
Retention's trim does not need the condition either.
The cut is at or below the tail the leader read, and the trim entry goes after every entry the leader holds.
So the entry always lands past the floor it sets.

A Raft log applies a trim's floor only once the trim entry is committed.
A later leader may still cut an entry above the commit, and a floor from a cut entry would hide records nobody asked to hide.
Once a member's commit passes the trim, it hides exactly what every other member hides.

### What a reader sees

A read below the floor is refused, never served from wherever the log happens to start.
A subscriber gets `subscribe_cursor_error` with the reason `too_old`, and `available` names the oldest offset still readable.
That is how a resuming subscriber tells records that existed and are gone from records not written yet, which get `in_future`.

A subscriber asking for `earliest` keeps working on a trimmed stream.
It means the oldest record still retained, so it starts at the first readable record.

A follower may not yet hold a trim its leader has already answered.
So before it serves a read from an offset, a follower asks the leader how far it must have applied, and waits.
[Reading safely](../part5/reading-safely.md) covers that read index, and the leader's side of it.

### Freeing the disk is a purge

A trim only hides records.
Their bytes stay on disk until something deletes them, and on a Raft shard only a Raft log purge may.

The reason is that openraft, the Raft library, owns the start of a Raft log.
It takes the log to start just after the entry it last purged.
A log that started above that point would be missing entries openraft believes it holds.
So the storage engine deletes no segment of a Raft log below a floor.

On the same retention timer, every member purges in two steps:

1. It writes and syncs a **stream snapshot** at a point below its floor. A snapshot is a small file that stands in for the log below that point, so a member that is far behind can start from it instead of from the dropped entries.
2. It drops its Raft log up to that point.

The order means the log never starts above the snapshot.
A leader purges no further than what its live members have already received.
So it does not force snapshots on members that are only slightly behind.
A member that stopped answering is not waited for, so it cannot keep the leader's disk full.
When it comes back behind the purge, it installs the leader's snapshot and keeps the floor that snapshot carries.

The purge waits for the fleet feature `raft_stream_purge`.
A build older than it refuses every stream snapshot, and would be stuck behind its leader after a purge.
Every 0.8 cluster finalizes it by itself; only if the control plane logged that it gave up does a shard run without it, hiding what retention drops but keeping all of it on disk, until an operator finalizes it ([Upgrades and fleet features](../part10/upgrades.md#what-a-new-cluster-finalizes-by-itself)).

The size bound counts hidden segments too, until a purge deletes them.
So it keeps about that many bytes readable, not that many bytes on disk.

## Try it

Start a one-broker cluster and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows, with one more setting exported before `felix-cluster up`, so that a retention pass runs every 2 seconds instead of every 60:

```sh
export FELIX_DURABLE_RETENTION_INTERVAL_SECONDS=2
```

Publish a record that you will come back for, and keep its offset:

```sh
{{#include ../../labs/3.4-retention-hides-old-records/steps.sh:publish-first}}
```

You should see something like:

```text
{{#include ../../labs/3.4-retention-hides-old-records/sample/publish-first.txt}}
```

Now publish 48 records of 64 KiB each, about 3 MiB, so that the shard's 1 MiB segments roll.
The command writes a file named `block` in your directory:

```sh
{{#include ../../labs/3.4-retention-hides-old-records/steps.sh:fill}}
```

You should see something like:

```text
{{#include ../../labs/3.4-retention-hides-old-records/sample/fill.txt}}
```

Look at the shard's segment files in the broker's data directory:

```sh
{{#include ../../labs/3.4-retention-hides-old-records/steps.sh:segments-before}}
```

You should see something like:

```text
{{#include ../../labs/3.4-retention-hides-old-records/sample/segments-before.txt}}
```

Three segments are sealed, and the last one is the active segment.
`orders` has no retention bound yet, so a read from offset 0 still starts at the beginning:

```sh
{{#include ../../labs/3.4-retention-hides-old-records/steps.sh:read-before}}
```

You should see something like:

```text
{{#include ../../labs/3.4-retention-hides-old-records/sample/read-before.txt}}
```

Give the stream a size bound of 1 MiB:

```sh
{{#include ../../labs/3.4-retention-hides-old-records/steps.sh:set-retention}}
```

You should see something like:

```text
{{#include ../../labs/3.4-retention-hides-old-records/sample/set-retention.txt}}
```

Wait until a read from offset 0 fails, then ask for offset 0 and for `order-1`'s offset:

```sh
{{#include ../../labs/3.4-retention-hides-old-records/steps.sh:refused}}
```

You should see something like:

```text
{{#include ../../labs/3.4-retention-hides-old-records/sample/refused.txt}}
```

Neither read is served from wherever the log now starts.
Each is refused, and the refusal names the oldest offset still readable.
Your offsets may differ, but both refusals name the same one.

A reader that asks for `earliest` is not refused:

```sh
{{#include ../../labs/3.4-retention-hides-old-records/steps.sh:earliest}}
```

You should see something like:

```text
{{#include ../../labs/3.4-retention-hides-old-records/sample/earliest.txt}}
```

It starts at exactly the offset the refusals named.
The line is cut short here, because the payload is 64 KiB of `x`.

Last, look at the segment files again:

```sh
{{#include ../../labs/3.4-retention-hides-old-records/steps.sh:segments-after}}
```

You should see something like:

```text
{{#include ../../labs/3.4-retention-hides-old-records/sample/segments-after.txt}}
```

The three sealed segments are gone, and a stream snapshot stands in for the log below the purge.
The bound is 1 MiB, but only about 200 KB is left.
The newest sealed segment and the active one together were over the bound, a segment is kept or dropped whole, and the active segment is never chosen.
The active segment is a few bytes longer than before, because the trim is a record in the log too.

You have seen both steps from [The short answer](#the-short-answer).
The leader's retention timer chose a cut at a sealed segment boundary and proposed a head trim, which hid everything below its floor.
Then the member purged its Raft log below that floor, which is what freed the disk.

## The code

### Choosing segments

This is the loop at the heart of `RetentionPlan::choose`, in `crates/server/felix-storage/src/disk_log/segments.rs`:

<!-- expect-end: chosen.push(candidate.id()); -->
<!-- expect: for candidate in &self.candidates { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/disk_log/segments.rs:529:553}}
```

Listing: Whole sealed segments, oldest first, until the first one a bound keeps.

What to notice:

- The candidates are sealed segments only, so the active segment cannot be chosen.
- The loop `break`s at the first segment no bound drops. Retention only ever cuts from the head, so it never leaves a gap.
- An unreadable timestamp keeps the segment. Missing evidence is never a reason to delete.
- A segment a trim already hides is taken without reading it. An age bound does not reread hidden segments on every pass.

`DiskLog::retention_cut`, in `crates/server/felix-storage/src/disk_log/retention.rs`, turns that choice into an offset, and deletes nothing:

<!-- expect-end: Ok(plan.end_of(chosen.len())) -->
<!-- expect: if !bounds.is_set() { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/disk_log/retention.rs:177:182}}
```

Listing: Where the bounds would start the log: one past the last chosen segment.

### The leader proposes

This is the middle of `RaftShards::enforce_retention`, in `services/felix-broker-service/src/shards/raft/retention.rs`.
By this point the pass has checked that this broker leads the shard:

<!-- expect-end: if cut <= log.head_trim().map_or(0, |trim| trim.floor) { -->
<!-- expect: let bounds = storage.stream_retention(&key.tenant_id, &key.namespace, &key.stream); -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/shards/raft/retention.rs:138:146}}
```

Listing: The leader reads the stream's bounds and proposes a trim only when the cut is past the floor.

What to notice:

- The pass asks for the cut, not a deletion. On a Raft log, the trim it proposes next is the only way retention acts.
- A cut at or below the floor is nothing to do, so an idle shard proposes no entry on every tick.

### The storage engine stands aside

This is `delete_below_floor`, in `crates/server/felix-storage/src/disk_log/retention.rs`. It deletes the segments a trim's floor has hidden, on any log but a Raft one:

<!-- expect-end: self.delete_head_before(&manifest, before) -->
<!-- expect: pub(super) fn delete_below_floor(&self) -> Result<Vec<crate::log::SegmentDescriptor>> { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/disk_log/retention.rs:246:267}}
```

Listing: A Raft log's floor stays logical. Its segments leave only through a purge.

What to notice:

- The first check returns before anything is read or locked. On a Raft log, everything after it is skipped.
- On any other log, deletion stops at `delete_bound`, below the trim record that set the floor. So the floor can always be read back.

### Each member purges

This is how `purge_below_floor` chooses where to purge, in `crates/server/felix-replication/src/raft/group.rs`:

<!-- expect-end: at = at.min(matched.as_ref()?.index); -->
<!-- expect: let floor = self.log.disk_log().head_trim()?.floor; -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/group.rs:1436:1446}}
```

Listing: The purge point: below the floor, applied here, and on a leader, received by every live member.

What to notice:

- `floor.checked_sub(1)?` puts the purge strictly below the floor. With no floor, there is nothing to purge.
- `last_applied` bounds it too: a member never purges past what it has applied.
- On a leader, only members in `live` are counted. A member that stopped answering does not hold the purge back.

## What goes wrong if you get this wrong

**Followers that judge retention for themselves.**
Each member would cut at its own segment boundaries, by its own clock.
A record readable on one member would be refused on another, and a client's answer would depend on which broker served it.

**A Raft log that deletes its own segments.**
The log would start above the point openraft last purged.
openraft would still believe it holds the entries in between, which are gone.
The exercise below makes exactly this change.

**Deleting segments out of order.**
A power loss can keep a newer unlink and undo an older one, unless each is synced before the next.
The surviving segments would then have a gap in their offsets, and recovery refuses a gap as corruption.
So segments go oldest first, with a directory sync after each.
A crash mid-pass leaves a longer log, never a gap.

**Age taken from the file system.**
Copying or restoring a directory resets a file's times.
A bound read from them would keep data far too long, or drop data at once.

## Proving it

The Raft retention and purge tests are in `services/felix-broker-service/src/shards/raft/tests/`:

```sh
cargo test -p felix-broker-service --features raft --lib shards::raft::tests::retention
cargo test -p felix-broker-service --features raft --lib shards::raft::tests::purge
```

`the_leader_trims_what_the_streams_retention_drops` sets a stream's bounds and checks that the leader's trim hides what they drop.
`a_member_not_leading_proposes_no_trim` checks that a follower never evaluates the bounds.
`retention_frees_every_members_disk_and_a_member_cut_off_catches_up` checks that every member frees its disk, and that a member cut off during the purge catches up from the snapshot.

**Try breaking it.**
In `delete_below_floor`, let a Raft log delete segments below its floor like any other log:

```rust,broken
if self.head_floor() == 0 || self.holds_seal() {
```

Before you run it, predict: does any read return a record below the floor?

Run the Raft log's tests:

```sh
cargo test -p felix-storage --lib raft_log::
```

One fails, `a_trim_entry_deletes_no_segment`.
It commits a trim to offset 25, forces a retention pass, and checks that the log still starts at 0:

```text
  left: 24
 right: 0
```

No read goes wrong: the floor still refuses everything below 25.
What breaks is that the log now starts at 24, though openraft has purged nothing and takes it to start at 0.
Revert the change when you are done.

**What an operator would see.** Nothing at first, because reads below the floor are refused either way. The disk would shrink sooner than the docs say it should, and the log would no longer hold entries its Raft group counts on.

## Operating notes

### Size the disk for the bound plus a segment

<div class="in-production">

**In production:** size each shard's log at its retention bound plus `FELIX_DURABLE_SEGMENT_BYTES`, and leave room for overshoot between passes. See [Disk](https://docs.getfelix.dev/deployment/production/#disk).

**Why:** The active segment is never deleted, so a log never settles below one segment. Retention runs every `FELIX_DURABLE_RETENTION_INTERVAL_SECONDS` (60), so usage overshoots between passes.

</div>

## Further reading

- [Durable storage](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/durable-storage.md), "Retention" and "Conditional head trim": the bounds, the floor, and what a reader sees.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Retention", "Head trims" and "Purging below the floor".
- [Disk](https://docs.getfelix.dev/deployment/production/#disk): sizing a broker's disk from its retention.

## What comes next

Retention is deletion the log chose.
[When a flush fails](when-a-flush-fails.md), the next chapter, is about bytes the log did not choose to lose.
It shows why one failed fsync stops a log for good, and how its shard gets a new copy.
