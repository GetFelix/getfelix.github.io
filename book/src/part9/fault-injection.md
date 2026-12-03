# Fault injection

> What faults does Felix inject, and where does each one enter?

*Terms used here:* [broker](../appendices/glossary.md#broker), [leader](../appendices/glossary.md#leader), [lease](../appendices/glossary.md#lease), [torn tail](../appendices/glossary.md#torn-tail), [poisoned log](../appendices/glossary.md#poisoned-log), [marks](../appendices/glossary.md#marks), [control plane](../appendices/glossary.md#control-plane), [unknown outcome](../appendices/glossary.md#unknown-outcome).

## The short answer

[The failure model](../part1/distributed-systems-primer.md#the-failure-model) lists what Felix must survive: processes that crash or freeze, networks that partition, disks that lose what was not flushed.
Felix can also do each of those to itself on purpose.

Most of these faults come from the **cluster harness**, the test crate that runs real brokers on one machine (the subject of [History checking and the cluster harness](history-checking.md)).
Process and link faults need nothing from the broker, because the harness sends the signals and owns the network between brokers.
Three faults do need the broker's help, and we give each one narrow seam in its code: storage faults at felix-storage's I/O module, clock faults at `felix_common::clock`, and a peer partition at the peer pool.
The harness drives each seam by writing a file the broker was told about at start.

We compile all three seams into debug builds and into builds with the `fault-injection` cargo feature, and into nothing else.
You cannot tell a release broker to fail its disk, skew its clock or drop its peers, and CI checks the release binary to prove it.

## How it works

### Two ways to cause a fault

A kill is a signal, and a dropped packet is decided by whoever carries it, so both happen outside the broker's process.
The harness can do these to any broker binary, because the broker plays no part.

A failed `fsync` is different, because it is an error a system call returns, and a clock jump is likewise a value a function returns.
Both happen inside the process, where the harness cannot reach into a running broker and change them, so the broker has to ask.
At each place where it touches the disk, the clock or a peer, a **fault-injection build** (a debug build, or one with the `fault-injection` feature) checks whether it has been told to fail.
If it has, it fails.

That check is the **seam**, and the code that makes one fault happen on demand is a **fault injector**.
There are three seams, and we put each on the single path all such calls already take, so that one check covers every caller.

### The seams in one picture

```mermaid
flowchart LR
    H[cluster harness] -->|SIGKILL, SIGSTOP| P[broker process]
    H -->|drop or delay rules| X[harness proxies]
    X <-->|peer QUIC, control-plane HTTP| P
    H -->|writes| SF[storage fault file]
    H -->|writes| CF[clock fault file]
    H -->|writes| PF[partition file]
    SF -.->|read on next write or flush| S[felix-storage io]
    CF -.->|read on next clock reading| C[felix_common::clock]
    PF -.->|read on next peer request| R[peer pool]
    S --- P
    C --- P
    R --- P
```

<p class="figure-caption">Where each fault enters a broker under the cluster harness. Solid arrows need no help from the broker. Dotted ones exist only in a fault-injection build.</p>

A broker may read one of these files at any moment and must never see half of it, so the harness writes each file to a temporary name and renames it into place.
Each file is named by an environment variable the harness sets when it spawns a broker: `FELIX_STORAGE_FAULT_FILE`, `FELIX_CLOCK_FAULT_FILE` and `FELIX_PEER_PARTITION_FILE`.
A missing or empty file means no fault, which makes injecting a write and healing a delete.

A broker reads each file lazily.
It keeps its last reading for a short time: 50 ms for the storage and clock files and 100 ms for the partition file.
Once that time is up, it reads again on the next call that passes the seam.
So a fault lands within a fraction of a second.

### Storage faults

A disk can be slow, full or failing, and a broker meets each of those through its writes and flushes.
To cause them on demand, we need one place that sees every write and flush felix-storage makes, and that is `crates/server/felix-storage/src/io.rs`.
Segment appends go through `write_all_at`, while flushes go through `sync_data`, `sync_all`, `sync_dir` and, on Linux, the `io_uring` submission.
Each of those calls `crate::fault` first.

The storage fault file holds `key=value` lines:

| Line | What the broker does |
| --- | --- |
| `fsync_delay_ms=<n>` | Every flush waits first: a slow disk |
| `fsync=fail` | Every flush fails with `EIO` |
| `fsync=fail_once` | The next flush fails with `EIO`, and later ones succeed |
| `write=enospc` | Every segment write and preallocation fails with `ENOSPC`: a full disk |
| `write=eio` or `write=eio_once` | Every write, or only the next one, fails with `EIO` |
| `write_to=segments` or `write_to=marks` | A write failure hits only segment appends, or only Raft mark writes |

Two details make these faults behave like real ones.
First, a failed write lands half of its buffer before it reports the error.
A disk that fills part way through a batch leaves a partial record in the same way.
So the writer's cleanup is what gets tested.

Second, we make `fail_once` copy Linux, which reports a writeback error to one `fsync` and then lets the next one succeed, though the data never reached the disk.
A broker that retried the flush and trusted the retry would pass this fault's second call and lose data, and [When a flush fails](../part3/when-a-flush-fails.md) explains why Felix stops a log for good after one failure.
A one-off fault is armed again only when its line changes or its generation line changes (`generation=<n>` for flushes, `write_generation=<n>` for writes).
So a test can fail a second flush on purpose.
An edit to another line cannot fail one by accident.

**A power cut** is the largest storage fault. A crash keeps the page cache, and a power cut does not.
The power-loss model, `io::power_loss`, remembers for each file the bytes that each flush covered, captured as the flush is issued.
When the fault file says `power_loss=<seed>` with `power_loss_into=<dir>`, the broker builds into `<dir>` the tree a reboot would find, and kills itself.
For every page no flush covered, a generator seeded with that seed decides whether it survived, was torn, or was lost, and it also decides which directory changes stuck.
That is how the harness produces the torn tails [Recovery](../part3/recovery.md) must repair.

The model is Linux only.
A broker arms it at start when `FELIX_STORAGE_POWER_LOSS_ROOT` is set.
The broker service makes that call only in a debug build.

### Clock faults

Leases are judged on time, so testing them means making a clock jump or drift under a running broker.
Felix reads that time through two functions in `felix_common::clock`.
`boottime` is the broker's lease clock, which on Linux keeps counting while the machine is suspended.
`wall_millis` is the wall clock the control plane reads its time from.
In a fault-injection build both pass through `clock::fault`, which adds an offset to every reading.

The clock fault file has two lines.
`offset_ms=<n>` is added to every reading, so changing it is a step.
`rate=<x>` makes the clock run at that multiple of real time from the moment it is seen, and keeps the drift so far when the rate changes again.

Boottime never runs backwards.
A broker's lease clock stepped backwards would report unsafety no machine can produce.
So we have the harness refuse a step back on a broker.
Healing a broker's clock keeps any forward step and drift.
The control plane's wall clock can be stepped either way, through `clock::fault::follow` in the test process it runs in.

A forward step on a broker has a useful side effect.
As [Terms, leases and fences](../part5/terms-leases-and-fences.md) showed, the lease check compares boottime with the monotonic clock and reads a gap of more than 10 ms as a suspend.
The fault moves boottime but not tokio's monotonic `Instant`, so to the check a step forward looks exactly like the machine waking from a suspend, and the check refuses for one lease.

### Network faults between brokers

A leader can be cut off from its followers and keep heartbeating, so the control plane goes on believing in it.
No signal produces that, since a frozen broker stops heartbeating and is noticed by other means.
Of our two network injectors, the first exists for this situation.

**The partition file** lists node ids, one per line.
Before any request, dial or capability probe to a listed peer, the broker's peer pool fails it at once with `PeerError::Unavailable` ([Listing 9.3.1](#listing-9-3-1)).
Requests from that peer still get answers unless the peer's own file lists this broker, which is why the harness's `partition_node` writes both sides.
We made the refusal fast on purpose, because what is under test is how the broker behaves when a peer cannot be reached, not how long QUIC takes to notice.

**Proxied links**, the second injector, act on the traffic itself, so a broker notices a cut only when its connections time out, as it would in production.
A cluster started with `ClusterConfig::proxy_links` puts a harness-owned proxy in front of every broker's internal listener, and in front of the control plane for each broker, and has each broker advertise its proxy's address.
A `Fault::Drop { from, to }` loses traffic in one direction only, discarding QUIC datagrams between brokers and sending HTTP to the control plane into a black hole.
A `Fault::Delay` makes one direction late.
For a symmetric partition you need two one-way drops, and `Fault::partition` builds that pair.

One-way cuts produce the cases the failure model warns of: a broker that hears everyone while its answers never arrive, or one whose heartbeats land while it never hears that they did.
These faults need no build flag, because the broker does not know about the proxies.

### Process faults

A process can die, its whole machine can crash, or it can freeze and later wake up in the middle of its work.
The harness causes each of these through methods on its `Cluster`:

- `kill_node` sends `SIGKILL` and returns at once, so a test timing a failover starts its clock at the kill. `stop_node` kills and then waits until the control plane agrees the broker is gone.
- A kill alone keeps the page cache. Calling `reboot_node` after a kill makes the next start a new boot, as if the machine restarted, so a kill and a reboot is a machine crash.
- `pause_node` sends `SIGSTOP` and waits until the kernel reports the process stopped, and `resume_node` sends `SIGCONT`. The broker stays alive, holds its connections and its view of its lease, and answers nothing. When it wakes, the writes it was in the middle of must be refused. Unix only.

A `SIGSTOP` does not stop the host's clocks, so a paused broker's lease ages past its end.
That gives the two faults different jobs: the clock step tests the check that sees a machine suspend, and a pause tests the lease running out while the broker cannot act.

### Faults as values

A fault that a test believes it has injected, but that has not landed yet, lets the test pass while proving nothing.
The harness turns every fault above into one vocabulary, `felix_cluster::Fault`: `Drop`, `Delay`, `Refuse`, `Suspend`, `Clock`, `Fsync` and `Write`.
`Cluster::inject` applies one and returns only once it is in effect, `Cluster::heal` undoes it, and `Cluster::heal_all` undoes everything still in effect, newest first.

"Once it is in effect" is the part that is easy to get wrong.
Because a broker reads the partition file lazily, writing it is not enough, so `inject` waits 400 ms after writing it, longer than any broker keeps a reading.
It waits 250 ms after a clock file and 150 ms after a storage file.
For a pause, `pause_node` polls `ps` until the process state is `T`.

Faults of different families compose, because each lives in its own file or proxy rule, so you can have a test cut a leader's outbound links and run its clock fast at once.
Where faults share one file, healing one rewrites the file with the rest still in it.

### Which builds carry the seams

A switch that cuts a broker off from its peers is useful in a test and dangerous in production.
We gate every in-process seam with the same attribute:

```rust
#[cfg(any(debug_assertions, test, feature = "fault-injection"))]
```

The feature is defined in felix-storage, felix-common and felix-replication.
felix-broker-service's `fault-injection` feature turns on all three.
A debug build has the seams through `debug_assertions`.

A release build has neither, so the seams compile to nothing: the clock returns its raw reading, `write_all_at` writes the whole buffer, and the peer pool has no `partition` field.
A release broker's list of known environment variables does not contain `FELIX_PEER_PARTITION_FILE`, so setting it produces the warning for an unknown variable.

Until 0.8.0-preview.2, every build read the partition file.
In preview.2 (#3386 in the changelog) we moved it behind the gate the storage and clock faults already used, so an environment variable can no longer cut a production broker off from its peers.

We keep that rule in three ways.
CI checks the release binary, with `scripts/check_no_fault_injection.sh` searching a broker binary for two strings: the variable name `FELIX_PEER_PARTITION_FILE` and the refusal text `partitioned from this broker (fault injection)`.
CI's `checks` job runs it through `task check:no-fault-injection` on every pull request that changes code, against a broker built with the `no-debug-assertions` profile, and the release workflow runs it on `target/release/felix-broker` before it packages anything.

The opposite mistake is a partition test run against a broker that severed nothing.
So that such a test can never pass, the harness searches the broker binary for the same refusal text before it writes a partition, and refuses a broker it cannot partition.
It also builds its own broker with the feature: `task test:cluster` passes `--features fault-injection`.

The check reads only the partition markers.
The clock and storage variable names are in every build's list of known variables, so their strings are in a release binary even though no code there reads them.

### Schedules: the nemesis

Bugs live in sequences: a fault, a heal, a second fault while the first is still being repaired.
The part of a test that chooses which fault to inject next, and when, is a **nemesis**, and Felix has two.

[Deterministic simulation](deterministic-simulation.md) described the simulator's nemesis and its modes.
Its faults do not use this chapter's seams, since the links are the simulator's own `Wire`, the timers are its clock, and the power cut comes from the in-memory filesystem of felix-storage's `sim` feature.
What it shares with the harness is the shape, a seeded schedule of faults, each held and then healed.

In the real-cluster harness, the nemesis is `history::nemesis`, used by the history campaigns [History checking and the cluster harness](history-checking.md) describes.
Its `Nemesis` trait's `next_fault` takes the campaign's seeded generator and a view of the cluster, and returns the next fault.
`RandomNemesis` picks a kind uniformly from a list, and aims at a broker that leads one of the workload's lists 75% of the time.
The campaign waits a quiet spell of 1 to 4 seconds, injects, holds the fault for 2 to 6 seconds, heals, and goes round again.

The lists are named by what they need from the cluster:

| Nemesis | Picks from |
| --- | --- |
| `process_faults` | kill, pause, partition |
| `all_faults` | those, plus one-way drops and delays, lost control-plane replies, a broker clock at half speed or twenty times, a control-plane clock 15 seconds ahead, a 200 ms fsync, a failed fsync, a shard move and a drain |
| `adversarial` | compound faults: an isolated leader, two kills at once, two overlapping faults, a move interrupted by a kill, a restart loop, a torn write, a drain, a whole-cluster power cut, a control-plane crash with work in flight |
| `metadata` | kills and a partition inside the control plane's own Raft group, and broker kills between them |

Most campaign faults are built from the harness's `Fault` values.
`TornWrite` is a `Write` fault of `IoOnce`, and healing it restarts the broker so recovery meets the half-written record.
`FsyncFailOnce` heals the same way, because a poisoned log stays poisoned until the process restarts.

### Adding a fault

As the nemesis module sets out, a new campaign fault takes a `FaultKind` variant, a campaign `Fault` variant, and their arms in `inject`, `heal` and `Display`.
If you can build it from the harness's `Fault` values, its `inject` and `heal` are the default arm, and `harness_faults` lists what it is made of.

A fault that needs a new kind of help from the broker needs a seam, and the existing three show the pattern.
Find the one path every such call already takes, and gate the check with `#[cfg(any(debug_assertions, test, feature = "fault-injection"))]`.
Then read the fault from a file named by a variable, and keep a missing file as no fault.
Keep the disabled path to one atomic load.
Then add a `crate::Fault` variant whose `inject` returns only once the broker has seen the file, and a test in `tests/failures/faults.rs` that checks the fault itself, not what it does to replication.

## The code

### The partition check

In `PeerPool::request_inner`, in `crates/server/felix-replication/src/peer/pool.rs`:

<!-- expect-end: } -->
<!-- expect: // Test-only, and `None` unless `FELIX_PEER_PARTITION_FILE` is set. -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/peer/pool.rs:313:327}}
```

Listing: A request to a listed peer is refused before the pool touches a connection.

What to notice:

- The `#[cfg]` removes the whole block, and the `partition` field it reads, from a release build, which leaves nothing to turn on.
- The `detail` string is the marker the CI script and the harness search binaries for. If you change it, both checks must change with it.

### A torn write

`write_all_at`, in `crates/server/felix-storage/src/io.rs`:

<!-- expect-end: } -->
<!-- expect: pub(crate) fn write_all_at(site: WriteSite, mut file: &File, buf: &[u8]) -> io::Result<()> { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/io.rs:625:640}}
```

Listing: The storage seam for writes: a delay, then a failure that lands half the buffer first.

What to notice:

- `refresh` is the lazy read of the fault file, and when `FELIX_STORAGE_FAULT_FILE` is not set it costs one atomic load.
- `site` says whether this is a segment append or a mark write, so you can aim a one-off failure at one of them.
- The half write is real, and it leaves a partial record on disk for the rewind, or recovery, to deal with.

## What goes wrong if you get this wrong

One failure is a fault that does not happen.
A partition file a release broker ignores, a pause that returns before the process has stopped, a clock file not yet re-read: each lets a test pass while proving nothing.
That is why `inject` waits, the harness checks the binary, and the tests in `tests/failures/faults.rs` check each fault itself rather than anything about replication.

The opposite error is a fault that cannot happen, such as a broker's lease clock stepped backwards.
It would report unsafety no machine can produce, and the harness refuses the step.

Faults can also reach production.
Before #3386, anyone who could set a broker's environment could cut it off from its peers.
Now a release binary that regained the partition code fails CI.

## Proving it

The parsers and re-arm rules of the in-process injectors have unit tests:

```sh
cargo test -p felix-storage --lib fault::tests::
cargo test -p felix-common --lib clock::fault::
cargo test -p felix-replication --lib peer::partition::
```

A fault turned on is process-wide and would fail every other test's writes, so we stop the storage tests at parsing.
We test the faults themselves in real brokers, in `crates/testing/felix-cluster/tests/failures/faults.rs`, beside modules such as `clocks.rs`, `fsync.rs` and `partition.rs` in the same directory that test what a fault does to a broker.
For example, `a_suspend_fault_pauses_and_heals` checks that the kernel reports a suspended broker stopped, and that it answers again once healed.
The task builds the broker first:

```sh
task test:cluster SUITE=failures
```

The test `a_broker_without_partition_injection_is_refused_a_partition` pins the harness's binary check, and you can check the release rule the way CI does:

```sh
task check:no-fault-injection
```

**Try breaking it.**
In `crates/server/felix-storage/src/fault.rs`, make `rearms` compare only the failure mode and drop the generation:

```rust,broken
        applied.failure != next.failure
