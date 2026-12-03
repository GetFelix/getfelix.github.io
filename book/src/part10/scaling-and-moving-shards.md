# Scaling and moving shards

<!-- Revisit before v0.8.0. felix #3361 (an in-memory stream shard becomes a one-member Raft group over a log held in memory; its control-plane-assigned owner, lease and generation go): about 3 lines here rest on an in-memory shard having no log and one placed owner. The issue does not say whether such a stream gains offsets. Decided for 0.8 and not built at v0.8.0-preview.2. -->

> How do you add, drain and remove brokers, and move a shard by hand?

*Terms used here:* [placement](../appendices/glossary.md#placement), [replica set](../appendices/glossary.md#replica-set), [replication factor](../appendices/glossary.md#replication-factor), [member](../appendices/glossary.md#member), [learner](../appendices/glossary.md#learner), [preferred leader](../appendices/glossary.md#preferred-leader), [hand-over](../appendices/glossary.md#hand-over), [drain](../appendices/glossary.md#drain), [failure domain](../appendices/glossary.md#failure-domain), [heartbeat](../appendices/glossary.md#heartbeat), [in-memory stream](../appendices/glossary.md#in-memory-stream).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will run each shard of an in-memory stream as a Raft group of one member, over a log held in memory. Today such a shard has no log, and one owner placed by the control plane ([#3361](https://github.com/GetFelix/felix/issues/3361)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

To scale a cluster, you change a broker's state, not where its shards live, and placement, which runs on the control plane every few seconds, writes the moves that follow.
A new broker that registers gets shards by the balance rules.
A broker you mark draining keeps serving while it loses its leaderships first and its copies after.
A broker that dies keeps its copies on paper for five minutes, in case it comes back, and only then are they copied elsewhere.
You can also move one shard yourself with `felixctl shard move`, which writes the same kind of step placement would and is refused where the shard's Raft group could not carry it out.
A stream's shard count and replication factor are fixed when it is created.

## How it works

In [Leadership, membership and moves](../part5/leadership-membership-and-moves.md) you saw how a change happens, with the control plane writing a preferred leader and a target set and the group's own leader carrying out each change through its log.
Here you are the operator, so we follow what you do, what placement writes in answer, and what to watch.

### A broker's lifecycle

The control plane keeps one record per broker, and that record has a **lifecycle**, which is `live`, `draining`, `down` or `left`.
Only two of the moves between those states are yours to make.

```mermaid
stateDiagram-v2
    [*] --> live: the broker registers
    live --> draining: you drain it
    draining --> live: you cancel, or the broker restarts
    live --> down: heartbeats stop
    draining --> down: heartbeats stop
    live --> left: the broker deregisters as it stops
    draining --> left: the broker deregisters as it stops
    down --> left: the broker deregisters as it stops
    down --> live: the broker registers again
    left --> live: the broker registers again
    down --> [*]: you delete the record
    left --> [*]: you delete the record
```

<p class="figure-caption">A broker's lifecycle in the control plane. An operator moves a broker only between live and draining, and deletes a record that nothing names.</p>

We let a `PATCH /v1/nodes/{id}` move a broker between `live` and `draining` and nothing else; `down` and `left` are things the control plane observes, never things you set.
Every registration sets the lifecycle to `live`.

### Adding a broker

A new broker holds no copy of anything, and only a member of a group can lead that group.
To get it into the cluster, start it with a node id no other broker uses and the same control-plane URL as the others.
It also needs a control-plane credential that holds `node.manage` on its own node id (`node:<id>`) or on `cluster:*`, and its zone if the cluster uses zones.
[Configuration, startup and shutdown](configuration-and-lifecycle.md) covers the settings.
Once it registers it is `live`, and the next placement pass may use it.
Passes run every 5 seconds by default (`FELIX_SHARD_RECONCILE_INTERVAL_MS`).

Placement then works from two rules, and for each shard it counts how many shards each live broker leads, for that stream and in total.
The first rule moves leadership within a set.
If a member of the shard's set leads two or more fewer than the current leader, placement names that member the preferred leader, evening out each stream first and then the totals.
We ask for a gap of two so that two brokers don't trade one shard back and forth.

The second rule reaches outside the set.
If no member qualifies, but a live broker outside the set leads two or more fewer, placement writes one step that gives that broker a follower's seat and names it leader.
The group's leader adds the new copy as a learner, swaps the follower out once the copy has caught up, and then hands leadership over.
This `raft_replace` step is how a new broker gets its first shards.
A one-copy shard has no follower to swap, so it moves the way an operator's move does, with the set growing to two and then shrinking to the new broker.
That copies a whole log, which is why we only have placement do it where the cluster's totals also improve.

### The pace of a rebalance

A new broker could set off many elections at once, and several limits hold that back.

| Limit | Value |
| --- | --- |
| Leader changes one pass may write | 64 |
| Set changes one pass may write (swaps, top-ups, seats outside the set) | 16 |
| How often a pass runs | `FELIX_SHARD_RECONCILE_INTERVAL_MS`, 5 seconds by default |
| Hand-overs per broker | 8 in flight, 20 started per second ([Leadership, membership and moves](../part5/leadership-membership-and-moves.md#pacing-so-a-group-does-not-churn)) |

After a broker dies, failover is busy opening its shards, and a leader change for balance would add to that work.
So balance also stops for the whole cluster while it is **recovering**, meaning that some broker is `down` or `left` and was last heard from less than the [restore delay](#a-broker-that-died) ago.
Drains, replacements and your own moves go on, but if you add a new broker just after another one died, it waits up to five minutes before it gets shards.
`felixctl placement plan` shows each held shard as waiting with `a broker is down or a copy is being restored; moves for balance wait until that is over`.

New shards are placed as [The control plane](../part5/the-control-plane.md) described.
For 10 seconds after the first broker registered (`FELIX_PLACEMENT_SETTLE_MS`), a new shard that would get fewer brokers than its replication factor waits for more.

### Draining a broker

Before you take a broker down for maintenance, drain it:

```sh
felixctl node drain broker-2
```

This is `POST /v1/nodes/broker-2/drain`, and needs `node.manage` on `node:broker-2` or on `cluster:*`.
You can't drain a broker that is `down` or `left`; the request is refused with 409.

A draining broker keeps serving and gets nothing new, while placement moves what it already has in two phases.

```mermaid
flowchart TD
    D["broker-2 marked draining"] --> L{"leads the shard?"}
    L -->|"yes, and another member is live"| R["raft_leader: name a live member,<br/>the one the group elected if any"]
    R --> H["the group's leader hands over"]
    H --> F
    L -->|"no"| F{"follower on broker-2?"}
    F -->|"yes"| S["raft_replace: swap broker-2's seat<br/>for a live broker outside the set"]
    S --> J["the group adds a learner,<br/>catches it up, changes the voters"]
    J --> E["broker-2 holds no copy"]
    L -->|"yes, and it is the only member"| G["raft_replace: grow to two,<br/>shrink once the copy votes"]
    G --> E
```

<p class="figure-caption">What a drain writes for one shard. Leadership goes first; the copy goes on a later pass, as a follower.</p>

Leaderships go first.
Every shard the draining broker leads gets a new preferred leader among the live members: the one the group last reported electing if there is one and otherwise the member leading fewest.
The group's leader then hands over, by the rules in [Leadership, membership and moves](../part5/leadership-membership-and-moves.md#handing-leadership-over).

The copies follow on later passes, as each seat the broker still holds as a follower is swapped for a live broker outside the set.
The newcomer is the broker holding fewest shards, preferring a zone the staying members lack.
A swap needs every other member serving and the group settled on its current set, so each shard makes one set change at a time.

Sometimes nothing can take the seat, so a swap has to wait, and the plan tells you why:

| `felixctl placement plan` says | Meaning |
| --- | --- |
| `the copy on broker-2, draining, has no live node to move to; it stays until one can take it` | Every live broker is in the set already, at `max_shards`, or not allowed by region or storage |
| `a copy must move off a broker that is draining; waiting for broker-3 to serve before replacing it` | Another member is down; the joint change needs it |
| `waiting for a move slot` | This pass spent its 16 set changes |

A drain can look finished before it is, so judge it by the assignments: it is done when none names the broker.
To watch it get there, first wait until the broker leads nothing:

```sh
felixctl shard ls --leader broker-2
```

Then wait until no assignment names it as a follower either, which you can check in the `leader` and `replicas` that `felixctl shard ls --json` lists.
On each broker, the gauge `felix_broker_raft_shards_off_placement` counts groups whose voters are not yet the brokers placement names, and falls to zero as the swaps land.
But it also reads zero before placement has written any swap, so zero alone does not mean the drain is done.
Nor does an empty list from `felixctl shard moves`, which lists only an operator's leader moves on Raft shards, so a drain's swaps never appear there.

To cancel a drain, set the broker back to live:

```sh
curl -X PATCH -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"lifecycle":"live"}' http://controlplane:8443/v1/nodes/broker-2
```

A restart cancels a drain too, because registering sets `live`, so if you restart a broker you meant to empty, drain it again.

A broker told to stop also drains itself, but it waits only for its leaderships; see [Configuration, startup and shutdown](configuration-and-lifecycle.md).

### What clients see

A drain is a series of hand-overs and membership changes, and clients notice some of them.
During a hand-over, publishers see a short run of retryable refusals, and the cluster client resends each publish to the new leader, as [The cluster client](../part7/the-cluster-client.md) showed.
A subscriber on a broker that stops leading the shard gets `shard_moved` and resumes elsewhere without gaps or repeats, as [Subscribing across brokers](../part7/subscribing-across-brokers.md) showed.
When only a follower is swapped and the leader stays put, clients see nothing.

### Removing a broker for good

Removing a broker without draining it leaves the shards it followed a copy short, so go in this order:

1. Drain it, and wait until no assignment names it, as leader or as follower.
2. Stop the process. On its way down it deregisters, and its lifecycle becomes `left`.
3. Delete its record: `DELETE /v1/nodes/broker-2`.

The delete is refused with 409 while the broker is `live` or `draining`, and also while any shard names it, because an assignment is the only record of where a copy is.
`felixctl` has no command for the delete.

### A broker that died

A broker that stops sending heartbeats is marked `down` once the expiry timeout passes, 15 seconds by default.
What that costs depends on what it held for each shard.
Where it led, the group elects a new leader if a majority is up, and placement names the member it elected.
Where it was a follower, its seat stays in the set and the shard runs one copy short.
And a shard whose only copy it held has to wait for it to return; [Backup, restore and disaster recovery](backup-and-restore.md) covers what to do when it will not.

A restarted broker only has to reopen its log and catch up on what it missed, whereas a replacement copies the whole log to a new broker.
That is why a follower's seat is given away only once the broker has been down or gone for the **restore delay**, `restore_after_millis` in the control plane's move policy, set by `FELIX_SHARD_RESTORE_AFTER_MS`.
It is also why that delay is minutes, not seconds.
Its default is five minutes.
After that, placement swaps the lost seat for a live broker, through the same membership change a drain uses, and lost seats go before draining ones.

If the delay is shorter than a restart, every rolling restart copies every shard once for each broker restarted.
Setting `FELIX_SHARD_RESTORE_AFTER_MS` to `0` never replaces a lost follower at all, though a set short of its factor is still topped up.

Once the dead broker's seats are replaced, nothing names it, and you can delete its record.
If its disk is gone for good, `felixctl node declare-dead` records that, which [Re-forming a group](../part5/re-forming-a-group.md) relies on.

### Moving one shard by hand

```sh
felixctl shard move orders 0 --to broker-3
felixctl shard move orders 0 --to broker-3 --dry-run
felixctl shard move sessions 2 --to broker-3 --cache
```

This is `POST /v1/shard-moves` with a body naming `tenant_id`, `namespace`, `stream`, `shard`, `kind` (`stream` or `cache`), `destination` and `dry_run`, and it needs `node.manage` on `cluster:*`.
While you move shards yourself, you may want placement's own moves out of the way.
Pausing placement does that, and the pause does not hold your move.

The answer names the step written, and `felixctl` prints it with the new assignment:

| Step | When | What happens |
| --- | --- | --- |
| `raft_leader` | The destination is a voting member | One write names it preferred leader. The group hands over once it is caught up and the caught-up voters are a majority. If it has not landed in two minutes, the move is given up |
| `raft_replace` | The destination is outside the set | It takes the leader's seat. The group adds it as a learner, changes the voters, and hands over. A one-copy shard grows to two first |
| `raft_move_undone` | You move a one-copy shard mid-move back to its leader | The destination leaves the set again |

When brokers report zones, the answer also says how many zones the shard's copies span before and after.

Placement may later move your shard again to keep leadership even, so if you want to keep an uneven layout, pause placement.
You also can't cancel a move, because each step is one membership change the group commits.
`felixctl shard move cancel` always answers `not_moving` on a shard with an assignment, and the way back is to move the shard back.

### When a move is refused

Every refusal is a 409, except an unknown shard or node, which is 404.

| Code | Why | What to do |
| --- | --- | --- |
| `member_down` | A member of the set is not serving. A change outside the set needs every member up, and one within it needs a majority | Bring the broker back, or wait out the restore delay for placement to replace its seat, then try again |
| `set_unsettled` | The group's target for its current set is not stored yet, or the group has not formed on it. An earlier change is still under way | Wait a few seconds and retry |
| `no_durable_storage` | The destination has no durable storage, and the shard is a durable stream's or a cache's | Pick a broker with a data directory |
| `not_a_member` | The destination is still a learner from an earlier change | Wait for that change to finish |
| `already_leader`, `at_capacity`, `destination_not_live`, `internal_node`, `region_not_allowed`, `destination_halted` | The destination cannot take the shard | Pick another destination |

### Zones and placement labels

A broker registers a zone from `FELIX_NODE_ZONE`.
A broker without one counts as a failure domain of its own, which means a cluster that reports no zones is as spread as it can be.
A replacement prefers a zone the staying members lack, and a balance swap never leaves a spread set short of a zone, but placement does not move a follower only to spread zones.
`felix_shards_zone_unspread` counts shards whose copies share a zone although brokers in another zone could hold them.
An operator's move is never refused for zones, though one that narrows the spread logs a warning.

A broker's labels are set at registration and by `PATCH`, and placement acts on two reserved ones, which the patch cannot change through `labels`:

- `felix.dev/node-role=internal`, from `FELIX_NODE_ROLE=internal`, holds no tenant shard; placement treats such a broker as draining. The patch's `internal` field changes it.
- `felix.dev/node-storage=none` marks a broker with no durable storage.

The patch's `capacity.max_shards` caps the roles a broker holds, leaders and followers counted alike.

### Brokers without durable storage

A broker started without `FELIX_DURABLE_STORAGE_DIR` registers with `felix.dev/node-storage=none`.
Placement gives it no durable stream's shard and no cache's shard, so it holds only in-memory stream shards.
An in-memory shard has one owner and no log, which makes moving one a single write naming a new owner, counted as `owner_replaced`.
Nothing is copied, and the new owner starts empty.

### Changing a stream's shape

At this release you can't change a stream's replication factor or shard count after creating it.
`PATCH` on a stream takes retention, consistency, delivery, durability and its mount, and has no field for either of those two.
[Keys and shards](../part1/keys-and-shards.md) explains why the shard count is fixed.

## Try it

Start a three-broker cluster and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows, with `felix-cluster up --nodes 3 --shards 3 --replication-factor 2`.

This cluster has one limit, which is that `felix-cluster up` runs placement only while the cluster starts.
A drain is recorded here and you can see what placement would write, but nothing moves, which makes it a good place to learn what an unfinished drain looks like.

List the brokers and the shards:

```sh
{{#include ../../labs/10.5-drain-a-broker/steps.sh:before}}
```

You should see something like:

```text
{{#include ../../labs/10.5-drain-a-broker/sample/before.txt}}
```

`broker-2` leads one shard of `orders`, and `broker-1` holds its other copy.
Ignore `STATE`, which reads `assigning` on a fresh cluster.

Try to drain `broker-2` with your context's token:

```sh
{{#include ../../labs/10.5-drain-a-broker/steps.sh:refused}}
```

You should see something like:

```text
{{#include ../../labs/10.5-drain-a-broker/sample/refused.txt}}
```

That token may view brokers, but not manage them.

Each broker's own credential holds `node.manage` on itself, and on this local, throwaway cluster you can borrow `broker-2`'s from its data directory.
In a deployment, use an operator's credential.

```sh
{{#include ../../labs/10.5-drain-a-broker/steps.sh:drain}}
```

You should see something like:

```text
{{#include ../../labs/10.5-drain-a-broker/sample/drain.txt}}
```

Only the lifecycle and the `ELIGIBLE` column changed, and the broker is still running and still sending heartbeats.

Ask what a placement pass would write now:

```sh
{{#include ../../labs/10.5-drain-a-broker/steps.sh:plan}}
```

You should see something like:

```text
{{#include ../../labs/10.5-drain-a-broker/sample/plan.txt}}
```

This is the drain's first phase, with `raft_leader` naming the other member of the group as leader.
The plan is only a preview, and no pass here will write it.

Publish six records with different keys, then read all three shards.
The seventh record is `felix-cluster`'s own probe:

```sh
{{#include ../../labs/10.5-drain-a-broker/steps.sh:serving}}
```

You should see something like:

```text
{{#include ../../labs/10.5-drain-a-broker/sample/serving.txt}}
```

The first column is the shard.
Every shard took writes and served them, including the one `broker-2` leads.
A draining broker keeps serving a shard until it has handed it off.

Now wait ten seconds, which is two passes at the default interval, and ask whether the drain has finished:

```sh
{{#include ../../labs/10.5-drain-a-broker/steps.sh:finished}}
```

You should see something like:

```text
{{#include ../../labs/10.5-drain-a-broker/sample/finished.txt}}
```

It has not, because `broker-2` still leads a shard and an assignment still names it.
Yet `shard moves` reports nothing, and the off-placement gauge reads zero on all three brokers.
Neither proves a drain is done: the gauge compares each group's voters with the brokers placement has named, and placement has named nothing new.

In a deployment you would repeat the first two commands until both print nothing.
First `broker-2` would lead nothing, and then its follower seat would be swapped to the broker outside the group, leaving no assignment that names it.
Only then is it safe to stop the process.

Cancel the drain.
`felixctl` has no command for this, so patch the broker back to `live`:

```sh
{{#include ../../labs/10.5-drain-a-broker/steps.sh:undrain}}
```

You should see something like:

```text
{{#include ../../labs/10.5-drain-a-broker/sample/undrain.txt}}
```

The broker is eligible again, and the plan has nothing left to do.

Draining only changes a broker's state.
Placement turns that state into moves and the groups carry them out, so judge a drain by what the assignments still say about the broker.

## The code

### When a follower counts as lost

This is in `plan_once`, in `services/felix-controlplane-service/src/cluster/placement/plan.rs`:

<!-- expect-end: }; -->
<!-- expect: // A follower whose broker has been down or gone long enough that -->
```rust
{{#include ../../../felix-src/services/felix-controlplane-service/src/cluster/placement/plan.rs:202:219}}
```

Listing: A follower's broker counts as lost once it is not serving and has been silent for the restore delay.

What to notice:

- `restore_after` is `None` when the variable is `0`, and then nothing is ever lost.
- The clock is the time of the reports this pass reads, so with no reports, nothing is copied.
- A `draining` broker is serving, so it is never lost, and the drain moves it instead.

### When balance waits

A little further down the same function:

<!-- expect-end: }; -->
<!-- expect: // A broker down and not yet replaced: brokers are busy failing over or -->
```rust
{{#include ../../../felix-src/services/felix-controlplane-service/src/cluster/placement/plan.rs:226:239}}
```

Listing: Balance holds while any broker went down within the restore window.

What to notice:

- This mirrors `is_lost`: `< window` here, `>= after` there. A down broker holds balance until it is lost.
- With the delay set to `0`, the window is still five minutes, so a dead broker releases balance in the end.

### An operator's move outside the set

This is `raft_seat_move`, in `services/felix-controlplane-service/src/cluster/placement/operator.rs`:

<!-- expect-end: } -->
<!-- expect: /// Give a Raft shard's leader seat to `destination`, outside its set. Every -->
```rust
{{#include ../../../felix-src/services/felix-controlplane-service/src/cluster/placement/operator.rs:434:474}}
```

Listing: An operator's move to a broker outside the set needs every member serving, room on the destination and a settled set.

What to notice:

- Any member not serving gives `member_down`, before anything else is checked.
- `seat_open` is the one-change-at-a-time rule. Its failure becomes `set_unsettled`.
- A one-copy shard gets `grown`: the leader and the destination, shrunk once the destination votes.
- `expected_generation` makes the write conditional, which means a pass that changed the shard first wins.

## What goes wrong if you get this wrong

With a restore delay shorter than a restart, every broker restart in a rolling upgrade would count as a loss.
Placement would copy each of its followers' logs to another broker instead of letting it catch up in seconds.

If balance carried on during a failover, each hand-over it made would close another shard for writes while the brokers left were still busy opening the dead broker's shards.

And a broker removed without a drain leaves each shard it followed a copy short until the restore delay passes, with the majority gone if one more member is lost in that window.

## Proving it

You don't need any brokers to run the placement tests, because they build a cluster in memory and plan one pass:

```sh
cargo test -p felix-controlplane-service --lib cluster::placement::tests::
```

In `tests/raft_leaders.rs`, `a_raft_follower_lost_past_the_delay_is_replaced` checks that a follower silent for one minute stays and one silent for ten is swapped.
The balance hold is covered by `a_raft_leader_balances_outside_its_set_only_while_nothing_recovers`, and a new broker getting shards by `a_raft_leader_balances_onto_a_broker_that_holds_no_seat`.
In `tests/raft_drain.rs`, `an_rf3_drain_moves_the_lead_then_the_copy` checks the drain's two phases, and `a_drain_moves_a_one_member_raft_shard_to_a_live_broker` the one-copy case.
In `tests/operator.rs`, `an_operator_move_is_refused_where_placement_would_not_make_it` checks the refusals, including `member_down`.

**Try breaking it.**
In `plan_once`, drop the restore delay from `is_lost`, so any silent broker counts as lost:

```rust,broken
&& now.saturating_sub(node.status.last_heartbeat_at_millis) > 0
```

Before you run it, predict what placement does with a follower whose broker went quiet one minute ago.

```sh
cargo test -p felix-controlplane-service --lib cluster::placement::tests::raft_leaders::
```

`a_raft_follower_lost_past_the_delay_is_replaced` fails on its first check.
After one minute of silence the plan holds a move swapping the follower for `broker-d`, so `assert_eq!(early.moves().count(), 0)` prints `left: 1` and `right: 0`.
Other tests with a down member may fail too.
Revert the change when you are done.

**What an operator would see.** Every rolling restart would become a wave of full copies, with `felix_shard_move_steps_total{step="raft_replace"}` jumping for each restarted broker.

## Operating notes

### Set the restore delay above your longest restart

<div class="in-production">

**In production:** we recommend keeping `FELIX_SHARD_RESTORE_AFTER_MS` above your longest broker restart. Its default is five minutes. See [Tuning](https://docs.getfelix.dev/deployment/scaling/#tuning).

**Why:** It is how long a follower's broker may be gone before placement copies the shard to another broker. If you set it below a restart, a rolling restart copies every shard once per broker.

</div>

## Further reading

- [Control plane](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/control-plane.md), "Raft shards": every step placement writes, and every refusal.
- [Adding, draining and removing brokers](https://docs.getfelix.dev/deployment/scaling/) and [Moving shards by hand](https://docs.getfelix.dev/deployment/moving-shards/). Parts of these pages are out of date at this release.
- [Observability](observability.md) for the placement metrics, and [Diagnosing and inspecting](diagnosing.md) for `felixctl inspect shard` on a group that will not settle.

## What comes next

Moving shards keeps a cluster serving while brokers come and go, but only while a majority of each group survives.
When one doesn't, whether through a lost disk, a lost broker holding the only copy or a lost cluster, you need [Backup, restore and disaster recovery](backup-and-restore.md).
