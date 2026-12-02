# Re-forming a group

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 1 lines here rest on the mechanism it replaces. Both are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> What can be done for a shard whose Raft group has lost its majority for good?

*Terms used here:* [re-form](../appendices/glossary.md#re-form), [Raft group](../appendices/glossary.md#raft-group), [member](../appendices/glossary.md#member), [copy id](../appendices/glossary.md#copy-id), [storage identity](../appendices/glossary.md#storage-identity), [learner](../appendices/glossary.md#learner), [term](../appendices/glossary.md#term), [committed](../appendices/glossary.md#committed), [relaxed broker](../appendices/glossary.md#relaxed-broker), [fleet feature](../appendices/glossary.md#fleet-feature).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

Raft cannot help such a group, because every decision in Raft needs a majority of the voters.
Felix starts the group again instead, as a new **group epoch**.
The new epoch takes the log of one surviving copy as its **base**, names new voters, and begins at an offset above every offset the old epoch could have given out.

A re-form is an operator's command, in two steps.
`felixctl raft reform plan` reads every copy and prints what would happen, and changes nothing.
`felixctl raft reform apply` stops the copies, reads them again, and starts the new epoch only where the second reading matches the plan the operator saw.
A plan that could drop acknowledged records says so, and is applied only when the operator names the shard.

## How it works

### Why Raft cannot fix this

[Storage and copy identity](storage-and-copy-identity.md) showed that a copy which may have lost entries comes back under a new copy id.
The new copy has an empty log and has never voted.
The voter it replaced is gone, and its seat stays empty until the leader adds the new copy.

One such loss is routine: the other voters still elect a leader, and the leader brings the new copy in.
Several at once are not.
Lose the disks of two brokers of three, or cut the power to two relaxed brokers together, and the group has one voter left of three.
A shard with one copy is in that position after any rotation.

Raft has no move from there.
An election needs votes from a majority of the voters, and a membership change is an entry that must commit, which needs the same majority.
The group answers "not ready", and it stays that way until something outside Raft decides how it starts again.

### Why "take the longest copy" is not enough

The obvious repair is to pick the surviving copy with the longest log and make it the leader.
Three things are wrong with it.

**The longest log can hold entries that never committed.**
A leader that was cut off appends entries nobody else receives.
Its log is long, and its tail was never acknowledged to anyone.

**The survivors can all be short of what was acknowledged.**
On relaxed brokers, a `Quorum` publish is acknowledged once a majority has written it, before any of them has synced it.
If the brokers that wrote it lose power, the record is gone from every disk that is left.
Nothing can bring the record back.
What must not happen next is worse than the loss: the new leader giving that record's offset to a different record.
A reader that saved the offset would then find another record under it.

**A copy nobody asked may hold more.**
A broker that was removed from the group, or was the target of a move in progress, can have the newest entries on its disk.

A re-form deals with each of these.
It keeps from each copy only what that copy can prove was committed.
It starts the new epoch above every offset that could have been given out.
And it asks every broker that was ever placed for the group in the epoch, not only the current voters.

### The group epoch

A group's epoch starts at 0 and rises by one at each re-form.
It is recorded in three places.

- **The control plane's shard record** holds the current epoch, the base each earlier epoch ended on, the voters the epoch started with, and every broker placed for the group since the epoch began.
- **Each copy** keeps a `raft-epoch` file in its directory, saying which epoch it belongs to and where each epoch of its log began. A rotation carries the file into the new copy.
- **Every Raft message** between members carries the sending copy's epoch.

The third is what keeps two epochs apart.
A copy the re-form left out still holds its old membership, in which the other brokers vote.
If its vote request or its append were taken, it could lead beside the new group, or cut the new group's log.
So a member answers only messages from its own epoch, and refuses every other one before Raft sees it.
A broker that learns from the control plane that its copy's epoch has been left behind closes that member.

### The plan

<div class="in-production">

**In production:** before you declare a broker dead, make sure its process is stopped or its host fenced, and that its disk is gone. See [`felixctl node declare-dead`](https://docs.getfelix.dev/reference/felixctl/#felixctl-node-declare-dead).

**Why:** A plan waits for every broker placed for the group, and plans without a broker only once it is declared dead. The control plane cannot tell that a broker has stopped. Two brokers wrongly declared dead can still be a majority of the old epoch, and what they acknowledge before they hear of the new one is lost. Declaring a broker dead cannot be undone.

</div>

`felixctl raft reform plan` covers every Raft shard in the cluster, or the shards placed on one broker.
Two lost brokers leave thousands of groups without a majority, so the command is never per group.
It covers cache shards as well as stream shards.

The control plane never calls a broker, as [The control plane](the-control-plane.md) explained, and a re-form keeps to that.
The plan is a **survey**.
Each broker polls the control plane every two seconds, picks up the questions for its shards, and posts its answers.

A broker answers from disk, without stopping its member.
For its copy of the shard, and for every older copy a rotation kept beside it, it reports:

- the copy id, and why the copy was rotated, if it was;
- the last entry it holds, as an index, an epoch and a term;
- the commit index it saved;
- its newest vote;
- every set of voters named in its log for this epoch;
- whether its member leads the epoch right now.

A kept copy is evidence, not a vote.
Its records can become the base even though its copy id will never vote again.

```mermaid
flowchart TD
    S["every broker placed in the epoch<br/>has answered, or is declared dead"] --> L{"does any copy<br/>report a leader?"}
    L -->|"yes"| A["left_alone:<br/>the group is working"]
    L -->|"no"| U{"a placed broker neither<br/>answered nor declared dead?"}
    U -->|"yes"| B["blocked, with the reason"]
    U -->|"no"| V["keep from each copy<br/>what it can vouch for"]
    V --> P["reform: the longest kept log is the base,<br/>the copies that hold it are the voters"]
    P --> M{"could a term have been elected<br/>that no vote read knows of?"}
    M -->|"yes"| X["marked: MAY LOSE<br/>ACKNOWLEDGED RECORDS"]
    M -->|"no"| O["unmarked: nothing a reached<br/>disk holds is dropped"]
```

<p class="figure-caption">What a plan decides for one group. Only the two boxes at the bottom lead to a re-form.</p>

Each shard gets one line:

```text
plan 3f2a9c (cluster): done; 1 to re-form, 0 blocked, 2 left alone
SHARD           EPOCH  STATE       SOURCE    VOTERS              NOTE
t1/ns/orders/0  0      reform      broker-1  broker-1, broker-3  keeps every acknowledged record
t1/ns/orders/1  0      left_alone
t1/ns/orders/2  0      left_alone
```

The output above is illustrative, not captured from a run.

### What a copy can vouch for

The plan has to choose a base without trusting any log's tail.
The rule is about what each copy can **vouch for**: the prefix of its log that it can prove was committed.

A copy vouches for its **whole log** when its last entry is in the highest term the plan can find.
One leader wrote that term's entries into one log.
A copy that ends in that term holds the start of the log that term's leader committed in, by the same log matching Raft itself relies on.
This is the common case: a follower that was a little behind when the other disks were lost.

A copy that ends in an older term vouches only up to its **saved commit index**, the point it last heard was committed.
Above that, the plan cannot tell an entry that committed from one that a later leader replaced.

The base is the longest prefix any copy vouches for.
The copies that hold all of it become the voters of the new epoch, and every other copy read becomes a learner.

"The highest term the plan can find" depends on votes.
A term is elected by a majority of some set of voters, and a member syncs its vote to disk before it answers.
So the plan reads each copy's vote.
While the copies whose votes it cannot read are a minority of every voter set of the epoch, some vote it did read is at least as new as every elected term.
When they are a majority of one, a term could have been elected that the plan knows nothing of.
The plan is then **marked**: no copy vouches past its saved commit, and the line says `MAY LOSE ACKNOWLEDGED RECORDS`, with the voters whose votes are unknown.

### Above every offset given out

The base can end below a record that was acknowledged.
The new epoch must still never reuse that record's offset.
So the plan sets the epoch's **first index** above all of these:

- the end of the base;
- the **offset floor**, the highest commit any leader of the shard reported to the control plane;
- every **reservation** a copy holds. Each copy keeps on disk the highest index it may report as written, and raises that file before it reports past it. A reservation survives when the entries under it do not;
- every record any copy read still holds, and the first index of every earlier epoch.

The offsets between the end of the base and the first index are an **epoch gap**.
No record is ever written there.
[Segments and the byte format](../part3/segments-and-the-byte-format.md#the-segment-header) showed how a log holds one: the first segment of the new epoch sets `FOLLOWS_GAP` in its header, and `gap_from` names where the epoch gap began.
A reader steps over the epoch gap as over any offset that holds no record.
A subscriber sees it as a jump in offsets, which is how a lost record already looks.

The floor is the last value the control plane stored.
Records acknowledged after a leader's last report, and then lost with a majority of the disks, are the one case the floor does not cover.
The reservations cover it wherever a copy that reserved survives.

### Applying a plan

`felixctl raft reform apply <plan-id>` names a plan the operator has read.
Each shard the plan marked `reform` goes through four rounds, on the same survey channel.

```mermaid
sequenceDiagram
    participant O as Operator
    participant C as Control plane
    participant B as Brokers of the group
    O->>C: apply plan 3f2a9c
    Note over C: state: stopping
    C-->>B: stop your copy (picked up at the next poll)
    B->>B: member leads? refuse. Otherwise stop it, sync raft-stopped
    B->>C: a fresh reading of the stopped copy
    C->>C: plan again. Same as the plan the operator saw?
    Note over C: state: writing
    C->>C: StartReformedEpoch, one compare-and-swap
    Note over C: state: starting
    C-->>B: the new epoch, in the shard feed
    B->>B: start the copy from the base, open the member
    B->>C: started
    Note over C: state: started
```

<p class="figure-caption">One shard's re-form. Nothing is written until every reachable copy has stopped and been read again.</p>

**Stop.**
Each broker checks again that its member leads no term of the epoch, and refuses the stop if it does.
Otherwise it stops the member and syncs a `raft-stopped` file in the copy's directory.
A stopped copy never votes, acknowledges or appends in that epoch again, even after a restart.
Only then does the broker read the copy and answer.
With a majority gone the old epoch cannot commit anyway, but a slow voter could still be about to answer an old leader.
Stopping every reachable copy first closes that.

**Compare.**
The control plane plans again from the readings taken after the stop.
If the source, the base, the first index, the voters, the learners, the mark or the dropped entries differ from the plan the operator saw, the shard is skipped as `changed`.
Nothing is done that the operator did not see.

**Write.**
The control plane commits one command, `StartReformedEpoch`.
It carries the epoch the plan was made at, the floor the plan read, the base and the voters.
It is a compare-and-swap: it is refused if the group is at another epoch, or if a leader has reported a higher floor since the plan.
In the same write it records the next epoch, appends the base to the record's list of bases, and stores each broker's part of the plan.

**Start.**
Each broker sees the new epoch in its shard feed, with its own part of the plan.
A voter keeps the base's records, cuts anything it holds past the base, and writes its `raft-epoch`.
It stores a snapshot of the group's state as of the base, placed at the end of the epoch gap, so the first leader appends at the first index.
A learner empties its log and catches up from the new leader, as [Snapshots and catching up](snapshots-and-catching-up.md) describes.

A plan lives in the memory of the control plane's leader, so a change of leader drops it.
A plan changes nothing, so planning again is always safe.
Once the epoch is written, nothing needs the plan any more: each broker starts from the record.
A crash between the stop and the write leaves the copies stopped, and a second `apply`, or a new plan, finishes the group.

### Accepting a loss

A marked plan may drop records that were acknowledged and that a reached disk still holds.
`apply` skips such a shard unless the operator names it:

```sh
felixctl raft reform apply 3f2a9c --accept-loss t1/ns/orders/2
```

The acceptance travels with the start.
A voter whose saved commit covers records past the base cuts them only in a re-form that accepted the loss, and refuses to start otherwise.
An unmarked plan never lowers a saved commit, whatever the operator typed.

### Groups that re-form by themselves

Felix decided against re-forming automatically, with one exception.
An automatic re-form would have to prove that no copy it cannot see holds a newer record, and an operator who knows which machines are gone does not need the proof.

The exception is a group of one.
A shard with a replication factor of 1 has one copy, so no other disk can hold a newer record.
When a relaxed broker's machine crash rotates that copy, the broker plans the next epoch from the copy it kept, and asks the control plane to record it.
The control plane writes it only when the group is alone on that broker, with no move in flight, and the epoch is the one the broker planned from.
Here the copy vouches for its whole log: a lone voter committed every entry by itself.
What is lost is the unsynced tail, which a relaxed broker could always lose.
This needs the fleet feature `raft_alone_reform`, which a new cluster starts with.

A standalone broker, with no control plane, does the same for each of its groups, from files in its own data directory.

### Re-forming from a backup point

A whole-cluster restore is a re-form too.
`felixctl raft reform plan --restore-point` re-forms each shard from the copy a backup restored, and starts the new epoch on a line set by the control plane's clock, plus a gap of 2^40 offsets by default, because the files alone cannot say what was acknowledged after the backup was taken.
[Backup, restore and disaster recovery](../part10/backup-and-restore.md), in Part 10, covers the procedure.

### What is lost, and what is not

| The record | What happens to it |
| --- | --- |
| A record on a copy the plan reached, in an unmarked plan | Kept if it committed. An entry that is dropped was never committed. |
| A record only brokers declared dead held | Lost |
| A record in a marked plan, above every saved commit | May be lost, and only with `--accept-loss` |
| An offset that was acknowledged | Never given to another record, wherever a floor or a reservation covering it survives |

After a re-form a group may have a single voter.
The leader promotes each learner once it has caught up, as [Leadership, membership and moves](leadership-membership-and-moves.md) describes.
Until then a `Quorum` acknowledgement rests on as many copies as there are voters.

## The code

### What each copy vouches for

This is the loop in `plan_reform_as`, in `crates/server/felix-storage/src/raft_copy/vouch.rs`, that decides how much of each copy's log the plan keeps:

<!-- expect-end: } -->
<!-- expect: for copy in &copies { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/raft_copy/vouch.rs:454:473}}
```

Listing: Each copy vouches for its whole log, or only up to its saved commit and the floor.

What to notice:

- `safe` starts at the copy's saved commit. It rises to the floor only if the copy holds the floor's own entry, checked by index, epoch and term.
- `whole` needs an unmarked plan and a last entry at `top`, the highest term the plan found. `alone` is the group of one, which always vouches for everything.
- `cap` keeps a copy from an older epoch from vouching past where that epoch ended.
- `cut_by_vote` records the case where a vote or the floor is above every entry read, and that cut a copy below what it holds. Such a plan needs the loss accepted too.

### Only its own epoch

This is the check in `admit_message`, in `crates/server/felix-replication/src/raft/runtime/admission.rs`.
Every Raft message from a peer passes it before the member sees the message:

<!-- expect-end: } -->
<!-- expect: if member.reform_epoch != request.reform_epoch { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/runtime/admission.rs:115:117}}
```

Listing: A member takes a message only from a copy of its own epoch.

The refusal is returned to the sender as an unreachable member, with a reason that names both epochs.
Nothing reaches openraft, so a vote request from the old epoch cannot even raise this member's term.

### The epoch write

This is the start of `ShardAssignment::start_reformed_epoch`, in `services/felix-controlplane-service/src/model/shard/raft_reform.rs`:

<!-- expect-end: } -->
<!-- expect: let current = self.group_epoch(); -->
```rust
{{#include ../../../felix-src/services/felix-controlplane-service/src/model/shard/raft_reform.rs:309:333}}
```

