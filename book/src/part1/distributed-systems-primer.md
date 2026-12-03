# The kind of system Felix is

> What kind of distributed system is Felix, and which ideas from the field does the book lean on?

*Terms used here:* [stream](../appendices/glossary.md#stream), [offset](../appendices/glossary.md#offset), [broker](../appendices/glossary.md#broker), [control plane](../appendices/glossary.md#control-plane), [routing key](../appendices/glossary.md#routing-key).

## The short answer

Felix is a sharded, replicated log.
Each shard is its own totally ordered log, kept on a few brokers by its own Raft group.
A write is safe once a majority of that group holds it, so a group of at least three survives losing any one broker.

## How it works

This chapter is a primer on the basics.
It names the ideas the rest of the book uses and says what each means in Felix, and each section points to where the book covers it in depth.
If you know Raft well, skim the headings and read "The code".

### Why a log

A log is a sequence of records that only grows at the end.
Every record gets the next offset, and nothing is rewritten.

That shape leaves replication with one thing to agree on.
If two machines start empty and apply the same records in the same order, they end in the same state, so keeping copies identical reduces to agreeing on the order of the records.
This idea is called state machine replication.

```mermaid
flowchart LR
    LOG["log<br/>0: put a = 1<br/>1: put b = 2<br/>2: put a = 3"]
    LOG -->|"apply 0, 1, 2 in order"| M1["copy 1<br/>a = 3, b = 2"]
    LOG -->|"apply 0, 1, 2 in order"| M2["copy 2<br/>a = 3, b = 2"]
```

<p class="figure-caption">Two copies that apply the same records in the same order end in the same state.</p>

Felix stores everything this way, so streams, caches and queues all inherit whatever replication gives the log engine.
[One kind of log, many semantics](one-log.md) shows that streams, caches and queues are all readings of logs of this kind.

### Shards: spreading the work

A stream kept as a single log can go no faster than one machine, because one log has one order and one order needs one machine deciding it.
That machine appends every record, writes it to disk, sends it to the other copies and delivers it to subscribers.

We shard to remove that limit.
A stream is created with a **shard count**, and each shard is an independent log with its own offsets.
The shards are spread across the cluster, so each broker leads some of them and does that work only for those.
A stream with more shards on more brokers spreads the load further.
No single machine has to carry the whole stream.

A record finds its shard in two steps.
First the routing key picks the shard: the publisher gives each record a key, such as a customer or device id, and Felix hashes it and maps the hash onto the stream's shard count.
Then placement picks the brokers: the control plane places each shard's copies on brokers and spreads them evenly, and one copy, the shard's leader, takes the shard's writes, as the next sections explain.

```mermaid
flowchart LR
    K["routing key<br/>device-42"] -->|"hash, mapped onto 4 shards"| S2["shard 2"]
    S0["shard 0"] -->|"leader"| BA["broker A"]
    S1["shard 1"] -->|"leader"| BB["broker B"]
    S2 -->|"leader"| BC["broker C"]
    S3["shard 3"] -->|"leader"| BA
```

<p class="figure-caption">A stream with 4 shards. The key picks shard 2, and broker C leads it.</p>

The hash is deterministic and is defined once, in the wire protocol crate, so every broker and every client computes the same shard for the same key.
Records with one key always land in one shard.

Sharding spreads the load only as well as the keys spread it.
A publish with no routing key always goes to shard 0, so a stream published to without keys runs on one shard, however many it has.
One very busy key is the same problem on a smaller scale, because all its records share one shard and one leader.

The other cost is order, which exists only within a shard.
Two records with the same key share a shard, so they have a definite order.
Two records in different shards have none, because they are in different logs.
When you choose the routing key, you are choosing what has to stay in order.

[Keys and shards](keys-and-shards.md), the next chapter, shows the hash and the two ways Felix maps it onto a shard count.

### Replicas and leaders

Each shard is kept on several brokers, its **replica set**.
At any moment one of them is the **leader**.
The leader decides the order: it appends each new record and sends it to the others, the **followers**.
Clients write to the leader, and a broker that receives a write for a shard it does not lead forwards it.

The control plane decides which brokers hold a copy of each shard and names one of them as the shard's preferred leader, but it does not appoint that leader directly.
The copies elect a leader among themselves, and the elected leader hands leadership to the preferred broker once that is safe.
Elections need no control plane, so when it is down, the copies still replace a leader that fails.

### Raft: agreeing on the order

Raft is the protocol each shard's replica set runs to agree on its log.
Felix runs one Raft group per shard, using the openraft library, so a broker carries one Raft member for every shard copy it holds.

Raft divides time into numbered **terms**.
A term starts with an election, and at most one leader wins each term.
A candidate needs votes from a majority, and members only vote for a candidate whose log is at least as complete as their own.
Felix stores the term in each record as its **generation**, the term plus one.
It is the number that tells an old leader's writes from a new one's.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Follower
    Follower --> Candidate: hears no leader before its election timeout
    Candidate --> Leader: wins votes from a majority
    Candidate --> Follower: sees a leader or a higher term
    Leader --> Follower: sees a higher term, or hands leadership over
```

<p class="figure-caption">A Raft member's three roles, and what moves it between them.</p>

The leader appends an entry, Raft's word for one item in the log, and sends it to the followers.
An entry is **committed** once a majority of the voters hold it in the leader's current term.
A committed entry is permanent: any future leader must have it, because a future leader needs votes from a majority, and two majorities always share a member.

```mermaid
flowchart LR
    A["A<br/>holds the entry"] --- C
    B["B<br/>holds the entry"] --- C
    C["C<br/>holds the entry<br/>and votes"] --- D["D<br/>votes"]
    C --- E["E<br/>votes"]
```

<p class="figure-caption">A, B and C hold a committed entry, and C, D and E elect the next leader. C is in both majorities and votes only for a log as complete as its own, so the new leader has the entry.</p>

Raft also lets a leader hand over on purpose, by asking a caught-up follower to start an election it will win.
Felix uses this to move leadership to the broker placement prefers.
Felix waits until the preferred member and every other voter are caught up, so a handover never leaves the group short of a majority.
[Leadership, membership and moves](../part5/leadership-membership-and-moves.md), in Part 5, covers the rules and the pacing that stop it from churning.

A new leader's first act is to append a blank entry in its own term.
Felix stores it as the generation-start record.
Once that entry commits, the leader knows it holds every committed record, and only then does Felix let it serve.

```mermaid
sequenceDiagram
    participant C as Client
    participant L as Leader
    participant F1 as Follower 1
    participant F2 as Follower 2
    C->>L: publish
    L->>L: append at the next offset
    L->>F1: entry, term 7
    L->>F2: entry, term 7
    F1-->>L: written, term 7
    Note over L: leader + follower 1 = 2 of 3, a majority
    L-->>C: acknowledged
    F2-->>L: written, term 7 (later)
```

<p class="figure-caption">A Quorum publish in a group of three. The client is answered once two of the three copies have the record, the leader's included.</p>

### Majorities and what they tolerate

<div class="in-production">

**In production:** we recommend a replication factor of 3, across three zones, for data you cannot lose, and 5 if the stream must survive two brokers down at once. See [Replication factor and zones](https://docs.getfelix.dev/deployment/production/#replication-factor-and-zones).

**Why:** A majority of 3 is 2, so one copy can be lost and writes go on. A replication factor of 2 buys no availability for a `Quorum` stream, because its majority is both copies. A factor of 1 is a single disk, and losing it loses the shard.

</div>

A majority of `n` voters is more than half of them, so a group of three needs two and survives one failure, and a group of five needs three and survives two.
In general, `2f + 1` members survive `f` failures.

A group of one is its own majority, so it needs no network round, and it survives nothing.

### What an acknowledgement promises

An acknowledgement is the only promise Felix makes about a write, and what it promises depends on two separate settings.

The first, consistency, says how many copies hold the record.
A `Quorum` stream is acknowledged once a majority holds it.
A `Leader` stream is acknowledged from the leader's own log, which is faster and can lose recent records if the leader is lost.

The second, durability, says where the record is on each copy: in the page cache, which is the operating system's memory and is lost in a power cut, or flushed to the disk with fsync.
[Making it durable](../part2/making-it-durable.md), in Part 2, covers fsync policies and why one flush can serve many writers.

The two combine.
A `Quorum` record whose copies are not yet fsynced is lost only if a majority of the machines lose power before their next flush.

### Leases: acting without asking

<div class="in-production">

**In production:** run brokers on hosts that are never paused: no VM snapshots that include memory, and no live migration. Where that cannot be promised, set `FELIX_SHARD_RAFT_LEASE_MS=0` on every broker. See [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md).

**Why:** A lease is safe only if a process cannot sleep through the end of it and wake up still acting as leader. A paused host is exactly that case. With the lease set to 0, every `Leader` write waits for its commit, like a `Quorum` write. `Quorum` streams never rely on the lease.

</div>

A leader that answers reads or acknowledges `Leader` writes on its own must be sure it is still the leader, and asking a majority every time would cost a network round per operation.
A **lease** avoids that.

In Felix, a leader's lease is measured from the newest message a majority has answered.
While that is recent enough, no other member can have won an election, so the leader may act alone.
The lease is measured on each broker's monotonic clock, so disagreement between machines about the time of day does not matter.
What does matter is a broker that stops running for a while and then carries on, unaware that time has passed.
Felix checks whether its machine was suspended before it trusts a lease.
It cannot see a hypervisor pausing the whole VM, because every clock inside the VM stops with it, and that is the case the advice above is for.

### Fencing: stopping the old leader

The dangerous case is a leader that has been replaced and does not know it yet.
It may have been paused, or cut off from the network, while the others elected someone new.

**Fencing** makes sure its writes cannot land anyway.
In Raft, every entry carries the term it was written in, so a write from an old term cannot commit in a new one.
Followers also refuse messages from a term older than one they have seen.
Felix adds its own write fence around that: a shard is closed to writes the moment its member stops leading the term it opened.

```mermaid
sequenceDiagram
    participant L1 as Old leader, term 7
    participant F as Followers
    participant L2 as New leader, term 8
    Note over L1: paused
    F->>L2: votes, term 8
    L2->>F: entries, term 8
    Note over L1: resumes, still thinks it leads
    L1->>F: entry, term 7
    F-->>L1: refused: the term is 8
    Note over L1: steps down, and its write fence closes
```

<p class="figure-caption">A leader from an old term is refused, steps down and stops serving.</p>

[Terms, leases and fences](../part5/terms-leases-and-fences.md), in Part 5, covers leases and fences in Felix.

### The failure model

Every guarantee holds only under some assumptions, and these are ours.
A broker can die at any instruction, be killed, or be suspended and later resume.
It can be cut off from some peers while it keeps running, and links can be one-way or slow.
A power cut loses what was not fsynced, and can leave a torn record at the end of a file; [Recovery](../part3/recovery.md), in Part 3, covers what happens next.
We assume nodes do not lie: Raft tolerates crashes, not a broker that sends false answers, so brokers authenticate each other with mutual TLS so that only cluster members take part.

Under partition, we choose safety.
A leader cut off from its majority cannot commit, so `Quorum` writes on that side wait and then fail.
They are never acknowledged on the strength of a minority.

### An error is not a "no"

A write that fails after it reached the leader has an **unknown outcome**.
The record may already be on a majority, and may appear when the client reads.
Only a refusal before anything was written tells you the record does not exist.

This is true of every replicated system, and it is why Felix has [idempotent producers](../part4/idempotent-producers.md): a client can re-send a write whose answer it never got, and it lands once.

## The code

### Counting a majority

The majority rule is short enough to read in full.
This is the body of `majority_wrote` in `crates/server/felix-replication/src/raft/written.rs`.
It answers one question: has a majority of the voters written the entry the leader wrote at `at`?

<!-- expect-end: .all(|set| 2 * set.iter().filter(|member| wrote(member)).count() > set.len()) -->
<!-- expect: let wrote = |member: &MemberId| { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/written.rs:256:265}}
```

Listing: The body of `majority_wrote`: has a majority of the voters written the leader's entry?

What to notice:

- The leader counts itself (`member == me`). It wrote the entry, so it holds it.
- A follower counts only if its report names the leader's **term** and an index at or past the entry. A report at the same index in another term says nothing: that log may hold a different leader's entry at that position.
- `2 * count > set.len()` is "more than half", written without division so odd and even sizes need no special case.
- `voters` is a list of sets, and `.all(...)` needs a majority of each. When one voter is swapped for another, Raft runs for a while with two voter sets at once, the old and the new, and a write must be safe under both.
  Adding or removing one voter needs only one set.
- A member that has said nothing counts as having written nothing.

## What goes wrong if you get this wrong

Counting a report from another term is the mistake that section 5.4.2 of the Raft paper, Diego Ongaro and John Ousterhout's [In Search of an Understandable Consensus Algorithm](https://raft.github.io/raft.pdf), warns against.
Suppose a follower says "I have index 20" but that index came from an earlier leader in an earlier term.
The current leader's entry at index 9 may not be in that follower's log at all.
The earlier leader could have written something else there.
Counting it could declare an entry committed that only a minority holds.
A new leader elected from the others would not have it, and an acknowledged write would vanish.

Counting a majority wrongly fails the same way.
With too low a bar, a leader acknowledges writes that a later election can lose.
With too high a bar, a group that has lost one member stops accepting writes.
The cluster then loses the fault tolerance it was built for.

## Proving it

The unit tests for the count are in `crates/server/felix-replication/src/raft/tests/written.rs`.
The Raft code sits behind the crate's `raft` cargo feature, which the broker turns on by default, so the command names it:

```sh
cargo test -p felix-replication --features raft --lib raft::tests::written::
```

**Try breaking it.**
In `majority_wrote`, delete the term check so that any report at or past the index counts:

```rust,broken
from == member && point.index >= at.index
```

Before you run it, predict which reports the leader will now count that it should not.
Run the tests again.
Four fail.
The plainest is `a_report_at_another_term_is_not_counted`.
It gives the leader reports at index 20 from terms 2 and 4.
It expects them not to make a majority for an entry of term 3.
Two others, `a_report_at_another_term_does_not_end_the_wait` and `a_report_from_another_term_does_not_make_a_majority`, show the same mistake ending a publisher's wait early.
The fourth, `a_relaxed_leader_counts_only_reports_of_its_term`, shows it on a running group: a leader cut off from its followers acknowledges a write on their reports from another term.
Revert the change when you are done.

The lease rules have a TLA+ model, `docs/formal/FelixRaftLease.tla`, and [TLA+ models](../part9/tla-models.md), in Part 9, explains what such models check.

## Operating notes

### Choosing a routing key and a shard count

<div class="in-production">

**In production:** key by what must stay in order, such as an order id or a device id.
Choose a key with many distinct values. Give a stream at least as many shards as brokers you expect to lead it, and a few times that to leave room to grow. Use one shard only when you need total order. See [Sharding](https://docs.getfelix.dev/features/sharding/).

**Why:** A stream's shard count is fixed when the stream is created, so it has to fit the stream's future. A key spreads load only as well as its busiest value.
If one device writes half the records, its shard does half the work, however many shards there are.

</div>

### Durability for data you cannot lose

<div class="in-production">

**In production:** for data you cannot lose, declare the stream `Quorum` and set `FELIX_DURABLE_FSYNC_MODE=on_commit` on every broker. This is Felix's [production default](https://docs.getfelix.dev/deployment/choosing-a-configuration/#production-default).

**Why:** A `Quorum` acknowledgement means a majority of the copies hold the record, so it survives losing the leader, its machine or its disk. `on_commit` makes every acknowledged record reach the device before the answer, so a power cut loses nothing that was acknowledged. Concurrent publishes share one flush, which keeps the cost down.

</div>

### Retrying safely

<div class="in-production">

**In production:** publish through an idempotent producer wherever a retry could land twice. See [Resilient clients](https://docs.getfelix.dev/clients/resilient-clients/).

**Why:** A publish that times out waiting for its majority has an unknown outcome, not a failed one. An idempotent producer numbers its batches, so the shard's leader recognises a re-sent batch and does not append it again.

</div>

## Further reading

- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md): the design of Felix's Raft engine, including leases, the write fence and acknowledgement.
- [Semantics](https://docs.getfelix.dev/architecture/semantics/): exactly what an acknowledgement promises, and where each guarantee stops.
- [In Search of an Understandable Consensus Algorithm](https://raft.github.io/raft.pdf), by Diego Ongaro and John Ousterhout (2014): the paper that defined Raft. Section 5.4 explains why a leader counts only entries of its own term.

## What comes next

[Keys and shards](keys-and-shards.md) looks closely at how a key picks its shard, and at the mapping that would let a stream grow while moving few keys.
