# Tasks, threads and blocking

> What runs each stage of a record's path, and where may each one wait?

*Terms used here:* [control stream](../appendices/glossary.md#control-stream), [lane](../appendices/glossary.md#lane), [publish scheduler](../appendices/glossary.md#publish-scheduler), [proposal order](../appendices/glossary.md#proposal-order), [raft group](../appendices/glossary.md#raft-group), [node ticker](../appendices/glossary.md#node-ticker), [group commit](../appendices/glossary.md#group-commit), [commit hold](../appendices/glossary.md#commit-hold), [replay ring](../appendices/glossary.md#replay-ring), [overflow policy](../appendices/glossary.md#overflow-policy), [connection writer](../appendices/glossary.md#connection-writer).

## The short answer

A runtime worker that waits on the disk stalls every task queued behind it, so we built the broker around one rule: no task serving network traffic waits on the disk.
A broker is one process with one main tokio runtime, which runs a worker thread per core.
Almost every stage of a record's path is a task on that runtime: the read loop, the publish executors, the answer task, the release, the feeders and the writers.
The work that must not share those workers gets threads of its own: each log's fsyncs and appends, the Raft groups on a large machine, the MQTT listener, and the lease heartbeat.
Every queue between two stages has a bound, so a stage that falls behind is felt as a full queue and never as an unbounded pile of memory.

*Following one record:* on broker C, the `device-42` record is read by its control stream's read loop, proposed by one of four publish executors, made durable by shard 2's flush thread, and answered by its answer task.
The answer task then fans it out to each subscriber's feeder.

## How it works

This chapter walks the same path again and asks of each stage what runs it, how many of those there are, what it may wait on, and what bounds its queue.

### The threads in a broker

`main` builds one multi-threaded tokio runtime and runs the whole broker inside it.
It sets no worker count, so tokio's default applies, which Felix's own code describes as "a worker per core".
On Linux each worker names itself `felix-rt-worker`, so a thread sampler can tell it from tokio's blocking-pool threads.

We decide what gets a thread of its own with one question: what must not share those workers?

```mermaid
flowchart TB
    subgraph MAIN["main runtime: a worker per core"]
        Q["QUIC listeners,<br/>connections and streams"]
            P["publish executors,<br/>answer tasks, releases"]
        S["feeders and writers"]
        T["node ticker"]
    end
    G["Raft group threads<br/>(8 cores or more)"]
    LT["per log: an append thread<br/>and a flush thread"]
    BP["tokio blocking pool:<br/>log reads, rollovers"]
    M["MQTT runtime,<br/>2 threads"]
    H["membership heartbeat thread"]
    P -->|"propose"| G
    G -->|"append, flush"| LT
    S -->|"history"| BP
```

<p class="figure-caption">Where a broker's work runs. Everything inside the box shares the main runtime's workers; everything outside has threads of its own.</p>

A broker binds several QUIC listeners on consecutive ports: half the core count, between 1 and 4, unless `FELIX_QUIC_LISTENERS` says otherwise.
Each listener's driver, the quinn task that moves its packets, is a single task, so more listeners let the transport use more than one core.
On Linux the drivers run on the main runtime, and on macOS on single-threaded I/O runtimes of their own (`FELIX_IO_RUNTIME_THREADS`).
The Kafka listener accepts on the main runtime too.
We gave the MQTT listener a runtime of its own, with 2 threads by default (`FELIX_MQTT_WORKER_THREADS`), so a reconnect storm of TLS handshakes spends those threads and not the ones serving QUIC.

On a machine with 8 cores or more, Raft groups run on **group threads**: one per four cores, at most 8.
Below 8 cores they run on the main runtime.

Each shard's log has a thread for its fsyncs, named `felix-flush`, and one for its appends, named `felix-append`.
Each starts on its first job and exits after 10 seconds without one, so quiet shards hold no threads.

The membership heartbeat, which renews the broker's lease with the control plane, runs on a thread of its own with its own runtime.
Logs are written by a thread of their own, and so are a few housekeeping jobs.
Anything else that blocks goes to tokio's shared blocking pool.

`FELIX_CORE_SHARDS` changes this picture, and it is off by default.
Set to N, it starts N single-threaded runtimes, pinned to cores on Linux, and runs each stream's publish executors and feeders on the one that owns it.

### A connection's tasks

Each QUIC connection is a task, which accepts the client's streams and spawns a task for each.

A control stream has three tasks.
The **read loop** reads frames in order, and runs inside the stream's own task.
Quinn does not allow two writers on one stream, so the **response writer** is the only code that writes to it, and everything else queues answers for it, up to 2048.
A third task times out publishes acknowledged on commit.
A one-way publish stream has a read loop and nothing else.

Delivery adds tasks for each subscription and each connection.
A subscription has a **feeder**, the task that drains its subscriber queue and builds frames.
A connection has up to 4 **writer lanes** between its feeders and its writer, and one **connection writer**, the task that writes every event stream of the connection.
[Slow consumers](../part7/slow-consumers.md) follows each of those queues in turn.

### The publish path

The read loop never waits for the shard.
It checks, decodes, authorizes and routes the publish, then hands it to the publish scheduler and reads the next frame.
It waits in two cases, and both are its bound.
A connection may have 256 acknowledged publishes unanswered at once by default (`FELIX_BROKER_PUBLISH_WINDOW`), and the read loop stops reading publishes at that depth.
A control stream may park 1024 acknowledged publishes waiting for room in the scheduler's queue, and only 16 that want no acknowledgement; past either, the read loop waits too.
While it waits, the client's frames stay in QUIC's receive window, and the client's own sends slow down.

The publish scheduler has a fixed set of **executors**, the tasks that run jobs off its lanes.
There are 4 by default (`FELIX_BROKER_PUB_WORKERS_PER_CONN`, a name older than the scheduler), for the whole process and not per connection.
The scheduler's queue holds 512 jobs per executor, 2048 in all, and every tenant is guaranteed 512 of them.
An executor holds a lane only for the ordered part of a job, which on a Raft shard is the proposal.

The proposal happens under the stream's proposal-order lock, as [Claiming a place in line](claiming-a-place-in-line.md) showed.
The commit wait is the one stage that can take milliseconds, and we don't want an executor sitting in it.
So the executor spawns an **answer task** for the batch and goes back to the queue.
One answer task per proposal waits for the commit and the turn, answers every publisher in the batch, and usually runs the release and the fanout itself, as [Fanout](fanout.md) described.
The wait holds a cheap task and no executor.

```mermaid
sequenceDiagram
    participant R as Read loop
    participant E as Executor
    participant G as Raft group tasks
    participant F as Flush thread
    participant A as Answer task
    participant FD as Feeder
    R->>E: job, into the scheduler's queue
    E->>G: propose, under the proposal-order lock
    E->>A: spawn
    Note over E: back to the queue
    G->>F: flush
    F-->>G: durable
    G-->>A: committed
    A->>R: answer, through the response writer
    A->>FD: release: one envelope per subscriber queue
```

<p class="figure-caption">One acknowledged publish, by the task that runs each step. Only the answer task waits for the commit.</p>

### Raft groups and the ticker

A group's openraft tasks are its core, its state-machine worker, its I/O forwarder and its replication streams.
They start on one group thread, a single-threaded runtime, and stay there, so a wake between them is a push onto that thread's own queue and not a hop between threads.
A new group goes to the least busy thread, and cache groups have a second pool of the same size.
One task per broker, the node ticker, drives every group's elections and heartbeats: it wakes every 50 ms and visits only the groups that are due.
[Thousands of groups per broker](../part5/thousands-of-groups.md) covers both, and Part 5 covers what the tasks do.

### Where the disk is touched

An `fsync` can block for milliseconds, and a runtime worker stuck in one stalls every task queued behind it.
That is why no task serving network traffic waits on the disk, and why an fsync never runs on a runtime worker.
The flush that [Making it durable](making-it-durable.md) described hands its fsync to the log's flush thread, and awaits the answer.
The append thread exists for a subtler reason: a `write` into the page cache also blocks, once the kernel throttles a process dirtying pages faster than the device takes them.

We made one deliberate exception.
When a Raft log's append thread is idle and the batch holds at most 128 KiB of records, the append writes on its caller, the Raft group's task.
The reason is that the hand-off to the thread cost more than the write itself.
A write slower than 10 ms is what throttling looks like, so after one, the log sends its appends back to the thread for a second.

We don't use tokio's `spawn_blocking` for the log's own work.
Its one queue is shared with every other shard's work, and the hand-off grows slower the more shards are busy, while a log thread is one channel send away.
Work off the publish path does use the blocking pool: reads from the log, a rollover's fsyncs, and recording where a new leader's generation begins.
So a subscriber paging through sealed segments waits on a blocking-pool thread, never on a worker.

### Locks: which may be held across an await

Most of the broker's locks are `parking_lot` mutexes, which block a thread rather than suspend a task.
We take them only inside functions that are not `async`, so nothing can `.await` while holding one.
Two are central to Part 2:

- **The proposal-order lock.** `ProposalOrder::hand_over` takes it, takes the next place, and calls the closure that queues the batch with openraft. The closure is not `async`, so the lock is released before any disk or network work.
- **The ring's lock.** The release appends a batch to the replay ring, and takes the list of subscribers, under the stream's `log_state` lock, in a function that is not `async`. A new subscriber registers under the same lock, as [Subscribing](subscribing.md) showed.

A few locks are tokio mutexes, which a task may hold across an `.await` because the wait is the point:

- An idempotent producer's turn is held while its batch waits for the producer's previous batch, so two batches of one producer are never checked at once.
- A stream's `log_pass` is held across a pass that delivers from the engine's log on a follower, so the pass and a new leader's move to the committed tail never interleave.

`LogInner::flush` follows the same rule: it captures what to flush under the segment lock and releases the lock before the fsync.

### Long loops yield

A task on a tokio runtime runs until it awaits something that is not ready.
A loop that always finds work never yields, and every task queued behind it on that worker waits.

An executor with a backlog finds its next job ready at once, and an in-memory publish never suspends.
Left alone, the executor would fan out job after job while the feeders it had woken waited for its thread, and their bounded queues would overflow however fast the subscribers read.
So the executor calls `yield_now` after every job.
The fanout loop offers a batch to 64 subscribers at a time, then calls `consume_budget`, which yields only when the task has used up its share of the thread.

### Every queue is bounded

[What Felix is for](../part1/what-felix-is-for.md) promised that every stage has an explicit depth or byte limit, and this table is where those limits sit.

| Stage | What runs it | What it waits on | Its bound |
| --- | --- | --- | --- |
| Reading frames | The read loop, a task per stream | The next frame; room in the scheduler | 256 unanswered acked publishes per connection; 1024 parked per stream |
| Queued for a lane | Executors, 4 tasks for the process | The next ready lane | 2048 jobs, 512 per tenant; 64 MiB of publish bytes |
| Proposing | An executor, under the proposal-order lock | Nothing: the lock is not held across an await | Refused once the oldest unsettled batch has waited 5 s |
| Replicating | The group's openraft tasks | Followers, and the log | Part 5 |
| Writing and flushing | The log's append and flush threads | The device | One job at a time per log |
| Waiting for the commit | An answer task per proposal | The commit and the turn | The publish timeout, 5 s |
| Fanout | The answer task, or a release task | Nothing under `DropNew` | Each subscriber queue: 512 batches, 128 MiB |
| Building frames | A feeder per subscription | Its share of the connection's egress budget | 256 MiB per connection |
| Writing events | Writer lanes, and a connection writer per connection | The stream's flow-control window | 64 frames per subscription |
| Writing answers | The response writer, a task per stream | The stream's flow-control window | 2048 answers |

When a stage falls behind, the queue in front of it fills, and the stage before it waits, refuses or drops, as that queue's policy says.
Under the defaults, waits run back towards the publisher and drops happen at a subscriber's queue, so a slow reader costs only itself.

### When a task panics

Aborting on panic would turn one request-triggered panic into an outage of the whole broker, so Felix's release build unwinds instead.
Its `Cargo.toml` gives the reason: tokio contains a panicking task by unwinding it.
A panic therefore ends the task it happened in, and drops what that task held.
A dropped publish moves its unfinished work to a task of its own, and a dropped turn releases its place, as [Claiming a place in line](claiming-a-place-in-line.md) showed.
A connection whose task panics is lost; the others carry on.

Nothing else would restart the long-lived tasks, so they are supervised:

- A publish executor that panics is replaced on the same queue, and `felix_broker_publish_worker_restarts_total` counts it.
- The node ticker is restarted after one heartbeat, and counted in `felix_broker_raft_ticker_restarts_total`.
- A log thread catches a panicking job, reports it to its caller as a failed flush, and goes on serving the jobs queued behind it.

### Seeing a stalled stage

A stalled stage shows first as a full queue in front of it, so start with the queue metrics in [Observability](../part10/observability.md).
`felix_tenant_publish_queue_full_total` rises when the scheduler's queue is full, `felix_sub_lane_queue_len` when writer lanes back up, and `felix_sub_queue_dropped_total` when subscriber queues overflow.
`felix_storage_sync_batch_appends` near 1 means appends are waiting on the device one at a time.

Threads are named, so a per-thread view such as `top -H` shows which kind of work is busy.
The names are `felix-rt-worker` for the main runtime, `felix-raft-group-N` for group threads, `felix-flush` and `felix-append` for log threads, and `felix-mqtt`, `felix-membership` and `felix-log-writer` for the rest.
If a `felix-rt-worker` thread is waiting on the disk, report it as a bug, because nothing on those threads should be.

## The code

### An executor's loop

From `build_tracked_publish_context`, in `services/felix-broker-service/src/serving/quic/handlers/publish/worker.rs`:

<!-- expect-end: } -->
<!-- expect: while let Some((job, lane)) = partition.next().await { -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/quic/handlers/publish/worker.rs:100:108}}
```

Listing: A publish executor runs one job at a time, and yields between jobs.

What to notice:

- `partition.next()` returns a job with its `LaneGuard`. The lane stays held until the guard is dropped, which for a Raft shard is right after the proposal.
- `lanes.run` returns once the job has been handed on. The commit wait is on the answer task it spawned, not here.

### The fanout's budget check

From `Completion`, in `crates/server/felix-broker/src/broker/publish/completion.rs`:

<!-- expect-end: } -->
<!-- expect: async fn offer(&mut self) { -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/broker/publish/completion.rs:436:445}}
```

