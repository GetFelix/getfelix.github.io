# A map of the code

> Which crate owns which behaviour, and why is the broker logic separate from the process?

*Terms used here:* [broker](../appendices/glossary.md#broker), [control plane](../appendices/glossary.md#control-plane), [shard](../appendices/glossary.md#shard).

## The short answer

The workspace is grouped by role: how peers talk, what the servers are built from, what applications link, and what tests use.
We keep the broker's semantics in a library, `felix-broker`, that opens no sockets, and put the process in a separate crate, `felix-broker-service`.
That is why every rule in this book can be tested without a network.

## How it works

### The groups

Every crate sits in a directory named for its role:

| Directory | What it holds | Crates |
| --- | --- | --- |
| `crates/protocol/` | How peers talk | `felix-wire`, `felix-transport`, `felix-mqtt-wire` |
| `crates/server/` | What the services are built from | `felix-broker`, `felix-storage`, `felix-replication`, `felix-router`, `felix-authz`, `felix-common`, `felix-kafka`, `felix-mqtt` |
| `crates/sdk/` | What applications link | `felix-client`, `felix-python`, `felix-typescript`, `felix-capi` |
| `crates/testing/` | Exercising Felix | `felix-cluster`, `felix-sim`, `felix-conformance`, `felix-loadgen` |
| `crates/tools/` | Operating Felix | `felixctl` |
| `services/` | The two deployables | `felix-broker-service`, `felix-controlplane-service` |

The crates this book spends most time in:

- **`felix-wire`** is the frame codec: it encodes and decodes and does no I/O. Part 4 is about it.
- **`felix-transport`** is QUIC. It knows nothing about Felix messages.
- **`felix-broker`** is what a broker means: streams, caches, consumer groups, the publish path and fanout. Parts 2 and 6 live here, and `Broker` is the place to start.
- **`felix-storage`** is where records are kept: the segment format, the durable log, recovery and group commit. Part 3 is about it.
- **`felix-replication`** is brokers talking to brokers: each shard's Raft group, in its `raft` module, and the broker-to-broker transport under it. Part 5 uses it.
- **`felix-broker-service`** is the broker process: listeners, connection handling, cluster membership, shard ownership and shutdown.
- **`felix-controlplane-service`** is the metadata service: tenants, streams, the node catalog and placement.
- **`felixctl`**, in `crates/tools/felixctl`, is the operator's command line. It talks to brokers through the public client, and to the control plane over REST. Its `data` commands run the broker binary's own tools on a data directory, without starting a broker.

### Dependencies point one way

The protocol crates depend on nothing else in the workspace, the client depends only on the protocol crates, and the server crates build on the protocol, with the services on top of them.
The diagram shows the crates this book uses most, not every edge.

```mermaid
flowchart BT
    wire[felix-wire] ~~~ transport[felix-transport]
    client[felix-client] --> wire
    client --> transport
    storage[felix-storage] --> common[felix-common]
    broker[felix-broker] --> storage
    broker --> wire
    service[felix-broker-service] --> broker
    service --> transport
    service --> replication[felix-replication]
    replication --> broker
```

<p class="figure-caption">First-party dependencies among the crates this book uses most.</p>

Two things follow from this shape.

An Apache-2.0 crate that linked an AGPL one would be AGPL in practice, so the direction of the arrows is also a licensing rule.
The client stays small and permissively licensed.
The protocol crates, the client and its bindings, and `felix-common` are Apache-2.0.
The other server crates, the two services, the test tooling and `felixctl` are AGPL-3.0-only.

We also keep the broker's semantics free of the network.
`felix-broker` has no dependency on `felix-transport` or on any networking library.
It is driven by method calls: publish, subscribe, claim, acknowledge.
The service owns the sockets, the control-plane client and the environment, and calls into the broker.

```mermaid
flowchart LR
    CL["clients, over QUIC"] --> SVC
    CP["control plane"] -.-> SVC
    PEERS["other brokers"] <--> SVC
    SVC["felix-broker-service<br/>listeners, connections,<br/>config, membership"] -->|"method calls"| BRK["felix-broker<br/>what a publish,<br/>subscribe or claim means"]
    TEST["unit tests"] -->|"the same method calls,<br/>no network"| BRK
    BRK --> STO["felix-storage"]
```

<p class="figure-caption">The service is the process around the broker's logic. Unit tests call that logic directly.</p>

### Finding your way in

Each crate's `lib.rs` is a table of contents: the crate docs, the module declarations and the re-exports, with no logic of its own.
Modules are named for what they are about, such as `stream/`, `queue/` and `publish/`.
Unit tests sit beside their module in `<module>/tests.rs`, and integration tests in the crate's `tests/`.
These rules come from Felix's `CONTRIBUTING.md`, which makes the directory tree a reliable guide to the code.

## The code

`felix-broker`'s crate documentation states the split directly.
From `crates/server/felix-broker/src/lib.rs`:

<!-- expect-end: //! is why the semantics can be tested without a network. -->
<!-- expect: This crate is the *logic*, not the process. -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/lib.rs:9:11}}
```

Listing: `felix-broker`'s crate documentation: the logic, not the process.

Its manifest backs that up.
These are all of `felix-broker`'s runtime dependencies, from `crates/server/felix-broker/Cargo.toml`:

<!-- expect-end: parking_lot = { workspace = true } -->
<!-- expect: [dependencies] -->
```toml
{{#include ../../../felix-src/crates/server/felix-broker/Cargo.toml:16:28}}
```

Listing: Every runtime dependency of `felix-broker`.

In that list `tokio` is there for tasks and channels, but there is no `quinn`, no `felix-transport`, and no HTTP client.
The only first-party crates are `felix-common`, `felix-storage` and `felix-wire`.

The client's first-party dependencies, from `crates/sdk/felix-client/Cargo.toml`, are only the two protocol crates:

<!-- expect-end: felix-wire = { path = "../../protocol/felix-wire", -->
<!-- expect: felix-transport = -->
```toml
{{#include ../../../felix-src/crates/sdk/felix-client/Cargo.toml:28:29}}
```

Listing: The client's first-party dependencies: the two protocol crates.

The split is what makes tests like the one in [What Felix is for](what-felix-is-for.md) possible.
`slow_subscriber_drops_messages_without_blocking_publish` builds a whole `Broker` inside a unit test, with an in-memory cache and no listener, so it runs in milliseconds and needs no ports, certificates or control plane.
The queue and cache tests in [One kind of log, many semantics](one-log.md) run the same way, inside one process.

## What goes wrong if you get this wrong

Suppose the publish path lived inside the connection handler.
Every test of it would need a QUIC endpoint, a certificate and a client, so tests would be slower and flakier, and fewer of them would get written.
Worse, a reader would have to separate "what a publish means" from "how a frame arrived", and the rules would be harder to see.

The other mistake is an arrow pointing the wrong way.
If `felix-client` ever depended on `felix-broker`, every application linking the client would link AGPL code, and the compiler would not object.
The mistake would ship unless something checked the dependency graph.

## Proving it

Felix checks the licence direction with a script that walks the workspace's dependency graph.
`task publish:check` runs it along with the publish metadata checks; on its own it is:

```sh
python3 scripts/check_license_graph.py
```

It reports that none of the permissive first-party crates links an AGPL crate.

**Try breaking it.**
Add the broker to the client's dependencies, in `crates/sdk/felix-client/Cargo.toml` under `[dependencies]`:

```toml,broken
felix-broker = { path = "../../server/felix-broker" }
```

Before you run it, predict how many crates the script will name.
Run the script again.
It fails and names four crates: `felix-client`, and the three bindings that wrap it, `felix-capi`, `felix-python` and `felix-typescript`.
For each one it prints the path that pulls in AGPL code, such as `felix-capi -> felix-client -> felix-broker`.
Revert the change, and restore `Cargo.lock` if Cargo rewrote it.

## Further reading

- [ARCHITECTURE.md](https://github.com/GetFelix/felix/blob/{{felix_ref}}/ARCHITECTURE.md): what is inside each important crate, and the invariants that hold across them.
- [crates/README.md](https://github.com/GetFelix/felix/blob/{{felix_ref}}/crates/README.md): a table of every crate.
- [CONTRIBUTING.md](https://github.com/GetFelix/felix/blob/{{felix_ref}}/CONTRIBUTING.md): how the code is organized, file by file.
- [LICENSING.md](https://github.com/GetFelix/felix/blob/{{felix_ref}}/LICENSING.md): which path is under which licence.

## What comes next

This is the end of Part 1.
Part 2, [The life of a record](../part2/index.md), follows one record through a broker, from the publish that brings it in to the subscriber that reads it.
