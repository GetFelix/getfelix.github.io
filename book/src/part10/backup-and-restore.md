# Backup, restore and disaster recovery

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets): about 4 lines here rest on a point being an entry index. Also felix #3360 (a consumer group's claim becomes leader-held, not an entry in the log): about 2 lines here rest on group state being cut with the log. Both are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> How do you take a backup of a cluster, and bring it back?

*Terms used here:* [committed](../appendices/glossary.md#committed), [leader](../appendices/glossary.md#leader), [term](../appendices/glossary.md#term), [storage identity](../appendices/glossary.md#storage-identity), [copy id](../appendices/glossary.md#copy-id), [learner](../appendices/glossary.md#learner), [re-form](../appendices/glossary.md#re-form), [group epoch](../appendices/glossary.md#group-epoch), [gap](../appendices/glossary.md#gap), [floor](../appendices/glossary.md#floor), [reservation](../appendices/glossary.md#reservation).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will make a Raft entry a batch of records, so a backup point's offset will no longer be an entry index ([#3359](https://github.com/GetFelix/felix/issues/3359)). It will also have a shard's leader hold a consumer group's claims itself, where today each claim is an entry in the log that a restore cuts with the records ([#3360](https://github.com/GetFelix/felix/issues/3360)).

</div>

## The short answer

A backup of a Felix cluster has three parts.
A **backup point** is a small file that records, for every shard, one offset that its leader had acknowledged, and the term of the entry below it.
With it go copies of each leader's shard directories, taken while the brokers run, and a snapshot of the control plane's store taken at or after the point.

A restore stops every broker and puts back only the leaders' copies.
`felix-broker restore-point` cuts each copy back to the point and gives the data directory a new storage id.
Then `felixctl raft reform plan --restore-point` and `apply` start each shard's group again from its cut copy, in a new group epoch.
The new epoch starts at an offset far above anything the lost cluster can have given out.
Everything acknowledged after the point is lost, and its offsets are never given to another record.

## How it works

### What replication does not cover

Each shard is a Raft group, and every acknowledged write is on a majority of its copies.
That covers a lost broker, a lost disk, or a minority of a group lost together.
[Re-forming a group](../part5/re-forming-a-group.md) covers a group that lost its majority but kept at least one disk.

Three things are left that only a backup covers.

- **Operator error.** Raft copies a mistaken delete or a bad batch of writes to every copy as faithfully as a good one.
- **A lost majority with no surviving disk.** A re-form needs a copy to start from.
- **A lost region.** If every broker sat in one place, nothing of the cluster is left.

When some copies of a shard are still healthy, a backup is not the tool.
Rebuilding one broker's copy, by wiping its whole data directory and letting each copy rejoin as a learner, is covered in [Recovery](../part3/recovery.md).

### Why a volume snapshot is not a backup

A tar of a running broker's volume looks like a backup, and is not one.
Each broker's volume is taken at a different moment.
A leader may hold entries no majority has acknowledged.
And nothing ties the copies to the control plane's metadata, which says which streams exist and where their shards live.

The backup point is the tie.
The copies can be taken while the brokers keep writing, because the restore cuts every copy back to the point.

### Taking a point

`felixctl backup-point NAME` takes the point.
It talks to the control plane, so it needs a control-plane token allowed `node.view` on the cluster.
It writes `NAME.backup-point.json` unless `--out` names another file.

```mermaid
sequenceDiagram
    participant F as felixctl
    participant C as Control plane
    participant B as Every broker
    F->>F: barrier: note the time
    F->>C: read shard assignments
    loop until each shard has an answer, at most 5 rounds
        F->>B: GET /backup/offsets
        B-->>F: members, terms, voters, offsets
    end
    F->>C: read shard assignments again
    alt a leader or generation changed
        F->>F: start over, at most 5 times
    else no change
        F->>F: write the manifest
    end
```

<p class="figure-caption">Taking a backup point. The barrier comes before every read.</p>

The order is what makes the point safe.
The barrier instant is noted first, and every offset is read after it.
So a record acknowledged before the barrier is below the offset read for its shard.

Each broker answers `GET /backup/offsets` on its metrics listener, port 8080 unless `--metrics-port` says otherwise.
Every broker is asked, because a Raft shard's leader is whichever member won its election, not the broker placement names.
Each broker lists every Raft member it has open, with the member's term and the voters of its newest membership.
A member that leads the term it serves also gives its offset: one past the furthest entry it acknowledged.
That can be past its commit index for a moment, and the point keeps such a record, because leaving it out would lose an acknowledged write.

`felixctl` takes a shard's offset from the leader at the highest term any member reported.
It does so only when a majority of each of the shard's voter sets has answered in the same round.
A deposed leader that has not heard yet cannot then pass for the leader, because one of the brokers that answered has seen the newer term.

A shard with no good answer is asked about again, in up to five rounds, with a pause of 200 ms after the first that doubles each time.
After that the command fails and names the shard.
A point missing a shard would restore that shard to nothing, so there is no partial point.

Per shard, the manifest holds the shard's name and kind (`stream` or `cache`), the leader's node id, the incarnation, `end_term`, and the offset under `logs.records`.
For a Raft shard that offset is an entry index.
Consumer-group state lives in its stream shard's log and counters in their cache shard's log, so the shard's one offset covers them too.
The manifest also records `taken_at_millis`, the barrier, and `metadata_version`, the control plane's assignment sequence the point was read against.

The point is not one instant across shards.
Offsets are read one leader at a time with no pause in writes.
A record written during the collection can be in the point on one shard and not on another.
Felix orders nothing across shards, so no guarantee is broken.

### Copying the rest

<div class="in-production">

**In production:** right after taking the point, copy each shard's directory from the broker the manifest names as its `leader`, small files first, then `.log` segments oldest first, then `.index` files. Store the manifest with the copies, and snapshot the control plane's volumes at or after the point. See [Taking a backup](https://docs.getfelix.dev/deployment/backup-and-restore/#taking-a-backup).

**Why:** that order keeps every file from claiming more than the segments copied after it hold. A copy without its manifest cannot be cut back to a committed point.

</div>

A live copy is safe because records are never rewritten in place.
The bytes below the point are final once written, and whatever lands after them is cut on restore.
A torn last record is repaired when the copy is opened, as [Recovery](../part3/recovery.md) describes.

A stream shard's directory is `<root>/<shard dir>` under `FELIX_DURABLE_STORAGE_DIR`, and a cache shard's is under `<root>/caches/`.

### Restoring a cluster

A Raft shard has no running leader to copy a backup into.
So a restore cuts the leader's copy at the point, wipes every other copy, and re-forms each group from the cut copy.

```mermaid
flowchart TD
    A["stop every broker;<br/>restore the control plane's store"] --> B["each broker: empty data directory,<br/>plus the copies it led in the point"]
    B --> C["felix-broker restore-point --point FILE --node ID:<br/>new storage id, cut each copy to the point"]
    C --> D["start every broker:<br/>Raft shards wait, not ready"]
    D --> E["felixctl raft reform plan --restore-point FILE"]
    E --> F["felixctl raft reform apply ID --accept-loss SHARD"]
    F --> G["each group serves from its cut copy;<br/>empty copies join as learners"]
```

<p class="figure-caption">A whole-cluster restore. Only the leaders' copies come back from the backup.</p>

`felix-broker restore-point` (or `felixctl data restore-point`, which runs it) works on a stopped broker's data directory.
With `--node`, it cuts every shard the point names that broker as leader of.
A copy missing from the directory, whose point is past zero, is an error: starting that shard empty would drop records the point says were committed.

Its first act is to give the data directory a new storage id, before any cut.
[Storage and copy identity](../part5/storage-and-copy-identity.md) explained why a copy put back from a backup must not keep its id: its copy ids have already voted, and could vote again in a term they voted in.
`felix-broker rotate-storage-id` does only that step, and is the tool for a standalone broker or a rebuilt copy.
When the broker next opens a shard, its copy comes back as a new member with no vote.
The cut log is kept beside it as evidence, marked as rotated by a restore, and the re-form plan reads it there.

Then it cuts each Raft copy back to the point.
The copy's saved commit is set to the entry below the point, raised or lowered: the operator chose this state.
The cut is refused, with nothing written, when the copy holds state past the point that no cut can take back:

- a snapshot or a purge at or past the point, since the entries it covers may be gone;
- a retention floor past the point;
- a re-form that started at or past the point, or one that did not finish;
- an entry below the point of another term than `end_term`. The leader lost that write, and a newer leader wrote over it before the copy was taken.

The answer to each is the same: take a new point and copy again.

### The re-form and the offset gap

Once the brokers start, their Raft shards stay "not ready": every copy has a new copy id and no vote, so no group can elect a leader.
A restore uses the plan and apply of [Re-forming a group](../part5/re-forming-a-group.md).

`felixctl raft reform plan --restore-point FILE` sends the control plane each shard's offset and incarnation from the point.
A shard is `blocked` if the point does not name it, names another incarnation of it, or no restored copy ends at the point.
The cut copy is the only voter.
The plan is marked `MAY LOSE ACKNOWLEDGED RECORDS`, because the wiped copies' votes are unknown, so `apply` needs `--accept-loss` for each shard.
What it loses is what was acknowledged after the point.

The hard part is the new epoch's first offset.
The restored files cannot say what the lost cluster acknowledged after the copy was taken, or what an earlier restore of the same backup handed out.

It comes from the clock instead.
The new epoch starts at or above a **time line**: 2^14 offsets for every millisecond of the control plane's clock when the plan was made, plus an offset gap of 2^40 by default.
Felix assumes a shard gives out at most 2^13 offsets per millisecond, half the line's slope.
So the line rises faster than any epoch can use offsets, and every restored epoch starts past every offset given out before it.
The point's own `taken_at_millis` is shown in the plan, and never used for the first offset.

`--offset-gap N` chooses another gap, never above 2^40, and below 2^32 only with `--accept-short-gap`.
A plan whose line is not far enough above the shard's floor or an earlier epoch's first offset is blocked until the clock moves on.
With the default gap that is about 4.4 minutes after the last restore's plan, and longer with a smaller gap.
Safety also needs the control plane's clocks to agree within about four minutes.

The offsets between the point and the first index are a [gap](../part3/segments-and-the-byte-format.md#the-segment-header), written as a header in the next segment, not as disk space.

### What a client sees

A subscriber reading a stream from the start gets every record below the point.
The first record published after the restore arrives at an offset at least the point plus the gap, and the subscriber sees a jump.
A reader that kept an offset past the point can tell from it that its record is gone, and no new record will ever take that offset.
A consumer group's state is in the same log, so it goes back to the point too: an acknowledgement written after the point is gone, and its record can be delivered again.

Each shard serves and takes writes on its one cut copy, and shows as under-replicated, until the wiped copies catch up as learners and become voters.

## The code

### Rotating before cutting

This is the start of `restore`, in `services/felix-broker-service/src/restore.rs`:

<!-- expect-end: let id = crate::node::storage::rotate_storage_id(root)?; -->
<!-- expect: // Before the first cut: a restore that fails or crashes part way must not -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/restore.rs:85:88}}
```

Listing: The data directory gets a new storage id before any log is cut.

A crash after one cut and before the rotation would leave older data under an id the other brokers know.
In this order, a crash part way leaves a rotated directory with some copies cut, and running the command again finishes the job: the cut is a no-op once done.

### Cutting a Raft copy

Further down the same function, each Raft copy is cut where it lies:

<!-- expect-end: } -->
<!-- expect: // A Raft member's directory is never opened as a plain log; it is -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/restore.rs:106:125}}
```

Listing: A Raft copy is cut to the point, checked against the term the point recorded.

What to notice:

- `claimed_for_raft` reads a marker in the directory. A Raft copy is never opened as a plain log.
- The term is passed only for the records log. `restore_copy`, in `crates/server/felix-storage/src/raft_copy/restore.rs`, refuses the cut when the entry below the point holds another term, and checks first for a snapshot, purge, floor or re-form past the point.

### The first offset of a restored epoch

This is `RestoreAt::first_index`, in `crates/server/felix-storage/src/raft_copy/vouch.rs`:

<!-- expect-end: } -->
<!-- expect: pub fn first_index(&self) -> Option<u64> { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/raft_copy/vouch.rs:102:106}}
```

Listing: A restored epoch starts on the time line, anchored to the plan's clock, not to the point.

What to notice:

- `self.end`, the point, does not appear. The plan takes the larger of this and the base's end, the floor, every reservation and every earlier epoch's first offset.
- `None` past the last offset becomes a refusal, `RestoreTooLate`, never a wrap.

## What goes wrong if you get this wrong

**Restoring every broker's volume as it was.**
The copies were taken at different moments, a leader's tail may hold entries that never committed, and the copies' ids could vote again in a term they already voted in.

**Starting the new epoch at the point plus a gap.**
Restore a backup, run for a day, then restore the same backup again: both epochs start at the same offset, and the second hands out offsets the first already acknowledged.
A consumer that stored one of them would read a different record under it.

**Re-forming without the point.**
A plain re-form sets the first offset from the files and the control plane's floor.
Both come from the backup, so neither knows what was acknowledged after it.
Only the time line stands above those offsets.

**Copying long after the point.**
A copy that has since stored a snapshot past the point no longer holds the log as it stood at the point.
The restore refuses it, and the backup is useless.

## Proving it

The cut is tested on real Raft logs, in `crates/server/felix-storage/src/raft_copy/tests/restore.rs`:

```sh
cargo test -p felix-storage --lib raft_copy::tests::restore::
```

`a_cut_copy_vouches_for_exactly_the_entries_below_the_point` cuts a copy twice and checks the second run changes nothing.
`a_snapshot_past_the_point_refuses_the_cut` and `a_copy_with_another_term_below_the_point_refuses_the_cut` check the refusals, and that nothing is written.

The first offset is tested on hand-built readings in `crates/server/felix-storage/src/raft_copy/tests/vouch.rs`:

```sh
cargo test -p felix-storage --lib raft_copy::tests::vouch::
```

`two_drills_of_one_backup_never_share_an_offset` restores one backup twice, a minute apart.
`an_older_backup_restored_after_a_newer_one_starts_past_it` restores backup B, takes backup A from the restored cluster 17 hours later, restores A, then restores B again.
`a_restore_whose_base_misses_the_point_refuses` checks that a copy cut anywhere else is blocked.

`a_restore_that_fails_part_way_has_already_rotated_the_storage_id` checks the order of the command, and `a_group_restored_at_a_backup_point_re_forms_at_it` restores and re-forms a whole group:

```sh
cargo test -p felix-broker-service --lib restore::tests::
cargo test -p felix-broker-service --lib shards::raft::tests::restore::
```

`a_deposed_leader_answering_alone_gives_no_point` checks the collector:

```sh
cargo test -p felixctl --bin felixctl backup_point::
```

Felix also takes a point from real brokers under load, in `crates/testing/felix-cluster/tests/backup/restore.rs`.
`a_live_copy_restored_to_the_point_keeps_every_ack_before_it_and_nothing_after` copies each leader's shard while publishers run, cuts it, and checks that every record acknowledged before the barrier is in it:

```sh
cargo build -p felix-broker-service --bin felix-broker
cargo build -p felixctl
cargo test -p felix-cluster --test backup restore::
```

**Try breaking it.**
In `RestoreAt::first_index`, anchor the new epoch to the point instead of the clock:

```rust,broken
pub fn first_index(&self) -> Option<u64> {
    self.end.checked_add(self.gap)
}
```

Before you run it, predict what happens when the same backup is restored twice.

Run the `vouch` tests again.
`a_restore_starts_its_epoch_past_the_point_plus_the_gap` fails first, because the epoch now starts at the point plus the gap:

```text
  left: 1099511627782
 right: 1099511627776
```

`two_drills_of_one_backup_never_share_an_offset` and `an_older_backup_restored_after_a_newer_one_starts_past_it` fail too: both restores of one backup now start at the same offset.
So do `a_leader_that_moved_after_the_point_is_below_the_time_line` and the tests that wait for the line to pass an earlier epoch.
Revert the change when you are done.

**What an operator would see.** Nothing, the first time. The second restore of the same backup would hand out offsets the first had acknowledged, and a consumer that stored one would later read a different record under it, with no error anywhere.

## Operating notes

### Keep placement quiet while a point is taken

<div class="in-production">

**In production:** pause placement with `felixctl placement pause` while you take a point. See [Pausing placement](https://docs.getfelix.dev/deployment/moving-shards/#pausing-placement).

**Why:** a leader or generation that changes while offsets are read starts the collection over, and after five tries the command fails. The window in which a record can be in the point on one shard and not another is one request per broker, and a quiet cluster keeps it short.

</div>

### Test the restore

<div class="in-production">

**In production:** after a restore, run `felixctl raft reform plan` again: every shard should read `left_alone`. Then read a stream from `earliest` and a cache key back. See [Restoring a Raft cluster](https://docs.getfelix.dev/deployment/backup-and-restore/#restoring-a-raft-cluster).

**Why:** a stream should return the records the point held, and the first record published after the restore should arrive at an offset at least the point plus the gap.

</div>

## Further reading

- [Backup and restore](https://docs.getfelix.dev/deployment/backup-and-restore/): what a point guarantees, the copy order, and the restore step by step. Parts of this page are out of date at this release.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "A restore from a backup point is a re-form": the time line argument, with clock skew worked through.
- [Metadata Raft](https://docs.getfelix.dev/architecture/metadata-raft/): how the control plane's store is kept, and restored.

## What comes next

A backup costs one copy of every leader's shards, and a restore one full copy per learner.
[Sizing and capacity](sizing.md) covers how big a cluster must be for its shards, with room for copies like these.
