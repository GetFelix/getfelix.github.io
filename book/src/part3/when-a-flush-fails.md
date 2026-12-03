# When a flush fails

> Why does one failed fsync stop a log for good?

*Terms used here:* [Raft](../appendices/glossary.md#raft), [durable mark](../appendices/glossary.md#durable-mark), [durable bound](../appendices/glossary.md#durable-bound), [group commit](../appendices/glossary.md#group-commit), [storage identity](../appendices/glossary.md#storage-identity), [copy id](../appendices/glossary.md#copy-id), [copy root](../appendices/glossary.md#copy-root), [poisoned log](../appendices/glossary.md#poisoned-log), [learner](../appendices/glossary.md#learner), [re-form](../appendices/glossary.md#re-form).

## The short answer

When an fsync fails, the operating system may have thrown away the data it could not write, and the next fsync can then succeed without writing anything.
A retry would tell you the data is safe when it is gone.
So Felix never retries: the first failed fsync stops the log for good, and it refuses every later write.
Felix calls this poisoning the log.

A poisoned log never recovers while it is open.
It has to be closed and opened again, and the open must not trust the bytes the failed fsync left behind.
Every shard's log on a broker is a copy in a per-shard Raft group, and such a copy is never opened again as itself.
It comes back as a new member with an empty log, and never votes again under its old identity.
The broker does this without restarting, once the disk takes writes again.

*Following one record:* suppose the fsync on a follower that covers `device-42`'s record at offset 41 fails.
That follower's copy of shard 2 stops at once, and only that copy: the broker's other shards keep serving.
The shard's other copies carry on without it.

## How it works

### Why one failure is final

A retry after a failed fsync can lie.
An fsync asks the kernel to write a file's dirty pages to the device, and to say when they are there.
On Linux, when that write fails, the kernel may drop the pages it could not write and mark them clean, so a second fsync finds nothing dirty and returns success.
The bytes are gone, and the success says they are stored.
Database developers call this "fsyncgate".

A log that retried would acknowledge records that are not on disk, which is the silent loss [Recovery](recovery.md) refuses to risk.
We chose to treat one failed fsync as the end of that log's run.

The rule covers every sync a log makes, not only the group commit's:

- the flush that makes appends durable;
- sealing a segment and its index, and a new segment's directory entry;
- a truncation, and a retention removal;
- the small state files beside the segments: the vote, the replica set, the replica state, the generation history and the snapshots.

A directory sync counts as a flush.
Failing to open a directory to sync it does not: no sync was issued, so nothing can have been dropped.

### What a poisoned log does

The operation that hit the failure returns `SyncFailed`, and so does every append waiting on that flush.
Every later append, commit, flush, state write and shutdown returns `Poisoned`, naming the shard and the first failure.
The durable bound never moves again.

Readers stop at the durable bound.
The batch whose flush failed is written past it, but its publish was refused.
So a resumed subscription, a Kafka fetch and a group poll all end at the last durable offset.

The flush thread poisons the log itself, before it answers.
A caller that stopped waiting, such as a dropped future, cannot leave a failed sync unrecorded.

### A failed write is different

A batch reaches the page cache in one `write`.
A full disk or an I/O error there can still leave part of the batch in the file.

That does not poison the log.
The writer cuts the segment back to its last good byte, and returns the error without using any offsets.
The publish is refused, nothing of it survives, and the next append lands where this one would have.
Nothing already written is in doubt, so the log carries on as soon as the disk does.

If the cut itself fails, the writer no longer knows the file's length.
It refuses every later append until the log is opened again, when recovery repairs the tail as a torn one.

A Raft copy cannot refuse the append, because openraft, the Raft library, already holds the entry and stops a member on any append error.
So the copy's log holds the append and writes it again, backing off, for up to a minute.
Meanwhile it reports nothing as written, so it counts toward no majority.
A failure that lasts past the minute stops the member, and the broker reopens it as the sections below describe.
That log was never poisoned, so the copy keeps its id, and catches up from its leader.

### The next open, and the marker

A poisoned log stays poisoned until it is closed and opened again.
After a reboot or a power loss, that open is safe: recovery reads only what reached the disk, as after any crash.

An open on the same boot is not, whether the broker restarted or only reopened the log.
The failed flush's bytes can still sit in the page cache, looking valid.
Recovery would read them, and its own fsync of them would succeed without writing anything.

So a poisoned log leaves a `poisoned` marker in its directory.
It holds the last point a sync reached, and the fsync mode of the run that failed.
It is written without a sync, because the page cache is enough for a process restart and the disk just failed.

```mermaid
flowchart TD
    F["an fsync fails"] --> P["log poisoned:<br/>later writes refused,<br/>marker written"]
    P --> O{"the next open<br/>finds the marker"}
    O -->|"a Raft copy"| R["rotated: old directory kept,<br/>new copy id, empty log"]
    O -->|"failed run was on_commit"| C["cut back to the last sync"]
    O -->|"failed run was relaxed"| W["bytes past the last sync<br/>written again, then synced"]
    C --> S["state files written again,<br/>marker removed last"]
    W --> S
```

<p class="figure-caption">What the next open does with a poisoned log. The fsync mode is the failed run's, read from the marker.</p>

The first branch is the one a broker's shards take, and the next section explains it.
The other two are the storage engine's own repair, for a log that is opened directly and is not a Raft copy.
That repair goes by the marker's mode, not the mode of the run doing the open.

Under `on_commit`, nothing past the last sync was acknowledged, so the log is cut back to that point, as a power loss would have left it.
Under a relaxed mode, those records were acknowledged and have to stay, so every byte past the last sync is written again before the sync, and the sync really reaches the device.

Either way, the state files are written again from the values read.
That is a real write, unlike an fsync of pages the kernel already calls clean.
The marker is removed last, so a crash part way repeats all of it.

### A Raft copy is replaced, not repaired

Neither repair is safe for a per-shard Raft copy.
Under `periodic` or `none`, a `Quorum` leader can acknowledge a record once a majority has written it, before any of them has synced it.
A copy cut back to its last sync could then have lost a record its group counted:

1. The leader and one follower write a record, and it is acknowledged on their two writes.
2. The follower's fsync fails. It restarts, cut back to its last sync, without the record.
3. The leader is unreachable. The follower and the third copy elect a leader, and neither holds the record.

The record would be lost with no machine losing power.
So a poisoned log counts as losing the copy.
The **copy root** is the code that opens every Raft copy on a broker, and decides whether a directory may keep its copy id.
It checks for the marker before the log is opened, and rotates the copy: it moves the directory aside, unchanged, and starts an empty one under a new copy id.

The broker does not wait for a restart to do this.
openraft stops a member whose log returns an error, and never starts it again.
The broker notices the stopped member, closes it and its log, and opens it again once the disk takes writes:

1. It writes, syncs and removes a probe file at the data root. While that fails, nothing opens.
2. It opens the copy through the copy root, as a start does. The marker is there, so the copy rotates.

The rotation goes wider if the broker restarts instead.
A poisoned log also makes the broker's run record stop vouching for its boot.
The restarted broker then takes a new storage identity, and every Raft copy on its data root rotates, not only the poisoned one.

A rotated copy is a new member, so it rejoins its group through a membership change.
The broker reports the new copy id to the control plane, which names it in the group's member set in place of the old one.
The group's leader then adds the new copy as a learner, and makes it a voter once it has caught up.
Until then the shard runs one voter short, and serves on its other copies.

That needs another copy to catch up from.
A shard with one copy, or one whose every copy rotated, is held and serves nothing until an operator re-forms it with `felixctl raft reform`.
[Leadership, membership and moves](../part5/leadership-membership-and-moves.md) covers membership changes, and [Re-forming a group](../part5/re-forming-a-group.md) covers a group that has lost its majority.

### What the broker reports

<div class="in-production">

**In production:** alert when `felix_broker_raft_shards_stopped_on_storage_error` stays above zero, and check that broker's disk. See [A follower is lagging or stopped](https://docs.getfelix.dev/deployment/diagnosing/#a-follower-is-lagging-or-stopped).

**Why:** A copy stopped on a storage error is in no majority. The broker reopens it under a new copy id once the disk takes writes, but with no other copy to catch up from, the shard needs a re-form.

</div>

A poisoned shard log stops that shard's copy and nothing else.
The copy takes no write, answers no read and casts no vote, and if it led, the other copies elect a new leader.
The broker's `/ready` probe stays 200, because its other shards still serve.

Until the copy hears a leader again, the broker reports it in three places:

- `felix_broker_raft_shards_stopped_on_storage_error` counts it.
- The broker's answer to an inspect request for the shard carries the term the copy stopped at and the storage error, in the `stopped` field of its Raft view. `felixctl inspect shard` does not print that field at this release.
- A publish or subscribe for the shard on that broker is refused at once with `not_ready`, saying the copy was stopped by a storage error.

The refusal leaves the error itself out, because it can name the broker's data paths.
The broker's log has it.

One failed sync does still fail `/ready` with 503: a sync of one of the broker's own records in the data directory, such as `copy-trust`.
Those records belong to no shard, so the failure cannot be confined to one.
The body names the record, then says what to do:

```text
a sync of the node record copy-trust failed: (...)
reboot the host before restarting the broker; the broker log has the details
```

The process does not exit, and `/live` stays ok, so restarting is up to the operator.
A reboot empties the page cache, so the next start reads only what reached the device.

## The code

### Any sync, one rule

The state-file writes, the removals and the directory syncs all pass their result through `poison_on_sync_failure`, in `crates/server/felix-storage/src/disk_log/append.rs`:

<!-- expect-end: self.poison(format!("a flush of {what} failed ({err})")); -->
<!-- expect: pub(super) fn poison_on_sync_failure<T>(&self, what: &str, result: Result<T>) -> Result<T> { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/disk_log/append.rs:1182:1189}}
```

Listing: A failed sync anywhere poisons the log, and the error still goes back to the caller.

What to notice:

- Only a sync failure poisons. Any other error is returned and the log carries on, as a failed write does.
- Nothing here retries. A retry is exactly the call that could report success for pages the kernel dropped.

### Poisoning

This is `poison`, in the same file:

<!-- expect-end: flush wrote" -->
<!-- expect: pub(super) fn poison(&self, reason: String) { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/disk_log/append.rs:1056:1086}}
```