Listing: The epoch write refuses a stale plan and a floor raised since the plan.

What to notice:

- `expected` is the epoch the plan was made at. A second write of the same plan finds the group one epoch on, and writes nothing over it.
- `stored` is the highest floor the record holds now. If it is above `planned_floor`, a leader committed entries after the plan read the copies, and the plan may cut them. The write is refused.
- `base.first_index` must be above the floor. This is the control plane's own check that no acknowledged offset is given out again.

### Accepting a loss, or not

This is `AcceptLoss::of`, in `crates/server/felix-storage/src/raft_copy/start.rs`:

<!-- expect-end: } -->
<!-- expect: pub(crate) fn of<B>(plan: &ReformPlan<B>, accepted: bool) -> Result<Self, LossNotAccepted> { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/raft_copy/start.rs:156:162}}
```

Listing: A start may lower a saved commit only when the plan needs it and the operator accepted it.

An `AcceptLoss` that allows a lower can be built only here, from the plan and the operator's answer together.
The value it returns is `needs`, not `accepted`.
So an operator who names a shard whose plan is unmarked accepts nothing: a start that then finds a commit to lower still fails.

## What goes wrong if you get this wrong

**Forming the group again from empty copies.**
Every rotated copy has a new id, no vote and an empty log, which is what a copy no group has ever reached looks like.
A group formed from them would start at index 0 and give out offsets it had already acknowledged.
So a copy that has a kept copy beside it never says it is blank, and the shard waits for a re-form.

**Trusting the longest log.**
The longest log may end in entries a cut-off leader wrote and nobody committed.
The new epoch would serve them at offsets that were acknowledged with other records.

**Planning from a stored report.**
An early design re-formed from reports the control plane had kept.
A copy had since rotated and rejoined, and the plan rested on a log that was no longer there.
Every answer is now read when the command runs, and read again after the stop.

**Asking only the current voters.**
Take a group moved from brokers A, B and C to A, B and D, and back.
C never received the entries of the middle period, and then A and B lose their disks.
Only D's disk holds them, and D is no longer a voter.
A plan that listed only the current brokers would re-form from nothing.

**Letting the old epoch keep talking.**
Without the epoch on every message, a vote request from a copy the re-form left out would reach a member of the new epoch under the same shard, and an old leader's append could cut the new log.

## Proving it

The planning rule is tested without a disk, on hand-built readings, in `crates/server/felix-storage/src/raft_copy/tests/vouch.rs`:

```sh
cargo test -p felix-storage --lib raft_copy::tests::vouch::
```

`one_dead_broker_of_three_keeps_a_read_copys_committed_entry` checks that a follower's entry stays in the base when one voter of three is dead.
`two_dead_brokers_of_three_mark_the_group` checks that the plan is marked when two are.
`a_base_never_ends_inside_a_gap` covers a group re-formed a second time.

What a start does to a copy on disk is tested in `tests/start.rs`, beside it:

```sh
cargo test -p felix-storage --lib raft_copy::tests::start::
```

The epoch check on messages has its own test, `a_message_from_another_reform_epoch_is_refused_and_changes_nothing`:

```sh
cargo test -p felix-replication --features raft --lib reform_epoch
```

The design has a TLA+ model, `docs/formal/FelixRaftReform.tla`.
It checks that a record is lost only when a disk that held it was lost, and that no offset is given out twice.
Several of its configurations are expected to fail: each drops one rule, such as the term in the floor, and shows the loss that follows.
[TLA+ models](../part9/tla-models.md), in Part 9, explains how such models are read.

Felix also re-forms real groups in its cluster harness, in `crates/testing/felix-cluster/tests/raft_shards/reform.rs`.
`a_group_whose_relaxed_followers_lose_power_re_forms_with_every_ack` cuts the power to two relaxed followers while the leader's process is killed.
It checks that the group acknowledges nothing until `plan` and `apply` have run, and that the new voters then serve every acknowledged record at its offset.

**Try breaking it.**
In `AcceptLoss::of`, stop asking whether the operator accepted the loss:

```rust,broken
let needs = plan.needs_accept_loss();
let _ = accepted;
Ok(Self(needs))
```

Before you run it, predict what a marked plan now does when the operator has not named its shard.

Run the start tests again.
One fails, `accept_loss_needs_the_operator_for_a_lossy_plan`:

```text
  left: Ok(AcceptLoss(true))
 right: Err(LossNotAccepted)
```

A plan that needs the loss accepted now starts as if it had been.
A voter would cut records its saved commit covers, records a client was told are stored, with nobody having agreed to it.
Revert the change when you are done.

**What an operator would see.** `apply` would still skip the shard, because the control plane checks `--accept-loss` before it writes. The guard this exercise removes is the broker's own, the last one before records are cut. It matters when the first is wrong.

## Further reading

- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Re-forming a group": the decision to leave it to an operator, the vouch rule, what a start writes, and each crash point. Parts of this page are out of date at this release.
- [`felixctl raft reform`](https://docs.getfelix.dev/reference/felixctl/#felixctl-raft-reform): the commands, their options and each state they print.
- [Felix durable segment format](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/storage-format.md), "Gap segments" and "`raft-epoch`: a Raft copy's group epoch".
- [Restoring a Raft cluster](https://docs.getfelix.dev/deployment/backup-and-restore/#restoring-a-raft-cluster): a re-form from a backup point, step by step.

## What comes next

A re-form is the repair for a group that can no longer decide anything.
[Leadership, membership and moves](leadership-membership-and-moves.md) covers the changes a working group makes by itself: handing leadership on, replacing a copy, and moving a shard to another broker.
