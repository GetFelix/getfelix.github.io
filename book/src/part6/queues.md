# Queues: claims and the cursor

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 3 lines here rest on the mechanism it replaces. Also felix #3360 (a consumer group's claim becomes leader-held with a visibility lease, not an entry in the log; a failover redelivers claimed records): about 45 lines here rest on claim entries, including the short answer, the poll's steps, the listings and the exercise. Also felix #3361 (an in-memory stream shard becomes a one-member Raft group over a log held in memory; its control-plane-assigned owner, lease and generation go): about 1 lines here rest on an in-memory shard having no log and one placed owner. The issue does not say whether such a stream gains offsets. All are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> How does a consumer group hand out work from a stream's log without copying it?

*Terms used here:* [consumer group](../appendices/glossary.md#consumer-group), [claim](../appendices/glossary.md#claim), [visibility timeout](../appendices/glossary.md#visibility-timeout), [offset](../appendices/glossary.md#offset), [Raft group](../appendices/glossary.md#raft-group), [leader](../appendices/glossary.md#leader), [read index](../appendices/glossary.md#read-index), [snapshot](../appendices/glossary.md#snapshot), [dead letter](../appendices/glossary.md#dead-letter).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will have a shard's leader hold a consumer group's claims itself, under a visibility lease, where today each claim is an entry in the log. A change of leader will then hand claimed records out again ([#3360](https://github.com/GetFelix/felix/issues/3360)). Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). Felix 0.8.0 will run each shard of an in-memory stream as a Raft group of one member, over a log held in memory. Today such a shard has no log, and one owner placed by the control plane ([#3361](https://github.com/GetFelix/felix/issues/3361)). Much of this chapter will be rewritten when that lands.

</div>

## The short answer

A consumer group holds no records.
It holds a small table about a stream shard's log: where the group has finished, which records are out with a worker, and which were finished out of order.
Every change to that table is an entry in the same log, beside the records it describes.
Each member of the shard's Raft group folds those entries into the same table, so a new leader already has it.

Only the shard's leader hands out work.
It keeps a second, private structure for what cannot be the same on every member: the clock time at which each claim lapses.
A poll is answered only once the claims it makes are in the log, and an acknowledgement only once its entry has applied.

## How it works

The cache, its watches and its counters each fold a cache shard's own log, but a consumer group has none.
[One kind of log, many semantics](../part1/one-log.md) gave the idea: a queue is a cursor over a stream's log.
This chapter is the broker's side, meaning what is written, what is kept in memory and what a new leader finds.
[Working a queue](../part7/working-a-queue.md), in Part 7, follows a worker through the same steps.

### A table about the log

A group belongs to one stream shard, and it has a name.
For each group, the shard keeps this:

| Part | What it says |
| --- | --- |
| **Cursor** | Every record below it is finished. It only moves forward, unless an operator moves it. |
| **Acknowledged ahead** | Offsets above the cursor that are finished, while a record below them is not. |
| **Claims** | Offsets out with a worker: the attempt this hand-out is, who holds it, and how long it was granted for. |
| **Dead letters, and those redriven** | Offsets the group gave up on, and the ones an operator put back. |
| **Creation token** | Which incarnation of the group this is. A seek or a delete starts a new one. |

None of it is a record's payload: the records stay where the publisher put them, so a subscriber and three groups can read the same ones.
Each group's table is independent, so one group being slow or stuck costs the others nothing.

### Every change is an entry

A group has no storage of its own, and a table held only in the leader's memory would be lost with the leader.
So each change to the table is written as a **group entry**: one entry in the stream shard's own Raft log.
It is stored as a record of the group kind that [Segments and the byte format](../part3/segments-and-the-byte-format.md#the-record) listed among Felix's own.

```mermaid
flowchart LR
    subgraph LOG["stream shard's log"]
        direction LR
        R0["0: order 17"] --> R1["1: order 18"] --> G2["2: claim, group billing: 0 and 1"] --> R3["3: order 19"] --> G4["4: advance, group billing: to 2"]
    end
    LOG -->|"every member applies<br/>the group entries in order"| T["group table:<br/>billing: cursor 2"]
    T -->|"on the leader only"| K["tracker:<br/>when each claim lapses"]
```

<p class="figure-caption">Group entries sit in the stream's log between its records. Every member folds them into the same table. The leader alone keeps the tracker.</p>

Two things follow from putting them there.

Every member holds the table.
A group entry is folded when it is applied.
Applying a committed entry is the same act on every member, as [A Raft group on the segment store](../part5/a-raft-group-on-the-segment-store.md) showed.
So two members that applied the same entries hold equal tables.
A log tail that a later leader cuts was never committed, so it never reached the table.

Group entries also take offsets.
In the figure, offsets 2 and 4 hold no record a reader receives.
A subscriber is told so by the `skipped_before` count from [Subscribing](../part2/subscribing.md), and a group's own poll passes over them the same way.

A member reads no clock when it folds an entry, and an entry names no time.
A claim entry says how long the claim was granted for, never when it ends.

### What is written, and what is not

Not everything a group does is an entry.
Our rule is that an answer a worker was given must survive a change of leader, and everything else may be the leader's memory.

| What happens | What is written |
| --- | --- |
| A new group's first hand-out | An advance to where the group starts, which creates it |
| A poll hands records out | One claim entry for all of them |
| A worker extends a claim | A claim entry that replaces the old claim |
| An acknowledgement closes a run of finished records | An advance to the new cursor |
| An acknowledgement above an unfinished record | An ack entry for that offset |
| A worker hands a record back, at once or after a delay | Nothing |
| A claim lapses | Nothing |
| A poll passes over a group entry, a blank entry or a trimmed record | Nothing. The next advance covers it |

Felix's upgrade notes for `raft_consumer_groups` still say claims are held by the leader only.
At the release this edition describes they are entries, as the table says.

A hand-back is not written, because nothing was promised.
If the leader changes first, the new leader still holds that record as claimed and hands it out when the claim lapses.
So a record the worker asked to have go out sooner goes out later.

The entries that give up on a record or move a group, the dead letter, redrive, discard, seek and delete, belong to [Dead letters and redrive](dead-letters.md).

### The leader's tracker

Only the shard's leader serves its groups.
For each group it serves, it builds a **tracker** from the table: the table's contents, plus what only a leader can know.

That is mostly time.
The tracker holds each claim's deadline on the leader's own monotonic clock, and an index of claims by deadline, so finding the lapsed claims takes time in proportion to how many lapsed.
It also holds the records owed again after a hand-back or a lapse, and the next offset never yet handed to anyone.

A tracker is bound to the term it was built in, and a member that stops leading drops every tracker for the shard.

### A poll, from the leader's side

```mermaid
sequenceDiagram
    participant W as Worker
    participant L as Leader
    participant G as Shard's Raft group
    W->>L: poll, up to 10 records
    L->>G: read index
    G-->>L: confirmed, and applied
    Note over L: lapsed claims become owed.<br/>Choose owed records, then new ones
    L->>L: read the chosen offsets from the log
    L->>G: propose: claim on 0 and 1
    G-->>L: applied
    L-->>W: records 0 and 1, attempt 1
```

<p class="figure-caption">A poll. The worker hears nothing until the claim on its records has applied.</p>

A poll runs in this order.

1. The leader first confirms its term. It takes a read index, as [Reading safely](../part5/reading-safely.md) described, and waits until it has applied that far. A leader that was replaced without knowing it fails here, before it hands anything out.
2. Nothing at or past the commit is handed out, because a record a later leader could still cut must not become somebody's work.
3. Each claim whose deadline has passed becomes owed again.
4. Owed records go first, lowest offset first, then new records from where the group last stopped. An owed record that has used up its attempts is not chosen, and becomes a dead letter.
5. The chosen offsets are read from the log. A data record is added to the answer with its attempt number. Anything else at a chosen offset is marked finished in the tracker and skipped.
6. One claim entry names every record in the answer, with its attempt and the visibility. The poll is answered once that entry has applied.

Three bounds keep one poll and one group from taking too much.
A poll hands out at most 1,000 records, and stops reading after about 4 MiB of payload.
A group has at most 10,000 records out at once on a shard, and a poll past that answers empty.
On a Raft shard that number is fixed at this release, because `RaftGroups` takes the built-in default and does not read `FELIX_GROUP_MAX_IN_FLIGHT`.

### Acknowledge, extend, hand back

An **acknowledgement** marks one offset finished in the tracker.
If that closes a run from the cursor, the leader proposes an advance.
If a lower record is still out, it proposes an ack entry for the one offset, so a later leader does not hand a finished record out again.
The worker is answered once the entry has applied.

The leader proposes while it holds the group's lock and releases the lock before it waits for the entry to apply.
This lets many acknowledgements on one group be in flight at once and commit together.

An acknowledgement for a record that was never handed out is refused.
One that arrives after its claim lapsed is accepted, because the work was done and whoever else now holds the record will find it finished.

An **extension** names the attempt it belongs to, and a **hand-back** may.
If the tracker's claim on that offset is another attempt, or has lapsed, the request is refused with `stale_claim`.
The record is somebody else's now.

### The cursor moves over a closed run

The cursor moves only over a run of finished records with no gap.
[One kind of log, many semantics](../part1/one-log.md#a-queue-cursor-moves-only-over-a-contiguous-run) showed the loop that enforces it.

That rule is why delivery is at least once and never less.
Nothing below the cursor is unfinished, so a record can be delivered a second time and cannot be skipped.

### When the leader changes

The new leader takes a read index, applies up to it, and builds its trackers from the table.
The table tells it some things and not others:

| The old leader had | The new leader |
| --- | --- |
| The cursor, and acknowledgements ahead of it | Has them. An answered acknowledgement is never undone |
| A claim a worker was told about | Has it, with its attempt and its holder |
| How much of a claim's time was left | Does not know. It grants the whole visibility again, from now |
| A hand-back, or a delayed one | Does not know. The record waits out a full claim |
| A claim that had lapsed and not yet been handed out again | Holds it as claimed, for a full visibility |

Every difference runs one way: a claim lapses later than the old leader would have let it, never sooner, so no record goes to two workers because of the change.
The holder can still extend, acknowledge or hand back its record on the new leader.

The new leader does not count claims rebuilt this way against the in-flight limit.
Many of them belong to workers that went away with the old leader, and counting them would leave the group answering every poll empty until they lapsed.

### Retention does not wait for a group

A group does not hold its stream's retention back.
[Retention and trimming](../part3/retention-and-trimming.md) hides records below a floor, whatever any group has finished.

When the floor passes a group's cursor, the next poll finishes everything below the floor without delivering it.
A claim on a trimmed record is void, and a late acknowledgement of it is taken as a duplicate.
The first record handed out above the floor says how many offsets below it were skipped.
If a group must not miss records, you need retention longer than its worst backlog.

### In the snapshot

The purge of [Snapshots and catching up](../part5/snapshots-and-catching-up.md) drops the log below a snapshot, and group entries go with it, which is why a stream shard's snapshot carries the group table as of its last entry.
A member that installs the snapshot replaces its table with that one, forgets its trackers, and folds the entries above it.

### Where groups are not served

A cluster serves groups on a Raft shard once the fleet feature `raft_consumer_groups` is finalized, which every 0.8 cluster does by itself when its first broker registers.

An in-memory stream has no log, so a poll on one has nothing to hand out.
A broker with no durable storage does not offer consumer groups at all.

## Try it

Start a one-broker cluster and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows.

A group is created by its first hand-out, so poll once and acknowledge what you get.
This is the first row of the chapter's second table, an advance that creates the group.
The only record in the log so far is the probe `felix-cluster` published, so the cursor moves past it:

```sh
{{#include ../../labs/6.4-claims-and-the-cursor/steps.sh:create}}
```

You should see something like:

```text
{{#include ../../labs/6.4-claims-and-the-cursor/sample/create.txt}}
```

Publish three jobs:

```sh
{{#include ../../labs/6.4-claims-and-the-cursor/steps.sh:publish}}
```

You should see something like:

```text
{{#include ../../labs/6.4-claims-and-the-cursor/sample/publish.txt}}
```

Offsets rise, and your numbers will differ.

Poll for two, and let each claim stand for three seconds:

```sh
{{#include ../../labs/6.4-claims-and-the-cursor/steps.sh:poll}}
```

You should see something like:

```text
{{#include ../../labs/6.4-claims-and-the-cursor/sample/poll.txt}}
```

The first number in each claim is the shard, then the offset, then the attempt.
Both are attempt 1.
This is the poll from earlier in the chapter: the broker wrote one claim entry for both records before it answered.
It handed out only two because you asked for two.

Acknowledge the first record:

```sh
{{#include ../../labs/6.4-claims-and-the-cursor/steps.sh:ack}}
```

You should see something like:

```text
{{#include ../../labs/6.4-claims-and-the-cursor/sample/ack.txt}}
```

The first claim in `claims.txt` is `job-1`, the lowest offset, so this closes a run from the cursor.

Ask where the group stands:

```sh
{{#include ../../labs/6.4-claims-and-the-cursor/steps.sh:describe-claimed}}
```

You should see something like:

```text
{{#include ../../labs/6.4-claims-and-the-cursor/sample/describe-claimed.txt}}
```

`COMMITTED` is the cursor, the next offset not yet finished.
It sits at `job-2`'s offset, so everything below it is finished.
It is not the log's commit point.
A poll stops at that point, and `felixctl` does not show it.
`IN_FLIGHT` is 1, the claim on `job-2`.
`LAG` is the distance from the cursor to the tail, and it still counts `job-2` and `job-3`.
`job-3` has not been handed out.

Wait out the three seconds and look again:

```sh
{{#include ../../labs/6.4-claims-and-the-cursor/steps.sh:lapse}}
```

You should see something like:

```text
{{#include ../../labs/6.4-claims-and-the-cursor/sample/lapse.txt}}
```

Nothing was written when the claim lapsed.
The leader noticed the deadline had passed, so `IN_FLIGHT` fell to 0 and `OWED` rose to 1.
The cursor did not move.

Poll for one:

```sh
{{#include ../../labs/6.4-claims-and-the-cursor/steps.sh:repoll}}
```

You should see something like:

```text
{{#include ../../labs/6.4-claims-and-the-cursor/sample/repoll.txt}}
```

Owed records go first, so you get `job-2` again, not `job-3`.
The attempt is 2.

Acknowledge it and look a last time:

```sh
{{#include ../../labs/6.4-claims-and-the-cursor/steps.sh:describe-final}}
```

You should see something like:

```text
{{#include ../../labs/6.4-claims-and-the-cursor/sample/describe-final.txt}}
```

The cursor moved past `job-2` and now sits at `job-3`, which no one has claimed.
`LAG` is 1 for that reason.
A record can be delivered twice.
It is never skipped.

A claim that lapsed cost nothing but a later delivery, and the record came back with its attempt count raised.
That is at-least-once delivery, kept by a table beside the log.

## The code

### One entry, one change

Every write a group can make is a variant of `GroupOp`, in `crates/server/felix-broker/src/queue/entry.rs`:

<!-- expect-end: Ack { cre: CreationToken, offset: u64 }, -->
<!-- expect: pub enum GroupOp { -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/queue/entry.rs:63:89}}
```

Listing: Every change to a group is one of these, and each is one entry in the stream shard's log.

What to notice:

- There is no variant for a hand-back or a lapsed claim. Both are the leader's memory.
- `Claim` carries `visibility_ms` and its doc comment says "from when a leader learns of it". The entry holds a length of time, so folding it reads no clock.
- `Ack` exists only for an offset above a gap. A run that closes is one `Advance`, however many records it covers.
- Every variant but `Seek` and `Delete` carries `cre`, the creation token. A write decided for a group that has since been moved or deleted is dropped when it is folded.

### The claim is written before the answer

This is the end of `RaftGroups::poll_once`, in `crates/server/felix-broker/src/queue/raft.rs`.
By this point `claimed` holds the records the poll will return:

<!-- expect-end: Ok(claimed) -->
<!-- expect: if !claimed.is_empty() { -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/queue/raft.rs:363:388}}
```

Listing: A poll proposes one claim entry for everything it hands out, and returns only once it has applied.

What to notice:

- One entry covers the whole answer, with each record's offset and attempt. A poll of 500 records costs one entry.
- `write_held` proposes the entry and waits for it to apply. `Ok(claimed)` is reached only after that.
- On an error every record is unclaimed in the tracker. The worker got nothing, so nothing is owed to it.

### A new leader starts every clock again

This is where a tracker is rebuilt from the table, in `RaftGroups::current_with`, in the same file:

<!-- expect-end: } -->
<!-- expect: if let Some(state) = table.group(&key.group) { -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/queue/raft.rs:1061:1071}}
```

Listing: Each claim in the table becomes a claim in the new leader's tracker, for its whole visibility from now.

What to notice:

- `state.claims` is the folded table, the same on every member. `tracker` is this leader's own.
- `lapses` is `now` plus the granted length. The table cannot say when the old leader's clock would have ended the claim.
- The attempt count comes from the entry, so a record on its third delivery is still on its third.

## What goes wrong if you get this wrong

Suppose claims lived in the leader's memory alone.
A worker is handed record 7 and starts a long job.
The leader changes, and the new leader knows nothing of the claim.
It hands record 7 to a second worker at once, and both run the job.
At-least-once permits that, but it should take a failure of the worker, not of a broker the worker never chose.

Suppose the leader answered before the entry applied.
An acknowledgement answered from the tracker alone is lost with the leader.
The new leader hands the record out again, after its worker was told it was finished.
A handler that deleted its input on that answer has nothing to run the record against.

Suppose the entry held a deadline.
If a claim entry said "until 12:00:30" by the leader's wall clock, each member would judge it by its own.
A new leader whose clock ran ahead would end claims early and hand records to a second worker.
A length, counted again from when the new leader learns of it, can only be late.

Suppose a poll preferred new records.
A group that handed out new offsets before owed ones would never return to a record a worker failed, while publishers kept up.
The cursor would stay behind that record for as long as the stream was busy.

## Proving it

The tests for groups on a Raft shard are in `crates/server/felix-broker/src/queue/raft/tests.rs`.
They run a group against a stand-in for the Raft group, which commits entries when the test says so and can start a new term:

```sh
cargo test -p felix-broker --lib queue::raft::
```

`a_claim_survives_a_change_of_leader` hands two records to a named worker, starts a new term, and polls again.
It checks that only the third record goes out, that the holder can still extend and acknowledge, and that the records go out at attempt 2 once they lapse.
`an_ack_above_a_gap_survives_a_change_of_leader` covers the ack entry, and `out_of_order_acks_commit_together` the acknowledgements that share a commit.

The fold has tests of its own, and the Raft engine checks it across real members:

```sh
cargo test -p felix-broker --lib queue::table::
cargo test -p felix-replication --features raft --lib raft::tests::groups::
```

`the_same_entries_fold_to_the_same_table` applies one list of entries to two tables and compares them.
`every_member_folds_the_same_group_table_and_keeps_it_across_a_restart` does it with three members and a restart.

The rules the fold follows have a TLA+ model, `docs/formal/FelixRaftGroups.tla`.
It has no claims, visibility or attempts in it, so the claim rules rest on the tests above.
[TLA+ models](../part9/tla-models.md), in Part 9, explains what such a model checks.

**Try breaking it.**
In `RaftGroups::current_with`, make the new leader forget the claims in the table:

```rust,broken
for (&offset, claim) in state.claims.iter().take(0) {
```

Before you run it, predict which records the first poll after a leader change hands out.

Run the first command again.
`a_claim_survives_a_change_of_leader` fails at its second poll:

```text
assertion `left == right` failed: a standing claim went to someone else
  left: [0, 1, 2]
 right: [2]
```

The new leader handed out records 0 and 1 while their first worker still held them.
Ten tests fail in all.
`an_extension_survives_a_change_of_leader` and `a_reclaim_on_the_new_leader_takes_the_claims_back` are two of them, for the same reason.
Revert the change when you are done.

**What an operator would see.** Nothing on the broker, and no error on any worker. After each leader change, records in flight would be processed twice, by two workers at once.

## Operating notes

### Watch the in-flight limit

<div class="in-production">

**In production:** expect a poll to answer empty while a group has 10,000 records out on a shard. Felix's docs name `FELIX_GROUP_MAX_IN_FLIGHT` and `felix_group_polls_capped_total` for this limit, but at this release a Raft shard reads neither: the limit stays at 10,000 and a capped poll there is not counted. See [Limits](https://docs.getfelix.dev/features/queues/#limits).

**Why:** A poll past the limit answers empty until acknowledgements, hand-backs or lapsed claims free room. Workers that keep polling and do not settle leave the group waiting on visibility timeouts.

</div>

## Further reading

- [Queues](https://docs.getfelix.dev/features/queues/): what the broker guarantees a group, the limits, and the settings.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Consumer groups": the group table, the creation token, and the test behind each rule.
- [Felix durable segment format](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/storage-format.md), "Group records": how a group entry is stored.

## What comes next

Every record so far was finished or handed out again.
[Dead letters and redrive](dead-letters.md) covers the record that keeps failing, and the entries that move or remove a whole group.
