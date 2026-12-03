# Subscribing across brokers

<!-- Revisit before v0.8.0. felix #3361 (an in-memory stream shard becomes a one-member Raft group over a log held in memory; its control-plane-assigned owner, lease and generation go): about 3 lines here rest on an in-memory shard having no log and one placed owner. The issue does not say whether such a stream gains offsets. Decided for 0.8 and not built at v0.8.0-preview.2. -->

> Where does a subscription go, and how does it survive a leader change?

*Terms used here:* [cluster client](../appendices/glossary.md#cluster-client), [shard](../appendices/glossary.md#shard), [offset](../appendices/glossary.md#offset), [leader](../appendices/glossary.md#leader), [Raft group](../appendices/glossary.md#raft-group), [event stream](../appendices/glossary.md#event-stream), [lag report](../appendices/glossary.md#lag-report), [durable stream](../appendices/glossary.md#durable-stream), [fleet feature](../appendices/glossary.md#fleet-feature).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will run each shard of an in-memory stream as a Raft group of one member, over a log held in memory. Today such a shard has no log, and one owner placed by the control plane ([#3361](https://github.com/GetFelix/felix/issues/3361)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

A subscription reads one shard, from one broker that holds a copy of it.
A broker that holds no copy doesn't relay the records.
It redirects you to the shard's leader, and the client connects there.

A subscription is tied to the connection it was opened on, so it cannot move.
When its broker stops serving the shard, the broker ends the subscription and says why.
The cluster client then opens a new one on whichever broker serves the shard now, starting after the last record it delivered.
On a durable stream that resume is exact, so the application sees a pause and no gap.

## How it works

[Subscribing](../part2/subscribing.md) covered how a subscription registers inside one broker, where its records come from and how it learns of a drop.
What's left is which broker a subscription lands on, and what happens when that broker is no longer the right one.

### Redirect, not relay

Relaying a subscription would cost a hop for every record, for as long as the subscription lives, and a subscriber would depend on two brokers staying up.
Forwarding a publish costs one hop for one request, and a publish that reaches the wrong broker is forwarded, as [Brokers talking to brokers](../part4/brokers-talking-to-brokers.md) showed.
For a subscribe we chose differently: a broker that does not hold the shard answers it with `not_leader`.
The message names the leader's node id and the address clients reach it on, you open the subscription there, and from then on records travel straight from a broker that holds them to the client.

We put the cost of that choice on the client, which has to follow redirects, hold a connection to each broker it reads from, and reconnect when a shard moves.

### Which broker serves a subscription

<div class="in-production">

**In production:** set `FELIX_CLIENT_ADVERTISE_ADDR` on every broker to a `host:port` that clients can reach, and make sure clients can reach every broker, not only one address in front of them. See the [environment variable reference](https://docs.getfelix.dev/reference/environment-variables/#node-identity-and-membership).

**Why:** A redirect names the leader's client-facing address, which is a different listener from the one brokers use among themselves. A client that cannot reach that address cannot follow the redirect, and nothing falls back to relaying. A DNS name survives a broker moving to a new IP address.

</div>

A broker that answers a subscribe without knowing where its copy of the shard stands could hand a reader records from a log the group has moved past.
Each shard is kept by a Raft group, and a broker's **member** of that group is its copy of the shard, so what the broker does with a subscribe depends on what its member knows.

```mermaid
flowchart TD
    S["subscribe to shard 2"] --> M{"does this broker hold<br/>a member of the shard's group?"}
    M -->|"no"| P{"is the placed leader<br/>reported live?"}
    P -->|"yes"| R["not_leader: the leader's<br/>node id and client address"]
    P -->|"no"| U["shard_unavailable, retryable"]
    M -->|"yes"| K{"what does<br/>the member know?"}
    K -->|"it leads an opened term"| L["served here, live"]
    K -->|"it follows a leader it hears"| F["served here, from its own log,<br/>up to what it has committed"]
    K -->|"it knows no leader"| N["shard_unavailable: not_ready,<br/>retryable"]
```

<p class="figure-caption">What a broker does with a subscribe when it first checks it. A follower can still redirect once it looks at the offset asked for, as below.</p>

A leader serves the subscription live, as Part 2 described.

A follower that hears its leader serves it too, from its own copy of the log.
It delivers a record only once its member knows the record is committed, which means its subscribers can trail the leader's by a moment but never see a record the group later takes back.
Before it reads from an offset, a follower asks the leader how far it must have caught up, and waits until it has.
That question is a message an older build does not know, so it waits for the fleet feature `raft_follower_read`.
Every 0.8 cluster finalizes it by itself.
Only where the control plane logged that it gave up does a follower redirect such a subscribe to its leader, until an operator finalizes it ([Upgrades and fleet features](../part10/upgrades.md#what-a-new-cluster-finalizes-by-itself)).

A follower can also be behind you.
A resume offset past the end of its log came from a broker that was ahead of it.
So instead of reporting the offset as in the future, the follower sends the client to the leader.

A member that knows no leader may be cut off from its group, reading a log the group has moved past, so it serves no reader.
It refuses with `shard_unavailable` and the reason `not_ready`, which is retryable.
Nor does it redirect, since the last leader it heard of may be the one that is gone; the exception is when placement has moved the shard off this broker.

A broker with no member at all redirects to the leader that placement names.
Sending a client to a dead broker helps nobody, though.
If the cluster reports that broker down, it refuses with a retryable error instead.

### Following a redirect

During a rebalance two brokers can each name the other, and a client that followed redirects blindly would bounce between them.
The cluster client asks its entry broker first, the one it is already connected to, and on `not_leader` it connects to the address named, authenticates, and subscribes again.
We hold that loop to three rules.

- A cluster that keeps pointing elsewhere has not settled, so we allow at most three redirects per attempt, after which the attempt fails saying so.
- We never ask a broker twice in one attempt. The client keeps a list of the brokers it has asked, and a redirect back to one of them ends the attempt.
- A broker reached by redirect that answers `shard_unavailable` or `draining` has lost the shard since it was named. The entry broker routes by the current placement, so the client asks it one more time. It goes back only once.

A leader that has just won its election refuses until its term opens, so a `not_ready` describes a moment and says nothing lasting about the stream.
The client retries under its reconnect policy, with backoff.
Each further `not_ready` also moves the next attempt to the next broker it knows, so a broker that stays not ready cannot hold a client for ever.

A redirect is about one shard.
One shard living elsewhere says nothing about where your next request should go, so the client keeps its entry broker for everything else.

### Every shard of a stream

A stream with four shards is four logs, possibly led by four brokers, so there is no subscription to "the stream" for you to open.
The cluster client's `subscribe_sharded` asks a broker how many shards the stream has, then opens one subscription per shard, each following its own redirect.

A subscription that covered three shards of four would look complete to everything downstream.
That is why we open them all before the call returns, and fail it if any one cannot be opened.

Each shard then gets a task of its own that forwards its records into one bounded channel.
The application reads that channel, and each item says which shard it came from.

```mermaid
flowchart LR
    B1["broker A<br/>leads shards 0 and 3"] --> T0["shard 0's task"]
    B1 --> T3["shard 3's task"]
    B2["broker B<br/>leads shard 1"] --> T1["shard 1's task"]
    B3["broker C<br/>leads shard 2"] --> T2["shard 2's task"]
    T0 --> CH["one bounded channel"]
    T1 --> CH
    T2 --> CH
    T3 --> CH
    CH --> APP["application:<br/>records, each with its shard"]
```

<p class="figure-caption">A sharded subscription. Each shard is read from its own broker and re-established on its own.</p>

Don't expect order across shards.
Two records from one shard arrive in the order they were written, but two records from different shards arrive in whatever order the tasks delivered them.
Merging cannot restore an order that never existed, because Felix orders records per shard, and a routing key always lands on one shard.

We bound the channel at 64 items per shard.
If your application stops reading, the forwarding tasks slow down and in turn stop reading from their brokers.
From there the broker's own queue for each subscription fills, and the overflow rules of [Fanout](../part2/fanout.md) apply.

A shard that fails does not take the others with it.
Its task reports the loss as an item, `ShardLost`, and keeps trying to re-establish that one shard.
When it succeeds it reports `ShardRecovered`, and the records written meanwhile are read then.
We made a loss an item and not an error so that the other shards carry on, and the operating notes below say how to handle it.

### The checkpoint is one offset per shard

Offsets have meaning only within a shard, so a single saved number cannot say where a consumer is in a sharded stream.
Its position is a map from shard to the last offset handled, which this chapter calls the consumer's **checkpoint**.

The sharded subscription updates that map when it hands a record out, not when the record arrives, so a position is never ahead of what your application has seen.
To resume, you pass the map back.
Each listed shard starts at its offset plus one.
A shard that is not listed has delivered nothing and so has no position; it starts wherever the call says, which by default is the live tail.

### How a subscription ends

A consumer loop that stops when its subscription ends must not mistake a dead broker for a finished stream.
[Event and ack frames](../part4/event-and-ack-frames.md) listed the ways an event stream can close, and because each means something different, the cluster client treats each differently.

| What the client sees | What it means | What the cluster client does |
| --- | --- | --- |
| `shard_moved`, naming a broker and a `resume_from` | A drain or a rebalance moved the shard, and this broker delivered what it had first | Subscribes on the broker named, resuming as below |
| `shard_moved`, naming nobody | This broker stopped leading, or its member lost sight of a leader | Subscribes again through any broker, after the last record it delivered |
| `subscription_lagged` | The broker's queue for this subscription dropped a record | Subscribes again after the last record it delivered, and the log replays the gap |
| The connection is lost | The broker or the network went away | Reconnects, and subscribes again after the last record it delivered |
| `stream_deleted` | The stream is gone | Ends the subscription. There is nowhere to resume |
| `subscription_ended` | A subscription that asked for an end offset reached it | Ends the subscription. This is success |
| An `error` with the code `revoked` | The credential was revoked or has expired | Returns the error to the application |

For the sake of that consumer loop, we report a lost connection as an error, never as a clean end.

We also don't follow a subscription to a range, one with an end offset, because resubscribing without the bound would run past the end you asked for.
If its shard moves, you open a new range from the offset after your last record.

### Resuming without a gap or a duplicate

Resume too early and the consumer receives a record twice; resume too late and it skips records, sometimes with nothing to show it.
So every resume has to find the first offset this consumer has not been given, and the client has up to three facts to find it with.
One is the last offset it delivered, which puts the next record at that plus one.
Another is the broker's `resume_from`, the first offset the old broker did not offer this subscriber.
The last is where the subscription started, which the broker says when it accepts a subscribe.

After a move that names a `resume_from`, the client resumes at the larger of the first two.
It has to be the larger because a record fanned out just before the move can still be on its way to the client.
That puts the last delivered offset past `resume_from`.
Resuming at `resume_from` would then deliver that record twice.
In the other direction, records the subscriber's own queue dropped lie between the two, and they stay dropped, exactly as without a move.

A deposed leader sends no `resume_from`.
Its log past what it offered may be cut by the next leader, so no offset of its own means anything.
The client resumes after the last record it delivered.
If it had delivered nothing, it resumes where the subscription started.
Starting at the live tail instead would skip whatever the new leader committed in between, and you would see no jump in offsets to show it.

After a lag report the client ignores `resume_from` and resumes after its last record, for the reason [Subscribing](../part2/subscribing.md#how-a-subscriber-knows-it-missed-something) gave.

An in-memory stream has no offsets to resume from.
After a move its subscription resumes at the new broker's tail.
A lost connection is different: resuming would skip records without saying so, so the cluster client returns the error instead.

### What a leader change looks like

To the application, a leader change is a pause.

The old leader ends the subscriptions of its term with `shard_moved`, and a follower that loses sight of any leader during the election ends its own the same way.
A follower that keeps hearing a leader keeps its subscribers, and if yours is one of them you notice nothing.

The cluster client resubscribes, and for a moment the brokers it asks may answer `not_ready`.
It retries until one serves the shard, for up to 30 seconds unless its policy says otherwise.
The new subscription starts after the last record delivered, and the log supplies what was committed in the meantime.
A single-shard subscription counts its moves and reconnects, while a sharded one reports each as an item.

## Try it

Start a cluster and point `felixctl` at it as [Running the labs](../introduction.md#running-the-labs) shows, with three brokers, four shards and three copies of each:

```sh
felix-cluster up --nodes 3 --shards 4 --replication-factor 3
```

See where the shards of `orders` are:

```sh
{{#include ../../labs/7.5-sharded-subscription-checkpoint/steps.sh:owners}}
```

You should see something like:

```text
{{#include ../../labs/7.5-sharded-subscription-checkpoint/sample/owners.txt}}
```

Four shards are four logs, and their leaders are spread over the brokers.
Your leaders and ports will differ.
Ignore `STATE`, which reads `assigning` on a fresh cluster.

Publish three numbered readings for each of six devices, using the device as the routing key:

```sh
{{#include ../../labs/7.5-sharded-subscription-checkpoint/steps.sh:publish}}
```

You should see something like:

```text
{{#include ../../labs/7.5-sharded-subscription-checkpoint/sample/publish.txt}}
```

The sample shows the first four of 18 lines.
Offsets repeat across lines because each shard counts its own.

Now read the stream with the program below.
It connects to one broker, calls `subscribe_sharded` from the earliest offset, and prints each record with its shard.
After the number of records you ask for, or three quiet seconds, it writes `positions()` to a file, one shard and offset per line, and exits.
If that file already exists, it calls `resubscribe_sharded` with it instead.
Every broker here holds a copy of every shard, so by the flowchart above the one broker can serve a shard it follows from its own log, with no redirect.

Make a crate named `sharded-subscription-checkpoint` with these dependencies, and `src/main.rs` below:

```toml
[dependencies]
felix-client = { git = "https://github.com/GetFelix/felix", tag = "{{felix_ref}}" }
tokio = { version = "1", features = ["macros", "rt-multi-thread", "time"] }
anyhow = "1"
```

```rust
{{#include ../../labs/rust/src/bin/sharded-subscription-checkpoint.rs}}
```

Build it with `cargo build --release`, put its `target/release` directory on your `PATH`, and run it from the directory that holds `token.jwt` and `brokers.pem`.
Stop after 12 records:

```sh
{{#include ../../labs/7.5-sharded-subscription-checkpoint/steps.sh:first-read}}
```

You should see something like:

```text
{{#include ../../labs/7.5-sharded-subscription-checkpoint/sample/first-read.txt}}
```

Within each shard the offsets rise, and each device's numbers come in the order you published them.
They may skip offsets.
Which shards you hear from first differs from run to run, because each shard has its own task feeding the one channel.
In this run, 12 records came from only two shards.

Look at the checkpoint:

```sh
{{#include ../../labs/7.5-sharded-subscription-checkpoint/steps.sh:checkpoint}}
```

You should see something like:

```text
{{#include ../../labs/7.5-sharded-subscription-checkpoint/sample/checkpoint.txt}}
```

Each line is a shard and the last offset handed to the program.
A shard that delivered nothing has no line.

With the subscriber stopped, publish readings 4 and 5.
That prints 12 more lines, and the sample shows four:

```sh
{{#include ../../labs/7.5-sharded-subscription-checkpoint/steps.sh:publish-away}}
```

You should see something like:

```text
{{#include ../../labs/7.5-sharded-subscription-checkpoint/sample/publish-away.txt}}
```

Run the program again, with a limit high enough to read everything:

```sh
{{#include ../../labs/7.5-sharded-subscription-checkpoint/steps.sh:resume}}
```

You should see something like:

```text
{{#include ../../labs/7.5-sharded-subscription-checkpoint/sample/resume.txt}}
```

Each saved shard starts after its own saved offset.
Each unsaved shard starts at earliest, because the program passed that as `start`; without it, such a shard would start at the live tail and miss what was already in its log.
The `harness-probe` record is one that `felix-cluster` published while starting.

Last, join the two runs and list each device's readings in the order they arrived:

```sh
{{#include ../../labs/7.5-sharded-subscription-checkpoint/steps.sh:check}}
```

You should see something like:

```text
{{#include ../../labs/7.5-sharded-subscription-checkpoint/sample/check.txt}}
```

Every device reads 1 to 5, in order, with nothing missing and nothing twice, across a stop and a resume.
Order and position belong to a shard, so the map from [The checkpoint is one offset per shard](#the-checkpoint-is-one-offset-per-shard), with one offset per shard, is enough to resume the whole stream.

Every leader stayed where it was while the program read, so you haven't seen a redirect, a `ShardLost` item or a leader change here, only the checkpoint that makes surviving one possible.

## The code

### A follower serves readers

This is the first check in `redirect_for`, in `services/felix-broker-service/src/serving/quic/handlers/redirect.rs`.
The function returns the message to refuse a subscribe with, or `None` to serve it here:

<!-- expect-end: } -->
<!-- expect: // A member that follows its group's leader serves readers from its log. -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/quic/handlers/redirect.rs:57:60}}
```

Listing: A broker whose member follows a leader it hears serves the subscribe itself.

What to notice:

- Everything after this check in the function is about a broker that does not serve readers that way, whether it is the leader, a member with no leader or a broker with no member.
- Only a broker with no member produces a `not_leader`, along with a member with no leader whose shard placement has moved elsewhere.

### Never ask the same broker twice

This is from the client's redirect loop, `subscribe_shard_from`, in `crates/sdk/felix-client/src/cluster/subscribe.rs`:

<!-- expect-end: } -->
<!-- expect: if visited.iter().any(|seen| seen == &redirect.node_id) { -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/cluster/subscribe.rs:339:344}}
```

Listing: A redirect back to a broker already asked ends the attempt.

What to notice:

- `visited` holds the node id of every broker this attempt has been redirected to. Without it, two brokers that disagree about a shard would pass a client back and forth until its deadline.
- The error names the broker, so the disagreement shows up in the client's log.

### Where to resume

This is `resume_position`, in `crates/sdk/felix-client/src/cluster/follow.rs`:

<!-- expect-end: } -->
<!-- expect: pub(crate) fn resume_position( -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/cluster/follow.rs:499:511}}
```

Listing: The resume point, from the last delivered offset, the broker's `resume_from`, and where the subscription started.

What to notice:

- `after_last` is the last delivered offset plus one: the first record this consumer has not had.
- With both facts, the resume point is the larger. That one `max` is what prevents a duplicate after a move.
- With neither, the subscription resumes where it started, and `Latest` is the answer only when even that is unknown, which is an in-memory stream.

### One start per shard

This is `shard_start`, in `crates/sdk/felix-client/src/cluster/sharded/subscription.rs`:

<!-- expect-end: } -->
<!-- expect: fn shard_start( -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/cluster/sharded/subscription.rs:244:253}}
```

Listing: A resumed shard starts after its own last offset. A shard with no position starts where the caller said.

What to notice:

- `resume` is the checkpoint, a map from shard to offset.
- A shard missing from it falls through to `start`, never to offset 0, because we don't want to hand your application a history it did not ask for.

## What goes wrong if you get this wrong

A broker that relayed a subscription would put itself in the path of every record.
Your subscriber would stop when either broker did, and the relay's queue would hide a slow subscriber from the broker that holds the records.
Felix's design note states the rule: an unroutable shard is an error, and nothing falls back to relaying.

A member cut off from its group can still read its own log, but a leader it has not heard of may cut the entries past its last known commit.
A subscriber served from those entries would be given records that never happened.

Resume at `resume_from` alone, and the record that was already on its way to the client is delivered again.
The exercise below makes this change.

After a deposal, a subscriber that had received nothing yet and resumed at the tail would start after whatever the new leader committed in between.
Its offsets would show no jump, because it had no earlier offset to compare with.

Offset 500 on shard 0 says nothing about shard 1.
If you save a single number as a sharded position and resume every shard from it, you will replay some shards and skip part of others.

## Proving it

You can test the resume rule without a broker, using the unit tests beside it:

```sh
cargo test -p felix-client --lib cluster::follow::
```

`resumes_past_whichever_is_further` checks both directions of the `max`.
`resumes_where_it_started_with_nothing_delivered_and_no_broker_position` checks the deposal case.

The cluster client's tests in `crates/sdk/felix-client/src/cluster/tests/` run it against stub brokers inside the test process.
`a_subscription_deposed_after_an_event_resumes_after_it`, in `deposed_resume.rs`, ends a subscription with an unowned `shard_moved` and checks the offset the client asks for next.
`a_lagged_shard_resumes_after_its_last_event`, in `sharded_lag.rs`, does the same for a lag report on a sharded subscription.

The broker's side is tested in `services/felix-broker-service/src/serving/quic/handlers/subscribe/tests/handle_subscribe.rs`.
`a_raft_shard_is_subscribed_to_on_its_leader_and_followers` and `a_member_with_no_leader_serves_no_reader` cover the diagram above.

**Try breaking it.**
In `resume_position`, trust the broker's `resume_from` whenever there is one, and ignore what was delivered:

```rust,broken
(Some(_), Some(from)) => StartPosition::Offset(from),
```

Before you run it, predict whether the consumer will now miss a record or receive one twice.
Run the first command again.
One test fails, `resumes_past_whichever_is_further`, at its first assertion:

```text
  left: Offset(8)
 right: Offset(10)
```

The consumer had been given offset 9, and the old broker said to resume from 8.
The broken client resumes at 8, so offsets 8 and 9 are delivered a second time.
Revert the change when you are done.

**What an operator would see.** Nothing on the brokers. Consumers would process a few records twice after each drain or rebalance, and only an application that checks its offsets would notice.

## Operating notes

### A lost shard is an item

<div class="in-production">

**In production:** handle the lost-shard item a sharded subscription delivers, and alert on it. Save one offset per shard, and pass `earliest` alongside the saved positions if records published to a shard that had delivered nothing matter. See [Resume a sharded stream](https://docs.getfelix.dev/clients/resilient-clients/#resume-a-sharded-stream).

**Why:** The other shards carry on, so a consumer that ignored the item would read part of the stream while believing it read all of it. A single number carried across shards replays on every shard but one. A shard with no saved position starts at the live tail by default.

</div>

## Further reading

- [Reading without losing your place](https://docs.getfelix.dev/clients/resilient-clients/#reading-without-losing-your-place): checkpoints, resuming one shard or a sharded stream, and drops, lag and moves, in each client.
- [Subscribe routing: redirect, not proxy](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/subscribe-routing.md): the decision, the measurement behind it, and what it costs.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Delivering committed records": which member serves a subscribe, and when a subscriber is let go.
- [Wire protocol](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/protocol.md), "Shard moves": `shard_moved`, `resume_from` and the resume rule.

## What comes next

A subscription can always be resumed, because the log holds what the reader missed.
Resuming won't make a slow reader fast, though.
[Slow consumers](slow-consumers.md) follows a record from the broker's queue to the application, and shows what happens at each place it can wait.
