# Dead letters and redrive

<!-- Revisit before v0.8.0. felix #3360 (a consumer group's claim becomes leader-held with a visibility lease, not an entry in the log; a failover redelivers claimed records): about 6 lines here rest on claim entries, chiefly where the attempt count is kept. Both are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> What happens to a record that keeps failing, and how does an operator get it back?

*Terms used here:* [consumer group](../appendices/glossary.md#consumer-group), [claim](../appendices/glossary.md#claim), [visibility timeout](../appendices/glossary.md#visibility-timeout), [dead letter](../appendices/glossary.md#dead-letter), [redrive](../appendices/glossary.md#redrive), [Raft group](../appendices/glossary.md#raft-group), [leader](../appendices/glossary.md#leader), [snapshot](../appendices/glossary.md#snapshot).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will have a shard's leader hold a consumer group's claims itself, under a visibility lease, where today each claim is an entry in the log. A change of leader will then hand claimed records out again ([#3360](https://github.com/GetFelix/felix/issues/3360)). Much of this chapter will be rewritten when that lands.

</div>

## The short answer

A consumer group counts how many times it has handed each record out.
When a record that is owed again has reached the attempt bound, the group stops handing it out.
It writes the record's offset to the shard's log as a **dead letter**, and then moves its cursor past it.

Nothing is copied and nothing is deleted.
The record stays in the stream's log at its offset, and the group's table holds one more number.
An operator can **redrive** that offset, which makes the record owed again without moving the cursor back, or **discard** it, which drops it from the list.
Both are entries in the same log, so every copy of the shard agrees on which records the group gave up on.

## How it works

[Queues: claims and the cursor](queues.md) showed that a group's cursor moves only over a run of finished records.
This chapter is about the record that never finishes, and the other things an operator can do to a group's position.
[Working a queue](../part7/working-a-queue.md), in Part 7, shows the worker's side: poll, acknowledge, hand back, give up.

### One record that always fails

A record that makes its handler fail every time is called a **poison record**.
Each failure hands it back, or lets its claim lapse, and the group hands it out again.

The cursor cannot pass it.
The cursor rule is what makes a queue at least once: nothing below the cursor is unfinished.
So one poison record would hold the group's cursor at its offset for ever, and every record after it would be acknowledged above a cursor that cannot move.

A group needs a third way for a record to be finished, besides being acknowledged: being given up on.

### Counting attempts

The leader's **tracker** for a group, from [Queues: claims and the cursor](queues.md), counts how many times each unsettled record has been handed out.
The count goes with every delivery, so a worker sees `attempts: 1` on a first delivery and a higher number on a retry.

Each of these is one more attempt, because each ends with the record handed out again:

- a worker hands the record back;
- a claim lapses after the visibility timeout;
- the record goes to another worker after either.

One thing is not an attempt.
A named worker that restarts and takes back the records it still holds gets the same delivery again, with the same count.
A worker that crashes and restarts quickly therefore does not push its work toward the dead letters.

The count survives a change of leader.
Every hand-out is written to the log as a claim entry, and the claim carries each record's attempt count.
A new leader builds its tracker from the group table, claims included, so it starts each record at the count the old leader reached.

The bound is `FELIX_GROUP_MAX_ATTEMPTS`, 5 by default, and never less than 1.
It is a broker setting, the same for every group that broker leads.

### Giving up

The bound is checked at one moment: when a record that is owed again is about to be handed out.
A record that has already been handed out as many times as the bound allows is set aside, and the poll goes on to the next record.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Owed: appended to the stream
    Owed --> Claimed: handed out, one more attempt
    Claimed --> Owed: handed back, or the claim lapses
    Claimed --> Done: acknowledged
    Owed --> Dead: owed again at the attempt bound
    Claimed --> Dead: the worker gives up on it
    Dead --> Owed: redrive, attempts reset
    Dead --> Forgotten: discard
    Done --> [*]
    Forgotten --> [*]
```

<p class="figure-caption">The life of a record in a group, with the two ways it becomes a dead letter and the two ways it stops being one.</p>

So a record with a bound of 5 is delivered five times.
It becomes a dead letter at the poll that would have delivered it a sixth time, not at the moment its fifth claim ended.

A worker can also give up on a record it holds, without waiting for the bound.
It names the record in a `group_dead_letter` request, for example when it can see the payload will never parse.
The result is the same as running out of attempts.

Either way the leader writes two things, in a fixed order:

1. A **dead letter entry**, naming the group and the offset.
2. Whatever settling the record closed: usually an advance of the cursor over it.

Both are group entries in the stream shard's own Raft log, and the leader answers only once they have applied.
The order matters.
If the advance were written first and the leader stopped before the dead letter, the next leader would find a cursor past a record that nothing says was ever tried.
That is a silent skip.
Written the other way round, the worst a crash can leave is a dead letter the cursor has not passed yet, and the next leader finishes the job.

### What a dead letter is

A dead letter is an offset in a set.

The group table, which every member of the shard's Raft group folds from the log, holds a set of dead offsets for each group.
That set is the whole record of a dead letter.
It does not hold the payload, a reason, the attempt count or a time.
The payload is where it always was: in the stream's log, at that offset, readable by an ordinary subscription or range read.

Being in the set counts as finished for the cursor rule.
"Everything below this is settled, dead, or redriven", the table's comment on its cursor, is the rule the table keeps, so the cursor may pass a dead letter as it passes an acknowledged record.

A record can be given up on while an earlier record is still out with a worker.
The dead letter is then above the cursor.
It is in the set at once, and the cursor reaches it when the run below it closes.
A leader elected in between does not hand it out again, because the table already says it is dead.

### Finding them

`group_dead_letters` lists a group's dead offsets on one shard, lowest first.
The leader answers it after a read index, so the list includes every dead letter written before the request.
From the command line:

```sh
felixctl group dead-letters ls orders billing
felixctl group describe orders billing
```

The first prints a row for each dead letter: its shard, its offset, and its claim as `SHARD:OFFSET`, the form the other commands take.
The second shows, for each shard, the cursor, the lag, and how many dead letters the group holds.

Listing needs the same permission as polling.
Redriving, discarding, seeking and deleting change what every worker of the group sees, so they need `group.manage`.

To see why a record failed, read it.
The offset is all the group kept, so the reason has to come from the worker's own logs or from the payload.

### Redrive

A redrive puts one dead letter back in the queue.

```sh
felixctl group dead-letters redrive orders billing 0:15
```

The leader checks that the offset is in the dead set, and writes a **redrive entry**.
Applying it moves the offset from the dead set to a second set, **redriven**: dead letters put back and not yet finished.
In the tracker the record is owed again, with its attempt count reset to zero.

The cursor does not move back.
It has already passed that offset, and moving it back would deliver every record the group has finished since.
The record is owed out of order, which a queue never promised to avoid.

The redriven set is what makes a redrive survive a leader change.
A new leader finds the offset there and owes it again.
Without that set, a redrive would live only in the old leader's memory, and the record would be below the cursor, in no set, and never delivered.

Two things can happen to a redriven record.
A worker acknowledges it, and the leader writes a **finish entry** that takes it out of the redriven set.
Or it fails its attempts again, and a new dead letter entry moves it back to the dead set.

A redrive of an offset that is not a dead letter answers "not taken" and writes nothing.
That includes a record that is still in play, where resetting the count would let it escape the bound for ever.

### Discard

A discard drops one offset from the dead set.

```sh
felixctl group dead-letters discard orders billing 0:15 --yes
```

The record stays in the log.
What goes is the group's note that it failed, so the list stops showing it and it can no longer be redriven.
`felixctl` asks for confirmation, because nothing else records that the record was skipped.

The table sets no limit on how many dead letters a group holds.
Each is one more offset in memory on every member, and the whole table travels in each stream snapshot.
A group that dead-letters steadily and is never tended grows that list without bound, which is the reason to discard.

### When retention removes the record

A dead letter points at a record, and retention may trim that record later.
Nothing takes the offset off the list when that happens.

A poll that reaches a record retention has removed settles it without delivering anything, since nobody can.
So a redrive of a trimmed dead letter costs one poll and delivers nothing.
A group's dead letters are worth looking at before the stream's retention passes them.

### Seek and delete

Two more operator actions change a group's position, and both void what workers hold.

**A seek** sets the cursor to a new position, backwards to replay or forwards to skip.
Applying it does four things to the group:

- The cursor becomes the new position.
- Dead letters at or above the new position are dropped from the set. Those records are about to be delivered again as ordinary records. Dead letters below it are kept.
- Every claim, and every acknowledgement above the old cursor, is cleared.
- The group gets a new **creation token**: the term and index of the seek's own entry.

The token is how late writes are stopped.
Every write a tracker decides carries the token of the group it was decided for.
A worker that polled before the seek may acknowledge after it, and the leader that took that acknowledgement may already have proposed an advance.
When such an entry applies, its token is not the group's, and the fold drops it.
The new cursor is never moved by a decision made about the old one.

To the worker, an acknowledgement for a record at or above the new position is refused as `stale_claim`, and the record is delivered again.
One below the new position is a harmless duplicate.

**A delete** removes the group from the shard: its cursor, its dead letters, its redriven set and its claims.
The table keeps one number behind, the index of the shard's latest delete of any group.
A late write for a group that no longer exists is dropped when its token is older than that index.
Without it, a late advance would create the group again at a position nobody chose.

```mermaid
sequenceDiagram
    participant W as Worker
    participant L as Shard's leader
    participant T as Group table, on every member
    W->>L: poll
    L->>T: claim entry, token A
    L-->>W: record 7
    Note over L,T: an operator seeks the group back to 3
    L->>T: seek entry: cursor 3, claims cleared, token B
    W->>L: ack 7
    L-->>W: refused: stale_claim
    Note over T: an advance decided under token A,<br/>arriving now, is dropped by the fold
```

<p class="figure-caption">A seek gives the group a new token. Anything decided for the old one is dropped when it applies.</p>

## Try it

Build the binaries and put them on `PATH` as [Running the labs](../introduction.md#running-the-labs) shows, but start a different cluster: the one `felix-cluster up` starts writes no token that may redrive.

In the first terminal, export the segment settings from that section, and lower the attempt bound from 5 to 2:

```sh
export FELIX_DURABLE_SEGMENT_BYTES=1048576 FELIX_DURABLE_PREALLOCATE=false
export FELIX_GROUP_MAX_ATTEMPTS=2
```

Then start the cluster Felix uses to test its clients, with one broker, and leave it running:

```sh
{{#include ../../labs/6.5-dead-letter-and-redrive/steps.sh:cluster}}
```

You should see something like:

```text
{{#include ../../labs/6.5-dead-letter-and-redrive/sample/cluster.txt}}
```

It writes `fixture.json`, which includes a client token and a group operator token.
Your ports will differ.

In a second terminal, in the same directory, make a `felixctl` context that uses the client token.
This is your worker.

```sh
{{#include ../../labs/6.5-dead-letter-and-redrive/steps.sh:context}}
```

You should see something like:

```text
{{#include ../../labs/6.5-dead-letter-and-redrive/sample/context.txt}}
```

The stream to use is `conformance-quorum`, which has one shard.
Create the group `billing` by polling once and acknowledging the cluster's probe record:

```sh
{{#include ../../labs/6.5-dead-letter-and-redrive/steps.sh:create}}
```

You should see something like:

```text
{{#include ../../labs/6.5-dead-letter-and-redrive/sample/create.txt}}
```

Publish a poison record and a good one behind it:

```sh
{{#include ../../labs/6.5-dead-letter-and-redrive/steps.sh:publish}}
```

You should see something like:

```text
{{#include ../../labs/6.5-dead-letter-and-redrive/sample/publish.txt}}
```

Your offsets may differ.

Poll for one record and hand it back:

```sh
{{#include ../../labs/6.5-dead-letter-and-redrive/steps.sh:nack}}
```

You should see something like:

```text
{{#include ../../labs/6.5-dead-letter-and-redrive/sample/nack.txt}}
```

A claim reads shard, offset, attempt.
This was attempt 1.

Poll again, with a claim of two seconds, and let it lapse:

```sh
{{#include ../../labs/6.5-dead-letter-and-redrive/steps.sh:lapse}}
```

You should see something like:

```text
{{#include ../../labs/6.5-dead-letter-and-redrive/sample/lapse.txt}}
```

This is attempt 2, the last the bound allows.
Yet `DEAD_LETTERS` is still 0 and `OWED` is 1.
As [Giving up](#giving-up) says, the bound is not checked when a claim ends.

Poll once more, holding the claim for a minute, then list the dead letters:

```sh
{{#include ../../labs/6.5-dead-letter-and-redrive/steps.sh:bound}}
```

You should see something like:

```text
{{#include ../../labs/6.5-dead-letter-and-redrive/sample/bound.txt}}
```

The poll found `poison` owed at the bound, set it aside, and went on to `job-2`.
The list holds one offset and nothing else about it.
`COMMITTED`, the cursor, has moved past `poison` to `job-2`.

Now play a worker that sees `job-2` can never work, and give up on it while you hold it:

```sh
{{#include ../../labs/6.5-dead-letter-and-redrive/steps.sh:give-up}}
```

You should see something like:

```text
{{#include ../../labs/6.5-dead-letter-and-redrive/sample/give-up.txt}}
```

That was its first attempt.
An explicit give-up does not wait for the bound.

Try to redrive `poison` as the worker:

```sh
{{#include ../../labs/6.5-dead-letter-and-redrive/steps.sh:refused}}
```

You should see something like:

```text
{{#include ../../labs/6.5-dead-letter-and-redrive/sample/refused.txt}}
```

The client token may poll, settle and list, but a redrive needs `group.manage`.
The message says "dead letter refused" for a redrive too.

Redrive it with the operator's token:

```sh
{{#include ../../labs/6.5-dead-letter-and-redrive/steps.sh:redrive}}
```

You should see something like:

```text
{{#include ../../labs/6.5-dead-letter-and-redrive/sample/redrive.txt}}
```

`poison` has left the list and `OWED` is 1.
`COMMITTED` equals `TAIL` and stays there: the cursor did not move back.
`DEAD_LETTERS` is 1, and the list holds `job-2`.

Poll as the worker, and this time succeed:

```sh
{{#include ../../labs/6.5-dead-letter-and-redrive/steps.sh:again}}
```

You should see something like:

```text
{{#include ../../labs/6.5-dead-letter-and-redrive/sample/again.txt}}
```

The same offset comes out again, and its attempt count starts over at 1.

Last, discard `job-2` as the operator, list what is left, and read the stream:

```sh
{{#include ../../labs/6.5-dead-letter-and-redrive/steps.sh:discard}}
```

You should see something like:

```text
{{#include ../../labs/6.5-dead-letter-and-redrive/sample/discard.txt}}
```

The list is empty, shown by its header alone.
The log still holds both records at their offsets.

Nothing was copied to another queue.
A dead letter was an offset in the group table that let the cursor pass, a redrive made that offset owed again from below the cursor, and a discard dropped only the group's note.
Each was an entry in the stream shard's log, which is why [a new leader would agree](#redrive); with one broker, you did not see that here.

When you are done, press Ctrl-C in the first terminal, then run `felixctl context rm fixture` and `rm worker.jwt operator.jwt fixture-ca.pem*` in the second.

## The code

### The bound, at the moment a record is owed again

This is the middle of `GroupTracker::claim_as`, in `crates/server/felix-broker/src/queue/tracker.rs`.
It hands out records that are owed again before it takes new ones from the log:

<!-- expect-end: } -->
<!-- expect: while claim.offsets.len() < max -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/queue/tracker.rs:234:249}}
```

Listing: A record owed again at the attempt bound is reported as dead, not handed out.

What to notice:

- `redeliver` holds the offsets owed again. A record on its first delivery never passes through this loop, so it is never given up on untried.
- The test is `attempts >= self.max_attempts`. The count was raised when the record was last handed out, so the bound is the number of deliveries.
- The tracker only reports the record. It leaves it unsettled, and the comment says why: the caller settles it once the dead letter is durable.

### Dead letter first, then the advance

This is `RaftGroups::dead_letter_settled`, in `crates/server/felix-broker/src/queue/raft.rs`.
A poll calls it for each record the tracker reported, and so does a worker's `group_dead_letter`:

<!-- expect-end: } -->
<!-- expect: async fn dead_letter_settled( -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/queue/raft.rs:729:749}}
```

Listing: The dead letter entry is written and applied before the record is settled.

What to notice:

- `cre` is the group's creation token. The entry carries it, so a seek or delete that lands first makes the fold drop this write.
- `write_held` returns once the entry has applied. Only then does `settle` run, and `settle` is what proposes the advance.
- `take_redriven` covers a record that was redriven and failed again. The new dead letter replaces the redrive, so no finish entry is owed for it.

### What every member does with a redrive

These are three arms of `GroupTable::apply`, in `crates/server/felix-broker/src/queue/table.rs`.
Every member of the shard's group runs them, in log order:

<!-- expect-end: } -->
<!-- expect: GroupOp::Redrive { offset, .. } => { -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/queue/table.rs:183:202}}
```

Listing: Redrive, finish and discard, as the group table folds them.

What to notice:

- A redrive moves the offset from `dead` to `redriven` in one step. There is no moment where the record is in neither set.
- `state.dead.remove(&offset)` is also the check. A redrive of something that is not dead changes nothing.
- A discard only removes. It does not touch `redriven`, so a record already put back is still owed.
- None of the three creates a group. An entry for a group that does not exist is a no-op.

## What goes wrong if you get this wrong

**No bound.**
One record that always fails is delivered for ever, and the cursor never passes it.
The group's lag grows by every record published after it, and its workers spend their time on one record.

**Advancing before recording the dead letter.**
A leader that stops between the two leaves a cursor past a record that is in no set.
The record was never finished and is never listed.
Felix's TLA+ model has a configuration for this mistake, `FelixRaftGroupsDeadAfterAdvance.cfg`, and the checker finds the skipped record.

**A redrive kept only in memory.**
The dead letter is removed, the record is owed in the leader's tracker, and the leader changes.
The new leader's table shows a cursor past the record and nothing owed.
The exercise below makes this change.

**A late write applied to a group that was moved.**
A worker acknowledges record 7, an operator seeks the group back to 3, and the advance to 8 applies afterwards.
The cursor jumps from 3 to 8, and the replay the operator asked for never happens.
The creation token is what makes the fold drop that advance.

## Proving it

The tracker's rules, the fold, and the leader's writes each have their own tests in `crates/server/felix-broker/src/queue/`:

```sh
cargo test -p felix-broker --lib queue::tracker::
cargo test -p felix-broker --lib queue::table::
cargo test -p felix-broker --lib queue::raft::
```

`a_record_is_given_up_on_after_the_attempt_bound` and `a_redriven_record_gets_its_attempts_back` check the count.
`a_dead_letter_is_written_before_the_advance_over_it` reads back the entries a poll proposed, and checks their order.
`a_dead_letter_above_the_cursor_is_not_redelivered` gives up on a record above the cursor, changes the leader, and checks that the new one does not hand it out.
`creation_check_a_late_advance_does_not_undo_a_seek` and `delete_watermark_a_late_write_does_not_revive_a_deleted_group` check the token and the delete index.

The fold's rules are also modelled, in `docs/formal/FelixRaftGroups.tla`.
The model leaves out discard and claims, and [TLA+ models](../part9/tla-models.md), in Part 9, explains what such a model checks.

**Try breaking it.**
In `GroupTable::apply`, make a redrive delete the dead letter and record nothing else:

```rust,broken
GroupOp::Redrive { offset, .. } => {
    if let Some(state) = self.groups.get_mut(group)
    {
        state.dead.remove(&offset);
    }
}
```

Before you run it, predict where a redriven record is after this entry applies: which of the group's sets holds it?

Run the table's tests again.
`keep_redriven_a_redriven_record_stays_owed_until_finished` fails at its first assertion:

```text
  left: ({}, {})
 right: ({}, {2})
```

The left side is the table's dead set and redriven set after the redrive, and both are empty.
Offset 2 is below the cursor and in neither.
The leader that took the redrive still owes it from memory, so nothing looks wrong until that leader changes.
This is the mistake the model's `FelixRaftGroupsNoRedrivenSet.cfg` makes, and the checker reports it as a record below the cursor that is in no set.
Revert the change when you are done.

**What an operator would see.** A redrive that answers "taken", and a dead-letter list that no longer shows the record. If the shard's leader changed before a worker finished it, the record would never be delivered, and nothing would list it.

## Operating notes

### Who may redrive and discard

<div class="in-production">

**In production:** grant `group.manage` to few principals, and on one group where you can (`group:{tenant}/{namespace}/{stream}/{group}`). Give workers `group.consume`. See [Retries and giving up](https://docs.getfelix.dev/features/queues/#retries-and-giving-up).

**Why:** Redrive, discard, seek and delete change what every worker of the group sees. Polling, acknowledging, handing back and listing dead letters do not, and `group.consume` covers them.

</div>

## Further reading

- [Queues](https://docs.getfelix.dev/features/queues/), "Retries and giving up" and "Creating, moving and deleting a group": the calls in each client, and what a seek does to standing claims.
- [`felixctl group`](https://docs.getfelix.dev/reference/felixctl/#felixctl-group): `dead-letters ls`, `add`, `redrive` and `discard`, and `seek`, `describe` and `rm`.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), the "Consumer groups" passage: group entries, the group table and the creation token.
- [Felix durable segment format](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/storage-format.md), "Group records": the bytes of each entry.

## What comes next

A dead letter and the advance over it are two entries, and the design depends on their order.
[Atomic commits and keyed state](atomic-commits-and-keyed-state.md) covers the case where two writes must not be two entries at all: an event and the state it changes, written as one record.