Listing: First failure wins. Waiters are woken, the boot is no longer vouched for, and the marker is written.

What to notice:

- `note_poisoned_dir` runs first, before anything that can fail. A reopen in the same process must find the directory counted as poisoned.
- `if failure.is_some()` returns early. The first failure is the one worth reporting, and a later one for the same cause does not overwrite it.
- `self.durability.wake()` wakes every append waiting on the flush. They check the failure and return an error, rather than wait for a bound that will never move.
- `note_poisoned` takes `self.config.raft_log`, which marks a Raft copy's log. The broker's `/ready` probe leaves those out, because a Raft copy stops alone.
- `forget_watched` makes the run record stop vouching for this boot. That is what gives a restarted broker a new storage identity.
- A failure to write the marker is only logged. The disk just failed, and the run record still forces the rotation on a restart.

### The next open

This is the start of `after_poison`, in `crates/server/felix-storage/src/disk_log/recovery.rs`:

<!-- expect-end: it is, and bytes the failed flush wrote may not be on the device" -->
<!-- expect: if crate::fs::try_exists(dir.join(super::RAFT_COPY_FILE))? { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/disk_log/recovery.rs:383:399}}
```

Listing: A Raft copy is refused here; any other log is cut or rewritten by the failed run's mode.

What to notice:

- The refusal leaves the marker in place. A tool that opens the directory directly cannot cut the log and remove the evidence.
- A marker that cannot be read cuts and rewrites nothing. The log is kept as it is, with a warning.
- `poison.on_commit` is the failed run's mode, not this run's. A log reopened under a different fsync mode is still repaired by what was acknowledged.

### The rotation

The copy root decides to rotate in `judge_files`, in `crates/server/felix-storage/src/raft_copy/judge.rs`:

<!-- expect-end: Some(_) if crate::disk_log::left_poisoned(dir)? => Some(RotateReason::Poisoned), -->
<!-- expect: let reason = match marks.marks(shard) { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/raft_copy/judge.rs:529:536}}
```

