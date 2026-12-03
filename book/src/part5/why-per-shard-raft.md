# Why per-shard Raft

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 1 lines here rest on the mechanism it replaces. Also felix #3361 (an in-memory stream shard becomes a one-member Raft group over a log held in memory; its control-plane-assigned owner, lease and generation go): about 1 lines here rest on an in-memory shard having no log and one placed owner. The issue does not say whether such a stream gains offsets. All are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> Why does each shard get its own Raft group?

*Terms used here:* [Raft](../appendices/glossary.md#raft), [Raft group](../appendices/glossary.md#raft-group), [openraft](../appendices/glossary.md#openraft), [term](../appendices/glossary.md#term), [lease](../appendices/glossary.md#lease), [placement](../appendices/glossary.md#placement), [control plane](../appendices/glossary.md#control-plane), [fleet feature](../appendices/glossary.md#fleet-feature), [relaxed broker](../appendices/glossary.md#relaxed-broker), [copy id](../appendices/glossary.md#copy-id), [re-form](../appendices/glossary.md#re-form), [membership change](../appendices/glossary.md#membership-change).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). Felix 0.8.0 will run each shard of an in-memory stream as a Raft group of one member, over a log held in memory. Today such a shard has no log, and one owner placed by the control plane ([#3361](https://github.com/GetFelix/felix/issues/3361)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

A shard is already the unit of everything else in Felix, with one log, one order and one leader.
So we give it one Raft group, which makes it the unit of failure too.
When a shard loses its leader, it elects another by itself, with no help from the control plane and no effect on any other shard.

Cheaper designs tie shards together, or put a coordinator on every failover's path.
Raft also brings rules for elections, fencing and membership that are already proven and well used.
The price is a Raft group for every shard copy a broker holds, and the rest of this part is how we pay it.

## How it works

Parts 2 to 4 followed one record through one broker, and then the bytes on the wire.
Once several brokers hold a copy of each shard, which is where this part starts, they have to agree on which copy leads and what the log contains.
How they agree, and why we chose that way, is the decision that shapes the part.

### Four ways to replicate a sharded log

Each of the four designs below is in use somewhere, and each is a fair choice for some system.

The simplest to reason about is one group for the whole cluster, where every write to any shard is an entry in one Raft log, and you get one order across every shard for free.
You also get one leader for every write.
[The kind of system Felix is](../part1/distributed-systems-primer.md#shards-spreading-the-work) said why Felix has shards at all: one log can go no faster than the one machine that decides its order.
A single group puts that limit back.
Felix's control plane does run as one group, because its metadata is small and wants one order.

A second design bundles shards and gives each set of brokers one group, so each bundle shares a Raft log.
Timers and heartbeats cost little here, because a broker carries only a handful of groups however many shards it holds.
But the bundle's shards share a leader, a log and a fate.
A bundle without a majority takes every shard in it down, and if you want to move one shard, you have to carry its records into another bundle's log.

The third uses leases from a coordinator, plus log shipping: a replicated coordinator names each shard's leader and gives it a lease, and the leader ships its log to the followers.
Per shard this is cheap, with no election timers and one round of messages for each write.
The trouble comes when a shard's leader fails, because the shard then waits on the coordinator for the next lease.
And every rule Raft would supply, for choosing a leader, stopping an old one and changing the set of copies, has to be written and checked for the purpose.

The last is one group per shard, where each shard's copies run Raft among themselves.
Nothing is shared between shards, so nothing one shard does can hold up another.
What you pay for that is the number of groups, since a broker holds a Raft member for every shard copy it holds, and that can be thousands.

### Why a group per shard

We chose the last of these, and the first reason is that a shard's trouble stays its own.
A shard's leader's disk can fill, its follower can lag, its majority can be lost, and no other shard slows or stops because of it.
[What Felix is for](../part1/what-felix-is-for.md#what-felix-optimizes-for) made isolation a goal for tenants, and a group per shard applies that goal to replication.

Failover also has to work when the control plane doesn't, which is why the members elect a leader among themselves.
[The control plane](the-control-plane.md) decides where a shard's copies live and which broker it would like to lead, and nothing more.
Our release gate has a criterion for exactly this: a leader crash while the control plane is down must still fail over and keep serving.

Replication protocols go wrong in electing a leader, in stopping an old one, and in changing members without losing an acknowledged write.
We would sooner take those rules from someone else, well checked.
Raft has one for each (the vote, the term and joint consensus), backed by a published proof, years of use, and in openraft an implementation we did not have to write.

It also fits because the log was already a Raft log.
A Felix record has an offset, and since format version 9 it carries the term of the leader that wrote it.
That is all a Raft entry needs, with the offset as the index, the term taken from the generation and the record as the entry.
So there is no second log beside the stream's and no second write for each record.

Finally, agreeing on one shard at a time gives up nothing Felix offers.
Per-shard order is all it promises, and it never promised an order between two shards, as [One kind of log, many semantics](../part1/one-log.md#what-logs-share-and-what-they-do-not) said.

### What it costs, and where each cost is paid

| The cost | Where Felix pays it |
| --- | --- |
| A Raft member, with timers and heartbeats, for every shard copy on a broker | Idle groups heartbeat less often, and heartbeats to one peer travel together: [Thousands of groups per broker](thousands-of-groups.md) |
| An old leader may still believe it leads | A write is accepted only in its own term, behind a fence: [Terms, leases and fences](terms-leases-and-fences.md) |
| A leader's commit index can be out of date | A read that must be current runs a read-index round: [Reading safely](reading-safely.md) |
| Committing before the fsync, on a relaxed broker, is unsafe on its own | A copy that may have lost entries returns under a new copy id: [Storage and copy identity](storage-and-copy-identity.md) |
| A group that loses its majority stops | An operator re-forms it, with the possible loss stated first: [Re-forming a group](re-forming-a-group.md) |

Whether the design is practical at all comes down to the first row.

### The first decisions that follow

| Decision | The alternative | Why |
| --- | --- | --- |
| Use openraft, pinned to an exact version, never a fork | Write Raft in Felix | The point of choosing Raft is not to own its rules. |
| The record is the Raft entry | A Raft log beside the stream's log | One write and one fsync per record, and one thing for recovery to trust. |
| Readers get only committed records, on `Leader` streams too | Deliver from the leader's own log | A deposed leader could deliver records the next leader writes over. |
| Leaders follow placement | The control plane appoints the leader | Appointing would put the control plane on the failover path. |

The exception is an in-memory stream, which has no log to agree on and so is not a Raft group.
It keeps one owner, placed by the control plane, and if you lose that owner you lose the stream's records with it.

## The code

### The control plane gives a set, not a leader

If the control plane appointed leaders, it would sit on the failover path, so we don't let it.
This is what the control plane asks of a Raft group's members, its **Raft target**, in `crates/server/felix-replication/src/raft/membership.rs`:

<!-- expect-end: } -->
<!-- expect: /// The voters the control plane wants a group to have. -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/membership.rs:33:38}}
```

Listing: A target is a set of voters and a version. It names no leader and no term.

With no leader field and no term in it, the target leaves the group to decide who leads.
The group's leader moves its membership toward the target, and acts only on a target told to it in the term it leads.

### A commit counts only in the term that wrote it

Seeing the commit index pass your batch's offset is not enough to call the batch committed.
A leader deposed before its entry reached a majority has that offset taken by the next leader's entry.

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

- If the entry at the offset is of another term, this batch was replaced, so the wait ends with an error, which the publisher sees as an unknown outcome.
- We did not have to invent or prove this rule, because it is Raft's: an entry is identified by its index and its term together.

## What goes wrong if you get this wrong

With one group for everything, you can add brokers and get more copies, but no more throughput.
When shards share a group instead, a quiet shard's writes queue behind a hot one's.

Putting a coordinator on the failover path hurts on the day it is unreachable: a shard whose leader fails then has its data on two brokers, and neither may serve it.

Re-forming automatically is another trap.
A group that re-forms whenever it lacks a majority will do it during a partition, and both sides then hold a log for the shard.
Raft stops instead, and Felix leaves the decision to a person.

## Proving it

We check each rule we add around Raft with a TLA+ model, and [TLA+ models](../part9/tla-models.md) covers them.

You can break the rule in the last listing yourself, because its unit test is short.
The commit wait's tests are in `crates/server/felix-replication/src/raft/tests/commit.rs`:

```sh
cargo test -p felix-replication --features raft --lib raft::tests::commit::
```

`a_commit_wait_is_answered_by_the_apply_that_reaches_it` starts four waits for batches written in term 2.
It then applies entries of term 2 at the first two offsets and entries of term 3 at the last two.
It expects the first two waits to succeed and the last two to be refused.
On a running group, `a_write_whose_index_commits_under_another_term_is_refused` shows the same thing: a leader is cut off, the next leader's entry takes the offset, and the first leader's wait must not succeed.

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

**What an operator would see.** Nothing on the brokers. After a failover, you would find some acknowledged records missing from their streams, with other records at their offsets.

## Further reading

- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Summary" and "Questions": the design record, with each open question and how it was settled.
- [Correctness evidence](https://docs.getfelix.dev/architecture/correctness-evidence/): what is checked, how much runs, and what it caught.
- [In Search of an Understandable Consensus Algorithm](https://raft.github.io/raft.pdf), by Diego Ongaro and John Ousterhout (2014): the paper that defined Raft. Section 6 covers joint consensus.

## What comes next

[The control plane](the-control-plane.md) starts one level above the groups, where it says which brokers each group is made of and leaves the rest to them.
