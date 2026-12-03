# A Raft group on the segment store

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 25 lines here rest on the mechanism it replaces. Also felix #3387 (storage reads only the version 9 formats; a segment of versions 2 to 8 is refused at open): about 2 lines here rest on older versions being read. All are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> How does openraft sit on top of a Felix log?

*Terms used here:* [Raft](../appendices/glossary.md#raft), [Raft group](../appendices/glossary.md#raft-group), [openraft](../appendices/glossary.md#openraft), [member](../appendices/glossary.md#member), [term](../appendices/glossary.md#term), [generation](../appendices/glossary.md#generation), [offset](../appendices/glossary.md#offset), [committed](../appendices/glossary.md#committed), [relaxed broker](../appendices/glossary.md#relaxed-broker), [group commit](../appendices/glossary.md#group-commit), [head trim](../appendices/glossary.md#head-trim).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). Felix 0.8.0 will read only version 9 segments, and will refuse an older one when it opens it ([#3387](https://github.com/GetFelix/felix/issues/3387)). Much of this chapter will be rewritten when that lands.

</div>

## The short answer

openraft decides, and Felix stores.
openraft runs the elections, sends entries to the other members and works out what is committed.
It keeps nothing on disk itself: it asks for a log, a state machine and a network, and Felix supplies all three.

We gave Raft no log of its own.
The log is the shard's segment store: one record is one Raft entry, the record's offset is the entry's index, and the generation in its header gives the term.
So a record is written once, and the log a subscriber reads is the log Raft replicates.
A stream shard's state machine has almost nothing to apply, because the data is already in the log.

## How it works

[The kind of system Felix is](../part1/distributed-systems-primer.md#raft-agreeing-on-the-order) described Raft from the outside.
This chapter opens one member up.
A **member** is one broker's copy of one shard, taking part in that shard's Raft group.

### What openraft is given

openraft is a library, not a server.
It holds the protocol: when to start an election, what to send to whom, which entries a majority holds.
Everything that touches a disk or a socket is behind a trait the application implements.

```mermaid
flowchart TD
    OR["openraft<br/>elections, replication, commit"]
    OR -->|"append, truncate, purge,<br/>save the vote"| LOG["RaftLog<br/>felix-storage"]
    OR -->|"apply, snapshot"| SM["Machine<br/>felix-replication"]
    OR -->|"send to a member"| NET["Network<br/>felix-replication"]
    LOG --> DL["DiskLog: the shard's segments<br/>and its small state files"]
    SM --> MEM["in memory: last applied entry,<br/>membership, consumer groups"]
    NET --> PEER["the brokers' peer connections"]
```

<p class="figure-caption">One member. openraft holds the protocol and calls out for everything else.</p>

Felix implements four things, and we put each where its dependencies allow:

| What openraft asks for | Felix's type | Where |
| --- | --- | --- |
| A log: `RaftLogStorage` and `RaftLogReader` | `RaftLog` and `LogReader` | `crates/server/felix-storage/src/raft_log.rs` |
| A state machine: `RaftStateMachine` | `Machine` | `crates/server/felix-replication/src/raft/machine.rs` |
| A network: `RaftNetworkFactory` | `Network` | `crates/server/felix-replication/src/raft/network.rs` |
| A runtime for its tasks, timers and random draws | `ShardRuntime` | `crates/server/felix-replication/src/raft/draws.rs` |

We put the log adapter in the storage crate because it is storage: it knows segments and nothing about brokers.
It is generic over a **codec**, a small trait that says how one user's commands, memberships and member ids become bytes.
The replication crate supplies the codec for shards, `ShardCodec`.

The network is the peer protocol from [Brokers talking to brokers](../part4/brokers-talking-to-brokers.md).
The runtime is Tokio's with two changes: short sleeps yield instead of arming a timer, and a test can seed the random draws that pick election timeouts.
[Thousands of groups per broker](thousands-of-groups.md) covers how many members share one broker's threads and timers.

### One record is one entry

A Raft log kept beside the data would write every record twice, once as an entry and once as a record, and a crash between the two files would leave one ahead of the other.
We avoided that by making the entry and the record the same thing.
A Raft log entry has an index, a term and a payload.
A segment record has an offset, a generation and a payload.
[Segments and the byte format](../part3/segments-and-the-byte-format.md#the-record) showed the record, and noted that it "is also a Raft log entry, with nothing added".
The adapter is where that is made true:

| Raft | The record |
| --- | --- |
| Index | The offset |
| Term | The generation, less one |
| Payload | The record's kind, its payload and its optional parts |

Nothing else is written.
There is no second log that holds entries and is later applied to segments.

The term is stored plus one for a reason from Part 3: a generation of zero already means "writer unknown".
Term 0 is a real term, so the adapter never reads such a record as an entry of it: it refuses the record, and the read stops.
A record in a segment older than version 9 has no generation at all, and is refused the same way.

A publish of several records becomes several entries.
The leader hands openraft one entry per record in a single write, and openraft gives them consecutive indexes.
That is why a batch's records have consecutive offsets, and also why Raft does not commit a batch all or nothing: [Idempotent producers](../part4/idempotent-producers.md#a-batch-cut-in-half) showed what a batch cut in half looks like.

### Every kind of entry is a kind of record

openraft has three kinds of entry.
A **blank** entry is the one a new leader writes to open its term.
A **membership** entry changes who is in the group.
A **normal** entry carries a command, and what a command means is up to the application.

Felix's command for a shard is one record, with a few optional facts about it.
The codec turns each into a record kind:

| The entry | The record it is stored as |
| --- | --- |
| Blank | A generation-start record, whose payload repeats the generation |
| Membership | A membership record. The payload is Felix's own JSON layout of the voter sets and learners |
| A published record | A plain record |
| A record of an idempotent producer's batch | A record with a producer mark, as [Idempotent producers](../part4/idempotent-producers.md#the-sequences-live-in-the-log) described |
| A head trim | A trim record that names its floor |
| An atomic commit | A commit record |
| A consumer group's write | A group record |
| One record of a conditional batch | A conditional piece, naming its place in the batch |
| A conditional publish that landed at the wrong offset | A generation-start record: a blank |

A conditional publish names the offset it expects, but only the leader's append knows the index the entry finally got.
So the decision is made there, from the command and its index alone: at the expected index the record is stored, and anywhere else a blank is stored in its place.
Followers copy what the leader stored.
The entry still takes its offset, and no reader ever sees a record at it.

We keep the membership payload in Felix's own layout and not openraft's, so an upgrade of the library cannot change bytes that are already on disk.

Blank, membership, trim and group records hold nothing a subscriber receives.
Each takes an offset, because the offset is the index.
That is where the `skipped_before` counts in [Subscribing](../part2/subscribing.md#how-a-subscriber-knows-it-missed-something) come from.

### The one place a log is cut on purpose

Part 3 rested on a rule: records are never rewritten, and a log only grows at its end.
Raft needs one exception.

A leader can write entries that never reach a majority.
If it then loses its leadership, the next leader's log may hold different entries at the same indexes.
When the old leader follows the new one, openraft tells its log to **truncate**: drop everything after a given entry, so the new leader's entries can go there.

```mermaid
flowchart LR
    subgraph before["a follower's log, before"]
        a1["40<br/>term 7"] --> a2["41<br/>term 7"] --> a3["42<br/>term 7<br/>never committed"]
    end
    subgraph after["after the leader of term 8 appends"]
        b1["40<br/>term 7"] --> b2["41<br/>term 7"] --> b3["42<br/>term 8"]
    end
    before -->|"truncate after 41,<br/>then append"| after
```

<p class="figure-caption">A truncation. Offset 42 held an entry that only its old leader ever counted, and now holds the new leader's.</p>

This is safe only for entries that were never committed, and the adapter does not take openraft's word for it.

- The log refuses a cut below its own commit offset.
- The caller names the last entry to keep by index and term. If the log holds another term's entry at that index, the caller is not describing this log, and the cut is refused.
- The cut is on disk before the call returns, newest segment first. A crash part way leaves a longer log, never a gap.
- The cut waits for every append still waiting on a flush. A flush that came back to find its entries gone would report the append as failed, and openraft stops a member whose log fails.

A truncated entry was never committed.
A publisher on `Leader` consistency may still have been answered for one, which is the loss that level documents.
[Terms, leases and fences](terms-leases-and-fences.md) covers when a leader may answer alone.

### The vote and the saved commit

Two facts about a member are not in its segments.

The first is the vote: which candidate the member voted for, in which term.
A member that forgot its vote could vote twice in one term and help elect two leaders.
So we keep the vote in a small file beside the segments, `ballot`, which is synced before openraft is told it is saved.
No answer to a vote request leaves the member until then.
The file holds the generation, the leader's member id, and whether that leader was elected by a majority.
A saved vote only moves forward: to a higher term, or from "voted for" to "elected" within one.
Anything else is refused with nothing written.

The second is the saved commit, how far the member knew the log was committed.
It matters less, because Raft can always work the commit out again from a majority, and a member that restarts with an older value only applies a little later.
So the adapter does not wait for it: the commit is written behind the call, at most once a second, and at shutdown.
After a crash the value read back may be behind, and never ahead.

The term is saved beside the commit's offset.
On the next open, a saved commit whose index now holds another term's entry is dropped, and one past the end of the log is lowered.

The saved commit does one more job.
A head trim is an entry, and an uncommitted entry may still be truncated.
So a trim's floor takes effect only when the log's commit passes the trim's own record.
[Retention and trimming](../part3/retention-and-trimming.md#the-trim-hides-and-every-member-agrees) relied on this: every member hides the same records, at the same entry.

### Written, then flushed

openraft calls `append` with a run of entries and a **callback**.
The call returns once the entries are written and readable.
The callback fires later, and firing it is how a member says "I hold these".
A follower's answer to its leader, a vote, and the leader's count of itself all rest on it.

[Making it durable](../part2/making-it-durable.md#what-raft-counts) gave the publisher's view of this.
This is the member's.

```mermaid
sequenceDiagram
    participant R as openraft
    participant A as RaftLog
    participant D as DiskLog
    R->>A: append(entries, callback)
    A->>D: write the records, in order
    D-->>A: written, and readable
    Note over A: the written position moves
    A-->>R: returns
    Note over A,D: on_commit: the flush task waits for the fsync
    D-->>A: a flush covers the entries
    Note over A: the flushed position moves
    A-->>R: callback
```

<p class="figure-caption">One append on a broker that fsyncs on commit. A relaxed broker fires the callback at the write, and moves the flushed position when its next flush comes.</p>

The adapter keeps two positions for each log, each an index and a term.
**Written** moves as soon as the records are in the log, before any fsync.
**Flushed** moves once they are on the device.

On a broker that fsyncs on commit, the callback waits for the flush.
What Raft counts is then on a majority of devices.

On a relaxed broker the callback fires at the write.
Raft counts an entry a power cut could still take, which is safe only because such a broker's copies come back as new members after a machine crash.
The adapter checks this when it is built.
It refuses to open a relaxed log on a data directory that would not rotate after a crash.
[Storage and copy identity](storage-and-copy-identity.md) covers the rotation.

In both modes the flush is shared.
Appends that must wait put their callback on the log's **flush queue**, and one task per log serves it.
The task takes everything queued, waits once for the newest append, and then answers every append before it, in order. A flush covers a prefix of the file, so the newest being durable means the rest are.
An append with nothing to wait for fires its callback before it returns, but only when the queue is empty, so no callback overtakes an earlier one.

One more check sits in front of every write, so that no offset is given out twice if the group is ever re-formed.
Each copy keeps a **reservation**, a synced file naming the highest index it may count.
An append raises it before it writes, which means the file says how far any copy could have counted.
[Re-forming a group](re-forming-a-group.md) covers how it is used.

Replication reads an entry moments after it is appended.
So the adapter keeps the newest entries in memory, as the bytes the appender handed in, and a read among them touches no segment.

Every call openraft makes into the log runs on the member's own task, and while one runs the member sends no heartbeat and takes no write.
So the adapter times them, and counts each that takes longer than a heartbeat in `felix_storage_raft_log_slow_calls_total`, labelled by call.

### What "apply" means when the log is the data

In most Raft systems the state machine is where the data lives.
A key-value store's log holds commands, and applying a command changes the map.

A stream shard has no such map.
Its state is its log, and a committed entry is already in it, so when openraft applies a run of entries, the state machine does little:

- It records the last applied entry, which openraft asks for at startup.
- It keeps the membership in force, taken from the membership entries.
- It folds each consumer group's write into the shard's group table, so every member holds the same claims and cursors.
- It moves the member's **commit table**: how far this member knows the log is committed, and where each term starts.

The commit table is what the rest of the broker waits on.
A publisher waiting for its commit is woken by it, and a reader's bound is read from it.
[Reading safely](reading-safely.md) covers the bound.

Three things are derived from the log by the storage engine itself, and are not the state machine's work.
Producer state comes from the producer marks in the records.
A head trim's floor comes from the trim record, once the commit passes it.
Delivery to subscribers is the broker's: the leader delivers the publisher's own batch from memory once it is committed, as [Fanout](../part2/fanout.md) showed, and nothing is decoded in apply for it.

Apply has two rules.
It never skips an entry it cannot read: a group entry that does not decode stops the member.
A member that skipped would hold a table unlike the others'.
And it answers each run of entries only after the commit table has moved, so a publisher woken by its answer finds its commit already there.

A cache shard uses the same log and a different fold.
Its entries are applied to the in-memory table that [One kind of log, many semantics](../part1/one-log.md#caches-a-log-of-their-own-folded-into-a-table) described.

All of this state is in memory.
A member that restarts begins from its stored snapshot and applies the log above it again.
[Snapshots and catching up](snapshots-and-catching-up.md) covers what a snapshot holds.

A member's files all sit in its shard's directory: the segments, `ballot`, the saved commit in `replica`, and a handful named `raft-`.
[Files on disk](../appendices/files-on-disk.md#a-shards-directory) lists each one.

## The code

### The types every shard group shares

openraft is generic over one type that names all the others.
This is Felix's, in `crates/server/felix-replication/src/raft/types.rs`:

<!-- expect-end: ); -->
<!-- expect: openraft::declare_raft_types!( -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/types.rs:567:578}}
```

Listing: The openraft type configuration for every shard's group.

What to notice:

- `D = Command` is one record of a shard. `R = Applied` is what applying it answers, and it is an empty struct: a shard's state is its log, so there is nothing to say.
- `NodeId = MemberId` is a broker's name and a copy id. A copy that lost its directory comes back with a new id, as a member Raft has never seen.
- `LeaderId` is openraft's standard one, which allows one leader per term. The adapter depends on that: a record's header has room for a term and no room for a node.
- `Membership` is Felix's own type. It wraps openraft's voter sets and adds a version, which [Leadership, membership and moves](leadership-membership-and-moves.md) uses.

### An entry becomes a record

This is the heart of `record_from_entry`, in `crates/server/felix-storage/src/raft_log/codec.rs`:

<!-- expect-end: }; -->
<!-- expect: let record = match &entry.payload { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/raft_log/codec.rs:131:152}}
```

Listing: Each kind of entry is stored as a kind of record.

What to notice:

- The first arm is the conditional publish. `blank_at` is asked with the entry's final index, and a command that is off its offset is stored as a blank.
- The adapter itself picks the record kind for a blank and a membership entry. The codec only encodes the membership's payload, and a command it encodes as either kind is refused.
- `generation`, computed just above, is the term plus one. It goes in the record's header, not its payload, so the term of an entry can be read without decoding it.
- A trim is an ordinary command here. Its record sets the floor later, when the entry commits.

### A record with no term is no entry

Going the other way, this is `term_of`, in `crates/server/felix-storage/src/raft_log.rs`:

<!-- expect-end: } -->
<!-- expect: fn term_of(generation: Option<u64>, offset: Offset) -> io::Result<u64> { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/raft_log.rs:750:761}}
```

Listing: A record's generation gives its term, or the record is refused.

What to notice:

- `None` is a record from a segment that keeps no generation. `term_of_generation` returns nothing for generation zero, the unknown writer.
- Both are errors. Neither is quietly read as term 0, which is a real term: openraft writes its first entry there.

### Firing the callback in order

This is the end of the adapter's `append`, in `crates/server/felix-storage/src/raft_log/writer.rs`, on a broker that fsyncs on commit:

<!-- expect-end: Ok(()) -->
<!-- expect: // Fired here only when no earlier callback is still to come, so -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/raft_log/writer.rs:399:420}}
```

Listing: An append's callback fires now if nothing is ahead of it, and otherwise joins the flush queue.

What to notice:

- `commit_now` answers at once when a flush has already covered the append. It is tried only when the queue is empty, so callbacks keep the order of their appends.
- `done` raises the flushed position before it calls openraft. Anything woken by the callback finds the position already moved.
- A failed flush reaches openraft through the callback. openraft treats that as fatal for the member, which is the right reading of a failed fsync: [When a flush fails](../part3/when-a-flush-fails.md) explained why.

## What goes wrong if you get this wrong

**A Raft log beside the data.**
Every record would be written twice, once as an entry and once as a record.
Two files would each need recovery, and a crash between them would leave one ahead of the other.
With one log, there is nothing to reconcile.

**Reading an unknown writer as term 0.**
A record with no generation would become an entry of the first term.
A member holding it would describe its log to a candidate with a term nobody wrote, and Raft's vote compares exactly that.

**Firing the callback before the write is safe to count.**
On a broker that fsyncs on commit, a callback fired at the write would let a follower answer for an entry a power cut can take.
The entry could then commit on fewer than a majority of devices.

**Cutting below the commit.**
A truncation that removed a committed entry would remove a record a publisher was told is stored, on a member that may be the next leader.

**Skipping an entry in apply.**
One member's group table would differ from the others'.
A record would be claimed on one broker and owed on another, and which one a worker saw would depend on who led.

## Proving it

The adapter's tests are in `crates/server/felix-storage/src/raft_log/tests.rs` and the directory beside it.
The storage crate builds the adapter only with its `raft` feature:

```sh
cargo test -p felix-storage --features raft --lib raft_log::
```

`an_append_keeps_each_entrys_term_and_kind` appends every kind of entry across two terms and reads them back, before and after a reopen.
`the_callback_waits_for_the_flush_and_readers_do_not` holds the flush and checks that the entries are readable while the callback has not fired.
`a_truncation_waits_for_the_callbacks_of_what_it_cuts` holds a flush and checks that a truncation does not cut under it.
`a_vote_only_moves_forward` covers the ballot's rule, and `a_trim_entry_applies_once_it_is_committed` the floor's.

The adapter also passes openraft's own storage test suite, in `raft_log/tests/suite.rs`.
That suite is the library's statement of what it expects from a log.

**Try breaking it.**
In `term_of`, read whatever generation a record has, so that the unknown writer becomes a term:

```rust,broken
Some(generation) => Ok(generation.saturating_sub(1)),
```

Before you run it, predict which term a record of unknown writer is now given.
Run the adapter's tests again.
One fails, `an_unknown_writer_is_never_a_term_zero_entry`.
The test appends a record with generation zero after a real entry, and expects every read of it to be an error.
It stops at the first, where it asked for the log's state and expected an error.
The panic message begins `state: LogState`, and prints the state it got instead.

The log now says its last entry is of term 0.
That is what the member would tell a candidate that asked for its vote.
Revert the change when you are done.

**What an operator would see.** Nothing. The member would open and vote. A record copied in by some path that did not know its writer would be counted as an entry of the first term.

## Further reading

- [Replication engine](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/replication-engine.md), "Raft log on the segment store": how each of openraft's storage calls maps onto the log. Parts of this page are out of date at this release.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Writing through openraft" and "Group runtime": the two signals from one append, and how a member is opened.
- [Felix durable segment format](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/storage-format.md): the record kinds, and each state file in a shard's directory.
- [openraft](https://github.com/databendlabs/openraft): the library, and the traits this chapter implements.

## What comes next

A member can now store entries, vote and apply.
Nothing yet says when it may serve a publish or answer alone.
[Terms, leases and fences](terms-leases-and-fences.md) covers how a leader opens its term, how long it may act without asking, and what stops it the moment it is replaced.
