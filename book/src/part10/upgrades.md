# Upgrades and fleet features

> How does a cluster move to a new release, and what can never be rolled back?

*Terms used here:* [control plane](../appendices/glossary.md#control-plane), [broker](../appendices/glossary.md#broker), [metadata level](../appendices/glossary.md#metadata-level), [fleet feature](../appendices/glossary.md#fleet-feature), [finalize](../appendices/glossary.md#finalize), [capability](../appendices/glossary.md#capability), [baseline](../appendices/glossary.md#baseline), [segment](../appendices/glossary.md#segment), [heartbeat](../appendices/glossary.md#heartbeat), [drain](../appendices/glossary.md#drain)

## The short answer

Felix 0.8 has no upgrade path from 0.7.
Every 0.8 cluster starts as a new cluster on empty storage and finalizes its release's fleet features by itself.
This chapter is about the upgrades after that, from one 0.8 build to a later one and to later releases.

Upgrade the control plane first, one member at a time, then the brokers one at a time, then the clients whenever you like.
Each place where two builds meet has its own guard.
We ship changes that would split the fleet as fleet features.
On an upgraded cluster a feature the new build adds stays off until you finalize it.

Two things are one-way.
A finalized fleet feature can never be turned off, and a broker without it is refused from then on.
A segment written at a newer storage format can't be read by a build that predates it.
Before either, any broker can go back to the build it came from.
After either, rolling back means a build that still has the feature, or a restore from backup.

## How it works

### Where two builds meet

For as long as a rolling upgrade lasts, your cluster is running two builds that have to work with each other.
They meet in five places, and we guard each one differently:

| Where | Between | What guards it | Book chapter |
|---|---|---|---|
| Client protocol | client and broker | Flags agreed per connection, above a frozen baseline | [Negotiation, not versions](../part4/negotiation-not-versions.md) |
| Internal protocol | broker and broker | A version on every frame, capabilities and a Raft layout range per peer | [Brokers talking to brokers](../part4/brokers-talking-to-brokers.md) |
| Control-plane commands | control-plane member and member | Metadata levels | [The control plane](../part5/the-control-plane.md#metadata-levels) |
| Fleet features | every broker and every other | Off until finalized | [The control plane](../part5/the-control-plane.md#fleet-features) |
| Storage format | a broker and its own disk | A version in every segment header | [Segments and the byte format](../part3/segments-and-the-byte-format.md#versions) |

On most of them old and new builds interoperate, but two kinds of change can't be mixed at all.
The internal protocol's version, `INTERNAL_VERSION`, is 1, and a frame at any other version is refused, so a release that changes it can't be rolled: every broker stops, is upgraded, and starts again.
The storage format doesn't negotiate either, and the [rollback section](#rollback) below deals with it.

### Why the control plane goes first

Finalizing some fleet features makes the control plane write something that an older control-plane member can't store.
That is a matter of metadata levels, and they are why we have you start with the control plane.
The REST traffic between brokers and the control plane wouldn't force either order.
Its shapes are additive: a field a broker doesn't know is ignored, and one the control plane doesn't send takes its default.
Levels are different.
As [The control plane](../part5/the-control-plane.md#metadata-levels) showed, each kind of command has one, and the leader proposes a command only once every member says it can apply it.
At this tag the newest level is 57.
Several fleet features need a level of their own before they can be finalized:

| Finalizing | Needs every member at level |
|---|---|
| `jump_hash_routing` | 3 |
| `stream_incarnations` | 10 |
| `cache_incarnations` | 14 |
| `raft_alone_reform` | 55 |
| any other feature | 2 |

If some member lacks the level a finalize needs, the finalize is refused until you upgrade that member.

Levels also guard the control plane's own rollback.
A member must run a build at or above the group's join floor, which is the highest level the applied state already depends on.
If one comes back below it, for example after its volume was lost, the leader holds it: it sends that member no entries and no snapshot, and sets `felix_meta_raft_member_below_floor` to 1 for it.
The group keeps committing, but until you upgrade that member it can survive one fewer failure.

<div class="in-production">

**In production:** upgrade control-plane members one at a time, then brokers one at a time, and then clients whenever you like. Between brokers, wait for each one to report ready and for its shards to be back in their replica sets. Check that `felix_broker_raft_shards_stopped_on_storage_error` is 0 before moving to the next broker. See [Upgrade order](https://docs.getfelix.dev/deployment/upgrades/#upgrade-order).

**Why:** brokers serve from the catalog they hold while a control-plane member restarts, and the client protocol negotiates, so clients can move at any time. A copy that stopped during one restart won't be there for the next.

</div>

```mermaid
flowchart TD
    CP["1. control-plane members,<br/>one at a time"] --> BR["2. brokers, one at a time:<br/>ready, shards back, 0 stopped copies"]
    BR --> SOAK["run the new build<br/>for as long as you want<br/>the option to roll back"]
    SOAK --> DRY["felixctl features finalize X --dry-run"]
    DRY -->|"names a broker that lacks it"| BR
    DRY -->|"would enable"| FIN["felixctl features finalize X --yes"]
    FIN --> ONE["one-way: a broker without X<br/>is refused from now on"]
    BR -.->|"any time before the finalize"| BACK["roll any broker back"]
    CL["3. clients, any time"]
```

<p class="figure-caption">A rolling upgrade. Everything above the finalize can be reversed. The finalize cannot.</p>

### The mixed-version window

Between the first broker restarting and the last, old and new brokers run side by side.
They must never disagree about how a key maps to a shard or about which Raft entry kinds a member must accept.
Fleet features take care of that, because a new build reports its features but uses none of them until they are finalized.
Two other mechanisms from earlier chapters cover the traffic.
A broker sends a peer a message only in a form that peer said it reads, using the peer's capabilities and Raft layouts.
A new message kind sent to an older peer is answered `UnsupportedKind` ([Brokers talking to brokers](../part4/brokers-talking-to-brokers.md#saying-what-you-can-do)).
On the client side, every 0.8 client and broker offers the same frozen baseline, and anything above it is agreed per connection ([Negotiation, not versions](../part4/negotiation-not-versions.md#the-baseline)).

The window still has a cost.
Each broker restart moves leadership of the shards that broker led.
On a `periodic` or `none` broker it can cost more.
A stop that isn't recorded as clean can also give the broker a new storage id.
Then every shard it follows is copied to it again.
[Configuration, startup and shutdown](configuration-and-lifecycle.md#the-clean-stop-record-and-what-a-kill-leaves) explains when.

### Fleet features at this tag

A member whose build predates a new Raft entry kind, such as a trim, a commit or a group write, refuses the entry whole, and replication to that member stops there.
So the leader may not write the first one until every member can read it, and that is the reason behind most of our fleet features.
[The control plane](../part5/the-control-plane.md#fleet-features) explained the mechanism.
`felix_common::fleet::IMPLEMENTED` lists every feature this build reports, and the table has the ones a Raft cluster acts on, with the chapter that explains each.
A new cluster turns on all of them by itself except `publisher_principal` ([below](#what-a-new-cluster-finalizes-by-itself)):

| Feature | What finalizing it turns on | Needs first | Chapter |
|---|---|---|---|
| `jump_hash_routing` | New streams map keys to shards with jump hashing | | [Keys and shards](../part1/keys-and-shards.md) |
| `raft_written_commit` | On `periodic` and `none` brokers, a Raft entry counts once written, not once flushed | | [Making it durable](../part2/making-it-durable.md) |
| `raft_conditional_batches` | A conditional publish of several records | | [Claiming a place in line](../part2/claiming-a-place-in-line.md) |
| `head_trim`, `raft_head_trim` | Head trims on a Raft stream shard | `raft_head_trim` needs `head_trim` | [Retention and trimming](../part3/retention-and-trimming.md) |
| `raft_stream_purge` | Freeing the disk below a trim, with stream snapshots | `head_trim`, `raft_head_trim` | [Snapshots and catching up](../part5/snapshots-and-catching-up.md) |
| `record_headers`, `raft_record_headers` | Record keys and headers stored in Raft entries | `raft_record_headers` needs `record_headers` | [Kafka over the same log](../part6/kafka.md) |
| `publisher_principal` | Each record stores the principal that published it | | [Event and ack frames](../part4/event-and-ack-frames.md) |
| `raft_follower_read` | A follower serves offset reads after a read index | | [Reading safely](../part5/reading-safely.md) |
| `raft_alone_reform` | A lone copy re-forms itself after a crash | | [Re-forming a group](../part5/re-forming-a-group.md) |
| `raft_consumer_groups` | Consumer groups on a Raft stream shard | | [Queues](../part6/queues.md) |
| `atomic_commit`, `raft_atomic_commit` | Atomic commits on a Raft stream shard | `raft_atomic_commit` needs `atomic_commit` | [Atomic commits and keyed state](../part6/atomic-commits-and-keyed-state.md) |
| `stream_incarnations`, `cache_incarnations` | A stream or cache deleted and created again under the same name starts empty | | felix's [durable storage](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/durable-storage.md) notes |
| `raft_abandon` | The control plane may give up a Raft group whose every copy is lost | | felix's [per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md#abandoning-a-lost-group) notes |

`IMPLEMENTED` also lists six features that none of the Raft paths this book traces reads.
One of them, `record_generations`, gates format version 9 for logs other than a Raft log, whereas a Raft log writes version 9 from its first segment.

### Seeing what is supported and enabled

When one broker is behind, a feature it lacks goes missing from "supported", and the list doesn't tell you which broker that is.
You get the list from `felixctl features ls`, which asks the control plane's `GET /v1/fleet/features`.
It prints three lines: how many brokers are serving, the features every one of them supports, and the features that are enabled.
To find the broker, use the dry run.

`felixctl features finalize <feature> --dry-run` changes nothing.
It answers that the feature can be finalized, that it is already enabled, that it needs another feature finalized first, or which serving brokers lack it.
It doesn't count a broker that is down, and that broker will be refused if it comes back on the old build, so replace or retire it before you finalize.

### Finalizing

Once a feature is on, brokers write things an older build can't read: an entry kind, a key mapping, a directory layout.
An older broker let in after that would refuse what the fleet had already written, which is why we made finalizing one-way.
The control plane answers such a broker's registration with 409, naming the missing feature, and the broker exits.
The broker side agrees, and treats a heartbeat answer that lacks a feature it already has as stale and ignores it.

Because there is no way back, `felixctl features finalize <feature>` asks before it acts:

```text
Finalize <feature>? This is one-way: brokers without it are refused from then on.
```

Pass `--yes` to skip the question, which a script must.
The control plane checks again under the lock that registrations take, so a broker without the feature can't slip in meanwhile.
Each broker then turns the feature on at its next heartbeat, logs "an operator finalized this fleet feature; enabled", and sets the gauge `felix_broker_fleet_feature_enabled{feature="..."}` to 1.

### What a new cluster finalizes by itself

Every 0.8 cluster starts here, as a new cluster on empty storage.
[The control plane](../part5/the-control-plane.md#fleet-features) gave the conditions for a cluster to count as new, and the code checks them at each broker registration, in two parts.
Before the registration lands, `never_placed` checks that the store was never restored from a backup, that its group did not form over existing data, and that no shard assignment was ever written.
After it, `is_new_cluster` also needs every broker record at incarnation 0.
A record's incarnation goes up each time its broker registers again, so one restarted broker ends a cluster's newness, as does the first shard placed.
Streams and caches created before the first broker registers don't count against it.
A new cluster finalizes the features in `NEW_CLUSTER`, in order, through the same checks as an operator's finalize, and in practice that happens at the first broker registration.
The list is every feature in `IMPLEMENTED` except two, which stay the operator's: `publisher_principal`, which we leave to you because it grows every record by its publisher's id, and `record_generations`.
If some serving broker doesn't report a feature, that feature stays off, along with the features that need it, and is left to the operator.

The finalize also needs every control-plane member at the newest metadata level.
If one is still starting, the control plane retries in the background, first after 1 second and doubling up to 30 seconds between tries, for up to 600 seconds.
If it gives up, it logs a warning, and you finalize the features by hand with `felixctl features finalize`.

After that, a feature that a later build adds stays off until you finalize it, by the steps above.
The same holds for a cluster first started on an earlier 0.8 preview: if its first registration didn't finalize a feature because its build didn't have it, that feature is the operator's.

### Rollback

Rolling back can be as easy as reversing the upgrade order, or it can take a restore from backup.
It depends on what changed.

| What changed | Can a broker go back? |
|---|---|
| Nothing versioned | Yes. Reverse the order above |
| A client capability | Yes. Clients lose what the older broker does not advertise |
| A new internal message kind | Yes, once every broker is back on the old build |
| A fleet feature, not finalized | Yes, broker by broker |
| A fleet feature, finalized | Only to a build that still has the feature |
| `INTERNAL_VERSION` | Only as a cutover again: every broker at once |
| The storage format | No. Restore from backup |

The storage format needs the most care, because nothing in the control plane guards it.
A broker that has written even one segment at a new version can't be rolled back to a build that predates that version, since the older build refuses its own data directory.
Each segment header carries the format version it was written at.
A build reads versions 2 to 9, and rather than misread a segment from a newer build, it refuses it as corruption ([Segments and the byte format](../part3/segments-and-the-byte-format.md#versions)).
A new record kind within version 9 behaves the same way: a build that predates the kind refuses the log that holds it.

Two more limits apply.
Once `raft_written_commit` is finalized, a broker must not go back below the build that carries the copy's `raft-reserved` reservation.
That is because every copy counts an entry only below it, and because a later epoch needs it to start above every index a lost tail gave out ([Re-forming a group](../part5/re-forming-a-group.md)).
A new 0.8 cluster finalizes that feature at its start, so for you this limit applies from the first day.
The other limit is on the control plane, where a member can't go back below a level the group has already written at.
That is the hold described earlier.

<div class="in-production">

**In production:** take a backup before any upgrade that changes the storage format, and treat the rollout as one-way. See [Storage format](https://docs.getfelix.dev/deployment/upgrades/#storage-format-the-one-that-does-not-roll-back).

**Why:** the older build refuses a segment from a newer one instead of skipping it, so the only way back is a restore. [Backup, restore and disaster recovery](backup-and-restore.md) covers taking and restoring one.

</div>

### Upgrading clients

Upgrading a client can't make a request work before the fleet is ready for it.
A broker can advertise a request and still refuse it until the matching fleet feature is finalized: a trim on a Raft shard, for instance, is refused with `feature_not_enabled` before `raft_head_trim`.
Otherwise you can move clients whenever you like, because nothing on the client wire is one-way, as [the mixed-version window](#the-mixed-version-window) showed.

## The code

### Features only turn on

This is how a broker takes the enabled set, in `crates/server/felix-common/src/fleet.rs`:

<!-- expect-end: } -->
<!-- expect: /// Take the enabled set from a heartbeat. Returns the features this -->
```rust
{{#include ../../../felix-src/crates/server/felix-common/src/fleet.rs:555:577}}
```

Listing: A heartbeat can only add features; a registration's answer replaces the set.

What to notice:

- A control-plane member whose copy lags can answer a heartbeat with an older set, so `observe` uses `fetch_or`, and a feature missing from that answer stays on.
- A registration's answer is exact, so `restart` uses `swap` to replace the set, and returns what it turned off. That list is empty unless the control plane lost its state.
- `bits` maps names through what this broker reported. A name it never reported has no bit, which means the fleet can never enable here a feature this build lacks.

### What a new cluster starts with

This is the list, in `services/felix-controlplane-service/src/cluster/fleet.rs`:

<!-- expect-end: ]; -->
<!-- expect: /// The features a cluster created on this release starts with. A finalize -->
```rust
{{#include ../../../felix-src/services/felix-controlplane-service/src/cluster/fleet.rs:264:297}}
```

Listing: `NEW_CLUSTER`: every implemented feature but two, each after the ones it needs.

What to notice:

- The comment gives the reason for the whole rule: a finalize is one-way so that an upgraded fleet can roll back before it.
- Order matters here. We put `head_trim` before `raft_head_trim`, and `raft_stream_purge` after both, so a finalize in list order never meets an unmet prerequisite.
- The array's length is part of its type, so adding a feature here has to be a deliberate edit.

## What goes wrong if you get this wrong

Suppose finalizing were not one-way, and a broker without `raft_consumer_groups` could still register after the finalize.
By then the fleet has already written group entries into stream shard logs.
If placement put a copy of such a shard on the late broker, its Raft member would refuse the first group entry, and replication to it would stop there for good.
That copy would still count as a member of the group, so the shard could survive one fewer failure, and the cluster would behave differently depending on which broker held a copy.
That is the split fleet features exist to prevent.
So the 409 at registration keeps the broker out, and it exits with the reason rather than serving half a feature.

The storage format fails in a plainer way.
A broker you roll back past a format it wrote doesn't start: its log reports a segment version "written by a newer build", and the broker refuses to open the log rather than misread it.

## Proving it

The broker-side gate is tested in `crates/server/felix-common/src/fleet/tests.rs`:

```sh
cargo test -p felix-common --lib fleet::
```

`a_lower_heartbeat_answer_does_not_turn_a_feature_off` observes an empty answer after a feature is on, and checks it stays on.
`registering_again_starts_from_that_answer` checks that a registration's answer does replace the set.
`a_gate_never_enables_a_feature_this_broker_did_not_report` checks the third bullet of the listing.

The control-plane side is in `services/felix-controlplane-service/src/cluster/fleet/tests.rs`:

```sh
cargo test -p felix-controlplane-service --lib cluster::fleet::
```

`a_new_cluster_leaves_publisher_principal_to_the_operator` checks that exactly `publisher_principal` and `record_generations` are left out of `NEW_CLUSTER`.
`a_restored_store_is_not_new` and `a_broker_that_registers_again_is_not_new` check that an existing cluster never finalizes by itself, and `nothing_is_refused_before_a_finalize` covers the rollback window.

The storage side has `a_newer_segment_version_says_a_newer_build_wrote_it`:

```sh
cargo test -p felix-storage --lib a_newer_segment_version_says_a_newer_build_wrote_it
```

**Try breaking it.**
In `FleetGate::observe`, take a heartbeat's answer as the whole truth:

```rust,broken
let before = self.enabled.swap(bits, Ordering::AcqRel);
```

Before you run it, predict what a broker does when a control-plane member whose copy lags answers a heartbeat without a feature the fleet finalized.

Run the gate tests again.
`a_lower_heartbeat_answer_does_not_turn_a_feature_off` fails at its last line, `assertion failed: gate.supports(ROUTING)`.
The empty answer switched the feature off.
The line before it still passes, because it checks that `observe` reports nothing turned on, and `observe` returns only what it enabled, not what it lost.
Revert the change when you are done.

**What an operator would see.** A broker that flips features off and on as heartbeats land on members of different freshness. With consumer groups on Raft shards, that broker would refuse group operations for one heartbeat and serve them the next. Nothing is logged when a feature goes off, yet each time it comes back the broker logs "an operator finalized this fleet feature; enabled" again, though no operator did anything.

## Operating notes

### Give every broker the same configuration before a new cluster starts

<div class="in-production">

**In production:** give every broker the same settings before any of them starts, since the first broker to register decides what a new cluster finalizes. See [A new cluster: the first broker's configuration wins](https://docs.getfelix.dev/deployment/upgrades/#a-new-cluster-the-first-brokers-configuration-wins).

**Why:** if a setting drops a feature from a broker's report and that broker registers first, the feature stays out of the new cluster's finalize. If it registers later instead, it is refused with 409. Finalizing is one-way, so the only way to change what a new cluster finalized is to create it afresh.

</div>

## Further reading

- [Upgrades and compatibility](https://docs.getfelix.dev/deployment/upgrades/): the five surfaces, the per-feature notes and the runbook. Parts of this page are out of date at this release.
- [Control plane](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/control-plane.md), "Fleet features": the full rules. Parts of this document are out of date at this release.
- [`fleet.rs`](https://github.com/GetFelix/felix/blob/{{felix_ref}}/crates/server/felix-common/src/fleet.rs): each feature's own comment says what it gates.

## What comes next

An upgrade keeps the cluster's shape and changes its builds.
[Scaling and moving shards](scaling-and-moving-shards.md) does the reverse, changing the shape while the builds stay put: you add and remove brokers, and move a shard's copies from one to another.
