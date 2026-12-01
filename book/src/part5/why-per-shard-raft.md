# Why per-shard Raft

> Why does each shard get its own Raft group?

*Terms used here:* [Raft](../appendices/glossary.md#raft), [Raft group](../appendices/glossary.md#raft-group), [openraft](../appendices/glossary.md#openraft), [term](../appendices/glossary.md#term), [lease](../appendices/glossary.md#lease), [placement](../appendices/glossary.md#placement), [control plane](../appendices/glossary.md#control-plane), [fleet feature](../appendices/glossary.md#fleet-feature), [relaxed broker](../appendices/glossary.md#relaxed-broker), [copy id](../appendices/glossary.md#copy-id), [re-form](../appendices/glossary.md#re-form), [membership change](../appendices/glossary.md#membership-change).

## The short answer

A shard is already the unit of everything else in Felix: one log, one order, one leader.
Giving it one Raft group makes it the unit of failure too.
A shard that loses its leader elects another by itself, with no help from the control plane and no effect on any other shard.

The cheaper designs either tie shards together or put a coordinator on the path of every failover.
A protocol written for the purpose would need its own rules for elections, fencing and membership, and its own models to check them.
Raft has those rules already, and they are among the most studied in the field.
The price is a Raft group for every shard copy a broker holds, and the earlier chapters of this part are how that price is paid.

## How it works

The chapters before this one said how a shard's Raft group works.
This one says why Felix is built that way, and what the choice costs.

### Four ways to replicate a sharded log

There are four designs a system like Felix could pick.
Each is in use somewhere, and each is a fair choice for some system.

```mermaid
flowchart TD
    Q["how many logs agree together?"] --> A["all of them:<br/>one group for the cluster"]
    Q --> B["a range of them:<br/>one group per broker set"]
    Q --> C["none: a coordinator grants leases,<br/>leaders ship their logs"]
    Q --> D["each alone:<br/>one group per shard"]
    A --> A1["one order and one leader<br/>for every write"]
    B --> B1["few groups, but shards<br/>share fate and moves"]
    C --> C1["cheap per shard, but failover<br/>waits on the coordinator"]
    D --> D1["independent shards,<br/>thousands of groups"]
```

<p class="figure-caption">Four ways to keep the copies of many logs in agreement, and the main consequence of each.</p>

**One group for the whole cluster.**
Every write, to any shard, is an entry in one Raft log.
This is the simplest to reason about, and it gives one order across every shard for free.
It also gives one leader for every write.
[The kind of system Felix is](../part1/distributed-systems-primer.md#shards-spreading-the-work) said why Felix has shards at all: one log can go no faster than the one machine that decides its order.
A single group puts that limit back.
Felix's control plane does run as one group, because its metadata is small and wants one order.
A stream's records do not.

**One group per set of brokers.**
Shards are bundled, and each bundle shares a Raft log.
A broker then carries a handful of groups, however many shards it holds, so timers and heartbeats cost little.
The bundle is also the unit of everything Raft does.
Its shards share a leader, so one busy shard's leader carries the others.
They share a log, so one shard's retention cannot purge it while another's still needs it.
And they fail together: a bundle without a majority takes every shard in it down.
Moving one shard means carrying its records out of one bundle's log and into another's.

**Leases from a coordinator, and log shipping.**
No consensus runs for the shards at all.
A coordinator, itself replicated, names each shard's leader and gives it a lease.
The leader ships its log to the followers and counts their answers.
Per shard this is cheap: no election timers, and one round of messages for each write.
It has two costs.
A new leader needs a lease, and only the coordinator grants one, so a shard whose leader fails waits on the coordinator.
And every rule that Raft would supply has to be written for the purpose: how a leader is chosen, how an old one is stopped, how a copy that may have lost data is treated, and how the set of copies changes.
Each of those rules needs its own argument for why it is safe, and its own model to check the argument.

**One group per shard.**
Each shard's copies run Raft among themselves.
Nothing is shared between shards, so nothing one shard does can hold up another.
The cost is the number of groups: a broker holds a Raft member for every shard copy it holds, and that can be thousands.

### Why a group per shard

Five reasons, in the order they mattered.

**A shard's trouble stays its own.**
A group is three or five members, and its failures are counted in those members alone.
A shard whose leader's disk fills, whose follower lags, or whose majority is lost does not slow, stall or stop any other shard.
[What Felix is for](../part1/what-felix-is-for.md#what-felix-optimizes-for) made isolation a goal for subscribers and tenants.
This is the same goal, applied to replication.

**Failover does not need the control plane.**
The members elect a leader among themselves.
[The control plane](the-control-plane.md) decides where a shard's copies live and which broker it would like to lead, and nothing more.
When it is down, shards still replace a leader that fails.
Felix's release gate has a criterion for exactly this: a leader crash while the control plane is down must still fail over and keep serving.

**The hard rules are someone else's, and well checked.**
Electing a leader, stopping an old one, and changing a group's members without losing an acknowledged write are the three places a replication protocol goes wrong.
Raft has a rule for each: the vote, the term, and joint consensus.
They have a published proof, years of use, and in openraft an implementation Felix did not have to write.
What Felix adds around Raft is small enough to list, and each item has a chapter: member identity in [Storage and copy identity](storage-and-copy-identity.md), the lease check and write fence in [Terms, leases and fences](terms-leases-and-fences.md), and the operator command in [Re-forming a group](re-forming-a-group.md).

**The log was already a Raft log.**
A Felix record has an offset, and since format version 9 it carries the term of the leader that wrote it.
[A Raft group on the segment store](a-raft-group-on-the-segment-store.md) showed that this is all a Raft entry needs.
The offset is the index, the generation gives the term, and the record is the entry, with nothing added.
So a group per shard needs no second log beside the stream's, and no second write for each record.

**Per-shard order is all Felix promises.**
Felix never promised an order between two shards, or a write that is atomic across two logs.
[One kind of log, many semantics](../part1/one-log.md#what-logs-share-and-what-they-do-not) drew that boundary before any replication was discussed.
A design that agrees on one shard at a time gives up nothing Felix offers.

### What it costs, and how each cost is paid

No design here is free.
These are the costs of a group per shard, each with the chapter that deals with it.

| The cost | How Felix pays it |
| --- | --- |
| A Raft member, with timers and heartbeats, for every shard copy on a broker | One timer per broker ticks only the groups that are due, idle groups heartbeat less often, and heartbeats to one peer travel as one message. See [Thousands of groups per broker](thousands-of-groups.md). |
| No order, and no atomic write, across shards | Not paid. Felix does not offer either, and the routing key decides what stays in order. See [Keys and shards](../part1/keys-and-shards.md). |
| Every acknowledged `Quorum` write needs a majority | A replication factor of 2 buys no availability, as [The kind of system Felix is](../part1/distributed-systems-primer.md#majorities-and-what-they-tolerate) said. Run 3, or 5. |
| Committing before the fsync, on a relaxed broker, is unsafe on its own | A copy that may have lost counted entries comes back under a new copy id that has never voted. See [Storage and copy identity](storage-and-copy-identity.md). |
| A group that loses its majority cannot elect, and stops | An operator re-forms it, with a plan that says what could be lost. Nothing does this automatically, except for a shard with one copy. See [Re-forming a group](re-forming-a-group.md). |
| A new group has to elect before it serves | A new stream is not writable for the moment its groups take to elect. |

The first row is the one that decides whether the design is practical.
Systems that run a consensus group per range or per region met the same problem, and found the same two answers: send heartbeats together, and do less for groups that are idle.
Felix does both.

### The decisions that follow

Choosing a group per shard left a set of smaller choices.
Each was made on safety first and speed second, and each is written down in Felix's design documents with what it costs.

| Decision | The alternative | Why |
| --- | --- | --- |
| Use openraft, pinned to an exact version, never a fork | Write Raft in Felix | The point of choosing Raft is not to own election, fencing and membership rules. Changes Felix needed went upstream. |
| The record is the Raft entry | A Raft log beside the stream's log | One log means one write and one fsync per record, and recovery has one thing to trust. |
| The leader's entries go through openraft | Append first, then tell Raft what is already on disk | openraft appends its own entries. Handing it the batch keeps one owner for the log's tail. [Claiming a place in line](../part2/claiming-a-place-in-line.md) is the result. |
| A leader opens when the blank entry of its term commits | Open as soon as its vote is won | Until that commit, a leader does not know its commit index and holds no lease. A write taken earlier would wait for the blank entry anyway. |
| Readers get only committed records, on `Leader` streams too | Deliver from the leader's own log | A leader that lost its group could deliver records the next leader then writes over at the same offsets. Delivering only what is committed removes that case outright. A `Leader` publisher is still answered early, under the lease. |
| `Quorum` reads confirm with a read-index round | Trust the leader's lease for reads | A round needs no assumption about clocks. See [Reading safely](reading-safely.md). |
| Commit on a written majority, on relaxed brokers, behind a fleet feature | Always wait for a flushed majority | It gives `periodic` its speed back. It is safe only with copy identity, so a cluster turns it on only when every broker has both. See [Making it durable](../part2/making-it-durable.md#what-raft-counts). |
| Leaders follow placement | The control plane appoints the leader | An appointed leader puts the control plane on the failover path. A preferred one is a hint the group acts on when it is safe. See [Leadership, membership and moves](leadership-membership-and-moves.md). |
| Membership changes by joint consensus, one member at a time | Swap the whole set at once | Each step keeps a majority of the old set and of the new. A step that stalls leaves a group that still works. |
| A shard with one copy is a group of one | Keep single copies outside Raft, on a lease | One mechanism for every durable shard. A move is then a membership change, not a second code path. |
| Re-forming a group is an operator command | Re-form automatically when a majority is gone | A re-form can lose acknowledged records. That should be a decision someone made, with the loss stated first. |

### What is still open

Some questions were settled for this release by putting them off.
These are the ones a reader should know about, as they stand at the release this edition describes.

- **Idle groups do not sleep.** An idle group still heartbeats, less often than a busy one. Putting idle groups fully to sleep was designed, modelled and deferred. It comes back only if the cost of ticking idle groups proves too high.
- **Raft lease reads are off.** A read that must be current runs a read-index round. Reading on the lease alone would save the round, and was left out because the round is safe without any clock assumption.
- **Some loss is accepted, and named.** After a majority of a group's disks is lost or restored at once, a re-form starts from the last commit position the control plane was told. Offsets acknowledged since that report, a short interval, can be given out again. Closing that gap would put the control plane on the write path.
- **One shard directory restored on its own is unsupported.** A directory rolled back by less than a second, under a running broker, can escape the checks that catch a whole data root restored. [Recovery](../part3/recovery.md) already said never to restore one shard's directory alone, and this is why.
- **An in-memory stream is not a Raft group.** It has no log to agree on. It keeps one owner, placed by the control plane, and loses its records with that owner.

## The code

A design chapter has little code of its own.
These three excerpts are where the decisions above show most plainly.

### The control plane gives a set, not a leader

This is everything the control plane tells the replication engine about a shard.
It is in `crates/server/felix-replication/src/engine.rs`:

<!-- expect-end: } -->
<!-- expect: /// The brokers the control plane placed a shard on, by node id. -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/engine.rs:86:91}}
```

Listing: A placement is a list of brokers. It names no leader and no term.

There is no leader field and no generation.
The engine takes the list and moves the group's membership toward it.
Who leads is the group's own business, which is what keeps the control plane off the failover path.

### What the broker asks of replication

The `Engine` trait, in the same file, is the whole boundary between the broker and a shard's replication.
This is its first method:

<!-- expect-end: ) -> impl Future<Output = anyhow::Result<()>> + Send; -->
<!-- expect: /// Wait until the batch in `outcome`, written at `generation`, is -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/engine.rs:102:116}}
```

Listing: `Engine::await_commit`: the one thing a durable write waits on.

What to notice:

- The broker asks one question: is this batch held by enough copies that no later leader can lose it? How the engine knows is not the broker's concern.
- The batch is named with the `generation` it was written at. A commit counts only under the term that wrote the batch, which is Raft's own rule.
- The doc comment says what an error means: the broker cannot say the batch is committed, not that the batch is lost. That sentence is where every unknown outcome in this book starts.

The trait has six other methods: one for answering a `Leader` write early, two for how far a reader may see, one to confirm a read, one for a new placement, and one for a peer's message.
That is the whole surface.
Everything else in this part is behind it.

### A commit counts only in the term that wrote it

This is how the Raft engine answers that wait.
It is the first arm of the `select!` in `committed`, in `crates/server/felix-replication/src/raft/commit.rs`.
`at` is the term of the entry that was applied at the batch's offset:

<!-- expect-end: }, -->
<!-- expect: at = reached => match at { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/commit.rs:404:409}}
```

Listing: The batch is committed only if the entry applied at its offset is of the term that wrote it.

What to notice:

- The commit index passing the offset is not enough. A leader deposed before its entry reached a majority has that offset taken by the next leader's entry.
- An entry of another term at the offset means this batch was replaced. The wait ends with an error, which the publisher sees as an unknown outcome.
- This is Raft's rule, not one Felix had to invent or prove: an entry is identified by its index and its term together.

## What goes wrong if you get this wrong

**One group for everything.**
Every publish in the cluster would wait on one leader and one log.
Adding brokers would add copies, and no throughput.
One slow disk under that leader would slow every stream of every tenant.

**Shards that share a group.**
A hot shard and a quiet one in the same bundle share a leader, a log and a fate.
The quiet shard's writes queue behind the hot one's, and a bundle that loses its majority stops both.
The isolation Felix promises its tenants would hold at the queue and fail at the disk.

**A coordinator on the failover path.**
When the coordinator is unreachable, a shard whose leader fails has nobody to name the next one.
The data is intact on two brokers, and neither may serve it.
An outage of the metadata service becomes an outage of the data.

**Re-forming automatically.**
A group that re-forms itself whenever it cannot find a majority will, sooner or later, do it during a network partition.
The side that re-formed and the side that did not would then both hold a log for the same shard.
Raft stops instead, and Felix leaves the decision to a person.

## Proving it

A design is justified by evidence that it holds, and that it costs no more than it should.
Felix wrote down what that evidence had to be before any of it existed.

**The gate.**
Felix's `docs/replication-engine.md` lists the criteria its replication has to meet.
There must be no correctness violation in the simulator, the history checker or the cluster tests.
Throughput and p99 latency must stay within stated bounds in every measured cell, and so must failover time.
Failover must work with the control plane down.
A broker must carry 5,000 idle members.
`docs/release-gate.md` turns each into runs with pass conditions, and states the rule that matters most: a failure is fixed in the engine, and is not written up as a limit.

**The performance matrix.**
`docs/perf-raft-parity.md` describes the cells: latency and throughput at each consistency and fsync setting, failover, fanout, the Kafka and MQTT front ends, and a throughput cell with 2,000 idle groups on the same brokers.
*Measuring performance honestly*, in Part 9, covers how to read such numbers.

**The models.**
`docs/formal/` holds a TLA+ model for each rule Felix adds around Raft, among them `FelixRaft`, `FelixRaftLease`, `FelixRaftWritten`, `FelixRaftIdentity`, `FelixRaftMembership` and `FelixRaftReform`.
Several configurations are expected to fail.
They pin the accepted losses listed above, so that a change which made one worse, or quietly fixed one, would be noticed.
*TLA+ models*, in Part 9, explains what such a model checks.

**The simulator.**
Felix's deterministic simulator runs Raft groups through power loss, with modes named `raft-power-loss`, `raft-relaxed-power-loss`, `raft-majority-cut` and `raft-majority-cut-relaxed`.
*Deterministic simulation*, in Part 9, covers how it works.

One of the reasons above has a unit test short enough to break: the rule in the last listing.
The commit wait's tests are in `crates/server/felix-replication/src/raft/tests/commit.rs`:

```sh
cargo test -p felix-replication --features raft --lib raft::tests::commit::
```

`a_commit_wait_is_answered_by_the_apply_that_reaches_it` starts four waits for batches written in term 2.
It applies entries of term 2 at the first two offsets and entries of term 3 at the last two.
It expects the first two waits to succeed and the last two to be refused.
`a_write_whose_index_commits_under_another_term_is_refused` shows the same thing on a running group: a leader is cut off, the next leader's entry takes the offset, and the first leader's wait must not succeed.

**Try breaking it.**
In `committed`, let an entry of any later term count as the batch's commit:

```rust,broken
Some(TermAt::Term(at)) if at >= term => Ok(()),
```

Before you run it, predict what a publisher is told when another leader's record takes its batch's offset.

Run the tests again.
`a_commit_wait_is_answered_by_the_apply_that_reaches_it` fails where it expects a refusal:

```text
not an unknown outcome: Ok(())
```

`a_write_whose_index_commits_under_another_term_is_refused` and `a_closed_terms_write_the_new_leader_truncates_is_not_acked` fail the same way: three in all.
The publisher is told its batch is committed, and the record at that offset is another leader's.
An acknowledged write is gone, and nothing reported an error.
With Raft, the rule that prevents this is one comparison.
Revert the change when you are done.

**What an operator would see.** Nothing on the brokers. After a failover, some acknowledged records would be missing from their streams, with other records at their offsets.

## Further reading

- [The replication engine interface](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/replication-engine.md): the boundary between the broker and replication, the decisions with what each costs, and the gate. Parts of this document are out of date at this release.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Summary", "What changes for the rest of the broker" and "Questions": the engine's design record, with each open question and how it was settled.
- [The release gate](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/release-gate.md) and [the performance matrix](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/perf-raft-parity.md): what has to be proven, and how it is measured.
- [Correctness evidence](https://docs.getfelix.dev/architecture/correctness-evidence/): what is checked, how much runs, and what it caught.
- [In Search of an Understandable Consensus Algorithm](https://raft.github.io/raft.pdf): the Raft paper. Section 6 covers joint consensus.

## What comes next

This is the end of Part 5, which built a shard's replication up from one log to a group of brokers that agree on it.
Part 6, [Projections](../part6/index.md), returns to what is read from those logs: caches, queues, counters and atomic commits, each as one more reading of a replicated log.
