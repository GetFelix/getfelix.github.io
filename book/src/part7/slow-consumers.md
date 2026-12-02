# Slow consumers

<!-- Revisit before v0.8.0. felix #3361 (an in-memory stream shard becomes a one-member Raft group over a log held in memory; its control-plane-assigned owner, lease and generation go): about 3 lines here rest on an in-memory shard having no log and one placed owner. The issue does not say whether such a stream gains offsets. Decided for 0.8 and not built at v0.8.0-preview.2. -->

> What happens to a subscription when the application reads slower than records arrive?

*Terms used here:* [overflow policy](../appendices/glossary.md#overflow-policy), [lag report](../appendices/glossary.md#lag-report), [event stream](../appendices/glossary.md#event-stream), [event batch](../appendices/glossary.md#event-batch), [durable stream](../appendices/glossary.md#durable-stream), [in-memory stream](../appendices/glossary.md#in-memory-stream), [cluster client](../appendices/glossary.md#cluster-client).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will run each shard of an in-memory stream as a Raft group of one member, over a log held in memory. Today such a shard has no log, and one owner placed by the control plane ([#3361](https://github.com/GetFelix/felix/issues/3361)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

A record passes through a chain of bounded queues between the broker's fanout and the application's handler.
Some of them wait when they are full, and some drop.
Every wait a slow reader can cause is private to its own subscription, so the waiting costs nobody else.
The waiting backs up to the first queue that drops, and there the subscription loses records.

On a durable stream a drop is never silent, wherever in the chain it happens.
The subscription ends at the first dropped record, with the offset to resume from.
A slow consumer of a durable stream therefore loses time, not records.
A slow consumer of an in-memory stream loses records, and only counters say so.

## How it works

[Fanout](../part2/fanout.md) left a batch in a subscriber's queue on the broker.
[Subscribing](../part2/subscribing.md) showed what happens when that queue is full.
This chapter follows the batch the rest of the way, to the application.

### The chain

```mermaid
flowchart LR
    F["fanout"] --> Q["subscriber queue"]
    Q --> FD["feeder"]
    FD --> L["writer lane"]
    L --> W["connection writer"]
    W --> S["event stream"]
    S --> IO["client's read task"]
    IO --> FQ["frame queue"]
    FQ --> D["decode"]
    D --> EQ["event queue"]
    EQ --> A["application"]
```

<p class="figure-caption">Where a record can wait between the broker's fanout and the application. The first five stages are in the broker, and the last five in the client.</p>

Each stage has a bound, and a rule for when it is reached.
The figures are the defaults.

| Stage | Bound | When it is full |
| --- | --- | --- |
| Subscriber queue, on the broker | 512 batches and 128 MiB | The stream's overflow policy applies. By default the batch is dropped for this subscriber. |
| Feeder's share of the connection's egress budget | 256 MiB, divided among the connection's subscriptions | The feeder waits. Its batches stay in the subscriber queue. |
| Writer lane | 64 frames | The feeder waits. |
| Connection writer, per subscription | 64 frames | By default the frame is dropped for this subscription. |
| Event stream | The client's receive window: 64 MiB a stream, 256 MiB a connection | The broker's write waits. |
| Frame queue, in the client | 256 frames | The client's queue policy applies. By default the frame is dropped. |
| Event queue, in the client | 256 records | The same policy. By default the record is dropped. |

Three of the seven can drop: the subscriber queue, the connection writer, and the client's two queues taken together.
The rest only wait.

### On the broker: wait in private, drop in public

The broker's rule is the one from [What Felix is for](../part1/what-felix-is-for.md): a slow subscriber costs only itself.
So a stage may wait only where the wait is one subscription's own.

The **feeder** is the task that drains one subscriber's queue and builds its frames.
When it takes a batch, it first holds the batch's bytes against its subscription's share of the connection's **egress budget**, and only then builds a frame.
The budget bounds what one connection's subscriptions have built and not yet written.
Each subscription gets an equal share, so one whose stream has stalled fills its own share and stops there.
A feeder that cannot hold more waits, and takes nothing more from its queue.
The queue then fills behind it, and overflows under the stream's policy.

The **connection writer** is one task that writes every subscription of one connection.
It cannot wait for one of them, because the others share it.
So it keeps a short queue of frames for each subscription, behind that subscription's write in progress.
A frame that arrives when its subscription already has 64 waiting is dropped, and the others are written as before.

That is a second place a broker can drop, and it is treated the same way as the first.
The drop is recorded in the same account as the subscriber queue's drops.
On a durable stream the writer then sheds every later frame for that subscription too.
The client sees the drop as the point where its stream stops, never as a hole with later records after it.

When the feeder finishes, it sends the subscription's last frame: the lag report, `subscription_lagged`, with the offset to resume from.
The writer may have dropped a frame the feeder had already handed over, below the offset the feeder chose.
So the writer checks the account again, and rewrites the last frame to name the lowest dropped offset.
The last frame itself is never dropped for being over the limit.

### On the wire: flow control

QUIC gives every stream a **receive window**: the number of bytes the receiver is willing to hold unread.
A sender that has filled the window cannot send more until the receiver reads.
This is flow control, and it is how a client that stops reading is felt by the broker.

The Rust client grants 64 MiB to each event stream, and 256 MiB to a connection that carries events.
When a window is full, the broker's write to that stream waits.
The connection writer goes on writing the connection's other streams, and the stalled subscription's frames collect in its queue of 64.

### In the client: two queues and a policy

<div class="in-production">

**In production:** give a reader with bursty processing more room, with `client_sub_queue_capacity`, and hand slow work to a task over a bounded channel instead of doing it in the read loop. See [Slow consumers](https://docs.getfelix.dev/clients/resilient-clients/#slow-consumers).

**Why:** Work done in the read loop holds up the next record, so the client's queue fills while the handler runs. A larger queue makes drops rarer, and it does not change what a drop is. The Python, Node.js, C and C# clients take the defaults and do not expose these settings.

</div>

Two tasks stand behind every subscription in the client.
The **read task** takes frames off the event stream and puts them in the **frame queue**.
The **dispatch task** takes frames from that queue, decodes each into records, and puts the records in the **event queue**.
The application's `next_event` call takes one record from the event queue.

Both queues have the same capacity, `client_sub_queue_capacity`, which is 256 by default.
The frame queue counts frames, each of which may hold many records.
The event queue counts records.

What happens when either is full is the client's own **queue policy**, `client_sub_queue_policy`:

| Policy | A full queue |
| --- | --- |
| `DropNew`, the default | Drops the arriving frame or record. |
| `Block` | Waits for room. The read task stops reading the event stream. |
| `DropOld` | Behaves as `DropNew`, and is counted separately. |

Under `DropNew`, the client keeps reading the stream however slow the application is.
The broker's write never waits on it, and the loss happens in the client.

Under `Block`, the wait travels backwards.
The read task stops reading, the stream's window fills, and the broker's write waits.
The connection writer's queue for that subscription fills, and the broker drops there.
`Block` does not prevent the loss.
It moves it to the broker, and lets up to 64 MiB of frames collect in between.

A third setting belongs to the broker's end.
`broker_sub_queue_capacity` asks the broker for a subscriber queue of another size, as [Subscribing](../part2/subscribing.md#how-a-subscriber-knows-it-missed-something) showed.
The client cannot ask for another overflow policy on the broker, only for a size.

### A drop ends the subscription

The client treats its own drops as the broker treats the broker's.
On a durable stream, each record has an offset, so the client knows exactly which record it dropped.
The task that dropped it stops, and records the offset.
The dispatch task then queues one last item behind the records already queued: an error, `SubscriptionLagged`, carrying the lowest offset either task dropped.
That last item waits for room whatever the policy.
Dropping it would turn the failure back into a quiet end.

So the application reads every record that was queued before the drop, in order, and then gets the error.
It is the same error the client produces from the broker's `subscription_lagged`.
An application, or the cluster client above it, cannot tell which side dropped, and has no need to.
[Subscribing across brokers](subscribing-across-brokers.md) covers what the cluster client does next: it resubscribes after the last record it delivered, and the log fills the gap.

An in-memory stream's records have no offsets.
A drop there cannot be named, so the subscription carries on, and the client's counters are the only trace.

Two kinds of frame are never dropped by the client.
A JSON frame on the event stream may be the one that says where to resume, so the read task always waits for room for it.
And history is handled by a rule of its own.

### History is never dropped

The overflow policy exists so that a publisher never waits on a slow reader.
History has no publisher waiting on it.
The broker reads it from the log for this one subscription, so dropping it would only lose what the application asked for.

When a subscription starts in the past, the broker's answer names the **live offset**: the shard's tail at the moment the subscription was registered.
The client treats every record below it as history, and waits for room for it under any policy.
While it waits, it stops reading the stream.
The broker writes history straight to the stream, not through the writer's queue, so its next read from the log waits for the stream.
A resuming reader therefore paces the broker's disk reads to its own speed, and nothing is lost on either side.

Meanwhile new publishes collect in the subscriber queue, which was registered first.
A long replay can overflow it.
The broker does not rely on that queue for the handover: where the queued batches jump past what it has written, it reads the gap from the log.

### Finding the slow stage

Each stage that can fill has a metric, so the chain can be read from either end.

| Where | Metric | What it says |
| --- | --- | --- |
| Client | `felix_client_sub_queue_len` | Frames waiting in the frame queue |
| Client | `felix_client_sub_queue_dropped_total`, `felix_client_sub_dispatch_dropped_total` | Frames, and records, the client dropped |
| Broker | `felix_sub_egress_bytes` | Bytes built and not yet written |
| Broker | `felix_sub_queue_dropped_total` | Records dropped for subscribers, by a queue or a writer |
| Broker | `felix_subscription_lagged_total` | Subscriptions ended with a lag report |

Client drops with no broker drops mean the application is the slow stage, and the network kept up.
Broker drops with a high `felix_sub_egress_bytes` mean frames are waiting behind flow control: the network, or a client that stopped reading.
Broker drops with little waiting to be written mean the queue itself overflowed, from a burst or from records too large for its byte bound.

### What Felix gives up

A bounded chain has to give something up when the reader is slower than the writer, for long enough.
Felix gives up the reader's place.
On a durable stream the reader gets it back from the log, and pays in latency: it reads the gap as history, at its own pace.
On an in-memory stream there is no log, and the records are gone.

What Felix does not give up is the publisher, or any other subscriber.
That is why a subscriber can ask for a larger queue and never for `Block` on the broker.

## Try it

Start a one-broker cluster and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows.
`felix-cluster up` has already created `orders`, a durable stream, so a drop on it is never silent.

The program below makes the client the slow stage.
It sets `client_sub_queue_capacity` to 4, where the default is 256, and subscribes to the live tail.
It then publishes 40 records while it reads none, which fills the client's frame queue and event queue, [the two queues in the client](#in-the-client-two-queues-and-a-policy).
Under the default `DropNew` policy the client drops what does not fit, and the broker never waits on it.
After a second it reads until `next_event` returns an error, and that error is the lag report from [A drop ends the subscription](#a-drop-ends-the-subscription).
Then it subscribes again from the offset the error names, and checks every record against the 40 it sent.

Make a crate named `a-subscriber-that-falls-behind` with these dependencies, and `src/main.rs` below:

```toml
[dependencies]
felix-client = { git = "https://github.com/GetFelix/felix", tag = "{{felix_ref}}" }
tokio = { version = "1", features = ["macros", "rt-multi-thread", "time"] }
anyhow = "1"
```

```rust
{{#include ../../labs/rust/src/bin/a-subscriber-that-falls-behind.rs}}
```

Build it with `cargo build --release`, put its `target/release` directory on your `PATH`, and run it from the directory that holds `token.jwt` and `brokers.pem`:

```sh
{{#include ../../labs/7.6-a-subscriber-that-falls-behind/steps.sh:lag}}
```

You should see something like:

```text
{{#include ../../labs/7.6-a-subscriber-that-falls-behind/sample/lag.txt}}
```

The second line is the chapter's mechanism.
The application read the records that were queued before the first drop, in order, and then got `SubscriptionLagged`, a failure rather than a silent gap.
Here `resume_from` is the lowest offset either client queue dropped.
Your offsets differ, and so may the count of records read, which depends on how the queues drained.
The count is always small, because both queues hold four.

The third line is what the log gives back.
The program subscribed again at `resume_from`, and the broker read the gap from the log as history.
History is never dropped, so the small queue was enough to catch up at the program's own pace.
The last line checks that all 40 records arrived, in order, none missing.
Reading 40 records took more time than a large queue would, and that is the price the chapter names: the reader's place, not its records.

## The code

### What the client does with a frame

This is the read task deciding what to do with a frame it has just read.
It is in `run_subscription_io_task`, in `crates/sdk/felix-client/src/subscribe/pipeline.rs`:

<!-- expect-end: } -->
<!-- expect: // Events come in binary batches; a JSON frame can be `shard_moved`, -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/subscribe/pipeline.rs:201:222}}
```

Listing: The read task waits for room for a JSON frame or for history, and applies the policy to everything else.

What to notice:

- `control` is a frame with no flags, which is a JSON message. `history` is a batch whose first offset is below the live offset. Both use `send`, which waits.
- Everything else goes through `enqueue_frame`, which applies the policy and counts the outcome.
- `(Enqueued::Dropped, None)` carries on. That is an in-memory stream: there is no offset to report.
- `(Enqueued::Dropped, Some(offset))` records the offset and leaves the loop. The read task stops reading at its first drop.

The dispatch task has the same `match` after it queues each record, and both record into one place.
The error the application gets names the lower of the two offsets.

### The policy

The three choices, from `crates/sdk/felix-client/src/config.rs`:

<!-- expect-end: } -->
<!-- expect: /// What a subscription does when its bounded queue is full. -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/config.rs:247:259}}
```

Listing: The client's queue policy.

What to notice:

- The doc comment on `Block` states its cost: it stops reading the event stream.
- The one on `DropOld` says that it does not yet do what its name says. A bounded channel cannot evict what it holds, the same limit [Fanout](../part2/fanout.md#bounded-queues-and-who-pays-for-a-slow-subscriber) met on the broker.

### The broker's writer sheds for one subscription

This is the connection writer taking a frame for one subscription.
It is in `run_connection_writer`, in `services/felix-broker-service/src/serving/quic/handlers/subscribe/writer.rs`:

<!-- expect-end: } -->
<!-- expect: let queue = deliveries.entry(subscriber_id).or_default(); -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/quic/handlers/subscribe/writer.rs:467:486}}
```

Listing: A frame over one subscription's limit is dropped, recorded, and followed by everything after it.

What to notice:

- `queue` is this subscription's own. Its length says nothing about any other subscription on the connection.
- `account.dropped` records the drop where the subscriber queue records its own. That is what lets the last frame name the right offset.
- `shedding` is set only when the frame has an offset and the subscription ends at a drop. From then on every frame for it is dropped here, so nothing is written past the hole.
- `block` is the broker's lane setting, `FELIX_SUB_QUEUE_MODE`. Under it the writer stops taking frames for the whole connection, which is why it is not the default.

## What goes wrong if you get this wrong

**One queue for a whole connection.**
If the connection writer kept one queue for all its subscriptions, one stalled stream would fill it.
Frames for every other subscription on the connection would then be dropped, though their streams had room.
A per-subscription queue keeps the loss with the subscription that caused it.

**Carrying on after a drop.**
Suppose the client dropped a record on a durable stream and kept delivering the ones after it.
The application would see the jump only if it compared offsets, and only once a later record arrived.
If the stream then went quiet, it would never see it.
Ending at the drop tells the application at once, with nothing more published.

**Dropping history.**
A reader that resumes a million records behind would overflow any queue in the first second.
If history were dropped like live records, the subscription would end, resume, and overflow again, without ever catching up.
Waiting for history is what lets a slow reader finish.

**Blocking as the cure.**
`Block` in the client looks like the setting for a reader that must not miss records.
It only moves the drop to the broker, where the subscription ends in the same way.
The setting for that reader is a durable stream.

## Proving it

The client's tests for a lagging subscription are in `crates/sdk/felix-client/src/subscribe/tests/lag.rs`.
Each runs against a stub broker inside the test:

```sh
cargo test -p felix-client --lib subscribe::tests::lag::
```

`the_clients_own_drop_ends_the_subscription` gives the client a queue of one, and has the stub broker write offsets 7, 8 and 9 before anything reads.
It expects the record at 7, and then `SubscriptionLagged` with `resume_from` 8, while the stream is still open.
`the_brokers_lag_notice_ends_the_subscription` checks that the broker's own notice ends the subscription the same way.

The broker's side is tested in `services/felix-broker-service/src/serving/quic/handlers/subscribe/tests/`:

```sh
cargo test -p felix-broker-service --lib handlers::subscribe::tests::connection_writer::
```

`a_stalled_subscription_does_not_stop_the_others_on_its_connection` stalls one stream and checks the other is still written.
`a_writer_drop_after_the_feeder_chose_lagged_lowers_resume_from` checks the rewritten last frame.

**Try breaking it.**
In `run_subscription_io_task`, in `pipeline.rs`, let a dropped frame on a durable stream pass as it does on an in-memory one:

```rust,broken
(Enqueued::Dropped, Some(_)) => {}
```

Before you run it, predict what the application's second `next_event` call returns.
Run the client's lag tests again.
One fails, `the_clients_own_drop_ends_the_subscription`, after five seconds:

```text
Error: deadline has elapsed
```

The call returns nothing at all.
The records at 8 and 9 were dropped, the stream is still open, and no error was queued.
The application waits for records that are not coming, and believes it is up to date.
Revert the change when you are done.

**What an operator would see.** `felix_client_sub_queue_dropped_total` would rise on the client, and nothing on the broker. The consumer would fall silent without an error, and would start again only when a later record happened to arrive.

## Operating notes

### Watch a subscription fall behind before it drops

<div class="in-production">

**In production:** when records arrive late, run `felixctl inspect subs <stream> --shard <n>` a few times and watch `QUEUE` and `BEHIND`. See [A subscriber falls behind](https://docs.getfelix.dev/deployment/diagnosing/#a-subscriber-falls-behind).

**Why:** A queue that stays near full will drop at the next burst. One subscriber behind while others on the shard keep up points at that client. Every subscriber of a shard behind together points at the broker or its network.

</div>

## Further reading

- [Slow consumers](https://docs.getfelix.dev/clients/resilient-clients/#slow-consumers): the client's two settings, with an example of handing work to a bounded channel.
- [Isolation and backpressure](https://docs.getfelix.dev/features/pubsub/#isolation-and-backpressure): the broker's queue, its policies and choosing a size.
- [A subscriber misses records](https://docs.getfelix.dev/deployment/diagnosing/#a-subscriber-misses-records): reading the drop counters, and the likely causes.
- [Metrics](https://docs.getfelix.dev/reference/metrics/): every counter and gauge named in this chapter.

## What comes next

A subscription delivers each record to one reader, and a reader that falls behind loses its place.
[Working a queue](working-a-queue.md) covers the other way to read a stream: a group of workers that share one position, where a record that is not finished is handed out again.