Listing: The fanout offers a batch in runs, with a budget check between runs.

What to notice:

- `offer_run` is not `async`. Each run of 64 subscribers completes without suspending.
- `consume_budget` usually returns at once. It yields only when the task has spent tokio's budget, so a stream with few subscribers pays almost nothing.

### Replacing an executor that panicked

<!-- expect-end: } -->
<!-- expect: async fn supervise<F, Fut>(executor: usize, runtime: Option<tokio::runtime::Handle>, make_worker: F) -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/quic/handlers/publish/worker.rs:1274:1299}}
```

Listing: `supervise` runs an executor, and starts a new one if it panics.

What to notice:

- The executor runs as a spawned task, and the supervisor awaits its `JoinHandle`. A panic arrives as a `JoinError`, not as an unwinding supervisor.
- The replacement reads the same partition, so jobs queued behind the panicking one are run, not lost.

## What goes wrong if you get this wrong

Put an fsync on a runtime worker and that worker runs none of its queued tasks while the kernel holds it.
With a worker per core, a few slow flushes stall the read loops, feeders and answer tasks of every shard.
[Observability](../part10/observability.md) tells the same story for log lines, which is why logs have a thread of their own.

Put the lease heartbeat on the main runtime and a broker whose every worker was stuck on a stalled journal would stop renewing its lease, and lose its shards while otherwise healthy.
So the heartbeat has its own thread, and it watches the main runtime in turn.
A task on the main runtime ticks every 100 ms, and if the heartbeat sees no tick for 10 seconds, it stops renewing and logs `the broker's runtime has stopped; not renewing the lease`.
The lease runs out, and a live copy takes over the shards.

