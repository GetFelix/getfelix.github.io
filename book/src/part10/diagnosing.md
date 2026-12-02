# Diagnosing and inspecting

> How do you find out what is wrong with a broker or a shard?

*Terms used here:* [Raft group](../appendices/glossary.md#raft-group), [leader](../appendices/glossary.md#leader), [follower](../appendices/glossary.md#follower), [learner](../appendices/glossary.md#learner), [term](../appendices/glossary.md#term), [generation](../appendices/glossary.md#generation), [control plane](../appendices/glossary.md#control-plane), [torn tail](../appendices/glossary.md#torn-tail), [overflow policy](../appendices/glossary.md#overflow-policy), [consumer group](../appendices/glossary.md#consumer-group), [unknown outcome](../appendices/glossary.md#unknown-outcome), [error code](../appendices/glossary.md#error-code).

## The short answer

Ask the brokers, not the control plane.
The control plane knows what placement intends.
Only the brokers know what their Raft groups and their disks are doing.

Four tools answer most questions.
`felixctl inspect shard` asks every broker that holds a shard for its own view of it.
`felixctl inspect subs` asks every broker for the subscriptions it serves.
`felixctl group describe` shows where a consumer group stands on each shard.
`felixctl data inspect` reads a data directory from disk, with no broker running.
All four only read, so all four are safe on a live cluster.
Each failure below is written as what you see, what to run, what it means, and which chapter explains the mechanism.

## How it works

### The tools, and what each one reads

| Tool | Reads | Needs | Safe on a live system |
| --- | --- | --- | --- |
| `felixctl inspect shard` | Each broker's snapshot of the shard: phase, Raft role, tail, and on the leader its account of each member | A token allowed `node.view` on `cluster:*` | Yes. The broker takes no lock and opens no log that is not open already |
| `felixctl inspect subs` | Each broker's subscriber queues | The same grant | Yes |
| `felixctl group describe` | The shard leader's table for one group | `group.consume` on the group | Yes |
| `felixctl data inspect segments` and `records` | The files in a data directory | Read access to the directory | Yes. Every file is opened read-only |
| `/metrics` on the metrics listener, `FELIX_BROKER_METRICS_BIND` | Counters and gauges | Network access. The listener has no authentication | Yes |

The two `inspect` commands go over the client listener, the same QUIC port a publisher uses.
A token not granted `node.view` on `cluster:*` exactly is refused with `forbidden` and the message `shard_inspect needs node.view:cluster:*`, or the same for `subscriptions_list`.
[Tokens and RBAC](../part8/tokens-and-rbac.md) explains why a wildcard grant does not count.

`felixctl data` does not do the work itself.
It runs the `felix-broker` binary's own `inspect` subcommand on the host that holds the directory, found through `--broker-bin`, then `$FELIX_BROKER_BIN`, then `PATH`.
[Recovery](../part3/recovery.md) showed that it binds nothing, reads no configuration, and runs only the plan startup recovery makes.

### How `inspect shard` builds its answer

No single broker can describe a shard.
The leader knows its members only as its Raft group sees them, and a stopped copy knows only itself.
So felixctl asks each one and puts the answers together:

```mermaid
sequenceDiagram
    participant F as felixctl
    participant CP as Control plane
    participant A as Broker A
    participant B as Broker B
    participant C as Broker C
    F->>CP: the shard's assignment (if a URL is set)
    CP-->>F: generation, preferred leader, replicas
    F->>A: shard_inspect
    A-->>F: role, phase, tail, members' states
    F->>B: shard_inspect
    B-->>F: its own phase and tail
    F->>C: shard_inspect
    Note over F,C: no answer: listed as unreachable
```

<p class="figure-caption">felixctl takes the assignment from the control plane when a control-plane URL is configured, else from the broker it connects to, then asks every broker in it.</p>

A broker reports its role from its Raft group, not from the assignment, which names only the [preferred leader](../part5/the-control-plane.md).
When the two differ, the named broker says so: `not serving: not_assigned_here, broker-b leads it at term 7`.
That is not a fault: it tells you where the leader is.

### Exit codes

Scripts can branch on how felixctl ends.
For every command that talks to a cluster, the status is one of these:

| Status | Meaning |
| --- | --- |
| 0 | Success |
| 1 | Anything not covered below |
| 2 | Bad arguments, or settings missing or unreadable |
| 3 | No broker or control plane could be reached |
| 4 | A broker or the control plane refused the request |
| 5 | The key, resource or context does not exist |
| 6 | A write may have been applied: the broker stopped waiting for it |

`felixctl data` ends with the broker binary's own status, or 128 plus the signal that killed it.
Those statuses mean something else:

| Status | `data inspect segments` | `data inspect records` |
| --- | --- | --- |
| 0 | Every shard opens as it is | The range read cleanly |
| 1 | An I/O error | An I/O error |
| 2 | Bad arguments | Bad arguments |
| 5 | The directory or named shard is not there | The same, or the offset is below the oldest segment or past the end |
| 6 | Startup would repair a shard | The read ended at a torn tail startup would cut |
| 7 | Startup would refuse a shard, or a record fails its checksum | A record in the range is damaged, or an offset inside the log has no record |

So a 6 means different things from `felixctl data` and from the rest.
At this release only `felixctl stream trim` ends with 6 among the rest.
A `pub` refused with `quorum_timeout`, whose outcome is unknown, ends as an ordinary refusal, so a script must read the error too.

### A broker will not start, or will not open a shard

**What you see.** The broker exits at startup with `corruption detected: ...`.
Or it runs, `felix_broker_shard_open_failures_total` rises, and `inspect shard` shows the shard's phase as `failed` with the open error as the detail.

**What to run.** `felixctl data inspect segments` on the data directory, with the three settings the broker runs with: `--repair-checksum-tail`, `--index-spacing` and `--verify-all-on-open`.
Then `felixctl data inspect records DIR TENANT/NAMESPACE/NAME/SHARD --damage` to see the records around the first one that fails.
A shard you name is looked for at incarnation 0 unless `--incarnation` gives the one the catalog shows.

**What it means.** `clean` opens.
`repair` cuts only what no client was told is stored, and the broker makes exactly that repair when it starts.
`refuse` means damage in bytes that may hold acknowledged records.

**Where it is explained.** [Recovery](../part3/recovery.md) has the verdicts and what to do with a refusal.
Restoring a copy is in [Backup, restore and disaster recovery](backup-and-restore.md).

### A shard has no leader, or will not take writes

**What you see.** Publishes to one shard fail with `shard_unavailable` while its other shards work.
The error's `detail.reason` says why, such as `not_assigned`, `owner_unavailable`, `not_ready`, `stale` or `moving`.
`shard_unavailable` is retryable, so look further only when it does not clear.

**What to run.** `felixctl inspect shard orders --shard 3`.

**What it means.** Read the `leader` line first.
It is the answer of the broker the assignment names:

| Leader line | Meaning |
| --- | --- |
| `serving` | Its Raft member leads the group. Look at the members below. |
| `not serving: not_assigned_here, broker-b leads it at term 7` | Another member leads. Inspect that broker. |
| `not serving: not_assigned_here, no leader is known at term 7` | The group has no leader. Usually an election is under way, or too few members answer to win one. |
| `not serving: opening, ...` | The broker is still recovering the shard's log. Clients get `not_ready`. |
| `not serving: failed, ...` | The log could not be opened. Go to the section above. |
| `unreachable` | felixctl could not reach that broker at all. |

A group that stays without a leader cannot reach a majority of its members.
Bring the missing members' brokers back.
If a majority is gone for good, the group has to be re-formed with `felixctl raft reform plan`, which changes nothing until you apply it.

**Where it is explained.** [Terms, leases and fences](../part5/terms-leases-and-fences.md) explains terms and elections.
[Re-forming a group](../part5/re-forming-a-group.md) explains the re-form.

### A follower is lagging or stopped

**What you see.** `felix_shards_under_replicated` on the control plane stays above zero, or `felix_broker_raft_shards_stopped_on_storage_error` on a broker is above zero.

**What to run.** `felixctl inspect shard` for the shard, and read the member rows:

```text
REPLICA   ROLE      NEXT OFFSET  LAG  FENCE  STATE
broker-a  leader    1048576      -    -      active
broker-b  follower  -            -    -      shipping
broker-c  learner   -            -    -      stalled
```

**What it means.** The leader's row shows its tail.
Each other row is the leader's account of that member.
`NEXT OFFSET`, `LAG` and `FENCE` stay `-` on a Raft shard, because a Raft group counts log entries, not stream offsets.
`ROLE` is `follower` for a voter and `learner` for a member still being added.
`STATE` is `shipping` when the member has answered the leader and matched its log, and `stalled` otherwise.
A new member starts `stalled` until its first answer.

For a `stalled` member, check that its broker is up and its peer port is reachable.
A member that has fallen behind a trimmed log is sent a snapshot, so falling behind alone never needs a rebuild.

A copy stopped by a storage error is in no majority.
A publish to it on that broker is refused with `not_ready` and the message `this broker's copy of the shard was stopped by a storage error`.
The broker's answer to `inspect shard` carries the term and the error in its `raft.stopped` field.
At this release that field is left out of what felixctl prints, but the Rust client's `Connection::inspect_shard` returns it.

**Where it is explained.** [When a flush fails](../part3/when-a-flush-fails.md) explains why a copy stops.
[Snapshots and catching up](../part5/snapshots-and-catching-up.md) explains how a member catches up.

### Publishes time out, or are refused as overloaded

| Error | Retry class | What it says |
| --- | --- | --- |
| `quorum_timeout`, `the batch did not reach a majority within 5s` | Outcome unknown | The leader wrote the batch, and a majority did not confirm it in time |
| `overloaded`, such as `publish admission timed out` | Retryable | The broker had no room in its publish queue, or its byte budgets, in time |
| `shard_unavailable` | Retryable | See the section above |

**What to run.** For `quorum_timeout`, `felixctl inspect shard`.
If the followers are `stalled` or `unreachable`, no majority can form, and every `Quorum` write to the shard waits out `FELIX_PUBLISH_QUORUM_TIMEOUT_MS`, 5000 ms by default.
For `overloaded`, look at that broker's CPU and its `/metrics`.

**What it means.** A `quorum_timeout` is not a refusal: the record may still commit, so only an idempotent producer may send it again.

**Where it is explained.** [A publish arrives](../part2/a-publish-arrives.md) explains the publish queue and who is refused.
[Claiming a place in line](../part2/claiming-a-place-in-line.md) explains the wait for a majority.
[Unknown outcomes and retries](../part7/unknown-outcomes.md) explains the retry classes.

### A subscriber is dropping records or lagging

**What you see.** A subscriber of a durable stream sees offsets jump, or ends with `subscription_lagged`.
Or records arrive later and later.

**What to run.**

```sh
felixctl inspect subs orders --dropping
felixctl inspect subs orders --shard 0
```

```text
NODE      STREAM/SHARD           SUB  CONNECTION          PRINCIPAL  POLICY    QUEUE    DROPPED  POSITION  TAIL     BEHIND
broker-a  acme/default/orders/0  4    17 10.0.4.12:50122  p:billing  drop_new  498/512  0        1040000   1048576  8576
```

**What it means.** Run it a few times. `QUEUE` is depth and capacity in batches, and `DROPPED` counts records.
`POSITION` is one past the last offset taken from the queue for the client, `TAIL` the shard's next offset, and `BEHIND` the difference.
A full queue under the default overflow policy drops the batch for that subscriber only.
One subscriber behind points at that client; every subscriber on a broker behind points at the broker.

A page holds 100 subscriptions per broker unless `--limit` says otherwise, and at most 1000; felixctl prints the `--cursor` that continues.

**Where it is explained.** [Fanout](../part2/fanout.md) explains the queues and the overflow policy.
[Subscribing](../part2/subscribing.md) explains gaps.
[Slow consumers](../part7/slow-consumers.md) is the client's side.

### A consumer group is stuck

**What you see.** A group's lag grows, though workers are running.

**What to run.** `felixctl group describe orders billing`:

```text
SHARD  COMMITTED  TAIL   LAG   IN_FLIGHT  OWED  DEAD_LETTERS
0      1500       9200   7700  1          0     0
```

**What it means.** `COMMITTED` is the offset below which everything is finished, and `LAG` is `TAIL` minus `COMMITTED`.
The cursor moves only over a run of finished records.
So one record a worker holds and never settles keeps `COMMITTED` still, however many records after it are done.
It stays until the claim lapses at its visibility timeout and the record is owed again.
A record owed again too many times becomes a dead letter, and `DEAD_LETTERS` counts those.
`IN_FLIGHT` and `OWED` are the leader's memory, so they start again from zero after a leader change.

**Where it is explained.** [Queues: claims and the cursor](../part6/queues.md) explains the cursor.
[Dead letters and redrive](../part6/dead-letters.md) explains the attempt bound and redrive.
[Working a queue](../part7/working-a-queue.md) is the worker's side.

### The control plane is unavailable

**What you see.** felixctl commands that go to the control plane, such as `shard ls` or `placement plan`, end with status 3, or with status 4 and `503`.
A control-plane member's `/v1/system/ready` answers `503 not_ready`.

**What to run.** `/v1/system/ready` on each member, to find how many are serving.
Then confirm that traffic still flows: `felixctl inspect shard` from a context with no control-plane URL.
With one configured, `inspect shard` asks the control plane for the assignment first and fails when it cannot reach it.

**What it means.** Publishing and subscribing carry on, and each Raft group still elects its own leader.
Nothing new is decided: no stream is created, no shard is placed and no copy is moved.
A broker that restarts during the outage opens none of its Raft members until the control plane answers, unless `FELIX_START_WITHOUT_CONTROLPLANE` is on.

**Where it is explained.** [The control plane](../part5/the-control-plane.md), "While the control plane is away".

### The disk is filling

**What you see.** A broker's data disk grows without levelling off.
`felix_storage_full_total` counts storage errors that found the disk or a quota full.

**What to run.** On the broker's `/metrics`, `felix_broker_raft_retention_trims_refused_total` and, if offload is on, `felix_storage_offload_held_bytes`.
Then `felixctl data inspect segments` for how many bytes each shard holds.

**What it means.** Retention is off unless a stream sets a bound.
A Raft member frees disk only through a purge, which waits for the fleet feature `raft_stream_purge` ([Upgrades and fleet features](upgrades.md) explains fleet features).
With offload on, a segment is kept until it is copied, so a broken offload directory holds the disk.
A flush that fails for want of space counts as a failed flush, and stops that copy as above.

**Where it is explained.** [Retention and trimming](../part3/retention-and-trimming.md).
How much disk to plan for is in [Sizing and capacity](sizing.md).

## The code

### felixctl's exit statuses

<!-- expect-end: Unknown = 6, -->
<!-- expect: /// Why the process stopped. -->
```rust
{{#include ../../../felix-src/crates/tools/felixctl/src/error.rs:14:29}}
```

Listing: The statuses every cluster command ends with.

What to notice:

- The file's own comment says scripts branch on these, so each one means one thing and they do not change.
- `Unknown` is the unknown outcome from [Unknown outcomes and retries](../part7/unknown-outcomes.md). At this release only `stream trim` marks an error with it.
- An error is given a status where it was classified, or from its type: any refusal a broker sends back is `Server`, and an HTTP connect or timeout error is `Connection`.

### The data tool's statuses

<!-- expect-end: pub const EXIT_NOT_FOUND: u8 = 5; -->
<!-- expect: /// Startup would repair a shard: cut a torn tail, or remove what an -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/inspect.rs:21:30}}
```

Listing: `felix-broker inspect` has statuses of its own, which `felixctl data` passes through.

What to notice:

- 6 and 7 are verdicts, not failures of the tool. A script run across every broker can collect the 7s and leave the 6s to startup.

### Whose word decides a shard's state

`build`, in `services/felix-broker-service/src/serving/inspect.rs`, turns what a broker observed into its answer.
This is where it decides whether the shard is served here, and why not:

<!-- expect-end: }; -->
<!-- expect: let (reason, detail) = if role != "leader" { -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/inspect.rs:172:190}}
```

Listing: A broker's reason for not serving a shard, decided from its Raft group's view first.

What to notice:

- `role` came from the Raft group's own status when the broker runs a member of the group. The assignment is used only when there is no group.
- A member that does not lead names the leader and term its group knows. That is the `not_assigned_here` line in the table above.
- A Raft leader answers `serving` with no further checks. The phase checks in `not_serving` apply only before the group is running, such as while the log is still `opening`, or after it `failed`.

## What goes wrong if you get this wrong

**An inspection that changed what it looked at.**
If `inspect shard` opened a log that was not open, it would create one on disk, on a broker that may not hold the shard.
The handler reads only snapshots the lifecycle and the Raft group publish, and finds a log only when it is already open.

**Taking the assignment's word over the group's.**
After an election, the assignment can still name the old leader.
An inspection that trusted it would call the real leader a follower.

**One status for two meanings.**
A script that retried every refusal would write a record twice whenever the outcome was unknown.
That is why 6 is a status of its own.

## Proving it

The broker's view is built by a pure function, `build`, tested phase by phase without a cluster in `services/felix-broker-service/src/serving/inspect/tests.rs`.
`each_phase_that_does_not_serve_says_why` checks every non-serving phase.
`a_raft_member_reports_the_role_its_group_gave_it` checks that a Raft member reports the role its group gave it, whatever the route says.

```sh
cargo test -p felix-broker-service --lib serving::inspect::
```

`run_exits_with_the_documented_status`, `a_torn_tail_is_a_repair_with_status_6` and `rot_in_a_sealed_segment_is_damage_with_status_7`, in `services/felix-broker-service/src/inspect/tests.rs`, check the data tool's statuses against real directories.
`a_tenant_token_is_refused`, in `services/felix-broker-service/tests/inspect.rs`, checks the `node.view` refusal against a real broker:

```sh
cargo test -p felix-broker-service --lib inspect::tests::
cargo test -p felix-broker-service --test inspect
```

**Try breaking it.**
In `build`, find the branch that lets a Raft leader serve, `} else if raft.is_some() {`, and make it never taken:

```rust,broken
    } else if false {
```

Predict what a healthy Raft leader would now report, then run the first command again.
One test fails: `a_raft_member_reports_the_role_its_group_gave_it`.
Its leader now falls through to `not_serving`, which finds no lifecycle phase recorded and answers `opening`.
The assertion prints `(false, Some("opening"))` where it expected `(true, None)`.
Revert the change when you are done.

**What an operator would see.** Every healthy Raft leader would read `not serving: opening, assigned here, and this broker has not started opening it`, while its publishes succeeded, and send the operator after a fault that does not exist.

## Operating notes

### Inspect a shard before you act on it

<div class="in-production">

**In production:** when publishes to one shard fail with `shard_unavailable` and the error does not clear, run `felixctl inspect shard` for that shard and read the leader line before changing anything. See [A shard is not serving, or refuses writes](https://docs.getfelix.dev/deployment/diagnosing/#a-shard-is-not-serving-or-refuses-writes).

**Why:** `shard_unavailable` is retryable, because nothing was applied, and a client that retries rides out a move or a short failover. It is worth looking further only when it does not clear.

</div>

## Further reading

- [Diagnosing a cluster](https://docs.getfelix.dev/deployment/diagnosing/): every failure on this page with more examples. Parts of this page are out of date at this release.
- [felixctl reference](https://docs.getfelix.dev/reference/felixctl/): every command and flag.
- [Error codes](https://docs.getfelix.dev/reference/error-codes/): each code, its retry class and its reasons.
- [Observability](observability.md): the metrics this chapter names, and which to alert on.

## What comes next

You can now find what is wrong with a shard, a subscriber or a disk.
[Upgrades and fleet features](upgrades.md) covers changing the brokers themselves: a rolling upgrade, and turning on what the new build adds.
