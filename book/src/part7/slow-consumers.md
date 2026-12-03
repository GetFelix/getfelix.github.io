# Slow consumers

<!-- Revisit before v0.8.0. felix #3361 (an in-memory stream shard becomes a one-member Raft group over a log held in memory; its control-plane-assigned owner, lease and generation go): about 3 lines here rest on an in-memory shard having no log and one placed owner. The issue does not say whether such a stream gains offsets. Decided for 0.8 and not built at v0.8.0-preview.2. -->

> What happens to a subscription when the application reads slower than records arrive?

*Terms used here:* [overflow policy](../appendices/glossary.md#overflow-policy), [lag report](../appendices/glossary.md#lag-report), [event stream](../appendices/glossary.md#event-stream), [event batch](../appendices/glossary.md#event-batch), [durable stream](../appendices/glossary.md#durable-stream), [in-memory stream](../appendices/glossary.md#in-memory-stream), [cluster client](../appendices/glossary.md#cluster-client).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will run each shard of an in-memory stream as a Raft group of one member, over a log held in memory. Today such a shard has no log, and one owner placed by the control plane ([#3361](https://github.com/GetFelix/felix/issues/3361)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

When an application reads slower than records arrive, they pile up in a chain of bounded queues between the broker's fanout and the application's handler.
Some of those queues wait when they are full and some drop.
Every wait a slow reader can cause is private to its own subscription, so it costs nobody else, but the waiting backs up to the first queue that drops, and there the subscription loses records.

On a durable stream we never let that drop be silent, wherever in the chain it happens: the subscription ends at the first dropped record and tells you the offset to resume from.
So a slow consumer of a durable stream loses time, not records.
On an in-memory stream it does lose records, and only counters say so.

## How it works

[Fanout](../part2/fanout.md) left a batch in a subscriber's queue on the broker, and [Subscribing](../part2/subscribing.md) showed what happens when that queue is full.
Here we follow the batch the rest of the way, to the application.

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

A reader that falls behind would otherwise let records pile up without limit, so each stage has a bound, and a rule for what happens when it is reached.
The figures below are the defaults.

| Stage | Bound | When it is full |
| --- | --- | --- |
| Subscriber queue, on the broker | 512 batches and 128 MiB | The stream's overflow policy applies. By default the batch is dropped for this subscriber. |
| Feeder's share of the connection's egress budget | 256 MiB, divided among the connection's subscriptions | The feeder waits. Its batches stay in the subscriber queue. |
| Writer lane | 64 frames | The feeder waits. |
| Connection writer, per subscription | 64 frames | By default the frame is dropped for this subscription. |
| Event stream | The client's receive window: 64 MiB a stream, 256 MiB a connection | The broker's write waits. |
| Frame queue, in the client | 256 frames | The client's queue policy applies. By default the frame is dropped. |
| Event queue, in the client | 256 records | The same policy. By default the record is dropped. |

Only three of the seven can drop (the subscriber queue, the connection writer, and the client's two queues taken together), and the rest only wait.

### On the broker: wait in private, drop in public

One slow subscriber must not make anyone else pay for it, which is the rule from [What Felix is for](../part1/what-felix-is-for.md): a slow subscriber costs only itself.
On the broker, that means we let a stage wait only where the wait is one subscription's own.

The **feeder** is the task that drains one subscriber's queue and builds its frames.
What one connection's subscriptions have built and not yet written is bounded by the connection's **egress budget**.
So when the feeder takes a batch, it first holds the batch's bytes against its subscription's share of that budget, and only then builds a frame.
We give each subscription an equal share, which means one whose stream has stalled fills its own share and stops there.
A feeder that cannot hold more waits and takes nothing more from its queue, and the queue then fills behind it and overflows under the stream's policy.

The **connection writer** can't afford to wait for any one subscription.
It is one task that writes every subscription of one connection, so the others that share it would be waiting too.
Instead it keeps a short queue of frames for each subscription, behind that subscription's write in progress.
If a frame arrives when its subscription already has 64 waiting, it is dropped, and the others are written as before.

That makes a second place where a broker can drop, and we treat it the same way as the first.
The drop is recorded in the same account as the subscriber queue's drops, and on a durable stream the writer then sheds every later frame for that subscription too.
What the client sees is its stream stopping at the drop, never a hole with later records after it.

When the feeder finishes, it sends the subscription's last frame, which is the lag report, `subscription_lagged`, with the offset to resume from.
That offset may be too high, because the writer may have dropped a frame the feeder had already handed over, below the offset the feeder chose.
So the writer checks the account again and rewrites the last frame to name the lowest dropped offset.
The last frame itself is never dropped for being over the limit.

### On the wire: flow control

A client that stops reading has to be felt by the broker somehow, and QUIC's flow control is how.
Every stream has a **receive window**, the number of bytes the receiver is willing to hold unread, and a sender that has filled it cannot send more until the receiver reads.

The Rust client grants 64 MiB to each event stream, and 256 MiB to a connection that carries events.
When a window is full, the broker's write to that stream waits, while the connection writer goes on writing the connection's other streams and the stalled subscription's frames collect in its queue of 64.

### In the client: two queues and a policy

<div class="in-production">

**In production:** if your reader's processing is bursty, give it more room with `client_sub_queue_capacity`, and hand slow work to a task over a bounded channel instead of doing it in the read loop. See [Slow consumers](https://docs.getfelix.dev/clients/resilient-clients/#slow-consumers).

**Why:** Work done in the read loop holds up the next record, so the client's queue fills while the handler runs. A larger queue makes drops rarer, but it does not change what a drop is. The Python, Node.js, C and C# clients take the defaults and do not expose these settings.

</div>

When your handler is slow, records wait inside the client too, in two queues fed by two tasks that stand behind every subscription.
The **read task** takes frames off the event stream and puts them in the **frame queue**.
From there the **dispatch task** takes them, decodes each into records, and puts the records in the **event queue**, where your `next_event` call picks them up one at a time.

Both queues have the same capacity, `client_sub_queue_capacity`, which is 256 by default.
They count different things, though: the event queue counts records, while the frame queue counts frames, each of which may hold many records.

When either one is full, the client's own **queue policy**, `client_sub_queue_policy`, decides what happens:

| Policy | A full queue |
| --- | --- |
| `DropNew`, the default | Drops the arriving frame or record. |
| `Block` | Waits for room. The read task stops reading the event stream. |
| `DropOld` | Behaves as `DropNew`, and is counted separately. |

Under `DropNew`, the client keeps reading the stream however slow your application is, so the broker's write never waits on it and the loss happens in the client.

You might expect `Block` to prevent the loss.
It doesn't.
The wait travels backwards: the read task stops reading, which fills the stream's window and makes the broker's write wait.
Then the connection writer's queue for that subscription fills and the broker drops there.
All `Block` does is move the loss to the broker, and let up to 64 MiB of frames collect in between.

A third setting, `broker_sub_queue_capacity`, reaches the broker's end: it asks for a subscriber queue of another size, as [Subscribing](../part2/subscribing.md#how-a-subscriber-knows-it-missed-something) showed.
The size is all you can change there, since the client cannot ask for another overflow policy on the broker.

### A drop ends the subscription

If the client dropped a record and carried on, your application could be missing data without knowing it.
So we treat the client's drops as we treat the broker's.
On a durable stream each record has an offset, which means the client knows exactly which record it dropped.
The task that dropped it stops and records the offset, and the dispatch task then queues one last item behind the records already queued, an error, `SubscriptionLagged`, carrying the lowest offset either task dropped.
That last item waits for room whatever the policy, because dropping it would turn the failure back into a quiet end.

Your application therefore reads every record that was queued before the drop, in order, and then gets the error.
It is the same error the client produces from the broker's `subscription_lagged`, so neither you nor the cluster client above can tell which side dropped, and neither needs to.
What the cluster client does next is covered in [Subscribing across brokers](subscribing-across-brokers.md): it resubscribes after the last record it delivered, and the log fills the gap.

An in-memory stream's records have no offsets, so a drop there cannot be named.
So the subscription carries on, and the client's counters are the only trace.

The client never drops two kinds of frame.
One is a JSON frame on the event stream, which may be the one that says where to resume, so the read task always waits for room for it.
The other is history, which has a rule of its own.

### History is never dropped

Dropping history would only lose what the application asked for.
The overflow policy exists so that a publisher never waits on a slow reader, but history has no publisher waiting on it, because the broker reads it from the log for this one subscription.

When a subscription starts in the past, the broker's answer names the **live offset**, which is the shard's tail at the moment the subscription was registered.
Every record below it is history to the client, and the client waits for room for it under any policy, not reading the stream while it waits.
The broker writes history straight to the stream, not through the writer's queue, so its next read from the log waits for the stream too.
That way a resuming reader paces the broker's disk reads to its own speed, and nothing is lost on either side.

Meanwhile new publishes collect in the subscriber queue, which was registered first, and a long replay can overflow it.
The broker doesn't rely on that queue for the handover.
Where the queued batches jump past what the broker has written, it reads the gap from the log.

### Finding the slow stage

When a subscriber falls behind, you need to know which stage is slow.
Each stage that can fill has a metric, so you can read the chain from either end.

| Where | Metric | What it says |
| --- | --- | --- |
| Client | `felix_client_sub_queue_len` | Frames waiting in the frame queue |
| Client | `felix_client_sub_queue_dropped_total`, `felix_client_sub_dispatch_dropped_total` | Frames, and records, the client dropped |
| Broker | `felix_sub_egress_bytes` | Bytes built and not yet written |
| Broker | `felix_sub_queue_dropped_total` | Records dropped for subscribers, by a queue or a writer |
| Broker | `felix_subscription_lagged_total` | Subscriptions ended with a lag report |

If you see client drops and no broker drops, your application is the slow stage and the network kept up.
Broker drops with a high `felix_sub_egress_bytes` mean frames are waiting behind flow control, held up by the network or by a client that stopped reading.
When the broker drops while little is waiting to be written, the queue itself overflowed, from a burst or from records too large for its byte bound.

### What Felix gives up

When the reader is slower than the writer for long enough, a bounded chain has to give something up.
We give up the reader's place.
On a durable stream the reader gets it back from the log and pays in latency, because it reads the gap as history, at its own pace.
An in-memory stream has no log, so there the records are gone.

What we won't give up is the publisher, or any other subscriber, and that is why a subscriber can ask for a larger queue but never for `Block` on the broker.

## Try it

Start a one-broker cluster and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows.
`felix-cluster up` has already created `orders`, which is durable, so a drop on it is never silent.

The program below makes the client the slow stage.
It sets `client_sub_queue_capacity` to 4, where the default is 256, subscribes to the live tail, and publishes 40 records while it reads none.
That fills the client's frame queue and event queue, [the two queues in the client](#in-the-client-two-queues-and-a-policy), and under the default `DropNew` policy the client drops what does not fit while the broker never waits on it.
After a second the program reads until `next_event` returns an error, which is the lag report from [A drop ends the subscription](#a-drop-ends-the-subscription).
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

In the second line, the application read the records that were queued before the first drop, in order, and then got `SubscriptionLagged`, a failure rather than a silent gap.
Here `resume_from` is the lowest offset either client queue dropped.
Your offsets differ, and so may the count of records read, which depends on how the queues drained, but the count is always small because both queues hold four.

The third line is what the log gives back.
The program subscribed again at `resume_from`, the broker read the gap from the log as history, and because history is never dropped, the small queue was enough to catch up at the program's own pace.
The last line checks that all 40 records arrived, in order, none missing.
Reading 40 records took more time than a large queue would, and that is the price: the reader paid with its place and kept its records.

## The code

### What the client does with a frame

Here the read task decides what to do with a frame it has just read, in `run_subscription_io_task`, in `crates/sdk/felix-client/src/subscribe/pipeline.rs`:

<!-- expect-end: } -->
<!-- expect: // Events come in binary batches; a JSON frame can be `shard_moved`, -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/subscribe/pipeline.rs:201:222}}
```

Listing: The read task waits for room for a JSON frame or for history, and applies the policy to everything else.

What to notice:

- `control` is a frame with no flags, which is a JSON message, and `history` is a batch whose first offset is below the live offset. Both use `send`, which waits.
- Everything else goes through `enqueue_frame`, which applies the policy and counts the outcome.
- `(Enqueued::Dropped, None)` carries on, because it is an in-memory stream and there is no offset to report.
- `(Enqueued::Dropped, Some(offset))` records the offset and leaves the loop, so the read task stops reading at its first drop.

The dispatch task has the same `match` after it queues each record, and both record into one place, so the error your application gets names the lower of the two offsets.

### The policy

The three choices, from `crates/sdk/felix-client/src/config.rs`:

<!-- expect-end: } -->
<!-- expect: /// What a subscription does when its bounded queue is full. -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/config.rs:247:259}}
```

Listing: The client's queue policy.

What to notice:

- The doc comment on `Block` states its cost, which is that it stops reading the event stream.
- The one on `DropOld` admits that it does not yet do what its name says, because a bounded channel cannot evict what it holds. [Fanout](../part2/fanout.md#bounded-queues-and-who-pays-for-a-slow-subscriber) met the same limit on the broker.

### The broker's writer sheds for one subscription

Here the connection writer takes a frame for one subscription, in `run_connection_writer`, in `services/felix-broker-service/src/serving/quic/handlers/subscribe/writer.rs`:

<!-- expect-end: } -->
<!-- expect: let queue = deliveries.entry(subscriber_id).or_default(); -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/quic/handlers/subscribe/writer.rs:467:486}}
```

Listing: A frame over one subscription's limit is dropped, recorded, and followed by everything after it.

What to notice:

- `queue` is this subscription's own, so its length says nothing about any other subscription on the connection.
- `account.dropped` records the drop where the subscriber queue records its own, which is what lets the last frame name the right offset.
- `shedding` is set only when the frame has an offset and the subscription ends at a drop. From then on every frame for it is dropped here, so nothing is written past the hole.
- `block` is the broker's lane setting, `FELIX_SUB_QUEUE_MODE`. Under it the writer stops taking frames for the whole connection, which is why we don't make it the default.

## What goes wrong if you get this wrong

**One queue for a whole connection.**
If the connection writer kept one queue for all its subscriptions, one stalled stream would fill it, and frames for every other subscription on the connection would then be dropped, though their streams had room.
With a queue per subscription, the loss stays with the subscription that caused it.

**Carrying on after a drop.**
Suppose the client dropped a record on a durable stream and kept delivering the ones after it.
Your application would see the jump only if it compared offsets, and only once a later record arrived, so if the stream then went quiet, it would never see it.
Ending at the drop tells the application at once, with nothing more published.

**Dropping history.**
A reader that resumes a million records behind would overflow any queue in the first second.
If we dropped history like live records, the subscription would end, resume and overflow again without ever catching up.
Waiting for history is what lets a slow reader finish.

**Blocking as the cure.**
`Block` in the client looks like the setting for a reader that must not miss records, but it only moves the drop to the broker, where the subscription ends in the same way.
If your reader can't miss records, what it needs is a durable stream.

## Proving it

The client's tests for a lagging subscription are in `crates/sdk/felix-client/src/subscribe/tests/lag.rs`, and each runs against a stub broker inside the test:

```sh
cargo test -p felix-client --lib subscribe::tests::lag::
```

`the_clients_own_drop_ends_the_subscription` gives the client a queue of one and has the stub broker write offsets 7, 8 and 9 before anything reads.
What it expects is the record at 7 and then `SubscriptionLagged` with `resume_from` 8, while the stream is still open.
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

The call returns nothing at all, because the records at 8 and 9 were dropped, the stream is still open, and no error was queued.
The application waits for records that are not coming, and believes it is up to date.
Revert the change when you are done.

**What an operator would see.** `felix_client_sub_queue_dropped_total` would rise on the client, and nothing on the broker. Your consumer would fall silent without an error, and would start again only when a later record happened to arrive.

## Operating notes

### Watch a subscription fall behind before it drops

<div class="in-production">

**In production:** when records arrive late, run `felixctl inspect subs <stream> --shard <n>` a few times and watch `QUEUE` and `BEHIND`. See [A subscriber falls behind](https://docs.getfelix.dev/deployment/diagnosing/#a-subscriber-falls-behind).

**Why:** A queue that stays near full will drop at the next burst. If one subscriber is behind while others on the shard keep up, look at that client. If every subscriber of a shard is behind together, look at the broker or its network.

</div>

## Further reading

- [Slow consumers](https://docs.getfelix.dev/clients/resilient-clients/#slow-consumers): the client's two settings, with an example of handing work to a bounded channel.
- [Isolation and backpressure](https://docs.getfelix.dev/features/pubsub/#isolation-and-backpressure): the broker's queue, its policies and choosing a size.
- [A subscriber misses records](https://docs.getfelix.dev/deployment/diagnosing/#a-subscriber-misses-records): reading the drop counters, and the likely causes.
- [Metrics](https://docs.getfelix.dev/reference/metrics/): every counter and gauge named in this chapter.

## What comes next

A subscription delivers each record to one reader, and a reader that falls behind loses its place.
The other way to read a stream is a group of workers that share one position, where a record that is not finished is handed out again, and [Working a queue](working-a-queue.md) covers it.
