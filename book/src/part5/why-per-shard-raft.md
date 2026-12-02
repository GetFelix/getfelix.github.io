# Why per-shard Raft

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 1 lines here rest on the mechanism it replaces. Also felix #3361 (an in-memory stream shard becomes a one-member Raft group over a log held in memory; its control-plane-assigned owner, lease and generation go): about 1 lines here rest on an in-memory shard having no log and one placed owner. The issue does not say whether such a stream gains offsets. All are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> Why does each shard get its own Raft group?

*Terms used here:* [Raft](../appendices/glossary.md#raft), [Raft group](../appendices/glossary.md#raft-group), [openraft](../appendices/glossary.md#openraft), [term](../appendices/glossary.md#term), [lease](../appendices/glossary.md#lease), [placement](../appendices/glossary.md#placement), [control plane](../appendices/glossary.md#control-plane), [fleet feature](../appendices/glossary.md#fleet-feature), [relaxed broker](../appendices/glossary.md#relaxed-broker), [copy id](../appendices/glossary.md#copy-id), [re-form](../appendices/glossary.md#re-form), [membership change](../appendices/glossary.md#membership-change).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). Felix 0.8.0 will run each shard of an in-memory stream as a Raft group of one member, over a log held in memory. Today such a shard has no log, and one owner placed by the control plane ([#3361](https://github.com/GetFelix/felix/issues/3361)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

A shard is already the unit of everything else in Felix: one log, one order, one leader.
Giving it one Raft group makes it the unit of failure too.
A shard that loses its leader elects another by itself, with no help from the control plane and no effect on any other shard.

Cheaper designs tie shards together, or put a coordinator on every failover's path.
Raft brings rules for elections, fencing and membership that are already proven and well used.
The price is a Raft group for every shard copy a broker holds, and the rest of this part is how that price is paid.

## How it works

Parts 2 to 4 followed one record through one broker, and then the bytes on the wire.
In this part several brokers hold a copy of each shard, and they have to agree which copy leads and what the log contains.
This chapter is the decision that shapes the part: how those copies agree, and why.

### Four ways to replicate a sharded log

Each of these four designs is in use somewhere, and is a fair choice for some system.

**One group for the whole cluster.**
Every write, to any shard, is an entry in one Raft log.
It is the simplest to reason about, and it gives one order across every shard for free.
It also gives one leader for every write.
[The kind of system Felix is](../part1/distributed-systems-primer.md#shards-spreading-the-work) said why Felix has shards at all: one log can go no faster than the one machine that decides its order.
A single group puts that limit back.
Felix's control plane does run as one group, because its metadata is small and wants one order.

**One group per set of brokers.**
Shards are bundled, and each bundle shares a Raft log.
A broker carries a handful of groups, however many shards it holds, so timers and heartbeats cost little.
But the bundle's shards share a leader, a log and a fate.
A bundle without a majority takes every shard in it down, and moving one shard means carrying its records into another bundle's log.

**Leases from a coordinator, and log shipping.**
A replicated coordinator names each shard's leader and gives it a lease, and the leader ships its log to the followers.
Per shard this is cheap: no election timers, and one round of messages for each write.
But a shard whose leader fails waits on the coordinator for the next lease.
And every rule Raft would supply has to be written and checked for the purpose: choosing a leader, stopping an old one, and changing the set of copies.

**One group per shard.**
Each shard's copies run Raft among themselves.
Nothing is shared between shards, so nothing one shard does can hold up another.
The cost is the number of groups: a broker holds a Raft member for every shard copy it holds, and that can be thousands.

### Why a group per shard

**A shard's trouble stays its own.**
A shard whose leader's disk fills, whose follower lags, or whose majority is lost does not slow or stop any other shard.
[What Felix is for](../part1/what-felix-is-for.md#what-felix-optimizes-for) made isolation a goal for tenants, and this applies it to replication.

**Failover does not need the control plane.**
The members elect a leader among themselves.
[The control plane](the-control-plane.md) decides where a shard's copies live and which broker it would like to lead, and nothing more.
Felix's release gate has a criterion for exactly this: a leader crash while the control plane is down must still fail over and keep serving.

**The hard rules are someone else's, and well checked.**
Electing a leader, stopping an old one, and changing members without losing an acknowledged write are where replication protocols go wrong.
Raft has a rule for each: the vote, the term, and joint consensus.
They have a published proof, years of use, and in openraft an implementation Felix did not have to write.

**The log was already a Raft log.**
A Felix record has an offset, and since format version 9 it carries the term of the leader that wrote it.
That is all a Raft entry needs: the offset is the index, the generation gives the term, and the record is the entry.
So there is no second log beside the stream's, and no second write for each record.

**Per-shard order is all Felix promises.**
Felix never promised an order between two shards, as [One kind of log, many semantics](../part1/one-log.md#what-logs-share-and-what-they-do-not) said.
Agreeing on one shard at a time gives up nothing Felix offers.

### What it costs, and where each cost is paid

| The cost | Where Felix pays it |
| --- | --- |
| A Raft member, with timers and heartbeats, for every shard copy on a broker | Idle groups heartbeat less often, and heartbeats to one peer travel together: [Thousands of groups per broker](thousands-of-groups.md) |
| An old leader may still believe it leads | A write is accepted only in its own term, behind a fence: [Terms, leases and fences](terms-leases-and-fences.md) |
| A leader's commit index can be out of date | A read that must be current runs a read-index round: [Reading safely](reading-safely.md) |
| Committing before the fsync, on a relaxed broker, is unsafe on its own | A copy that may have lost entries returns under a new copy id: [Storage and copy identity](storage-and-copy-identity.md) |
| A group that loses its majority stops | An operator re-forms it, with the possible loss stated first: [Re-forming a group](re-forming-a-group.md) |

The first row decides whether the design is practical.

### The first decisions that follow

| Decision | The alternative | Why |
| --- | --- | --- |
| Use openraft, pinned to an exact version, never a fork | Write Raft in Felix | The point of choosing Raft is not to own its rules. |
| The record is the Raft entry | A Raft log beside the stream's log | One write and one fsync per record, and one thing for recovery to trust. |
| Readers get only committed records, on `Leader` streams too | Deliver from the leader's own log | A deposed leader could deliver records the next leader writes over. |
| Leaders follow placement | The control plane appoints the leader | Appointing would put the control plane on the failover path. |

An in-memory stream is the exception: it has no log to agree on, so it is not a Raft group.
It keeps one owner, placed by the control plane, and loses its records with that owner.

## The code

### The control plane gives a set, not a leader

This is what the control plane asks of a Raft group's members, its **Raft target**, in `crates/server/felix-replication/src/raft/membership.rs`:

<!-- expect-end: } -->
<!-- expect: /// The voters the control plane wants a group to have. -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/membership.rs:33:38}}
```

Listing: A target is a set of voters and a version. It names no leader and no term.

There is no leader field and no term.
The group's leader moves its membership toward the target, and acts only on a target told to it in the term it leads.
The group decides who leads, which keeps the control plane off the failover path.

### A commit counts only in the term that wrote it

A publish that needs its commit waits in `committed`, in `crates/server/felix-replication/src/raft/commit.rs`.
This is the first arm of its `select!`.
`at` is the term of the entry that was applied at the batch's last offset:

<!-- expect-end: }, -->
<!-- expect: at = reached => match at { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/commit.rs:404:409}}
```

Listing: The batch is committed only if the entry applied at its last offset is of the term that wrote it.

What to notice:

- The commit index passing the offset is not enough. A leader deposed before its entry reached a majority has that offset taken by the next leader's entry.
- An entry of another term at the offset means this batch was replaced. The wait ends with an error, which the publisher sees as an unknown outcome.
- This is Raft's rule, not one Felix had to invent or prove: an entry is identified by its index and its term together.

## What goes wrong if you get this wrong

- **One group for everything:** adding brokers adds copies and no throughput.
- **Shards that share a group:** a quiet shard's writes queue behind a hot one's.
- **A coordinator on the failover path:** when it is unreachable, a shard whose leader fails has its data on two brokers, and neither may serve it.
- **Re-forming automatically:** a group that re-forms whenever it lacks a majority will do it during a partition, and both sides then hold a log for the shard. Raft stops instead, and Felix leaves the decision to a person.

## Proving it

Felix checks each rule it adds around Raft with a TLA+ model; [TLA+ models](../part9/tla-models.md) covers them.

The rule in the last listing has a unit test short enough to break.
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

- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Summary" and "Questions": the design record, with each open question and how it was settled.
- [Correctness evidence](https://docs.getfelix.dev/architecture/correctness-evidence/): what is checked, how much runs, and what it caught.
- [In Search of an Understandable Consensus Algorithm](https://raft.github.io/raft.pdf): the Raft paper. Section 6 covers joint consensus.

## What comes next

[The control plane](the-control-plane.md) starts one level above the groups: it says which brokers each group is made of, and leaves the rest to them.
