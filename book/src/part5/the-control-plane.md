# The control plane

> What does the control plane decide, and what does it leave to each shard's group?

*Terms used here:* [broker](../appendices/glossary.md#broker), [control plane](../appendices/glossary.md#control-plane), [placement](../appendices/glossary.md#placement), [replica set](../appendices/glossary.md#replica-set), [Raft group](../appendices/glossary.md#raft-group), [leader](../appendices/glossary.md#leader), [copy id](../appendices/glossary.md#copy-id), [membership change](../appendices/glossary.md#membership-change), [fleet feature](../appendices/glossary.md#fleet-feature), [finalize](../appendices/glossary.md#finalize).

## The short answer

The control plane decides what should exist and where it should live.
It holds the catalog of tenants, streams and caches, the list of brokers, and each shard's set of brokers with the one it would like to lead.
It does not decide who leads a shard, and it never sees a record.
Each shard's Raft group elects its own leader and commits its own entries, with or without the control plane.

The control plane also never calls a broker.
Brokers read what it has decided, act on it, and report back.
So when the control plane is down, nothing new is decided, and everything already decided keeps running.

## How it works

Parts 2 to 4 followed one record through one broker, and then the bytes on the wire.
This part is about many brokers.
Several of them hold a copy of each shard, and they have to agree which copy leads and what the log contains.
[The kind of system Felix is](../part1/distributed-systems-primer.md) gave the outline: one Raft group per shard.
The chapters that follow build that group up from the storage engine of Part 3.

This chapter starts one level above the groups, with the service that says which brokers each group is made of.

```mermaid
flowchart LR
    subgraph CP["control plane: one Raft group of its own"]
        M1["member"] <--> M2["member, leader"]
        M2 <--> M3["member"]
    end
    BA["broker A"] -->|"reads the catalog,<br/>registers, heartbeats, reports"| CP
    BB["broker B"] --> CP
    BC["broker C"] --> CP
    BA <-->|"a Raft group per shard"| BB
    BB <--> BC
    BA <--> BC
```

<p class="figure-caption">Every arrow to the control plane starts at a broker. The shards' own groups run between the brokers, and the control plane takes no part in them.</p>

### What it holds

The control plane's state is small, and all of it is metadata:

| What | What it says |
| --- | --- |
| Tenants and namespaces | The scopes everything else is named under, and the keys that sign each tenant's tokens |
| Streams and caches | Each one's shard count, replication factor, consistency, retention and key mapping |
| Nodes | Each broker's id, addresses, zone, the storage id of its data directory, and whether it is live |
| Shard assignments | For each shard: the brokers that hold a copy, and the one placement prefers as leader |
| Fleet features | Which features every broker supports, and which are turned on |

Two things are absent on purpose.

It holds **no payload**.
A record goes from a client to a broker and from broker to broker, and never through the control plane.

It holds **no leader as a fact**.
An assignment names a leader, and for a shard run by a Raft group that name is a preference.
The group elects whoever it elects.
The control plane hears about it afterwards, from the leader's own reports, and keeps that only as a hint for its next decision.

### A Raft group of its own

<div class="in-production">

**In production:** give each control-plane member its own volume, on storage that honours fsync, and spread the members across zones. See [What Felix asks of you](https://docs.getfelix.dev/deployment/control-plane-ha/#what-felix-asks-of-you).

**Why:** Each member keeps the metadata log and its snapshots on its own volume, and that volume is what makes a restart a rejoin. A member that loses it comes back empty, does not vote until it has caught up, and is rebuilt from the others. Three members in one zone share that zone's fate.

</div>

The control plane is several processes, its **members**, and they keep the metadata identical with a Raft group among themselves.
This is not a shard's Raft group.
It uses the same library, openraft, and the same storage engine underneath.
Everything else about it is its own code, in `services/felix-controlplane-service/src/raft/`: there is one group for the whole cluster, its entries are changes to metadata, and its members exchange Raft messages as JSON over HTTP on a port of their own.

Each entry in its log is one **command**, shaped like one API call: create a stream, register a node, write a shard assignment.
Two properties of that design matter for the rest of this part.

**Applying a command reads nothing but the command and the state.**
It reads no clock and draws no random number.
A timestamp is taken by the leader when it proposes the command and carried inside it.
So three members that apply the same log hold the same metadata, exactly.

**A conditional write is decided as it is applied.**
A placement write carries the version of the assignment it was planned from.
Each member compares that version with the one it holds when the entry applies, so all of them reach the same answer, and a write planned from a stale view is refused on every member alike.

Any member accepts a write and forwards it to the group's leader, which commits it on a majority.
A group of three keeps taking writes with one member lost, and a group of five with two.
Reads are different: every member answers them from its own applied state.
That is what a broker's polling needs, and it keeps read load off the leader.

The two jobs that make decisions run only on the leader, so there is one of each.
One is the **expiry sweep**, which marks a broker down when it has gone silent.
The other is **placement**.

### Brokers ask, the control plane answers

A broker **registers** when it is ready to serve.
The registration carries its node id, the address other brokers reach it on, its zone, the storage id of its data directory, and the fleet features its build implements.
It then sends a **heartbeat** every 5 seconds.
A broker that deregisters has `left`.
One that just stops is found by its silence: after 15 seconds without a heartbeat, the sweep marks it `down`.
A heartbeat never revives a node that was marked down.
That broker has to register again, because a heartbeat proves a process is running and not that it still owns the identity.

For everything else, the broker reads.
The control plane serves each kind of record two ways: a **snapshot** of every current item, and a **change feed** of numbered changes after it.
A broker takes the snapshot once, then follows the feed from the number the snapshot gave it.
Because any member may answer, an answer can come from one that is behind.
The broker's position never moves backwards, so it ignores such an answer and asks again.

The control plane opens no connection to a broker, for any purpose.
Even an operator's request that needs something from brokers is left for them to collect on their next poll.
The consequence is the subject of the next section: nothing a broker is doing depends on the control plane reaching it.

### While the control plane is away

A control plane that has lost its majority fails its readiness probe and takes no writes.
Brokers carry on with the catalog they already hold.

| Still works | Waits for the control plane |
| --- | --- |
| Publishing, subscribing, cache reads and writes | Creating or deleting a stream, a cache or a tenant |
| A shard's group electing a new leader when its leader dies | Placing a new shard, or moving a copy to another broker |
| Brokers forwarding to the leaders they know | Replacing a broker that is gone for good |
| Tokens already issued, until they expire | Issuing a token, and finalizing a fleet feature |

One more thing waits, and it is easy to miss.
A broker that **restarts** while the control plane is away opens none of its Raft members until the control plane has answered.
The control plane keeps a record that lets a broker tell a data directory restored from an old copy from the one it last ran with, and a restored copy must not vote.
[Storage and copy identity](storage-and-copy-identity.md) covers that check.
Brokers that stayed up are not affected, so a leader that dies during the outage is still replaced.

An in-memory stream is the exception to all of this.
Its shard has no log and no group: it has one owner, chosen by placement, and nothing to elect with.

### Placement: a set, and a preference

Placement is a function from the metadata to a set of brokers for each shard.
It runs as a pass over every shard, every 5 seconds and whenever something relevant changes.
A pass over a settled cluster writes nothing.

For a new shard it chooses the brokers by **rendezvous hashing**.
Every live broker gets a score from a hash of the shard's name and the broker's id, and the highest scores win.
Removing a broker then moves only the shards that broker held.
Three rules bend the plain scores:

- **A bound on load.** A broker already holding its even share of shards is passed over. Plain scores balance only over many shards, and a cluster starts with few.
- **Zones.** A shard's copies go to different zones where the brokers registered more than one. A broker that registered no zone counts as a zone of its own.
- **Leaders are spread too.** A broker that already leads its share of a stream's shards, or of the cluster's, is passed over as the preferred leader.

The function is deterministic.
It depends only on the metadata it was handed, and it uses no floating point, so two members planning from the same metadata plan the same placement.

After the first write, placement leaves a Raft shard alone unless something forces a change:

| What happened | What placement writes |
| --- | --- |
| The preferred leader is down or draining, or leads two or more shards more than another live member | One write that names another member of the set as preferred leader |
| A follower's broker is draining, or has been gone for 5 minutes | One write that swaps that member for a live broker outside the set |
| The set is short of its replication factor | One write that adds one live broker |

Each write changes one member at most, and a pass starts at most 16 set changes and 64 leader changes.
A membership change means copying a log to a new broker, and a leader change closes the shard for the length of an election.
Neither should happen to thousands of shards in one pass.

The 5 minutes are longer than a broker restart takes, so a rolling restart does not copy every shard once per broker.

### From a set to a target

A set of broker names is not yet something a Raft group can act on.
A group's members are copies, and [When a flush fails](../part3/when-a-flush-fails.md) showed that a broker's copy of a shard can be replaced by a new one under a new copy id.
So the group needs to know which copy on each broker is meant.

```mermaid
sequenceDiagram
    participant P as Placement
    participant S as Control plane's store
    participant B as Brokers in the set
    participant L as The group's leader
    P->>S: write the set: A, B, D (D replaces C)
    B->>S: each reports the copy id it holds for this shard
    Note over S: every broker in the set has reported:<br/>store the target, counter + 1
    L->>S: reads the target
    Note over L: newer than my membership:<br/>change the group's members to match
    L->>S: reports the voters the group committed
    Note over P: the next change to this shard<br/>waits for that report
```

<p class="figure-caption">How a placement decision reaches a group. The control plane states what it wants, and the group's leader makes the change and says when it is done.</p>

Each broker in a shard's set reports the copy id it holds for that shard.
When every one of them has reported, the control plane stores the shard's **Raft target**: the copy id for each broker in the set, and a counter that rises by one with every change.
A target is never stored with a member missing.
To the group, a target that leaves a member out is an instruction to remove it.

The group's leader reads the target and compares its counter with the one its current membership was made from.
A newer target is a request, and the leader carries it out as a membership change.
[Leadership, membership and moves](leadership-membership-and-moves.md) covers how: a new copy joins as a learner, catches up, and only then becomes a voter.

The leader then reports the voters its group has committed.
Placement plans the next change to that shard only from a set the group has confirmed, so it never stacks one change on another that may not have happened.

The preferred leader travels the same way, as a name in the assignment.
The group's leader hands leadership to that member once it is safe to, and until then the group keeps the leader it has.
A broker that holds no copy of a shard forwards to the leader the assignment names.
So when the named leader is down, placement renames it to the member the group reported electing.

### Fleet features

[Keys and shards](../part1/keys-and-shards.md) introduced fleet features with one example, and [Making it durable](../part2/making-it-durable.md) and [Retention and trimming](../part3/retention-and-trimming.md) each leaned on another.
This is the whole mechanism.

Some changes alter what one broker expects of another: how a key maps to a shard, or when a member may report an entry as written.
Two brokers can read every frame the other sends and still disagree about such a thing.
So it cannot be agreed one connection at a time, the way [Negotiation, not versions](../part4/negotiation-not-versions.md) agrees a frame layout.
It has to be on for every broker or for none.

```mermaid
flowchart LR
    R["reported:<br/>each broker names what<br/>its build implements"] --> S["supported:<br/>every live or draining<br/>broker reported it"]
    S -->|"an operator finalizes it,<br/>or a new cluster does"| E["enabled:<br/>brokers act on it"]
    E -->|"from now on"| A["a broker without it<br/>is refused at registration"]
```

<p class="figure-caption">A fleet feature's three states. Only the last arrow changes behaviour, and nothing leads back.</p>

- **Reported.** A broker's registration lists every feature its build implements. A new build means a new process and a new registration, so the list is replaced each time.
- **Supported.** The control plane intersects the lists of every broker that is live or draining. A broker that is down or has left does not count. Support changes nothing: a feature every broker supports is still off.
- **Enabled.** An operator **finalizes** the feature. The control plane refuses unless at least one broker is serving and every serving broker reported it, and it refuses a feature whose prerequisites are not enabled yet.

Brokers learn the enabled set from the answer to their registration and to every heartbeat, and act on that set alone.
So a finalize takes effect on each broker within one heartbeat.

Finalizing is one-way.
Once a feature is enabled, a broker that registers without it is refused and exits.
Otherwise one older broker joining late would silently take the feature away from a fleet that is already using it.
The other side of the rule is just as useful: until the finalize, old and new builds mix freely, and any broker can be rolled back.

A new cluster has no older build to roll back to.
So when its first broker registers, the control plane finalizes the features that broker reports, by itself and through the same checks.
It leaves two to the operator, because each has a lasting cost: recording every record's publisher, and a storage format older builds cannot read.
A cluster counts as new only if no shard was ever placed on a broker, the metadata was never restored from a backup, and the control plane's group did not form over a catalog that already existed.

The control plane does not know what any feature means.
The names are plain strings to it, so it can gate a feature it has never heard of.

### Metadata levels

The control plane's own members have the same problem among themselves.
A member that meets a command it cannot decode cannot apply it, and its state would part from the others'.

So each kind of command has a **metadata level**, and each member says which level its build can apply.
The leader proposes a command above the baseline only once every member of the group, learners included, has said it can apply it.
A member that cannot be reached counts at what it last said, or at zero if it never answered.
An unknown member can hold a new command back, and can never let one through.

Storing a Raft target is one such command.
A control plane in the middle of its own rolling upgrade keeps running at the old level, and the newer behaviour starts when the last member is upgraded.

## The code

### What the control plane asks of a group

This is the Raft target, in `services/felix-controlplane-service/src/model/shard/raft_target.rs`:

<!-- expect-end: } -->
<!-- expect: pub struct RaftTarget { -->
```rust
{{#include ../../../felix-src/services/felix-controlplane-service/src/model/shard/raft_target.rs:19:24}}
```

Listing: The Raft target: a counter, and a copy id for each broker in the set.

That is all the control plane ever says to a group about its members.
It names no leader, no term and no log position.
The map's keys are node ids and its values are copy ids, so the target names copies, and a broker that comes back with a new copy is a different member.

### No target until every member has reported

This is `ShardAssignment::settle_raft_target`, in the same file.
The store calls it on every write to a Raft shard's assignment:

<!-- expect-end: } -->
<!-- expect: pub(crate) fn settle_raft_target( -->
```rust
{{#include ../../../felix-src/services/felix-controlplane-service/src/model/shard/raft_target.rs:70:99}}
```

Listing: When a shard's Raft target is stored, and when its counter rises.

What to notice:

- `retain` drops the copy id of a broker that left the set. The next target cannot name it.
- `complete` is the rule from above: every broker in the set has reported a copy id. Without it the function returns before it touches the target.
- A target equal to the one already stored changes nothing, so the counter rises only when the members really differ.
- `last` falls back to `raft_target_counter`, the highest counter this shard ever reached. A set change drops the old target, and the new one still has to be newer than any membership the group already made.

### Finalizing needs a broker to ask

This is `check_finalize`, in `services/felix-controlplane-service/src/cluster/fleet.rs`:

<!-- expect-end: } -->
<!-- expect: pub(crate) fn check_finalize<'a, I>(nodes: I, feature: &str) -> Result<(), StoreError> -->
```rust
{{#include ../../../felix-src/services/felix-controlplane-service/src/cluster/fleet.rs:100:127}}
```

Listing: A feature is enabled only if some broker is serving and every serving broker reported it.

What to notice:

- `is_serving` is true for a live or a draining broker. A broker that is down is skipped, and is refused when it comes back without the feature.
- `serving == 0` is refused. With no broker serving, "every broker supports it" is true of nothing, and proves nothing about the next broker to start.
- The refusal names the brokers that lack the feature. An operator reads it and knows which ones to upgrade.
- `feature` is a string. Nothing here knows what the feature does.

## What goes wrong if you get this wrong

**A control plane that appoints leaders.**
Suppose the control plane's record were the truth about who leads.
A broker cut off from the control plane, and still reachable by clients, would go on leading on the strength of a record it can no longer read.
The control plane, unable to hear it, would appoint another.
Two brokers would accept writes for one shard.
Felix leaves the decision to the group, where a leader needs a majority's votes, and two majorities always share a member.

**A control plane that brokers wait on.**
If a publish needed an answer from the control plane, a control-plane outage would be a cluster outage.
Because brokers only read, and keep what they read, the control plane can be down for an upgrade or an election with no effect on traffic.

**A target with a member missing.**
A target stored before every broker reported would name fewer copies than the set has.
The group's leader would take it as a request to shrink, and remove a healthy voter.
The exercise below makes this change.

**Applying a command by the member's own clock.**
Each member would stamp a different time on the same entry.
Their states would differ from the first heartbeat, and a new leader would mark different brokers down from the old one.

## Proving it

The Raft target's rules are unit tests on the record itself, in `services/felix-controlplane-service/src/model/shard/raft_target/tests.rs`:

```sh
cargo test -p felix-controlplane-service --lib model::shard::raft_target::
```

`no_target_until_every_broker_in_the_set_reported` gives a three-broker set two copy ids, and checks that no target is stored.
It adds the third, and checks for a target with counter 1 and all three copies.
`a_set_change_takes_the_next_counter_and_drops_the_leavers_id` swaps one broker and checks the counter moves to 2.

The fleet feature rules are tested beside them, in `services/felix-controlplane-service/src/cluster/fleet/tests.rs`:

```sh
cargo test -p felix-controlplane-service --lib cluster::fleet::
```

`finalizing_needs_every_serving_broker` checks all three cases of the listing above: a draining broker without the feature holds it back, a down one does not, and nothing serving is refused.
`a_joiner_lacking_an_enabled_feature_is_refused` covers the one-way rule.

**Try breaking it.**
In `settle_raft_target`, treat every set as complete:

```rust,broken
let complete = true;
```

Before you run it, predict what target is stored for a set of three brokers when only two have reported.

Run the target tests again.
`no_target_until_every_broker_in_the_set_reported` fails at its first assertion:

```text
  left: Ok(true)
 right: Ok(false)
```

A target was stored after two reports.
It names brokers A and B, and the shard's set is A, B and C.
A leader that read it would remove C's copy from its group.
Revert the change when you are done.

**What an operator would see.** Nothing that names the cause. A shard whose third broker was slow to report would be given a target of two copies, and a second target of three once the report arrived. A group acting on the first would run with two voters, and could not lose either of them, on a cluster where no broker had failed.

The control plane's own group has tests of a different kind, in `services/felix-controlplane-service/tests/`.
`raft_chaos.rs` runs three members through rolling restarts, a killed leader and a wiped volume, and checks that no acknowledged write is lost.

## Operating notes

Felix's production advice on this chapter's topics, kept here so it does not interrupt the explanation.

### Finalizing a fleet feature after an upgrade

<div class="in-production">

**In production:** after a release that adds a fleet feature, roll every broker, run the new build for as long as you want the option to roll back, then check with `felixctl features finalize <feature> --dry-run` before you finalize. See [Fleet features](https://docs.getfelix.dev/deployment/upgrades/#fleet-features-on-only-when-an-operator-finalizes-them).

**Why:** A rolling upgrade is safe to stop or reverse at any point before the finalize, and not after it. The dry run names every live or draining broker that lacks the feature. A broker that is down is not counted, and is refused if it returns on the old build, so replace or retire it first.

</div>

## Further reading

- [Control-plane high availability](https://docs.getfelix.dev/deployment/control-plane-ha/): running the members, what a failover looks like, and the probes.
- [Upgrades](https://docs.getfelix.dev/deployment/upgrades/): the fleet feature runbook, and the order to upgrade in.
- [Control plane](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/control-plane.md), "Broker liveness", "Fleet features", "Snapshot and change feeds" and "Raft shards": the full rules. Parts of this document are out of date at this release.
- [Metadata Raft design](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/metadata-raft-design.md): the control plane's own group, and why its state machine is the metadata store.

## What comes next

The control plane says which brokers hold a shard, and stops there.
[A Raft group on the segment store](a-raft-group-on-the-segment-store.md) starts on the other side of that line: how the copies on those brokers become a group, with the log of Part 3 underneath it.
