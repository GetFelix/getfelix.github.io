# Tenant isolation

> What keeps one tenant from reading, writing or slowing down another?

*Terms used here:* [tenant](../appendices/glossary.md#tenant), [namespace](../appendices/glossary.md#namespace), [shard](../appendices/glossary.md#shard), [Raft group](../appendices/glossary.md#raft-group), [token](../appendices/glossary.md#token), [share](../appendices/glossary.md#share), [lane](../appendices/glossary.md#lane), [overflow policy](../appendices/glossary.md#overflow-policy), [egress budget](../appendices/glossary.md#egress-budget), [placement](../appendices/glossary.md#placement).

## The short answer

Every name in Felix starts with the tenant.
A shard is known by its tenant, namespace, stream and number, and so are its directory and its Raft group.
Two tenants' streams called `default/orders` are therefore two streams, which share nothing but the brokers that serve them.

A broker serves a request only for the tenant of the token that came with it.
On Felix's own protocol the request names a tenant and the broker checks it against the token, while on Kafka and MQTT the tenant comes from the credential and there is none to spell out.

We bound load per tenant, per identity, per connection and per subscriber.
The bounds are a publish rate per tenant, a share of the publish queue, byte budgets for publishes in flight and a bounded queue for each subscriber.
Storage, memory and CPU are not bounded per tenant.
Tenants share brokers, disks and threads, and the only way to share none of them is not to share the cluster.

## How it works

### The tenant is the top of every name

Two tenants can each have a stream they call `default/orders`.
If the namespace and stream were all that identified it, each would read the other's records, so the tenant has to be part of the name everywhere the name is used.

[Segments and the byte format](../part3/segments-and-the-byte-format.md) showed a shard's directory, such as `acme_default_orders_0-0d3aed4b998d2798`.
That name is built from the storage layer's `ShardKey`, which has four parts: `tenant`, `namespace`, `stream` and `shard`.
The replication layer's `ShardKey` has the same four, with the tenant as `tenant_id`, and a fifth field, `kind`, that says whether the shard belongs to a stream or a cache.

That key names the shard's Raft group, its placement and its routing, and both keys start with the tenant.
No lookup takes a stream name without a tenant, which means whatever name a tenant chooses is always filed under its own tenant and cannot reach another's stream.

The directory name has two parts.
The readable part keeps letters, digits and `-` from each name, turns everything else into `_`, and keeps at most 32 characters of each.
That is lossy (`a/b` and `a?b` both read as `a_b`), so a hash of the exact names follows it, and the hash is what keeps two keys apart.
The hash is FNV-1a, which we chose because it never changes between Rust releases.
We could not accept a name that changed with the toolchain, since that would orphan every segment on disk.

The readable part also closes off paths out of the data directory.
`/` is not kept, and neither is `.`, so you cannot even write a tenant named `..` into a directory name.

Inside a tenant, a namespace works the same way one level down.
As Felix's security overview puts it, `acme/production/orders` and `acme/staging/orders` share nothing but a naming convention.

### Which tenant a request is for

If a broker trusted whatever tenant a request names, any valid token would open every tenant.
[Tokens and RBAC](tokens-and-rbac.md) showed that a token that verifies belongs to exactly one tenant, and that every handler then asks three questions.
The tenant boundary is the second of them, whether the request names the token's tenant.
A request that names another tenant is refused as `forbidden`, with the detail `tenant mismatch`, before any grant is looked at.
You saw this on the publish path in [A publish arrives](../part2/a-publish-arrives.md#3-authorization), and every other request handler makes the same comparison.

The grant check repeats the boundary in a second form.
A grant's resource is a string such as `stream:t1/default/orders`, and the resource it is matched against is built from the token's tenant, never the request's.
Even a grant that named another tenant could therefore never match.

A leader makes the same comparison again on a forwarded request, as [Tokens and RBAC](tokens-and-rbac.md#a-forwarded-request-is-verified-again) showed.

Kafka and MQTT have no tenant in a topic, so it has to come from somewhere else.
A client authenticates with the tenant id as its username and a Felix token as its password, checked by the same code as a Felix client's token.
The broker then keeps a `Principal` for the connection, holding the tenant and the matcher built from the token's grants.
Every topic the client names is looked up in that tenant, as [Kafka over the same log](../part6/kafka.md) and [MQTT over the same log](../part6/mqtt.md) showed.
The client has no field in which to put another one.

Both listeners have a development switch, `FELIX_KAFKA_ANONYMOUS_TENANT` and `FELIX_MQTT_ANONYMOUS_TENANT`.
With it, a connection that never authenticates acts as that tenant with every right.
It is the one way past the boundary, and as those chapters say, you should leave it unset.

### Bounding what one tenant takes

Reading and writing are a yes or no question.
Slowing another tenant down is harder to rule out, because tenants share every broker's queues, memory and network, and each shared thing needs its own bound.
A publish meets these on its way in:

```mermaid
flowchart LR
    P["publish"] --> A{"token's tenant,<br/>then a grant"}
    A -->|"no"| F["forbidden"]
    A -->|"yes"| Q{"tenant's rate<br/>quota"}
    Q -->|"in debt"| O["refused, dropped<br/>or delayed"]
    Q -->|"ok"| B["byte budgets:<br/>identity, connection,<br/>broker"]
    B --> S{"room in the queue<br/>within its share?"}
    S -->|"no"| QF["queue full"]
    S -->|"yes"| L["the shard's lane"]
```

<p class="figure-caption">The checks a publish passes, in order. The quota comes before any shared budget is taken, so a tenant over its quota holds none of what other tenants need.</p>

These are the bounds, with who each one belongs to:

| What | Bound | Kept per | Default | Where it is explained |
| --- | --- | --- | --- | --- |
| Publish rate | Bytes and messages per second | Tenant, per broker | Unlimited | Below |
| Publish queue | A share of slots kept for each tenant | Tenant | Set by the queue depth | [A publish arrives](../part2/a-publish-arrives.md) |
| Publish bytes in flight | A byte budget | Identity on a connection | 16 MiB | Below |
| The same, for a connection | Four identities' worth, at most the broker's budget | Connection | 64 MiB | Below |
| Subscriptions | A count | Identity on a connection | 4096 | Below |
| Delivery | A bounded queue, and its overflow policy | Subscriber | | [Fanout](../part2/fanout.md) |
| Frames built and not yet written | The egress budget, shared out | Connection | 256 MiB | [Slow consumers](../part7/slow-consumers.md) |
| Connections | A count | Source IP address | 512 | Below |

An **identity** here is a tenant and a token subject together.
A plain client authenticates every stream as one identity, so the identity's budgets are in effect its connection's budgets.
A gateway is different, since it acts for many users over one connection.
It gets each budget once per user, which stops one user from using up another's, and the connection as a whole is held to four identities' worth.

### The publish quota

The queue's reserved share stops a flooding tenant from shutting the others out of the queue, but once a tenant is in, nothing about that share limits how fast it publishes.
That is the quota's job.

<div class="in-production">

**In production:** set tenant quotas with `FELIX_TENANT_PUBLISH_BYTES_PER_SEC`, `FELIX_TENANT_PUBLISH_MSGS_PER_SEC` or `FELIX_TENANT_PUBLISH_QUOTAS`, dividing by the number of brokers a tenant's clients spread across. See [Connection limits and tenant quotas](https://docs.getfelix.dev/reference/environment-variables/#connection-limits-and-tenant-quotas).

**Why:** Every limit is per broker, so a tenant publishing through three brokers gets three times its quota. An invalid value stops the broker from starting, rather than falling back to unlimited.

</div>

Each tenant with a quota has two **token buckets**, one for bytes and one for messages.
A bucket fills at the tenant's rate, up to a burst of `FELIX_TENANT_PUBLISH_BURST_MS` worth of that rate, 1,000 ms by default.
A rate of `0` means no bucket, and with no quota set anywhere, every publish is admitted without touching shared state.
`FELIX_TENANT_PUBLISH_QUOTAS` names tenants whose rates replace the default, as `tenant:bytes_per_sec:msgs_per_sec`, separated by commas.

Some batches are larger than the burst, and a bucket that refused them would make them impossible to publish at any rate.
So we let a bucket go into debt.
A publish is admitted whenever its tenant is not already in debt, its whole cost is taken, and the tenant then waits out what it overdrew.
The debt is capped at 5 seconds of the tenant's rate, so one huge batch locks its tenant out for at most that long.

What happens to a publish in debt depends on how you sent it.
An acknowledged Felix publish is refused as `overloaded`, with the reason `tenant_quota` and the wait in `retry_after_ms`, and because nothing is taken from the bucket, a client that retries after the wait gets in.
A fire-and-forget publish is dropped like any other overload, unless `FELIX_PUB_INGRESS_WAIT` is on, in which case it waits for the quota and the publisher is slowed through QUIC flow control.

A Kafka produce is written and charged, and answered with a `throttle_time_ms`.
The connection then reads nothing more until that time has passed, which is how a Kafka broker enforces its own quotas.
An MQTT publish is charged the same way, and its connection stops reading until the tenant is back under its quota.

All four paths charge one set of buckets per broker, so a tenant's Felix, Kafka and MQTT publishes count against one quota.

A broker keeps buckets only for tenants that publish.
Once 4,096 tenants are tracked, buckets untouched for 60 seconds are swept, since a bucket that has been idle that long is full again.

### Per-tenant metrics

A broker counts each tenant's traffic with a `tenant` label:

| Metric | Counts |
| --- | --- |
| `felix_tenant_published_messages_total`, `felix_tenant_published_bytes_total` | What the tenant published through this broker |
| `felix_tenant_delivered_messages_total`, `felix_tenant_delivered_bytes_total` | What this broker handed to the tenant's subscribers |
| `felix_tenant_publish_throttled_total` | Publishes held back by the quota, by `action`: `refused`, `dropped` or `delayed` |
| `felix_tenant_publish_queue_full_total` | Publishes the queue had no room for, by `action` |

Every label value is a series Prometheus keeps for good, so on a broker with many tenants, a label per tenant would grow without end.
We cap it.
The first `FELIX_TENANT_METRICS_MAX` tenants a broker sees, 100 by default, get a label of their own.
The rest are counted together under `tenant="_overflow"`, and `felix_tenant_metrics_overflow_total` counts each time that happens.

These metrics also name tenants, and the broker's metrics port is plain HTTP with no authentication, so anyone who can reach it learns every tenant's name and traffic.
In Felix's hardening checklist we say that port is for Prometheus and operators only.

### What is not isolated

The checks above keep tenants apart, but they don't give each one its own processes, disks or keys.

Every tenant's shards run in the same broker processes and share their CPU and memory, and a broker's publish workers, lanes and the Raft runtime serve whichever tenant has work.
[Thousands of groups per broker](../part5/thousands-of-groups.md) showed every Raft group on a broker running on a few shared threads, with one node ticker for all of them.
So a busy tenant's groups share those threads with everyone else's.

Disk is shared too.
Shards have their own directories on the same volume, and with no storage quota per tenant, a tenant allowed to publish can fill a broker's disk ([#2804](https://github.com/GetFelix/felix/issues/2804)).
The subscription cap is per identity on a connection, not per tenant, and cache memory has no tenant bound.
Felix's docs list both of those tenant bounds as not built.
No cap bounds how many streams a tenant has, or how many shards one stream has, either ([#2948](https://github.com/GetFelix/felix/issues/2948)).

The control plane's database holds every tenant's policy and keys.
The broker also sees every tenant's payloads in plaintext, and [Encryption and keys](encryption-and-keys.md) covers what is encrypted where.

The quotas protect publishing and the queues protect delivery.
The rest is your capacity planning as the operator, and our advice in Felix's multi-tenant guide is to size brokers for the worst tenant and to cap tenants you do not trust at the edge.

If a tenant needs more than that, placement can give it some separation.
A stream created with a region keeps its leader and every replica on brokers that report that region, in `FELIX_REGION_ID`, or a region an operator has bridged it to.
That keeps the tenant's data in a set of brokers, but it does not keep other tenants out of them, because streams created without a region are placed anywhere.
A tenant that must share no broker at all needs a cluster of its own.

## The code

### Every part of the key goes into the hash

From `shard_dir_name`, in `crates/server/felix-storage/src/disk_log/layout.rs`:

<!-- expect-end: material.extend_from_slice(&shard.shard.to_be_bytes()); -->
<!-- expect: let mut material = Vec::new(); -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/disk_log/layout.rs:56:65}}
```

Listing: The exact tenant, namespace, stream and shard number are the input to the directory name's hash.

What to notice:

- Each name is preceded by its length, because otherwise tenant `a` with namespace `bc` and tenant `ab` with namespace `c` would hash alike.
- The hash is over the exact bytes, not the readable rendering, so two tenants whose names read the same in a directory listing still get different directories.
- The function then formats the readable parts, the shard number and the hash as `tenant_namespace_stream_shard-hash`.

### On Kafka, the tenant is the principal's

From `locate`, in `crates/server/felix-kafka/src/api/partition.rs`, which every produce and fetch uses to find its shard:

<!-- expect-end: .ok_or(ResponseError::UnknownTopicOrPartition)?; -->
<!-- expect: let Some(principal) = principal else { -->
```rust
{{#include ../../../felix-src/crates/server/felix-kafka/src/api/partition.rs:177:192}}
```

Listing: A Kafka topic names a namespace and stream; the tenant is the authenticated principal's.

What to notice:

- `parse_topic` returns only a namespace and a stream, since a topic has no tenant in it.
- `allowed` is `Principal::may_read` or `may_publish`, and each builds the resource from the principal's own tenant, as a Felix publish does.
- The stream is looked up with `principal.tenant_id()`. A topic that exists only in another tenant is unknown here, so a client cannot even learn that it exists.

### A bucket per tenant

From `TenantRates::with_buckets`, in `services/felix-broker-service/src/serving/limits/tenant_rate.rs`:

<!-- expect-end: Some(f(&mut entry)) -->
<!-- expect: if let Some(mut buckets) = self.buckets.get_mut(tenant) { -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/limits/tenant_rate.rs:110:126}}
```

Listing: A tenant's buckets are found, or made from its quota, under the tenant's own key.

What to notice:

- The map is keyed by tenant, and that one key is what makes a quota a tenant's and not the broker's.
- A tenant with no quota returns `None` before anything is stored, and callers read `None` as admitted.
- The sweep runs only when a new tenant arrives and many are already tracked, which leaves the common path as one map lookup.
- `f` is either `try_admit`, which refuses a tenant in debt, or `charge`, which the Kafka and MQTT listeners use to take the cost and learn how long to hold the connection.

## What goes wrong if you get this wrong

If any lookup, directory or Raft group were keyed by namespace and stream alone, two tenants' `default/orders` would be one stream, and each would read the other's records and write into the other's log.
We put the tenant in every key so that no code path can forget it.

A tenant taken on trust from the request would let any valid token into every tenant.
That is why the request's tenant and the token's are compared on every request, and why the leader repeats the comparison for a forwarded one.

A quota kept per broker and not per tenant would let one busy tenant use up the rate and get everyone else refused.
That is worse than no quota, because a quiet tenant would be told to retry because of traffic it never sent.

Order matters as well.
If the quota were checked after the byte budgets were taken, a tenant in debt would hold broker memory while it waited.
So the quota is checked first, and a throttled tenant holds nothing other tenants need.

## Proving it

Felix's demo `demos/cross_tenant_isolation` runs a real control plane, a real broker and a stand-in identity provider.
It creates the same namespace, stream and cache in tenants `t1` and `t2`, and gives one user rights in `t1` only.
It then checks that the user's `t1` token can publish, subscribe and use the cache in `t1`, and is refused all three when presented for `t2`.
A `t2` token minted for the same user, whose only grant is on another stream of `t2`, is refused too.

```sh
cargo run --manifest-path demos/cross_tenant_isolation/Cargo.toml
```

Unit tests cover each layer:

- `control_loop_publish_tenant_mismatch_sends_error`, `control_loop_subscribe_tenant_mismatch_sends_error` and `control_loop_cache_put_rejects_tenant_mismatch` send a `t1` token with a request for `t2`.
- `handle_binary_publish_batch_uni_tenant_mismatch` and `handle_binary_publish_batch_control_tenant_mismatch` do the same for binary batches.
- `distinct_keys_get_distinct_directories` and `path_traversal_cannot_escape_the_root` check the directory names.
- `tenants_are_limited_separately_and_overrides_win`, `a_produce_is_charged_to_the_tenants_quota` and `one_identity_at_its_byte_budget_leaves_another_room` check the load bounds.
- `tenants_past_the_cap_share_the_overflow_label` checks the metrics cap.

```sh
cargo test -p felix-broker-service --lib tenant
cargo test -p felix-broker-service --lib identit
cargo test -p felix-storage --lib disk_log::layout::
```

**Try breaking it.**
In `TenantRates::with_buckets`, file every tenant's buckets under one key:

```rust,broken
            .entry(String::new())
```

The lookup at the top of the function still asks for the tenant by name, finds nothing, and falls through to this line, which now returns the one shared entry.
Before you run it, predict which tests notice, keeping in mind that a test with only one tenant cannot.

```sh
cargo test -p felix-broker-service --lib -- tenant_rate:: a_produce_is_charged_to_the_tenants_quota
```

Three fail:

- `tenants_are_limited_separately_and_overrides_win` panics with `b has its own bucket`. Tenant `a` used up the shared bucket, and `b` is refused for it.
- `idle_tenants_are_swept_once_many_are_tracked` panics with `admit` after a few tenants. Thousands of tenants at 10 messages a second each now share one bucket of 10.
- `a_produce_is_charged_to_the_tenants_quota` fails its third assertion: a Kafka produce from `t2` is held for `t1`'s debt, where it should be admitted at once.

The other bucket tests use a single tenant and still pass.
Revert the change when you are done.

**What an operator would see.** You would see `felix_tenant_publish_throttled_total` rise for quiet tenants as soon as one busy tenant reached the shared rate.
Their clients would be told to retry with a wait they had not earned.

## Operating notes

### Keep the metrics port private

<div class="in-production">

**In production:** let only Prometheus and operators reach the broker metrics port, TCP 8080, and do not publish it on a load balancer. See the [hardening checklist](https://docs.getfelix.dev/deployment/production/#hardening-checklist).

**Why:** It is plain HTTP with no authentication, and it names tenants and streams.

</div>

## Further reading

- [Security overview](https://docs.getfelix.dev/security/#multi-tenancy-and-isolation), "Multi-tenancy and isolation": what is isolated and what is not built.
- [Threat model](https://docs.getfelix.dev/security/threat-model/#1-client-to-broker): the client-to-broker boundary, with what is defended and what is open.
- [Multi-tenant SaaS](https://docs.getfelix.dev/use-cases/multi-tenant-saas/#limits-you-can-plan-around): the limits to plan around.
- [Data residency](https://docs.getfelix.dev/use-cases/data-residency/): pinning a stream to a region.

## What comes next

A tenant's request is now checked by whichever broker receives it, and again by the leader when it is forwarded.
That second check only means something if the leader knows the forward came from a broker.
[Trust inside the cluster](trust-inside-the-cluster.md) covers how brokers and control-plane members prove who they are to each other.
