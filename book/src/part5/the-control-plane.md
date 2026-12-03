# The control plane

<!-- Revisit before v0.8.0. felix #3361 (an in-memory stream shard becomes a one-member Raft group over a log held in memory; its control-plane-assigned owner, lease and generation go): about 2 lines here rest on an in-memory shard having no log and one placed owner. The issue does not say whether such a stream gains offsets. Decided for 0.8 and not built at v0.8.0-preview.2. -->

> What does the control plane decide, and what does it leave to each shard's group?

*Terms used here:* [broker](../appendices/glossary.md#broker), [control plane](../appendices/glossary.md#control-plane), [placement](../appendices/glossary.md#placement), [replica set](../appendices/glossary.md#replica-set), [Raft group](../appendices/glossary.md#raft-group), [leader](../appendices/glossary.md#leader), [copy id](../appendices/glossary.md#copy-id), [membership change](../appendices/glossary.md#membership-change), [fleet feature](../appendices/glossary.md#fleet-feature), [finalize](../appendices/glossary.md#finalize).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will run each shard of an in-memory stream as a Raft group of one member, over a log held in memory. Today such a shard has no log, and one owner placed by the control plane ([#3361](https://github.com/GetFelix/felix/issues/3361)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

The control plane decides what should exist and where it should live.
It holds the catalog of tenants, streams and caches, the list of brokers, and each shard's set of brokers with the one it would like to lead.
It does not decide who leads a shard, and it never sees a record.
Each shard's Raft group elects its own leader and commits its own entries, with or without the control plane.

The control plane also never calls a broker.
Brokers read what it has decided, act on it, and report back.
So when the control plane is down, nothing new is decided, and everything already decided keeps running.

## How it works

The control plane is the service that says which brokers each shard's Raft group is made of.
It sits one level above the groups, and the figure shows the one rule that shapes the rest: every conversation with it starts at a broker.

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
It holds no payload: a record goes from a client to a broker and from broker to broker, and never through the control plane.
It also holds no leader as a fact.
An assignment names a leader, but for a shard run by a Raft group that name is only a preference, because the group elects whoever it elects.
The control plane hears about the result afterwards, from the leader's own reports, and keeps it only as a hint for its next decision.

### A Raft group of its own

<div class="in-production">

**In production:** give each control-plane member its own volume, on storage that honours fsync, and spread the members across zones. See [What Felix asks of you](https://docs.getfelix.dev/deployment/control-plane-ha/#what-felix-asks-of-you).

**Why:** Each member keeps the metadata log and its snapshots on its own volume, and that volume is what makes a restart a rejoin. A member that loses it comes back empty, does not vote until it has caught up, and is rebuilt from the others. Three members in one zone share that zone's fate.

</div>

The control plane is several processes, its **members**, and they keep the metadata identical with a Raft group among themselves.
This is not a shard's Raft group.
It uses the same library, openraft, and the same storage engine underneath.
Everything else about it is its own code, in `services/felix-controlplane-service/src/raft/`.
There is one group for the whole cluster, its entries are changes to metadata, and its members exchange Raft messages as JSON over HTTP on a port of their own.

Each entry in its log is one **command**, shaped like one API call: create a stream, register a node, write a shard assignment.
Two properties of that design matter for the rest of this part.

The first is that applying a command reads nothing but the command and the state.
It reads no clock and draws no random number.
The leader takes a timestamp when it proposes the command and carries it inside, so three members that apply the same log hold the same metadata, exactly.

The second is that a conditional write is decided as it is applied.
A placement write carries the version of the assignment it was planned from, and each member compares that version with the one it holds when the entry applies.
All of them reach the same answer, so a write planned from a stale view is refused on every member alike.

Any member accepts a write and forwards it to the group's leader, which commits it on a majority.
A group of three keeps taking writes with one member lost, and a group of five with two.
Reads differ: every member answers them from its own applied state, which is what a broker's polling needs, and it keeps read load off the leader.

Two jobs make decisions, and they run only on the leader so that there is one of each.
The expiry sweep marks a broker down when it has gone silent.
The other is placement.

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
Even an operator's request that needs something from brokers waits for them to collect it on their next poll.

### While the control plane is away

A control plane that has lost its majority fails its readiness probe and takes no writes.
Brokers carry on with the catalog they already hold.

| Still works | Waits for the control plane |
| --- | --- |
| Publishing, subscribing, cache reads and writes | Creating or deleting a stream, a cache or a tenant |
| A shard's group electing a new leader when its leader dies | Placing a new shard, or moving a copy to another broker |
| Brokers forwarding to the leaders they know | Replacing a broker that is gone for good |
| Tokens already issued, until they expire | Issuing a token, and finalizing a fleet feature |

One more thing waits.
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
Three rules bend the plain scores.
Plain scores balance only over many shards and a cluster starts with few, so a broker already holding its even share of shards is passed over.
A shard's copies go to different zones where the brokers registered more than one.
A broker that registered no zone counts as a zone of its own.
Leaders are spread the same way: a broker that already leads its share of a stream's shards, or of the cluster's, is passed over as the preferred leader.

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

We chose 5 minutes because it is longer than a broker restart takes, which keeps a rolling restart from copying every shard once per broker.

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
    Note over S: every broker in the set has reported:<br/>store the target, version + 1
    L->>S: reads the target
    Note over L: newer than my membership:<br/>change the group's members to match
    L->>S: reports the voters the group committed
    Note over P: the next change to this shard<br/>waits for that report
```

<p class="figure-caption">How a placement decision reaches a group. The control plane states what it wants, and the group's leader makes the change and says when it is done.</p>

Each broker in a shard's set reports the copy id it holds for that shard.
When every one of them has reported, the control plane stores the shard's **Raft target**: the copy id for each broker in the set, and a **version** that rises by one with every change.
A target is never stored with a member missing.
To the group, a target that leaves a member out is an instruction to remove it.

The group's leader reads the target and compares its version with the one its current membership was made from.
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

A broker's registration lists every feature its build implements, and a new build means a new process and a new registration, so the list is replaced each time.
The control plane intersects the lists of every broker that is live or draining, and that intersection is the supported set.
A broker that is down or has left does not count, and support alone changes nothing: a feature every broker supports is still off.
It turns on when it is **finalized**, on a new cluster by the control plane itself and otherwise by an operator.
The control plane refuses unless at least one broker is serving and every serving broker reported it, and it refuses a feature whose prerequisites are not enabled yet.

Brokers learn the enabled set from the answer to their registration and to every heartbeat, and act on that set alone.
So a finalize takes effect on each broker within one heartbeat.

Finalizing is one-way.
Once a feature is enabled, a broker that registers without it is refused and exits.
We made it one-way because otherwise one older broker joining late would silently take the feature away from a fleet that is already using it.
Until the finalize, old and new builds mix freely, and any broker can be rolled back.

A new cluster has no older build to roll back to.
So when its first broker registers, the control plane finalizes this release's features, by itself and through the same checks.
We leave two to the operator, because each has a lasting cost: recording every record's publisher, and a storage format older builds cannot read.
A cluster counts as new only if no shard was ever placed on a broker, the metadata was never restored from a backup, the control plane's group did not form over a catalog that already existed, and no broker has registered twice.
Every 0.8 cluster starts new, so an operator finalizes by hand only when the control plane logged that it gave up, as [Upgrades and fleet features](../part10/upgrades.md#what-a-new-cluster-finalizes-by-itself) explains.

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

## Try it

Start a three-broker cluster with `felix-cluster up --nodes 3 --shards 3 --replication-factor 3` and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows.

First ask the control plane for its list of brokers:

```sh
{{#include ../../labs/5.2-what-the-control-plane-knows/steps.sh:brokers}}
```

You should see something like:

```text
{{#include ../../labs/5.2-what-the-control-plane-knows/sample/brokers.txt}}
```

Each row is a registration, kept alive by heartbeats.
`HEARTBEAT AGE MS` is how long ago the last one arrived.

Next, compare the fleet features every broker supports with the ones that are enabled:

```sh
{{#include ../../labs/5.2-what-the-control-plane-knows/steps.sh:features}}
```

You should see something like:

```text
{{#include ../../labs/5.2-what-the-control-plane-knows/sample/features.txt}}
```

No one ran a finalize: the cluster is new, so the control plane did it.
`publisher_principal` and `record_generations` are the two it leaves to an operator.
The other three are reports from a broker about what its build does, which the control plane consults before it finalizes some other feature.

Now look at where `orders` lives:

```sh
{{#include ../../labs/5.2-what-the-control-plane-knows/steps.sh:assignments}}
```

You should see something like:

```text
{{#include ../../labs/5.2-what-the-control-plane-knows/sample/assignments.txt}}
```

This is the assignment: `LEADER` is the preferred leader, and `REPLICAS` names the other members of the set.
Each broker is preferred for one shard.
`assigning` is normal here, because nothing at this release reports a shard as active.

Print shard 0's Raft target beside the voters its group's leader reported:

```sh
{{#include ../../labs/5.2-what-the-control-plane-knows/steps.sh:target}}
```

You should see something like:

```text
{{#include ../../labs/5.2-what-the-control-plane-knows/sample/target.txt}}
```

The target names a copy id for each broker in the set, and a version, shown as `counter`.
The voters are the same copies, so the group has done what the control plane asked.

Ask the same question through a broker:

```sh
{{#include ../../labs/5.2-what-the-control-plane-knows/steps.sh:owners}}
```

You should see something like:

```text
{{#include ../../labs/5.2-what-the-control-plane-knows/sample/owners.txt}}
```

`topology` combines two sources.
`LEADER`, `ADDR`, `GENERATION` and the broker list come from a broker, which knows the group's own leader and term.
`REPLICAS` and `STATE` come from the control plane.
Here the leaders match the preferences.
The two `GENERATION` columns count different things and need not agree, and in this sample they differ for shard 0.

Create a second stream:

```sh
{{#include ../../labs/5.2-what-the-control-plane-knows/steps.sh:create}}
```

You should see something like:

```text
{{#include ../../labs/5.2-what-the-control-plane-knows/sample/create.txt}}
```

The catalog holds `audit` as soon as the command returns.
Now look for its assignments, and ask what placement would do:

```sh
{{#include ../../labs/5.2-what-the-control-plane-knows/steps.sh:plan}}
```

You should see something like:

```text
{{#include ../../labs/5.2-what-the-control-plane-knows/sample/plan.txt}}
```

`shard ls` prints only its header: the stream exists and lives nowhere.
The plan shows what a pass would write: a set of three for each shard, with the preferred leaders spread over the brokers.
It writes nothing.
A deployed control plane runs the pass every 5 seconds.
The one inside `felix-cluster` places shards only while the cluster starts, so `audit` stays unplaced, and a publish to it fails:

```sh
{{#include ../../labs/5.2-what-the-control-plane-knows/steps.sh:unplaced}}
```

You should see something like:

```text
{{#include ../../labs/5.2-what-the-control-plane-knows/sample/unplaced.txt}}
```

Last, find out who answers what.
Point `felixctl` at a control-plane address where nothing listens:

```sh
{{#include ../../labs/5.2-what-the-control-plane-knows/steps.sh:no-controlplane}}
```

You should see something like:

```text
{{#include ../../labs/5.2-what-the-control-plane-knows/sample/no-controlplane.txt}}
```

The publish succeeds, because it goes only to brokers.
`node ls` needs the control plane, and so does `topology` once a control-plane URL is set.

Then do the reverse, with a broker address where nothing listens:

```sh
{{#include ../../labs/5.2-what-the-control-plane-knows/steps.sh:no-broker}}
```

You should see something like:

```text
{{#include ../../labs/5.2-what-the-control-plane-knows/sample/no-broker.txt}}
```

The control plane still lists the brokers, and the publish has nowhere to go.
`features`, `stream`, `shard` and `placement` commands are the control plane's too.
These flags only misdirect `felixctl`.
The control plane stays up and the brokers still reach it, so this is not an outage.

You saw the split from [The short answer](#the-short-answer): the control plane holds the catalog, the preference and the target, while the brokers' groups hold the leadership and take the records.
`audit` shows the first half alone: something that should exist, with no placement written and so no group to serve it.

## The code

### What the control plane asks of a group

This is the Raft target, in `services/felix-controlplane-service/src/model/shard/raft_target.rs`:

<!-- expect-end: } -->
<!-- expect: pub struct RaftTarget { -->
```rust
{{#include ../../../felix-src/services/felix-controlplane-service/src/model/shard/raft_target.rs:19:24}}
```

Listing: The Raft target: its version, kept in the field `counter`, and a copy id for each broker in the set.

That is all the control plane says to a group about its members.
It names no leader, no term and no log position.
The map's keys are node ids and its values are copy ids, so the target names copies, and a broker that comes back with a new copy is a different member.

### No target until every member has reported

This is `ShardAssignment::settle_raft_target`, in the same file.
The store calls it each time a broker reports the copy id it holds for a Raft shard:

<!-- expect-end: } -->
<!-- expect: pub(crate) fn settle_raft_target( -->
```rust
{{#include ../../../felix-src/services/felix-controlplane-service/src/model/shard/raft_target.rs:70:99}}
```

Listing: When a shard's Raft target is stored, and when its version rises.

What to notice:

- `retain` drops the copy id of a broker that left the set. The next target cannot name it.
- `complete` is the rule from above: every broker in the set has reported a copy id. Without it the function returns before it touches the target.
- A target equal to the one already stored changes nothing, so the version rises only when the members really differ.
- `last` falls back to `raft_target_counter`, the version of the target a set change dropped. A set change drops the old target and every copy id, and the new one still has to be newer than any membership the group already made.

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
So we leave the decision to the group, where a leader needs a majority's votes, and two majorities always share a member.

**A control plane that brokers wait on.**
If a publish needed an answer from the control plane, a control-plane outage would be a cluster outage.
We made brokers only read, and keep what they read, so the control plane can be down for an upgrade or an election with no effect on traffic.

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
It adds the third, and checks for a target at version 1 with all three copies.
`a_set_change_takes_the_next_counter_and_drops_the_leavers_id` swaps one broker and checks the version moves to 2.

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

## Further reading

- [Control-plane high availability](https://docs.getfelix.dev/deployment/control-plane-ha/): running the members, what a failover looks like, and the probes.
- [Upgrades](https://docs.getfelix.dev/deployment/upgrades/): the fleet feature runbook, and the order to upgrade in.
- [Control plane](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/control-plane.md), "Broker liveness", "Fleet features", "Snapshot and change feeds" and "Raft shards": the full rules. Parts of this document are out of date at this release.
- [Metadata Raft design](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/metadata-raft-design.md): the control plane's own group, and why its state machine is the metadata store.

## What comes next

The control plane says which brokers hold a shard, and stops there.
[A Raft group on the segment store](a-raft-group-on-the-segment-store.md) starts on the other side of that line: how the copies on those brokers become a group, with the log of Part 3 underneath it.