## Proving it

The executor's tests are in `services/felix-broker-service/src/serving/quic/handlers/publish/worker/tests.rs`.
`an_executor_that_panics_is_replaced` sends one executor a job that panics, then a normal one, and expects the normal one answered.
`subscribers_drain_between_an_executors_queued_publishes` queues 32 publishes for one executor on a single-threaded runtime, with a subscriber whose queue holds 4, and expects the subscriber to receive all 32.

```sh
cargo test -p felix-broker-service --lib publish::worker::
```

**Try breaking it.**
In the executor's loop, delete the yield:

```rust,broken
lanes.run(job, lane).await;
// tokio::task::yield_now().await;  (removed)
```

Before you run it, predict how many of the 32 records the subscriber receives, given that its queue holds 4 and nothing else runs until the executor suspends.
Then run the worker tests again.
`subscribers_drain_between_an_executors_queued_publishes` fails at its `assert_eq!`, with `right: 32` and a `left` near the queue's size, and the message `a subscriber that keeps up lost records to the executor's backlog`.
The executor fanned out every job before the subscriber's task ran, and `DropNew` dropped what did not fit.
Revert the change when you are done.

**What an operator would see.** The subscriber's drops would rise in `felix_sub_queue_dropped_total` under a publish burst, though the subscriber was idle and reading fast. On a durable stream, each subscription would end with `subscription_lagged`.

## Operating notes

### The QUIC I/O runtimes on Linux

<div class="in-production">

**In production:** leave `FELIX_IO_RUNTIME_THREADS` unset on Linux, where it defaults to `0` and the QUIC drivers share the main runtime. If you do set it, give it at least one runtime per listener plus one. See [Environment variables](https://docs.getfelix.dev/reference/environment-variables/#felix_io_runtime_threads).

**Why:** Felix measured the separate I/O runtimes as a gain on macOS only. On Linux they add a cross-thread hop per datagram, and measured slower: p50 latency went from 86 µs to 152 µs. A pool smaller than the listeners puts several drivers back on one thread.

</div>

## Further reading

- [Internals: Backpressure & Core Sharding](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs-site/src/content/docs/development/internals-concurrency.md): every bounded queue on the path, core shards, the QUIC I/O runtime and group threads.
- [Storage performance](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/storage-performance.md), "Each log flushes on its own thread" and "Appends write on the log's own thread": the measurements behind the log threads.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Group threads".

## What comes next

Every stage of the path now has a task or a thread, a bound, and a rule for what it may wait on.
[The whole path](the-whole-path.md) puts the five stages back together, with the rules that keep a record in order.
