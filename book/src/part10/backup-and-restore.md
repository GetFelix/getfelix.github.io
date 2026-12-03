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
With it go copies of each leader's shard directories, which you take while the brokers run, and a snapshot of the control plane's store taken at or after the point.

A restore stops every broker and puts back only the leaders' copies.
`felix-broker restore-point` cuts each copy back to the point and gives the data directory a new storage id.
Then `felixctl raft reform plan --restore-point` and `apply` start each shard's group again from its cut copy, in a new group epoch.
The new epoch starts at an offset far above anything the lost cluster can have given out.
You lose everything acknowledged after the point, but its offsets are never given to another record.

## How it works

### What replication does not cover

Raft copies a mistaken delete to every copy of a shard as faithfully as a good write, so replication alone can't save you from one.
What it does cover is a lost broker, a lost disk, or a minority of a group lost together.
It covers these because each shard is a Raft group and every acknowledged write is on a majority of its copies.
If a group lost its majority but kept at least one disk, [Re-forming a group](../part5/re-forming-a-group.md) covers it.

That leaves three things that only a backup covers.

- Operator error, whether a mistaken delete or a bad batch of writes.
- A lost majority with no surviving disk, because a re-form needs a copy to start from.
- A lost region. If every broker sat in one place, nothing of the cluster is left.

While some copies of a shard are still healthy, don't reach for a backup.
To rebuild one broker's copy, you wipe its whole data directory and let each copy rejoin as a learner, as [Recovery](../part3/recovery.md) describes.

### Why a volume snapshot is not a backup

A tar of a running broker's volume looks like a backup, and is not one.
Each broker's volume is taken at a different moment, and a leader may hold entries no majority has acknowledged.
And nothing ties the copies to the control plane's metadata, which says which streams exist and where their shards live.

The backup point is that tie, and because the restore cuts every copy back to it, you can take the copies while the brokers keep writing.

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

A point is only safe if it can't leave out a record that was already acknowledged when you asked for it, and the order of the steps is what guarantees that.
`felixctl` notes the barrier instant first and reads every offset after it, so a record acknowledged before the barrier is below the offset read for its shard.

Each broker answers `GET /backup/offsets` on its metrics listener, port 8080 unless `--metrics-port` says otherwise.
`felixctl` asks every broker because a Raft shard's leader is whichever member won its election, not the broker placement names.
Each broker lists every Raft member it has open, with the member's term and the voters of its newest membership.
A member that leads the term it serves also gives its offset: one past the furthest entry it acknowledged.
That can be past its commit index for a moment, and the point keeps such a record, because leaving it out would lose an acknowledged write.

The danger in asking is a deposed leader that hasn't heard yet and still answers as leader.
So `felixctl` takes a shard's offset from the leader at the highest term any member reported, and only when a majority of each of the shard's voter sets has answered in the same round.
The old leader cannot then pass for the current one, because one of the brokers that answered has seen the newer term.

A point missing a shard would restore that shard to nothing, so there is no partial point.
`felixctl` asks again about a shard with no good answer, in up to five rounds, with a pause of 200 ms after the first that doubles each time.
After that the command fails and names the shard.

Per shard, the manifest holds the shard's name and kind (`stream` or `cache`), the leader's node id, the incarnation, `end_term`, and the offset under `logs.records`.
For a Raft shard that offset is an entry index.
One offset per shard is enough for consumer groups and counters too, because consumer-group state lives in its stream shard's log and counters in their cache shard's log.
The manifest also records `taken_at_millis`, the barrier, and `metadata_version`, the control plane's assignment sequence the point was read against.

Don't expect the point to be one instant across shards.
`felixctl` reads offsets one leader at a time without pausing writes, so a record written during the collection can be in the point on one shard and not on another.
That breaks no guarantee, since Felix orders nothing across shards.

### Copying the rest

<div class="in-production">

