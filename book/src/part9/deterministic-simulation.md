# Deterministic simulation

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 9 lines here rest on the mechanism it replaces. Decided for 0.8 and not built at v0.8.0-preview.2. -->

> How can a whole cluster run in one thread with a seed?

*Terms used here:* [Raft group](../appendices/glossary.md#raft-group), [term](../appendices/glossary.md#term), [leader](../appendices/glossary.md#leader), [committed](../appendices/glossary.md#committed), [read bound](../appendices/glossary.md#read-bound), [commit hold](../appendices/glossary.md#commit-hold), [torn tail](../appendices/glossary.md#torn-tail).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

A race that shows up once in a thousand real runs is hard to fix, because you can't make it happen again.
So Felix's simulator, `felix-sim`, runs every member of a Raft group in one test process, on one thread.
The clock, the links between members, the disks and every random choice belong to the simulator.
All of them come from one number, the **simulation seed**.
A run injects faults for a minute of simulated time, heals them, and then checks what clients saw against what the members' logs hold.
Nothing in the run depends on the machine or the moment.
So a seed that fails once fails the same way when you run it again.
The race becomes a bug you can replay and fix.

## How it works

### Why ordinary tests miss these bugs

The bugs that hurt a replicated log need things to happen in a bad order.
Examples are a leader cut off between its append and its followers' answers, a power cut in the middle of a write, and an answer lost after its request took effect.

A unit test arranges one such order, if its author thought of it.
A real cluster stumbles into one rarely, and then the order is gone.
With simulation we can run thousands of orders cheaply, and each one can be repeated.

### One seed, one thread

A failing run is useful only if it fails again, and threads and real clocks both get in the way of that.
So we put each run on a tokio runtime with one thread and a paused clock.
On a paused runtime, tokio moves the clock forward whenever every task is waiting on a timer, which means waiting costs no real time.

Every choice the run makes comes from one generator, `Rng`, seeded with the seed.
We wrote it out in `felix-cluster` as SplitMix64, so that a seed means the same schedule on every machine and toolchain.
Suppose every part of the run drew from one shared stream.
Adding a draw in one place could then change what other parts drew.
So the run **forks** the generator: each writer, reader, link and fault schedule gets one of its own, drawn from the parent.

The seed decides:

- how many members the group has, three or five;
- the delay on every message, 0.2 to 5 ms;
- when each fault starts, what it is, and how long it lasts;
- which member each client talks to, and when;
- in the skewed-clock mode, how fast each member's timers run, 0.8x to 1.2x.

Other code draws at random too, and the run has to seed it as well: openraft's election timeouts through `felix_replication::raft::seed_timers`, and the engine's hash map order through `felix_common::jitter::sim::seed`.
Tokio's `select!` also picks among ready branches at random, but tokio seeds that only in a build with `--cfg tokio_unstable`.

### What is real, and what is replaced

Each member is what a broker holds for a Raft shard: the group runtime, `GroupRuntime`; the per-shard Raft engine, `RaftEngine`; a broker core, `felix_broker::Broker`, whose reads are bounded by the engine's read bound; and one `DiskLog` per shard, opened with `FsyncMode::OnCommit` as a Raft log.
All of that is the code a broker runs.

| What | In a broker | In a run |
| --- | --- | --- |
| Time | tokio time and the host clocks | tokio's paused clock. `felix_common::clock` reads it through `felix_common::clock::sim::install`. |
| Links between members | a `RaftTransport` over peer connections | `Wire`, in memory, with cuts the simulator controls |
| Data directories | files on disk | felix-storage's `sim` feature: an in-memory tree with a power-loss model |
| Blocking storage work | tokio's blocking threads | tasks on the run's own thread, through `felix_common::blocking::spawn` |

The Raft engine reaches peers only through the `RaftTransport` trait, so for the links we give each member a `Wire` that implements it ([Listing 9.1.2](#listing-9-1-2)).

[Recovery](../part3/recovery.md) has to repair torn tails, and a run needs a way to produce them on demand.
The disk that does it is felix-storage's `sim` feature.
All of storage's file and directory calls go through one module, `crates/server/felix-storage/src/fs.rs`, which is plain `std::fs` without the feature.
With it, a path under a root the simulator claimed with `sim_fs::claim_root` goes to an in-memory tree, where each file keeps both what the program wrote and what the last flush made durable.
A power cut keeps the durable bytes plus a seeded choice for each unflushed 4 KiB page: whole, torn on a 512 B sector, or lost.

Blocking storage work is a problem of its own, because tokio's blocking threads are real threads, which finish in real time.
Where their results landed among the simulated tasks would depend on how busy the machine was, and that is why under the simulator that work runs on the run's own thread.

You won't find the broker service around the core in a run, with its QUIC listener and routing, and outside the disk modes there is no control plane either.
Clients are tasks that publish through the engine and read a member's log up to its read bound.

### A run, from start to verdict

```mermaid
sequenceDiagram
    participant S as simulator
    participant G as group (3 or 5 members)
    participant C as writers, readers, subscribers
    S->>G: open members, elect leaders
    S->>C: start clients
    loop for 60 s of simulated time
        S->>G: a fault, held 2 to 10 s
        S->>G: heal
    end
    S->>G: wait for every shard to acknowledge a write (30 s)
    S->>C: stop writers and readers
    S->>G: final read of each shard from its leader
    S->>S: run the checks
```

<p class="figure-caption">The phases of one run. The run records its phase, so a run that stalls says which phase it was in.</p>

By default a run has two shards and injects faults for 60 seconds of simulated time.
Each shard has two writers and a reader, and every member has a live subscriber on every shard.
A writer sends to the member that claims leadership at the highest term, but 15% of the time to any member, which must refuse unless it leads.
Every write carries a value no other write has.

A run whose leadership never moves leaves much untested.
So the **nemesis**, the part of the run that injects faults, by default first isolates one shard's leader for 8 seconds.
That way every seed moves leadership at least once.
Then it loops: a pause of 1 to 4 seconds, one fault, 2 to 10 seconds of that fault, a heal.
In the default mode that fault is a member isolated, a minority split off, one direction of one link cut, or the leader of a shard isolated.

### Modes

The default faults only touch links.
To go further you turn on a mode with an environment variable, and it adds faults to the default ones:

| Mode | Variable | What it adds |
| --- | --- | --- |
| `raft` | none | link faults only |
| `raft-clocks` | `FELIX_SIM_CLOCKS=bounded` | each member's timers run at their own rate |
| `raft-wipe` | `FELIX_SIM_WIPE=1` | a member stopped, a shard directory or data root emptied, the member restarted |
| `raft-restore` | `FELIX_SIM_RESTORE=1` | the same, putting back a copy saved at least 8 seconds earlier |
| `raft-power-loss` | `FELIX_SIM_POWER_LOSS=1` | one member's power cut inside its next log append |
| `raft-relaxed-power-loss` | `FELIX_SIM_POWER_LOSS=relaxed` | the same, with writes answered once a majority has written them, before any fsync |
| `raft-majority-cut` | `FELIX_SIM_MAJORITY_CUT=1` | those cuts, and once or twice a run two members or a majority cut at once |
| `raft-majority-cut-relaxed` | both of the last two | the relaxed cuts, and one cut of several members at once |

A power cut waits up to 2 seconds for an append to land in, and the member starts again on what its device kept.

### What a run checks

A client can be told a write succeeded and then not find it in the log, or read records that the final log doesn't hold.
The first part of the verdict is the history checker in `felix-cluster`, the subject of [History checking and the cluster harness](history-checking.md).
It fails a run on either one: an acknowledged write missing from the final log, or a read that saw records the final log does not hold.

The simulator runs the second part, the group checks, itself.
Some of them need watching while the run goes, so a watch task samples every member once a second:

- at most one member leads a term;
- a member's read bound never goes back, and never passes what a majority of members hold on disk;
- at most one member passes the leader lease check for a shard at one instant.

The rest run when a write is acknowledged, or at the end:

- the member that acknowledged a write holds it at that offset, below its read bound, and a majority holds the same record flushed;
- every record handed to a live subscriber came in offset order and is in the final log at its offset;
- within 30 seconds of the heal, every shard has a leader that acknowledges a write;
- every member's log agrees on the term of every entry below its read bound;
- a member opens a shard for writes only in a term Raft elected it in.

A run in which leadership never moved, or no fault landed, would pass every check without testing anything.
A seed therefore also fails when it **checked too little**: fewer than 1000 acknowledged writes, 500 live deliveries, 200 reads or 4 faults, or leadership that never moved.
A run still going after 360 seconds of simulated time ends with a `stalled` finding.

### Catching a Part 2 bug

[Claiming a place in line](../part2/claiming-a-place-in-line.md) set a rule that a subscriber gets a batch only once Raft has committed it, and the commit hold enforces it.
Suppose a change broke that, and let the leader's broker release a batch to subscribers as soon as it was appended.

A test in which every append commits would not notice, since its subscriber gets the same records, only a little early.
A simulator run does notice, because of what the nemesis does in its first seconds.
It isolates the leader of a shard, and until the others elect a new leader, the writers still send to that member because it still claims leadership at the highest term.
It appends their values at offsets 40, 41 and 42, cannot reach a majority, and with the broken hold, hands them to its subscriber.
Meanwhile the other members elect a new leader in a higher term, which writes a blank entry and then other writers' values at those offsets.
At the heal, the old leader learns of the new term and its uncommitted tail is replaced.

At the end, `deliveries::judge` ([Listing 9.1.3](#listing-9-1-3)) reports that the old leader delivered a value at offset 40 where the log holds another value or a blank entry.
If the new leader's subscriber was handed offset 40 too, the same check reports that offset 40 was delivered as two different values.
The subscriber's own check, that each delivery is below the member's read bound, fails too.
When you run the failing seed again, you get the same isolation at the same simulated millisecond, and the same wrong delivery.

### What simulation cannot see

Because no broker service runs, there is no QUIC, routing or real client, and a subscriber following a shard across leaders, consumer groups and reads after a restart are not covered.
We run real brokers for those, in [History checking and the cluster harness](history-checking.md).

One leader per term and the read bound are only sampled, once a second, so you won't see a leader that comes and goes between samples.
The disk is a model too: only files, directories and flushes are in it, and a flush is instant and exact.

The search is also random, not exhaustive.
A bug that needs a fault the nemesis never draws stays hidden however many seeds run.
[TLA+ models](tla-models.md) take the other approach.

## The code

### Building a run's runtime

`run_seed`, in `crates/testing/felix-sim/src/raft.rs`, builds the runtime a run lives on:

<!-- expect-end: let mut outcome = runtime.block_on(run(seed, config)); -->
<!-- expect: let mut builder = tokio::runtime::Builder::new_current_thread(); -->
```rust
{{#include ../../../felix-src/crates/testing/felix-sim/src/raft.rs:347:369}}
```

Listing: One thread, a paused clock, and the seed fixed in every place that would otherwise draw at random.

What to notice:

- `new_current_thread` with `start_paused(true)` is the whole of "one thread on a simulated clock", and every member, client and checker is a task on this runtime.
- A plain build goes without `rng_seed`. The run still makes the same faults at the same times there, but tasks that wake together may run in a different order.
- `on_thread_start` counts threads. On a current-thread runtime only the blocking pool starts any, and a run that used it would not replay, so we make a count above zero a finding.

### A simulated link

This is the body of `Wire::send`, in `crates/testing/felix-sim/src/raft/net.rs`:

<!-- expect-end: answer -->
<!-- expect: let to = member_index(&request.to().broker) -->
```rust
{{#include ../../../felix-src/crates/testing/felix-sim/src/raft/net.rs:101:115}}
```

Listing: A request crosses, is handled by the real runtime, and its answer crosses back, each crossing subject to a cut.

What to notice:

- Without a second check on the way back, no run would show a write that took effect while its writer saw a timeout. So the cut is checked twice, once each way: a cut from the target back to the caller loses only the answer, after the target has already acted on the request.
- `handle_unchecked` is the target member's own runtime handling the request, so no mock decides the answer.

### Judging deliveries

The body of `judge`, in `crates/testing/felix-sim/src/raft/deliveries.rs`:

<!-- expect-end: findings -->
<!-- expect: let mut findings = Vec::new(); -->
```rust
{{#include ../../../felix-src/crates/testing/felix-sim/src/raft/deliveries.rs:23:59}}
```

Listing: Every delivery must match the final log at its offset, and no offset may be delivered as two values.

What to notice:

- The first check needs no final log, because two subscribers handed different values at one offset is wrong whatever the log says.
- Offsets past the final read are skipped, since a write whose publisher gave up can still commit, and be delivered, after the read was taken.
- `held` is `None` when the log has no record at that offset, such as a blank entry from a new leader. Since `None` never equals `Some(value)`, a delivery there is a finding.

## What goes wrong if you get this wrong

**A run that does not replay.**
A failing seed that passes the next time leaves you with nothing to debug.
Storage work on real threads could do that, since where it lands among the simulated tasks depends on how fast the machine is that day.
So a run keeps that work on its own thread.
It treats a started thread as a finding.
An unseeded `select!` can also make two runs of one seed differ, which is why the replay checks need `--cfg tokio_unstable`.

**A checker that passes too easily.**
A quiet run can pass without having tested anything, which is what "checked too little" guards against.
The checks themselves also need to be shown to fail, so `ignored_flushes_are_caught_by_power_loss` runs the power-loss mode on logs that ignore their flushes, and requires each of seeds 1, 2 and 3 to fail.
It tests the checker, not Felix.

## Proving it

The simulator's own pieces have unit tests:

```sh
cargo test -p felix-sim --features raft --lib raft::deliveries::
```

Six of them pin the delivery judge.
`a_seed_draws_the_same_faults_twice`, in `tests/raft_seeds.rs`, checks that two runs of one seed draw the same member count and the same fault times, even without `tokio_unstable`:

```sh
cargo test -p felix-sim --test raft_seeds -- --exact a_seed_draws_the_same_faults_twice
```

The full replay check runs each seed twice in one process and prints the first event where the two traces differ:

```sh
RUSTFLAGS="--cfg tokio_unstable" FELIX_SIM_SEED_START=1 FELIX_SIM_SEEDS=4 \
  cargo test -p felix-sim --test raft_seeds each_raft_seed_runs_the_same_twice -- --exact --nocapture
```

A trace is one line per fault, operation, delivery, final read and finding, and its hash is FNV-1a over those lines.
`task sim:determinism` also runs one seed in two separate processes and compares the hashes.

**Run one seed.**
A failing seed prints the command that replays it.
To run seed 7 the way the nightly sweep runs it:

```sh
FELIX_SIM_SEED=7 RUST_LOG=info task sim:raft-replay
```

The task builds in release with `--cfg tokio_unstable`.
To replay a seed from a mode, put that mode's variable in front, such as `FELIX_SIM_POWER_LOSS=1`.
For a batch of seeds, run the ignored `raft_seeds` test, with `FELIX_SIM_SEED_START` and `FELIX_SIM_SEEDS` (default 4):

```sh
RUSTFLAGS="--cfg tokio_unstable" FELIX_SIM_SEED_START=1 FELIX_SIM_SEEDS=20 \
  cargo test -p felix-sim --test raft_seeds -- --ignored --exact raft_seeds --nocapture
```

**Try breaking it.**
Change the judge so that a delivery is wrong only when the log holds a different value there:

```rust,broken
if held.is_some_and(|held| held != delivery.value) {
```

It reads as harmless, because if the log has nothing at that offset, there seems to be nothing to compare.
Before you run it, predict which kind of bad delivery the judge now lets through, and which of the six tests notices.

```sh
cargo test -p felix-sim --features raft --lib raft::deliveries::
```

One test fails: `a_delivery_at_a_blank_entrys_offset_is_a_finding`.
It delivers value 99 at offset 2, where the log holds a blank entry, and expects one finding.
It gets none, and its `assert_eq!` reports `left: 0` against `right: 1`.
The other five pass, including the one where the log holds a different value.
A subscriber handed a record at the offset a new leader's blank entry took would now go unreported, and that is one of the two outcomes the broken commit hold above produces.
Revert the change when you are done.

## Operating notes

### The nightly sweep

`.github/workflows/dst-nightly.yml` runs the simulator every night at 01:13 Pacific.
It builds the `raft_seeds` test once, as `task sim:raft-replay` does, and splits the seeds across jobs that run them through `scripts/sim-sweep.sh`.
The `raft` mode runs seeds 1 to 2000 every night.
Each other mode runs a window of 250 seeds, and the window moves each night, so that eight nights cover seeds 1 to 2000 in every mode.
Because a seed runs the same way every night, you can replay a red night as it is.

We treat a history violation, a group finding or a crash as a real bug: it fails the job, and a scheduled run opens an issue labelled `dst-nightly`.
A seed whose only finding is `stalled` is listed apart and fails nothing.
The summary gives the command that replays each failing seed.

On pull requests, CI's `sim` job runs `task sim:determinism`, and `sim-seeds` runs a few seeds with and without skewed timers.

## Further reading

- [Deterministic simulation](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/simulation.md), "Raft groups" and "The nightly sweep": the full list of checks and modes. Parts of this page are out of date at this release.
- [felix-sim's README](https://github.com/GetFelix/felix/blob/{{felix_ref}}/crates/testing/felix-sim/README.md): commands for running and replaying seeds. Parts of this page are out of date at this release.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "What this does not catch": the window the restore mode is built around.

## What comes next

The simulator runs Raft groups with no broker service, no QUIC and no real client.
[History checking and the cluster harness](history-checking.md) runs real brokers instead, faults them, and checks what clients were told against what the log holds.
