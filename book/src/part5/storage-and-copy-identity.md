# Storage and copy identity

> Why does a copy that may have lost data come back as a new member?

*Terms used here:* [Raft group](../appendices/glossary.md#raft-group), [member](../appendices/glossary.md#member), [copy id](../appendices/glossary.md#copy-id), [storage identity](../appendices/glossary.md#storage-identity), [relaxed broker](../appendices/glossary.md#relaxed-broker), [poisoned log](../appendices/glossary.md#poisoned-log), [learner](../appendices/glossary.md#learner), [membership change](../appendices/glossary.md#membership-change), [term](../appendices/glossary.md#term).

## The short answer

Raft is safe only if a member never forgets what it has said: a vote it gave, or an entry it reported as written.
A disk can make a member forget.
A power cut takes what was not fsynced, a restored backup puts back an older log, and a failed fsync leaves the log in doubt.

Felix does not try to repair such a copy under its old name.
It gives the copy a new **copy id**, which makes it a member the group has never heard from, with an empty log and no vote.
The old member id is never used again, so the forgotten promises can never be contradicted.
The old directory is moved aside, untouched.

Three checks decide when this happens, and all of them run before a copy's member opens.
One at the start of the broker judges the last run.
One in front of Raft judges the whole data directory.
One per shard judges that shard's directory.

## How it works

### What Raft assumes

[The kind of system Felix is](../part1/distributed-systems-primer.md#raft-agreeing-on-the-order) showed why a committed entry survives an election.
Two majorities share a member, and that member votes only for a log as complete as its own.
The argument rests on the shared member still holding what it held when it was counted.

[Making it durable](../part2/making-it-durable.md#what-raft-counts) showed where Felix strains that.
A relaxed broker reports an entry as soon as it is written, before the fsync.
Three steps then lose an acknowledged record:

1. Leader A and follower B write record R. Two of three hold it, so R is committed and acknowledged. Neither has fsynced it.
2. B's machine loses power. B restarts with a log that ends before R.
3. A becomes unreachable. B and C hold an election. Neither has R, and one of them wins.

Nothing in step 3 breaks a rule of Raft.
B votes for a log as complete as its own.
The fault is that B's log is no longer the one A counted.

There are two ways out.
One is to make every member fsync before it reports, which is what `on_commit` does, at the cost of a flush on every commit.
The other is to make sure B cannot vote in step 3.
Felix does the second for relaxed brokers: the B that restarts is not the member that was counted.

### Three identities

A broker carries three names, and each answers a different question.

| Identity | Where it is kept | What it names | When it changes |
| --- | --- | --- | --- |
| **Node id** | `FELIX_NODE_ID`, in the broker's configuration | The broker, to the control plane and to its peers | Never, for the life of the broker |
| **Storage id** | `storage-id`, in the root of the data directory | This data directory, as one unbroken history | When the directory may hold less than the broker once reported |
| **Copy id** | `raft-copy`, in each shard's directory | One copy of one shard | When that copy may hold less than it reported |

A Raft **member id** is the pair of the node id and the copy id.
The node id says where to send a message.
The copy id says which history the member speaks for.

The storage id is 16 random bytes, written the first time a broker opens the directory.
A copy id is minted when a member is first created in a shard's directory.
The `raft-copy` file holds it together with the storage id the root had at that moment, and both are written by one rename.

Every Raft message names the member id it is for.
A copy refuses a message that names any other id, an older copy id of its own broker included.
The refusal says which copy id the broker does hold for the group, and nothing else: no vote, and no log position.
So a vote request sent to a member that no longer exists is never answered by its replacement, from an empty log.

### The run record: what happened last time

A broker cannot see its own power cut.
What it can do is leave a note while it runs, and read the note at the next start.

That note is the **run record**, the file `run-state` in the data directory's root.
While a broker runs, the record says "running".
It also says whether the run is **relaxed**, and which boot of the machine it began in.
A clean shutdown rewrites it as "stopped", after everything acknowledged is synced.
So a record that still says "running" at a start means the last run crashed.

A run is relaxed when the broker's fsync mode is `periodic` or `none`.
It is also relaxed once any copy in the directory has reported an entry before its fsync.
Before a copy does that for the first time, it syncs a marker, `vouched-unsynced`, in the root, and the marker is never removed.

The **boot id** tells a process crash from a machine crash.
The kernel gives each boot of the machine a random id, and a different one after any restart.
A process that dies leaves the kernel running, and the kernel's page cache still holds every write the process made.
A machine that goes down takes the page cache with it.

```mermaid
flowchart TD
    S["broker starts"] --> O{"directory older than the node's<br/>last registration?"}
    O -->|"yes"| R["new storage id"]
    O -->|"no"| L{"what does the run record say?"}
    L -->|"stopped"| K["keep the storage id"]
    L -->|"running, not relaxed"| K
    L -->|"running, relaxed"| B{"same boot as now,<br/>and the filesystem<br/>synced without error?"}
    B -->|"yes"| K
    B -->|"no, or a boot is unknown"| R
```

<p class="figure-caption">What a start decides from the run record. Any reason to rotate wins.</p>

Each branch that keeps the id is a case where nothing reported can be missing:

- **A clean stop.** Everything acknowledged was synced before the record was rewritten.
- **A crash that was not relaxed.** Every entry the copies reported had been fsynced first. A power cut takes only entries nobody was told about.
- **A relaxed crash in the boot still running.** The kernel still holds the crashed run's writes. The start syncs the directory's filesystems before it trusts that, and a sync that fails rotates the id.

A relaxed crash with a different boot, or with no boot id on either side, rotates the storage id.
So does a record that does not decode: it is read as a relaxed crash in an unknown boot.
Felix can read a boot id on Linux and macOS, but it can sync the filesystems after a crash only on Linux.
Everywhere else a killed relaxed broker rotates too.

[When a flush fails](../part3/when-a-flush-fails.md#a-raft-copy-is-replaced-not-repaired) showed one more input.
The first poisoned log in a process rewrites the run record without its boot id.
A restart then reads a relaxed crash in an unknown boot, and rotates.

### Rotating is lazy

Rotating the storage id is one synced write at the root.
No pass visits every shard directory, so there is nothing a crash could leave half done.

Each shard directory is judged later, when its member opens.
Its `raft-copy` file names the storage id its copy id was minted under.
If that is not the root's current id, the copy rotates.
A broker with ten thousand shards pays for the rotation one open at a time.

### The copy root

Nothing opens a Raft copy's directory directly.
Every member opens through the **copy root**, the code in `felix-storage`'s `raft_copy` module that owns the data directory's Raft state.
It judges a directory and either keeps its copy id or rotates it.

The copy root also keeps **marks**.
For each shard, in one file at the root, `raft-marks`, it records the copy id the marks belong to, the highest vote that copy saved, and a recent last log position.
The marks are a second record of what a directory should hold, kept outside the directory.
A vote's mark is synced before the vote is answered.
Log positions are marked in batches, once a second for the whole root, and only positions a flush has covered.

```mermaid
flowchart TD
    D["a member opens its shard directory"] --> E{"empty, or no copy file?"}
    E -->|"yes"| ROT["rotate"]
    E -->|"no"| S{"minted under the root's<br/>current storage id?"}
    S -->|"no"| ROT
    S -->|"yes"| M{"do the root's marks<br/>name this copy id?"}
    M -->|"no"| ROT
    M -->|"yes"| P{"poisoned marker?"}
    P -->|"yes"| ROT
    P -->|"no"| V{"vote or log<br/>below its mark?"}
    V -->|"yes"| ROT
    V -->|"no"| KEEP["keep the copy id,<br/>open the log"]
    ROT --> N["old directory moved into .kept/<br/>new copy id, empty log, no vote"]
```

<p class="figure-caption">How the copy root judges one shard directory. Every check but the last runs before the log is opened.</p>

Each check catches a different way a directory can go back in time:

- **Empty, or no copy file.** The directory was wiped, or is new.
- **Another storage id.** The whole data directory was judged to have lost something, as above.
- **Marks that name another copy.** The directory was wiped, a new copy was minted, and the old directory was put back later.
- **A poisoned marker.** A flush failed in the last run. The check comes before any open of the log, which would otherwise cut it back.
- **A vote or a log below its mark.** That one directory was restored or copied back from an older state.

A rotation moves the old directory into `.kept/` beside it, named with the copy id it held.
Nothing in it is changed.
A directory that held only a copy file has no records, so it is reused.
The new directory gets a new copy id, and fresh marks are synced before the open returns.
Each step is synced before the next, and a crash part way leaves a directory that rotates again.

The kept directory is still useful.
Its records are still the best evidence of what that copy held, and [Re-forming a group](re-forming-a-group.md) reads them.

### The gate: a directory that went back whole

The per-directory checks compare a directory with the root's marks.
They cannot catch a restore of the whole data directory, because the marks go back with everything else.
A disk snapshot rolled back, or a copy of the directory put on another machine, holds a matching set of older files.
Its copies would vote again in a term they already voted in.

So one more check runs once per start, in front of Raft: the **gate**.
It needs something outside the directory to compare against, and it has three things.

**The registration.**
The control plane counts a node's registrations, and the directory records the last count it saw.
A directory that recorded less than the control plane holds is from before the node's last start.

**The root sequence.**
A registration changes once per start, so it cannot show a copy taken and put back during one run.
The mark log therefore keeps a **root sequence**, a number that rises with every synced write of a mark.
Two places outside the directory hold a copy of it.
The **run witness** is a small file in memory, `/dev/shm` on Linux, written after each mark is synced and before the vote is answered.
It lasts as long as the machine stays up.
The control plane holds the other copy: each heartbeat carries the root's storage id and its last synced sequence, and the control plane keeps the highest it has seen.
That copy survives a reboot and a replaced machine.

The gate has three outcomes:

| Outcome | When | What happens |
| --- | --- | --- |
| **Passed** | The root is at or ahead of every copy of its sequence, or it has no marks yet | Members open |
| **Behind** | The root is below a copy of its sequence, or older than the node's registration | The root gets a new storage id, the broker stops, and its restart registers under the new id |
| **Unchecked** | The root holds marks, and nothing outside it has a copy to compare with | No member opens until a copy arrives |

A root that is ahead of a copy crashed between its own write and the copy's, so it passes.
An unchecked root waits.
The rule is that a hold ends on evidence, never on silence.
A broker whose root is held answers "not ready" for its Raft shards, sets `felix_broker_raft_root_held` to 1, and logs why once.

The gate has a limit, and Felix states it.
A root put back to a state from the last mark interval, with no vote saved since, passes.
That is about one second, and at most about six while the mark writer is backed up.
A restore of a live snapshot is supported only after the operator's command below, which rotates the id without asking any check.

### What the group does with a new copy

A rotated copy opens with a new member id, so its group does not know it.
The broker reports the new copy id to the control plane, with `POST /v1/nodes/{node_id}/raft-copy-id`.
The control plane names it in the shard's member set in place of the old one.
The group's leader then adds the new member as a learner, lets it catch up, and makes it a voter, as [Leadership, membership and moves](leadership-membership-and-moves.md) covers.

The old member is still a voter until that change commits.
It never answers, because no directory holds its copy id any more.
So the group runs one voter short in the meantime, and a group of three still has its majority.

Apply this to the three steps at the start.
B restarts after its power cut as a new member, which is not a voter.
In step 3, C needs two votes of three and can get only its own.
No leader is elected until A returns, and A holds R.
The shard is unavailable for a while, and no acknowledged record is lost.

A group whose every copy rotated at once has no member left that can vote, and no leader to seat the new ones.
[Re-forming a group](re-forming-a-group.md) covers how such a group is started again from the kept directories.

## Try it

Start a three-broker cluster with three copies of `orders`, and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows, but run `export FELIX_DURABLE_FSYNC_MODE=periodic` first and start it with `felix-cluster up --nodes 3 --replication-factor 3`.
You will stop one broker and read its data directory, so the steps below need `jq`, `lsof` and `xxd`.

Read each broker's storage id from the `storage-id` file in its data directory, and its copy id of the shard from the group's member set:

```sh
{{#include ../../labs/5.7-a-copy-that-comes-back-new/steps.sh:before}}
```

You should see something like:

```text
{{#include ../../labs/5.7-a-copy-that-comes-back-new/sample/before.txt}}
```

Every broker has its own storage id, shown here by its first eight hex digits, and each copy of `orders` has its own copy id.
The group names its members by node and copy id, as the chapter's table of identities says.
Publish three records, so that every copy has something in its log:

```sh
{{#include ../../labs/5.7-a-copy-that-comes-back-new/steps.sh:publish}}
```

You should see something like:

```text
{{#include ../../labs/5.7-a-copy-that-comes-back-new/sample/publish.txt}}
```

Now stop one of the two followers the way a crash stops it.
The step records the broker's settings, so that you can start it again, and sends `SIGKILL`:

```sh
{{#include ../../labs/5.7-a-copy-that-comes-back-new/steps.sh:crash}}
```

You should see something like:

```text
{{#include ../../labs/5.7-a-copy-that-comes-back-new/sample/crash.txt}}
```

The run record in its data directory still says "running", and the brokers run on `periodic`, so it also says "relaxed".
This is the record a crash leaves.
A killed process keeps its page cache, so on Linux a restart in the same boot would keep the storage id.
The broker you built cannot fake a reboot, so ask for the verdict a machine crash would reach, with the operator's command from the chapter's production note:

```sh
{{#include ../../labs/5.7-a-copy-that-comes-back-new/steps.sh:rotate}}
```

You should see something like:

```text
{{#include ../../labs/5.7-a-copy-that-comes-back-new/sample/rotate.txt}}
```

The command prints the old storage id and the new one.
Start the broker again with the settings you saved, and wait until it takes a publish:

```sh
{{#include ../../labs/5.7-a-copy-that-comes-back-new/steps.sh:restart}}
```

You should see something like:

```text
{{#include ../../labs/5.7-a-copy-that-comes-back-new/sample/restart.txt}}
```

Read the identities again:

```sh
{{#include ../../labs/5.7-a-copy-that-comes-back-new/steps.sh:after}}
```

You should see something like:

```text
{{#include ../../labs/5.7-a-copy-that-comes-back-new/sample/after.txt}}
```

Only the broker you killed changed, and it changed both ways: a new storage id, and a new copy id in the group's member set.
The other two brokers kept theirs.
The command waits for the member set to name the new copy, which is the control plane seating it, as the chapter's last section describes.
Now read the broker's own account:

```sh
{{#include ../../labs/5.7-a-copy-that-comes-back-new/steps.sh:log}}
```

You should see something like:

```text
{{#include ../../labs/5.7-a-copy-that-comes-back-new/sample/log.txt}}
```

The first line is the shard's copy id from the first start, minted for an empty directory.
The warning is the start judging the last run.
It found a relaxed crash with no boot to vouch for it, so it gave the directory a new storage id, and the warning is the one the chapter's "Try breaking it" says would go missing.
The last line is the lazy rotation: the shard's copy was minted under the old storage id, so it rotated when it opened.
The log prints copy ids in hex and `felixctl` in decimal.
Stop the broker you started:

```sh
{{#include ../../labs/5.7-a-copy-that-comes-back-new/steps.sh:stop}}
```

Then stop the cluster with Ctrl-C, as usual.

This is the chapter's chain.
One write at the root changed the storage id, and each shard directory judged itself against it when it opened.
The copy came back as a member the group had never heard from, and the control plane seated it in place of the old one.
The other two copies kept the group's majority while it did.

## The code

### Judging the last run

This is where a start decides whether the last run's crash costs the directory its id.
It is in `begin_with`, in `crates/server/felix-storage/src/run_state.rs`:

<!-- expect-end: }; -->
<!-- expect: let crashed = origin == Origin::Loaded -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/run_state.rs:312:321}}
```

Listing: A relaxed crash keeps the storage id only in the boot it happened in.

What to notice:

- `Clean` and a crash that was not relaxed are `false` together. Neither can have lost something a peer counted.
- For a relaxed crash, `crashed_in` is the boot the run recorded and `boot` is the boot now. Either one being unknown rotates: `None` never vouches for anything.
- `synced_after_crash` runs last, and only when nothing else would rotate. It flushes the crashed run's dirty pages before the id is announced again.
- `Unrecorded` is a directory from before run records existed. Only a repair waiting at startup, such as a torn tail, counts as a sign of a crash there.

### The gate's three outcomes

This is the end of `check`, in `crates/server/felix-storage/src/raft_copy/gate.rs`.
By this point it has read the root's sequence, and the two copies of it that were made under the root's current storage id:

<!-- expect-end: }) -->
<!-- expect: let behind = evidence.restored -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/raft_copy/gate.rs:160:177}}
```

Listing: A root is behind, unchecked or passed.

What to notice:

- `behind` is true if any one piece of evidence says so. The comparison is `<`, so a root ahead of a copy passes.
- A missing copy is `None`, never zero. `is_some_and` means a copy that is not there cannot fail the root, and the `else if` means it cannot pass a root with marks either.
- `sequence > 0` lets a root with no marks through. It has given no vote that a restore could take back.
- `GatePassed` is the only value a copy root can be opened from, and only this function and a rotation make one. A root nobody judged has no way to open a member.

### Why a directory rotates

The copy root records the reason for each rotation.
This is the whole list, from `crates/server/felix-storage/src/raft_copy/judge.rs`:

<!-- expect-end: } -->
<!-- expect: /// Why a directory could not keep its copy id. -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/raft_copy/judge.rs:57:81}}
```

Listing: Every reason a shard directory cannot keep its copy id.

What to notice:

- The first eight are the checks in the second diagram. `NoMarks` and `OtherCopy` are its one question about the marks, split in two. The last, `Stopped`, belongs to a re-form.
- `StorageId` is how one write at the root reaches every shard. No shard is touched until it opens.
- `VoteBelowMark` and `LogBelowMark` are the two reasons that need the log open. Every other reason is found from the copy file and the marks alone.
- What the reason means is stored with the kept directory, in a file named `rotated-by`: `power-cut` when the copy can have lost only an unsynced tail, as with `LogBelowMark`, and `restore` otherwise. A re-form reads it to decide how far to trust what the directory holds.

## What goes wrong if you get this wrong

**Keeping the member id after a relaxed crash.**
This is the three steps at the start of the chapter.
B comes back under its old id with a shorter log, votes, and an acknowledged record is gone.
No machine but B's lost power, and nothing reported an error.

**Cutting the log back and carrying on.**
Repairing a torn tail is right for a log whose every acknowledgement waited for its fsync, as [Recovery](../part3/recovery.md) showed.
For a copy that reported entries before the fsync, the tail that recovery cuts may hold entries its leader counted.
The repair is correct for the file and wrong for the group.

**One identity for the whole broker.**
With only a storage id, a broker that lost one shard's directory would look the same as one that lost nothing.
Either that copy would keep voting with an empty log, or every copy on the broker would have to start over for one lost directory.
The copy id is per shard so that the loss costs one copy.

**Answering for the member you replaced.**
If a new copy answered a vote request addressed to the old member id, it would vote from an empty log under a name that had already promised more.
That is why a request names the member it is for, and why the refusal carries no vote.

**Trusting silence.**
A root with marks and nothing to compare them with might be intact, or might be a restored backup.
Opening it would be right most of the time.
The other times, its copies vote twice in one term.

## Proving it

The run record's rules are unit tests in `crates/server/felix-storage/src/run_state/tests.rs`, and need no Raft code:

```sh
cargo test -p felix-storage --lib run_state::
```

`a_crash_in_another_boot_rotates_the_id` begins a `periodic` run in one boot and the next run in another, with no clean stop between.
It checks that the directory has a new storage id, and that the new id is on disk.
`a_crash_in_the_same_boot_keeps_the_id` is its twin for a process crash.
`a_crash_under_on_commit_keeps_the_id` and `a_clean_stop_keeps_the_id_under_every_fsync_mode` cover the branches that never rotate.

The copy root and the gate are tested in `crates/server/felix-storage/src/raft_copy/tests/`:

```sh
cargo test -p felix-storage --features raft --lib raft_copy::tests::judge::
cargo test -p felix-storage --features raft --lib raft_copy::tests::gate::
```

`a_directory_put_back_after_a_wipe_rotates` and `a_directory_restored_to_an_older_vote_rotates` each put an older directory back and check that it loses its copy id.
`a_rotation_stopped_at_any_step_rotates_again` crashes a rotation at every step.
`a_rebooted_root_with_marks_and_no_copy_of_its_sequence_is_unchecked` checks that silence opens nothing.

With whole groups, `a_wiped_voter_never_votes_under_its_old_id_and_its_record_survives`, in `crates/server/felix-replication/src/raft/tests/identity.rs`, wipes a voter and checks that the record it had acknowledged outlives the election that follows.

The rules also have a TLA+ model, `docs/formal/FelixRaftIdentity.tla`.
It runs three brokers through a write, a membership change and one fault, and checks that an acknowledged write survives and that each term has one leader.
The same directory holds twins that drop one rule each, such as `FelixRaftIdentityNoStorageIdCheck.cfg`, and the model checker finds the lost write in each.
[TLA+ models](../part9/tla-models.md), in Part 9, explains how such models are used.

**Try breaking it.**
In `begin_with`, in `run_state.rs`, stop comparing boots, so that a relaxed crash keeps the storage id whenever the crashed run recorded a boot at all:

```rust,broken
} => crashed_in.is_none() || !synced_after_crash(root),
```

Before you run it, predict what a broker on `periodic` does after its machine loses power.

Run the run record's tests again.
Fifteen fail, `a_crash_in_another_boot_rotates_the_id` among them:

```text
assertion failed: second.rotated
```

The second run began in another boot, with the first run's record still saying "running, relaxed".
It kept the storage id.
Every copy in that directory would open under its old copy id and vote, with whatever the power cut left of its log.
That is step 2 of the example, with nothing to stop step 3.
Revert the change when you are done.

**What an operator would see.** Nothing. The broker would start without the `gave it a new storage id` warning it should have logged, and its copies would rejoin their groups as if they had lost nothing. The damage would show only later, as a record a publisher was told is stored and no reader can find.

## Operating notes

### Putting a data directory back

<div class="in-production">

**In production:** to rebuild a broker's storage, stop the broker and replace its whole data directory, with an empty one or with a copy. If you put a copy back, run `felix-broker rotate-storage-id --dir <data directory>` before you start the broker. See [Rebuilding one broker's copy](https://docs.getfelix.dev/deployment/backup-and-restore/#rebuilding-one-brokers-copy).

**Why:** A copy of a data directory carries copy ids that have already voted. The command gives the directory a new storage id, so each shard's copy comes back as a new member that has never voted, joins its group as a learner and catches up from the leader. Felix's own checks catch most restores, but not one taken within the last few seconds of a run.

</div>

## Further reading

- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Group and member identity": every rotation rule, the gate, the root sequence, and what the gate cannot see.
- [Durable storage](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/durable-storage.md), "Storage identity" and "The run witness": the files at the data directory's root.
- [Backup, restore and disaster recovery](https://docs.getfelix.dev/deployment/backup-and-restore/): what is supported when a data directory is replaced.
- [Formal models](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/formal/README.md): the identity model and its twins.

## What comes next

A rotated copy rejoins a group that still has a leader.
[Re-forming a group](re-forming-a-group.md) covers the harder case: a group that has lost its majority, and has to be started again from what its copies still hold.