Listing: A marker, readable or not, makes the copy rotate before its log is ever opened.

## What goes wrong if you get this wrong

If the log retried the fsync, the retry would succeed and the durable bound would move past bytes the kernel dropped.
Publishers would be told their records are stored, and after the next reboot those records would not be there, with no error ever reported.

Without the marker, a repair on the same boot would read the failed flush's bytes from the page cache and find them valid.
It would sync them, the sync would succeed, and the log would keep records that are not on the device.

And if a Raft copy were cut back and kept its identity, it would vote with a log shorter than the one its group counted.
The three steps above show the result: a record acknowledged to a publisher, then lost with no machine losing power.

## Proving it

The tests for poisoning are in `crates/server/felix-storage/src/disk_log/tests/`:

```sh
cargo test -p felix-storage --features sim --lib disk_log::tests::flush_failures
cargo test -p felix-storage --lib a_restart_after_a_
```

`flush_failures.rs` fails each kind of flush in turn on a simulated file system, then cuts the power and reopens.
It is built only with the `sim` feature, hence the flag.
`a_restart_after_a_poisoned_flush_cuts_the_unsynced_bytes` and `a_restart_after_a_poisoned_flush_keeps_a_relaxed_logs_records` check the two repairs on the real file system.
There, the failed flush's bytes stay readable, as on a real same-boot restart.
`a_copy_whose_flush_failed_rotates`, in `crates/server/felix-storage/src/raft_copy/tests/judge.rs`, fails a Raft copy's flush, and checks that a direct open is refused and the copy root rotates it.
In the broker, `a_poisoned_log_stops_its_shard_alone_and_is_reported` checks that the shard stops alone and is reported, and `a_rotated_follower_is_reported_until_it_hears_the_leader` follows a rotated copy back into its group.
Both are in `services/felix-broker-service/src/shards/raft/tests/stopped_copy.rs`.

