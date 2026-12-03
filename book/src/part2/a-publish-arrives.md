# A publish arrives

<!-- Revisit before v0.8.0. felix #3362 (a 0.8 baseline feature set; its remaining work removes the broker's JSON publish path): about 14 lines here rest on brokers accepting JSON publishes. The issue says baseline clients send no JSON publish, while this chapter says Felix's clients send one for a publish that names its shard: check the code at the release. Also felix #3361 (an in-memory stream shard becomes a one-member Raft group over a log held in memory; its control-plane-assigned owner, lease and generation go): about 1 lines here rest on an in-memory shard having no log and one placed owner. The issue does not say whether such a stream gains offsets. Decided for 0.8 and not built at v0.8.0-preview.2. -->

> What happens between a QUIC frame landing and the broker accepting the write?

*Terms used here:* [Raft](../appendices/glossary.md#raft), [tenant](../appendices/glossary.md#tenant), [shard](../appendices/glossary.md#shard), [routing key](../appendices/glossary.md#routing-key), [leader](../appendices/glossary.md#leader), [control stream](../appendices/glossary.md#control-stream), [lane](../appendices/glossary.md#lane), [publish scheduler](../appendices/glossary.md#publish-scheduler), [quorum consistency](../appendices/glossary.md#quorum-consistency).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 is set to remove the broker's JSON publish path, as part of making a baseline set of features mandatory ([#3362](https://github.com/GetFelix/felix/issues/3362)). Felix 0.8.0 will run each shard of an in-memory stream as a Raft group of one member, over a log held in memory. Today such a shard has no log, and one owner placed by the control plane ([#3361](https://github.com/GetFelix/felix/issues/3361)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

A publish is checked, routed and queued before anything is written.
The broker's **read loop**, the task that reads one client stream's frames in order, checks the frame, decodes it, and authorizes it.
It then works out the shard from the routing key, and decides whether this broker leads that shard.
If it does, the publish joins the shard's **lane**, a queue that runs its publishes in arrival order.
From the lane, it is proposed to the shard's Raft group, and that is the moment the broker accepts it.

*Following one record:* a client publishes a record with the routing key `device-42` to the stream `acme/default/orders`, which has 4 shards. The key picks shard 2, and broker C leads it. If the client sent it to broker A, broker A forwards it to C.

## How it works

The path has six steps, and each one can refuse the publish before anything is written.

```mermaid
flowchart TD
    F["frame arrives on the control stream"] --> X{"flags known?"}
    X -->|"no"| E1["error, and the stream reads on"]
    X -->|"yes"| D["decode: binary fast path, or JSON"]
    D --> A{"authenticated, and allowed<br/>to publish to this stream?"}
    A -->|"no"| E2["refused: unauthenticated or forbidden"]
    A -->|"yes"| S["routing key picks the shard"]
    S --> R{"does this broker lead<br/>the shard's current term?"}
    R -->|"another broker does"| FW["forwarded to the leader"]
    R -->|"nobody yet"| E3["refused: not ready, retry"]
    R -->|"yes"| Q{"room in the queue<br/>for this tenant?"}
    Q -->|"no"| E4["dropped, or refused as overloaded"]
    Q -->|"yes"| L["joins the shard's lane"]
    L --> P["proposed to the shard's Raft group"]
```

<p class="figure-caption">The six steps a publish passes before the broker accepts it. Every exit to the side happens before anything is written.</p>

### 1. The frame

A client sends its publishes on a bidirectional QUIC stream called the **control stream**.
Every message on it is a **frame**: a 12-byte header, then a body.
The header's 16 **flags** say how the body is laid out, so a reader that ignored one would read the body at the wrong positions.
So the read loop checks the flags first and refuses a frame with a flag it does not understand.
A refused frame is answered on the stream while the loop goes on to the next one.
[Frames and flags](../part4/frames-and-flags.md) covers the header, each flag, and why an unknown one is refused.

### 2. Decoding

<div class="in-production">

**In production:** send publishes as binary frames. A Felix client's ordinary publish calls do this by themselves, so avoid its JSON publish methods, which the Rust client marks deprecated. `felix_broker_json_publishes_total` counts the JSON publishes a broker receives, so you can see whether anything still sends them.

**Why:** The binary batch is the data path: it carries many records in one compact frame and skips JSON decoding. For keyed 4 KiB publishes to 12 shards on one 8-vCPU Azure broker, Felix measured 895.6 and 925.8 MB/s for binary frames against 645.8 MB/s for JSON ([Measuring performance honestly](../part9/measuring-performance.md#the-numbers-this-book-has-quoted) gives the full settings). JSON publishes behave the same and are still accepted from any client; they only cost throughput.

</div>

A frame's body is in one of two encodings, and the flags say which.

A **binary batch** carries many records in a compact layout.
It is the data path, and every current Felix client sends its publishes this way.

A **JSON message** is a frame with no flags set, decoded into felix-wire's `Message` enum.
Most of the control stream's other traffic is JSON: authenticating, subscribing, and cache requests.
The broker also accepts JSON publishes, from any client that sends them, because the protocol is open and a client of any age, or one written outside Felix, may choose JSON.
Felix's own clients choose it in one case, a publish that names its shard directly, which the binary layout has no room for.
They have no JSON fallback, because every 0.8 broker reads the binary frames.
The Rust client also still has explicit JSON publish methods, marked deprecated.
What JSON costs is the throughput figure in the box above, from Felix's protocol specification.

A broker also accepts publishes on one-way QUIC streams, which are never acknowledged.
Everything below applies to them too, except the acknowledgement.
Felix's own client does not use them: it sends a publish that wants no acknowledgement on the same streams as one that does, as [Publishing from a client](../part7/publishing-from-a-client.md) shows.

### 3. Authorization

Each stream authenticates once, with the client's token, and holds the result, and every publish is then checked against it.
The tenant in the publish must be the token's tenant, and the token must allow publishing to that stream.
A grant can name one stream or cover many with a wildcard, so the check is made per publish.

### 4. Picking the shard

If the routing step and the write each computed the shard separately, a record could be routed for one shard and written into another.
So the routing key is hashed to a shard number **once**, as described in [Keys and shards](../part1/keys-and-shards.md), and the same number is carried with the publish from here on.

### 5. Routing

The broker now decides where the publish goes, and every publish passes through this one step, whether it came as a binary batch, as JSON or on a one-way stream.

```mermaid
flowchart LR
    Q["publish for shard 2"] --> M{"this broker's member<br/>of the shard's group"}
    M -->|"leads an opened term"| LOC["served here,<br/>at that term"]
    M -->|"follows a known leader"| FWD["forwarded to the leader"]
    M -->|"knows no leader"| NR["not ready: the client retries"]
    Q -.->|"no member here"| PL["forwarded to the leader<br/>placement names"]
```

<p class="figure-caption">The routing decision for a Raft shard. Only a broker that leads an opened term serves the publish itself.</p>

A member that has just won an election can't yet know it holds every committed record.
It learns that when the blank entry of its term commits, so a leader serves only once its term is opened.
The broker carries the term it routed at with the publish, and the proposal uses it later.
If leadership moves in between, the proposal is refused and nothing is written.
If the group moves on after the proposal, the batch is given up rather than committed in another term.

A forwarded publish travels to the leader over the brokers' own connections, and the leader's answer is relayed back.
The client does not need to know which broker leads which shard.
[Brokers talking to brokers](../part4/brokers-talking-to-brokers.md) follows a forward across that hop.

One kind of publish is not forwarded.
An idempotent publish, which a client may safely send again, is refused with `not_leader` and the leader's address, and the client sends it there itself.
[Idempotent producers](../part4/idempotent-producers.md) explains why.

### 6. Queueing on a lane

<div class="in-production">

**In production:** set tenant quotas (`FELIX_TENANT_PUBLISH_BYTES_PER_SEC`, `FELIX_TENANT_PUBLISH_MSGS_PER_SEC` or `FELIX_TENANT_PUBLISH_QUOTAS`) and connection limits from your client count. See the [hardening checklist](https://docs.getfelix.dev/deployment/production/#hardening-checklist).

**Why:** The queue's reserved share keeps a flooding tenant from shutting others out, but it does not limit how fast a tenant may publish. Quotas do, and they apply per broker, so a tenant publishing through three brokers gets three times the figure.

</div>

A publish served here is queued in the broker's **publish scheduler**.
The scheduler does two jobs, and the first is keeping order.
Every shard this broker writes has its own lane, and a lane runs one publish at a time, in the order they arrived.
That is what puts a shard's records in the log in arrival order.
If more publishes are already queued behind the one at the front, it takes them along, up to 64 publishes or 1 MiB, and they are proposed as one batch, still in arrival order.
Different shards' lanes run side by side, so one shard's order costs no other shard anything.

The second job is keeping tenants fair.
Lanes are fed tenant by tenant, by deficit round robin.
Each tenant with work waiting earns a quantum of bytes per round and spends a job's size to run it.
A tenant sending huge batches gets the same share of the broker, measured in bytes, as one sending small ones.

```mermaid
flowchart LR
    TA["tenant A:<br/>many large batches"] --> FQ["fair queue:<br/>tenants take turns by bytes"]
    TB["tenant B:<br/>a few small ones"] --> FQ
    FQ --> L1["lane: shard 1<br/>one at a time"]
    FQ --> L2["lane: shard 2<br/>one at a time"]
    FQ --> L3["lane: shard 7<br/>one at a time"]
    L1 --> RG["proposed to each<br/>shard's Raft group"]
    L2 --> RG
    L3 --> RG
```

<p class="figure-caption">Tenants take turns into the queue, and each shard's lane runs its publishes one at a time, in order.</p>

One flooding tenant must not be able to shut every other tenant out, so we bound the queue and hold part of it back.
While the queue has room, every tenant can queue up to its **share** of jobs.
Past its share a tenant may borrow idle space, but never the last share's worth of slots.
A tenant flooding the broker is turned away, and a quiet tenant still gets in.

What happens to a publish that finds no room depends on what it asked for:

| The publish asked for | When there is no room |
| --- | --- |
| No acknowledgement | It is dropped, unless `FELIX_PUB_INGRESS_WAIT` is on, in which case it waits |
| An acknowledgement once queued, on an in-memory stream only | It is refused at once with a retryable `overloaded` |
| An acknowledgement once committed, as every durable stream gets | It waits for room, for a bounded time, then gets `overloaded` |

A publish that waits does not block the connection.
The scheduler parks it and fixes its place in line, and the read loop moves on to the next frame.

### The moment of acceptance

When a publish reaches the front of its lane, the lane proposes it to the shard's Raft group, at the term it was routed at.
The lane is held only for the proposal.
Waiting for the group to commit happens on a task of its own, so the next publish on the lane can be proposed straight away.

```mermaid
sequenceDiagram
    participant C as Client
    participant R as Read loop
    participant L as Shard's lane
    participant G as Raft group
    participant T as Answer task
    C->>R: publish frame
    R->>R: check, decode, authorize, route
    R->>L: queue the publish
    R->>R: next frame
    L->>G: propose, at the routed term
    L->>T: hand over the wait
    Note over L: free for the next publish
    G-->>T: committed
    T-->>C: acknowledged
```

<p class="figure-caption">The read loop and the lane each let go as soon as their part is done. Only the answer task waits for the commit.</p>

When the client is answered depends on the stream.
A `Quorum` stream answers once a majority holds the record.
A `Leader` stream answers once the record is on the leader's own log, while its lease holds.
The next three chapters follow the record from here: its place in the log, its durability, and its delivery.

## Try it

Start a cluster and point `felixctl` at it as [Running the labs](../introduction.md#running-the-labs) shows, with one change: three brokers, four shards and three copies of each.

```sh
felix-cluster up --nodes 3 --shards 4 --replication-factor 3
```

First find who leads what.
`topology` asks a broker which broker owns each shard of `orders`:

```sh
{{#include ../../labs/2.1-publish-through-any-broker/steps.sh:topology}}
```

You should see something like:

```text
{{#include ../../labs/2.1-publish-through-any-broker/sample/topology.txt}}
```

Each row is a shard, and `LEADER` is the broker that leads it, the one that serves its publishes.
Your leaders and ports will differ.
The `assigning` state is what a fresh cluster shows, and it does not mean a move is under way.
The key `device-42` picks shard 2 of four, as in this chapter's example, so note which broker leads shard 2.

Now publish to shard 2 through each of the three brokers.
`felixctl` would not show this, because its client learns the leaders and sends each publish straight to one.
This short program opens one connection to each broker you name and publishes `device-42` through it.
`publishes_forwarded` is the client's own count of publishes a broker reported forwarding.

Make a crate named `publish-through-any-broker` with these dependencies, and `src/main.rs` below:

```toml
[dependencies]
felix-client = { git = "https://github.com/GetFelix/felix", tag = "{{felix_ref}}" }
tokio = { version = "1", features = ["macros", "rt-multi-thread"] }
anyhow = "1"
```

```rust
{{#include ../../labs/rust/src/bin/publish-through-any-broker.rs}}
```

Build it with `cargo build --release`, put its `target/release` directory on your `PATH`, and run it from the directory that holds `token.jwt` and `brokers.pem`:

```sh
{{#include ../../labs/2.1-publish-through-any-broker/steps.sh:publish-each}}
```

You should see something like:

```text
{{#include ../../labs/2.1-publish-through-any-broker/sample/publish-each.txt}}
```

All three publishes were acknowledged, and each at its own offset.
Two say `forwarded: true`.
Those went to a broker that does not lead shard 2, which sent them on to the leader, as in [Routing](#5-routing), and relayed its answer.
One says `forwarded: false`.
Match its address against the `ADDR` of shard 2 in `topology`: it is the leader, which served the publish itself.

Last, check where the records landed.
Read shard 2 from the start:

```sh
{{#include ../../labs/2.1-publish-through-any-broker/steps.sh:read}}
```

You should see something like:

```text
{{#include ../../labs/2.1-publish-through-any-broker/sample/read.txt}}
```

All three records are on shard 2, whichever broker took them, in the order they were acknowledged.
Your client never needed to know who leads: any broker takes a publish, and a broker that is not the leader forwards it.
A client that sends straight to the leader skips that extra hop, which is why `felixctl` learns the leaders and does.
This lab shows the forward only from the client's side, and it can't show the hop between brokers or the refusal of an idempotent publish to a non-leader.

## The code

### Authorizing a binary batch

From the acked binary batch handler in `services/felix-broker-service/src/serving/quic/handlers/publish/control/binary.rs`:

<!-- expect-end: reply_error(ClientError::forbidden("forbidden")).await?; -->
<!-- expect: let Some(auth_ctx) = auth_ctx else { -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/quic/handlers/publish/control/binary.rs:278:291}}
```

Listing: Authorizing an acked binary batch.

There are two separate checks.
The tenant check stops a stream writing into another tenant at all, and the permission check is per stream.
`allows_stream` asks whether the token's grants, which may use wildcards, cover publishing to this exact namespace and stream.
It also remembers the streams it has allowed.
So a connection's later publishes to the same stream skip the matcher.
A refusal answers this one publish and returns `Ok(())`, which leaves the connection open for the next one.

### Choosing the queue policy

From `services/felix-broker-service/src/serving/quic/handlers/publish/control/batch.rs`, as the publish is queued:

<!-- expect-end: EnqueuePolicy::Fail -->
<!-- expect: if ack_mode == felix_wire::AckMode::None { -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/quic/handlers/publish/control/batch.rs:398:404}}
```

Listing: Choosing the queue policy from the ack mode.

This is the table above in code.
A publish nobody waits on follows the operator's overflow policy: dropped by default, or held back with `FELIX_PUB_INGRESS_WAIT`.
A publish waiting for its commit (`commit_ack`) is allowed to wait for room.
A publish acknowledged on enqueue fails fast, because its acknowledgement would otherwise be late for no benefit.

### Keeping room for quiet tenants

The whole fairness rule for the queue's space is one function, in `services/felix-broker-service/src/serving/quic/handlers/publish/scheduler/fair_queue.rs`:

<!-- expect-end: held < self.share || self.queued + self.share < self.capacity -->
<!-- expect: fn admits(&self, held: usize) -> bool { -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/quic/handlers/publish/scheduler/fair_queue.rs:218:223}}
```

Listing: `admits`: the queue's whole fairness rule.

`held` is how many jobs this tenant already has queued, and `share` is the room each tenant is guaranteed.
Under its share, a tenant gets in whenever the queue has any room.
Over its share, it gets in only while at least `share` slots would still be free afterwards, because those last slots are kept for a tenant that has fewer than its share.

### Proposing from the lane

On a Raft shard, the lane's worker hands the publish to the shard's group.
This is the first decision `LaneWork::run` makes, in `services/felix-broker-service/src/serving/quic/handlers/publish/worker.rs`:

<!-- expect-end: return self.publish_on_raft(job, lane, raft); -->
<!-- expect: if let PublishTarget::Resolved { -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/quic/handlers/publish/worker.rs:256:265}}
```

Listing: The first decision in `LaneWork::run`: a Raft shard's publish goes to its group.

The condition has two parts.
The publish must carry a resolved shard, whether it is a plain publish (`Resolved`) or an idempotent producer's (`Idempotent`).
And `raft_shard` must find a Raft group for that shard on this broker.
Such a publish goes to `publish_on_raft`, with the group that was found.
Its doc comment says the rest: the publish is proposed on the lane, so the group's order is the lane's, and answered off the lane.

## What goes wrong if you get this wrong

**A queue with no reserve.**
If any tenant could fill the whole queue, one busy or misbehaving tenant would turn every other tenant away.
In a shared cluster that is an outage for everyone caused by one client.
Holding back a share of the queue costs nothing when the broker is quiet and keeps the others serving when it is not.

**Waiting in the read loop.**
If the read loop waited for room, or for a commit, every later frame on the connection would wait with it.
That includes publishes to shards with plenty of room, and the client's other requests.
Parking the publish, and handing the commit wait to its own task, keeps one slow shard from stalling a connection.

**Computing the shard twice.**
Suppose the routing decision and the write each hashed the key.
Any difference between them, such as a stale shard count, would route a record for one shard and write it to another.
That is why we carry one resolved shard number: it makes the mismatch impossible.

## Proving it

The queue's rules are tested without a network, in `services/felix-broker-service/src/serving/quic/handlers/publish/scheduler/`.
The one for this chapter is `a_flooding_tenant_is_refused_and_counted_while_a_quiet_one_gets_in`.
It builds a queue with room for 8 jobs and a share of 2, with no executors so nothing leaves it.
A tenant called `flood` sends 20 acknowledged publishes, and the test expects 14 of them to be refused.
Then a tenant called `quiet` sends 2, and both must get in.

```sh
cargo test -p felix-broker-service --lib flooding_tenant
```

**Try breaking it.**
In `FairQueue::admits`, drop the reserve, so that any tenant may fill the queue:

```rust,broken
held < self.share || self.queued < self.capacity
```

Before you run it, predict how many of `flood`'s 20 publishes will be refused now.
Run the test again.
It fails at `assert_eq!(flooded, 14)`, reporting `left: 12, right: 14`.
`flood` was refused only 12 times, because it took all 8 slots, including the 2 kept back.
A second test of the same rule, `a_flooding_tenant_does_not_starve_a_quiet_one`, fails with it.
Revert the change when you are done.

**What an operator would see.** `felix_tenant_publish_queue_full_total`, labelled by tenant, would show the quiet tenant refused alongside the flooding one. With the reserve in place, only the flooding tenant's count rises.

## Operating notes

### Least-privilege tokens

<div class="in-production">

**In production:** give each identity the least it needs.
Grant `stream.publish` on the streams it writes, `stream.subscribe` on the ones it reads, and `tenant.manage` to very few. See [RBAC](https://docs.getfelix.dev/security/authentication/#rbac-model-casbin).

**Why:** A broker checks every publish against the token's grants and nothing else. A token with broad grants turns one leaked credential into write access to every stream it covers.

</div>

### Seed brokers

<div class="in-production">

**In production:** connect with the cluster client and give it more than one seed broker, by name rather than by IP address. See [Resilient clients](https://docs.getfelix.dev/clients/resilient-clients/).

**Why:** Any broker can take any publish, but a client needs one reachable broker to start and to rebuild its connections after a failure. With several seeds, one broker being down does not stop it, and names survive brokers changing address.

</div>

## Further reading

- [Pub/Sub](https://docs.getfelix.dev/features/pubsub/): publishing, acknowledgement modes and batching.
- [Configuration](https://docs.getfelix.dev/reference/configuration/): the queue sizes, overflow policies and byte budgets.
- [Authentication](https://docs.getfelix.dev/security/authentication/): tokens and permissions.
- [Wire protocol](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/protocol.md): frames, flags, the binary batch format, and the JSON messages.

## What comes next

The publish now waits on its shard's lane, about to be handed to the Raft group.
[Claiming a place in line](claiming-a-place-in-line.md) shows what that hand-over decides: the record's offset, and its place in the order subscribers see.