**In production:** right after you take the point, copy each shard's directory from the broker the manifest names as its `leader`, small files first, then `.log` segments oldest first, then `.index` files. Store the manifest with the copies, and snapshot the control plane's volumes at or after the point. See [Taking a backup](https://docs.getfelix.dev/deployment/backup-and-restore/#taking-a-backup).

**Why:** that order keeps every file from claiming more than the segments copied after it hold. A copy without its manifest cannot be cut back to a committed point.

</div>

You can copy from a running broker because records are never rewritten in place: the bytes below the point are final once written, and the restore cuts whatever lands after them.
If the copy ends in a torn record, opening it repairs that, as [Recovery](../part3/recovery.md) describes.

A stream shard's directory is `<root>/<shard dir>` under `FELIX_DURABLE_STORAGE_DIR`, and a cache shard's is under `<root>/caches/`.

### Restoring a cluster

You can't restore a Raft shard by copying the backup into a running leader, because there is none.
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
If one of those copies is missing from the directory and its point is past zero, that is an error, because starting the shard empty would drop records the point says were committed.

A copy put back from a backup must not keep its id, because its copy ids have already voted and could vote again in a term they voted in, as [Storage and copy identity](../part5/storage-and-copy-identity.md) explained.
So the command's first act, before any cut, is to give the data directory a new storage id.
If you have a standalone broker or a rebuilt copy, `felix-broker rotate-storage-id` does only that step.
When the broker next opens a shard, its copy comes back as a new member with no vote.
The cut log is kept beside it as evidence, marked as rotated by a restore, and the re-form plan reads it there.

Then it cuts each Raft copy back to the point.
It sets the copy's saved commit to the entry below the point, raising or lowering it, because the operator chose this state.
The cut is refused, with nothing written, when the copy holds state past the point that no cut can take back:

- a snapshot or a purge at or past the point, since the entries it covers may be gone;
- a retention floor past the point;
- a re-form that started at or past the point, or one that did not finish;
- an entry below the point of another term than `end_term`. The leader lost that write, and a newer leader wrote over it before the copy was taken.

Whichever it is, you take a new point and copy again.

### The re-form and the offset gap

When you start the brokers, their Raft shards stay "not ready", because every copy has a new copy id and no vote and so no group can elect a leader.
To get them out of that state, a restore uses the plan and apply of [Re-forming a group](../part5/re-forming-a-group.md).

`felixctl raft reform plan --restore-point FILE` sends the control plane each shard's offset and incarnation from the point.
A shard is `blocked` if the point does not name it, names another incarnation of it, or no restored copy ends at the point.
The cut copy is the only voter.
The plan is marked `MAY LOSE ACKNOWLEDGED RECORDS`, because the wiped copies' votes are unknown, so `apply` needs `--accept-loss` for each shard.
What you are accepting is the loss of whatever was acknowledged after the point.

The hard part is the new epoch's first offset.
The restored files cannot say what the lost cluster acknowledged after the copy was taken, or what an earlier restore of the same backup handed out.

So it comes from the clock instead.
The new epoch starts at or above a **time line**: 2^14 offsets for every millisecond of the control plane's clock when the plan was made, plus an offset gap of 2^40 by default.
Felix assumes a shard gives out at most 2^13 offsets per millisecond, half the line's slope.
That means the line rises faster than any epoch can use offsets, and every restored epoch starts past every offset given out before it.
The point's own `taken_at_millis` is shown in the plan, and never used for the first offset.

You can choose another gap with `--offset-gap N`, never above 2^40, and below 2^32 only with `--accept-short-gap`.
If a plan's line is not far enough above the shard's floor or an earlier epoch's first offset, the plan is blocked until the clock moves on.
With the default gap that is about 4.4 minutes after the last restore's plan, and longer with a smaller gap.
Safety also needs the control plane's clocks to agree within about four minutes.

The offsets between the point and the first index are a [gap](../part3/segments-and-the-byte-format.md#the-segment-header), written as a header in the next segment, not as disk space.

### What a client sees

A subscriber reading a stream from the start gets every record below the point and then sees a jump.
The jump is there because the first record published after the restore arrives at an offset at least the point plus the gap.
If your reader kept an offset past the point, it can tell from that offset that its record is gone, and no new record will ever take it.
A consumer group's state is in the same log, so it goes back to the point too, which means an acknowledgement written after the point is gone and its record can be delivered again.

Until the wiped copies catch up as learners and become voters, each shard serves and takes writes on its one cut copy, and shows as under-replicated.

## The code

### Rotating before cutting

This is the start of `restore`, in `services/felix-broker-service/src/restore.rs`:

<!-- expect-end: let id = crate::node::storage::rotate_storage_id(root)?; -->
<!-- expect: // Before the first cut: a restore that fails or crashes part way must not -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/restore.rs:85:88}}
```

Listing: The data directory gets a new storage id before any log is cut.

If the command cut first, a crash after one cut and before the rotation would leave older data under an id the other brokers know.
The command rotates first, so a crash part way leaves a rotated directory with some copies cut, and you finish the job by running the command again, since the cut is a no-op once done.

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

If you restore every broker's volume as it was, you get copies taken at different moments.
You also get leader tails that may hold entries that never committed, and copy ids that could vote again in a term they already voted in.

Starting the new epoch at the point plus a gap seems enough until you restore a backup, run for a day, and restore the same backup again.
Both epochs start at the same offset, so the second hands out offsets the first already acknowledged, and a consumer that stored one of them would read a different record under it.

Re-forming without the point fails in a similar way.
A plain re-form sets the first offset from the files and the control plane's floor, and both come from the backup, so neither knows what was acknowledged after it.
Only the time line stands above those offsets.

And don't leave the copying until long after the point.
A copy that has since stored a snapshot past the point no longer holds the log as it stood at the point, so the restore refuses it and your backup is useless.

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

**Why:** those reads show whether the restore did its job. A stream should return the records the point held, and the first record published after the restore should arrive at an offset at least the point plus the gap.

</div>

## Further reading

- [Backup and restore](https://docs.getfelix.dev/deployment/backup-and-restore/): what a point guarantees, the copy order, and the restore step by step. Parts of this page are out of date at this release.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "A restore from a backup point is a re-form": the time line argument, with clock skew worked through.
- [Metadata Raft](https://docs.getfelix.dev/architecture/metadata-raft/): how the control plane's store is kept, and restored.

## What comes next

A backup costs you one copy of every leader's shards, and a restore costs one full copy per learner.
[Sizing and capacity](sizing.md) covers how big a cluster must be for its shards, with room for copies like these.