**Try breaking it.**
In `judge_files`, stop the copy root from noticing the marker:

```rust,broken
Some(_) if false && crate::disk_log::left_poisoned(dir)? => Some(RotateReason::Poisoned),
```

Before you run it, predict: does the poisoned copy come back under its old id, with its log cut back?

Run the copy root's tests:

```sh
cargo test -p felix-storage --lib raft_copy::
```

One fails, `a_copy_whose_flush_failed_rotates`.
The copy does not come back under its old id, because the log refuses to open:

```text
holds a Raft copy whose log was poisoned; it opens only through its copy root, which gives it a new copy id
```

That is the second guard in `after_poison`.
With the rotation gone, the copy is safe but stuck: it never opens, so its shard loses the seat anyway.
Revert the change when you are done.

**What an operator would see.** The broker would fail to reopen that copy, with this error in its log. `felix_broker_raft_shards_stopped_on_storage_error` would stay above zero, because the copy never comes back under a new id.

## Further reading

- [Durable storage](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/durable-storage.md), "Recovery": the full list of what poisons a log, the marker, and the node records beside the logs.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "A poisoned log" and "A member that stops on a storage error": the rotation, the reopen, and what happens when the marker could not be written.
- [A follower is lagging or stopped](https://docs.getfelix.dev/deployment/diagnosing/#a-follower-is-lagging-or-stopped): finding a stopped copy and what to do about it.
- [Probes](https://docs.getfelix.dev/features/observability/#probes): what `/ready` and `/live` report.

## What comes next

This is the end of Part 3, which kept one copy's bytes honest on disk.
It is also where the `device-42` record that Parts 2 and 3 followed leaves the story: from Part 4 on, each chapter picks its own examples.
Part 4, [The wire](../part4/index.md), turns to the bytes between brokers and clients, and how a reader refuses what it cannot interpret.