```

It reads as a simplification.
Before you run it, predict what the harness can no longer do, and which test notices.

```sh
cargo test -p felix-storage --lib fault::tests::
```

One test fails: `a_new_generation_rearms`.
It reads `fsync=fail_once` with generation 1, then again with generation 2, and expects the second reading to arm the failure again.
It panics with `assertion failed: rearms(Some(&fail_once(1)), &fail_once(2))`.
The others pass, including the one that checks a consumed failure stays consumed.

The harness bumps the generation for every `FsyncFault::FailOnce` it injects, and the file says `fail_once` each time.
With the change, a broker fails its first flush and never another, which means a campaign that injected two failures tests only one.
Revert the change when you are done.

## Further reading

- [The local cluster harness](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/cluster-harness.md), "Faults" and "The fault API": every fault, its mechanism, and what each test asserts.
- [`io/power_loss.rs`](https://github.com/GetFelix/felix/blob/{{felix_ref}}/crates/server/felix-storage/src/io/power_loss.rs): the power-loss model.
- [`history/nemesis.rs`](https://github.com/GetFelix/felix/blob/{{felix_ref}}/crates/testing/felix-cluster/src/history/nemesis.rs): every campaign fault, and how each is injected and healed.

## What comes next

Injected faults find bugs only in the orders a nemesis happens to draw.
[TLA+ models](tla-models.md) take the opposite approach: a small model of the protocol, and a checker that tries every order.
