# One implementation, several bindings

> How do the Python, Node.js, C and C# clients get the same behaviour as the Rust one?

*Terms used here:* [cluster client](../appendices/glossary.md#cluster-client), [error code](../appendices/glossary.md#error-code), [retry class](../appendices/glossary.md#retry-class), [unknown outcome](../appendices/glossary.md#unknown-outcome), [idempotent producer](../appendices/glossary.md#idempotent-producer), [golden vector](../appendices/glossary.md#golden-vector).

## The short answer

They are the Rust one.
We keep a single client implementation, the `felix-client` crate, and every other language calls into it.
Python and Node.js each load it as a native module, C gets it as a library with a header, and C# calls that library.
So routing, reconnecting, retrying and resuming are the same code in every language.

What a language's client writes for itself is the edge: how a call waits, how it is cancelled, and what an error looks like.
That edge can still differ from one language to the next, which is why a catalogue of required behaviour, the **conformance suite**, checks each client against the same list.

## How it works

### Two ways to have five clients

Most systems write a client per language, each speaking the wire protocol itself, and those clients differ in small ways.
You see the differences when a broker stops at a bad moment, and one language's client loses records another would have kept.

Small mistakes in that behaviour are easy to make, and there is a lot of it, as the earlier chapters of this part showed in describing one client in detail.
It finds the leader for every shard, follows a shard that moves, and decides which failures to retry.
It also resumes a subscription at exactly the next offset, and resends a write only where that is safe.

So we write that behaviour once, and give each language a **binding**: a thin layer that exposes one language's code to another.
That has a cost.
Building a binding needs a Rust toolchain (installing one does not, because the packages ship compiled), and a language that calls native code awkwardly is harder to serve.
In return, a fix to reconnection reaches every language in the same release, and no language can drift.

### The layers

```mermaid
flowchart TB
    PY["Python<br/>felix-python"] --> CORE
    TS["Node.js and TypeScript<br/>felix-typescript"] --> CORE
    CS["C#<br/>Felix.Client"] --> CABI
    CAPP["a C program"] --> CABI
    CABI["C ABI<br/>felix-capi: libfelix and felix.h"] --> CORE
    CORE["felix-client<br/>the Rust client of chapters 7.1 to 7.9"] --> WIRE["felix-wire and felix-transport"]
    WIRE -->|"QUIC"| B["brokers"]
```

<p class="figure-caption">Every client ends in the same Rust crate. Python and Node.js bind it directly, and C# binds it through the C library.</p>

These are the clients that exist at this release:

| Client | Where it lives | How it reaches `felix-client` |
| --- | --- | --- |
| Rust | `crates/sdk/felix-client` | It is the implementation |
| Python | `crates/sdk/felix-python` | A native module built with PyO3 |
| Node.js and TypeScript | `crates/sdk/felix-typescript` | A native addon built with napi-rs |
| C | `crates/sdk/felix-capi` | A C library, `libfelix`, with the header `felix.h` |
| C# | `sdks/dotnet` | Calls `libfelix` through P/Invoke |

There is no Go client, and no client written from scratch in another language.

Each binding is built on `Client`, the cluster client from [The cluster client](the-cluster-client.md).
Rust alone also exports `Connection`, the single-connection building block under it, so in Python, Node.js, C and C# every client is a cluster client, and you have no other kind to pick by mistake.

### Crossing into C

Rust and C# cannot call each other directly.
They have to meet at an **ABI**, an application binary interface, which is an agreement about how a compiled function is called, what its arguments look like in memory, and who frees what.
C's ABI is the one nearly every language can call, through its **FFI**, its foreign function interface, so `felix-capi` exports the Rust client through that ABI.

A Rust API does not survive the crossing unchanged, because C has no `async`, no `Result` and no destructors.
We therefore hold every exported function to four rules, stated at the top of the crate:

- Handles are opaque pointers, which means the caller cannot look inside a client, a subscription or an event. Each has a matching `*_free` function, and nothing else frees it.
- A call returns at once, and reports to a callback exactly once. The return value says only whether the call was accepted, and the result arrives later, in a function the caller passed in, on one of the client's own threads.
- An error is a status and a message. The status is a 32-bit integer with named values. The message for a refused call is kept per thread, and the caller reads it with `felix_last_error_message`.
- No Rust panic crosses the boundary. Unwinding from Rust into C is undefined behaviour, so a panic is caught and becomes the status `FELIX_STATUS_PANIC`.

We also give each client made through the C library its own Tokio runtime, so your C or C# program needs no async runtime of its own.
To cancel a call, you create a **cancel token**, a small handle that you pass to any number of calls and cancel when you give up.

The ABI also has to stay stable as it grows, and two more rules see to that.
An options struct starts with its own size, as the caller compiled it.
The library reads a field only when that size covers it, so a program built against an older header keeps working after we add fields.
And so that a caller never compiles against a stale signature, we generate `felix.h` from the Rust source and check it in, with a test that regenerates it and fails if the checked-in file differs.

### Python, Node.js and C#

Every language has its own way of waiting for a result, and each binding has to map the client's calls onto it.

**Python** has two surfaces over one client.
The blocking surface runs a call to completion, and it releases the interpreter's global lock while it waits so that other Python threads keep running.
The `asyncio` surface returns awaitables for the caller's event loop.
Both hand back the same Python types, and both run their work on one Tokio runtime shared by the whole process, not one per client.

**Node.js** has one surface, in which every call that waits on a broker returns a `Promise`.
A library may not block Node's event loop, so we offer no blocking form.
napi-rs runs the work on its own Tokio runtime and settles the promise from there.

**C#** turns the C library's callback into a `Task`.
The object that holds the task is pinned and passed to the C call as its `user_data`, and the callback completes the task and frees the pin.
A .NET `CancellationToken` is wired to a cancel token, and a cancelled call throws `OperationCanceledException`, as .NET code expects.

### What is shared, and what is not

The shared crate decides most of a client's behaviour, but errors, waiting and closing are left to each binding.

| Behaviour | Where it is decided |
| --- | --- |
| Which broker a record goes to, and following a shard that moves | `felix-client`, [The cluster client](the-cluster-client.md) |
| Which failures are retried, and how long | `felix-client`, [Unknown outcomes and retries](unknown-outcomes.md) |
| The idempotent producer's sequences and resends | `felix-client`, [Publishing from a client](publishing-from-a-client.md) |
| Resuming a subscription at the next offset | `felix-client`, [Subscribing across brokers](subscribing-across-brokers.md) |
| Renewing a token | `felix-client` asks, and the binding carries the question to the application's own code, [Staying authenticated](staying-authenticated.md) |
| The error type an application catches | Each binding |
| How a call waits, and how it is cancelled | Each binding |
| Whether closing twice is safe, and what a timeout returns | Each binding |

Of the rows left to each binding, the error type is the one you most need to understand.
[Event and ack frames](../part4/event-and-ack-frames.md) showed that a broker's refusal carries an error code and a retry class, and the Rust client hands a binding one error value with both inside.
The binding has to turn that into something its language can branch on.
That is an exception class in Python, a `FelixError` with a `kind` in Node.js, a status in C, and a `FelixException` holding that status in C#.

Since that mapping is written once per binding, it is the one piece of client behaviour that exists more than once.
An application that catches "the write may have landed" must get that answer in every language.
So every copy follows the same first rule: a retry class of `outcome_unknown` decides the error's type, whatever the code says.

### Browsers

A browser cannot open a QUIC connection to a broker, so none of these clients runs in one.
Our answer is `felix-gateway`, a separate program in a repository of its own.
A browser opens a WebSocket to the gateway and signs in, and the gateway opens a Felix connection for it, with a token narrowed to one scope, and relays JSON messages both ways.
Because it is built on the Rust client, it is one more program on top of the same implementation.

Its surface is smaller than a native client's.
From a browser you can publish, subscribe from an offset, use a cache and its watches, and add to a counter.
You get no consumer groups, no idempotent producer, no atomic commits and no choice of shard.
The gateway also never resends a publish, so your browser app decides for itself whether a retry is safe.

### The conformance suite

Sharing the implementation removes most differences, but the edge remains, and so does the question of whether a binding wired a surface up correctly at all.
The tests that would answer it cannot be shared, because each has to drive its own language's API.

What we can share is the list, so we keep a catalogue, `crates/testing/felix-conformance/scenarios.toml`.
Each entry is a **scenario**, which is one behaviour a client must have, with a stable id and the reason it matters.
At this release it holds 92 scenarios, 57 of them required.

A client's own test suite tags each test with a scenario id and writes a results file, which `felix-conformance verify` then checks against the catalogue:

- A required scenario that is missing, failed or skipped fails the client. A skip does not satisfy a requirement.
- An optional scenario may be left unclaimed, because a binding may not wrap every surface yet. It may not fail.
- A misspelled tag would otherwise look like coverage, so a result that names a scenario the catalogue does not have is reported, and fails the client.

The kit also runs a cluster for a suite to test against, and can break the client's link on purpose: dropping every packet, resetting connections, or stalling them.
Felix's docs say CI is gated on each binding passing every required scenario.

A client written from scratch in another language would be held to the same catalogue.
It would also have the golden vectors from [Event and ack frames](../part4/event-and-ack-frames.md) to check its encoder against, byte for byte.
Both help, because the vectors pin the frames, and the catalogue pins what a client does with them.

### Licences

[A map of the code](../part1/code-map.md) showed that the client is Apache-2.0 and the broker is AGPL-3.0, and that a script checks no Apache crate links an AGPL one.
We keep the bindings on the client's side of that line.
`felix-capi`, `felix-python` and `felix-typescript` are Apache-2.0, and that script walks all three.
The conformance kit is AGPL-3.0, because it links a broker to run its fixture.
That does not reach your application, since the verifier reads a results file and nothing from the kit is linked into what you ship.

## The code

### No panic leaves Rust

A panic that unwound into the caller's C frames would be undefined behaviour, so every exported function in `felix-capi` runs its body through `guard`, in `crates/sdk/felix-capi/src/boundary.rs`:

<!-- expect-end: } -->
<!-- expect: pub(crate) fn guard(body: impl FnOnce() -> Result<FelixStatus, Failure>) -> FelixStatus { -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-capi/src/boundary.rs:59:76}}
```

Listing: `guard`: a result, a failure or a panic each become a status.

What to notice:

- `catch_unwind` is the whole reason this function exists.
- A failure sets the calling thread's last error and a success clears it, so a message you read after a successful call is never a stale one.
- The third arm reports a panic as a status like any other. Your program keeps running, and the message starts `felix panicked:`.

### Exactly one callback

A caller whose accepted call never calls back is left waiting, so every accepted call owes one callback, however it ends.
`Completion` holds that debt.
This is its `Drop`, in `crates/sdk/felix-capi/src/completion.rs`:

<!-- expect-end: call::<V>(self.callback, &self.user_data, status, message, None, None); -->
<!-- expect: if self.done { -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-capi/src/completion.rs:115:128}}
```

Listing: A call dropped before it finished still calls back, as cancelled or as a panic.

What to notice:

- Every path that reports a result sets `done`, so only a `Completion` nobody finished reaches the rest.
- A drop during unwinding means the task panicked, while any other drop means the runtime shut down under the task, which the caller sees as cancelled.
- Either way the callback runs. That matters to C#, whose binding frees its pinned task in that callback: a call that never called back would leak it, and a `Task` nobody completes waits for ever.

We use the same idea for the dropped publish in [Claiming a place in line](../part2/claiming-a-place-in-line.md): what is owed is paid in `Drop`, so no way of ending can skip it.

### From a code and a class to a status

If a refusal that may have been applied reached your application as a plain failure, you could resend a write that landed.
The status a C or C# caller sees for a broker's refusal is picked by `status_for_code`, in `crates/sdk/felix-capi/src/status.rs`:

<!-- expect-end: } -->
<!-- expect: pub(crate) fn status_for_code(code: &str, retry: RetryClass) -> FelixStatus { -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-capi/src/status.rs:118:130}}
```

Listing: The retry class is read before the code.

What to notice:

- The class is checked first, so a refusal whose class is `outcome_unknown` is `FELIX_STATUS_OUTCOME_UNKNOWN` whatever its code is.
- A code this build does not know falls to the general `FELIX_STATUS_ERROR`. It is not guessed into a more specific class.
- `kind_for_code` in the Python binding and its twin in the Node.js binding have the same shape and the same first line. This is the rule written three times.

### Waiting without the lock

One thread that held Python's global interpreter lock while it waited on a publish would stop every other Python thread in the process.
So the Python binding's blocking surface runs every call through `block_on`, in `crates/sdk/felix-python/src/runtime.rs`:

<!-- expect-end: } -->
<!-- expect: pub(crate) fn block_on<F, T>(py: Python<'_>, future: F) -> PyResult<T> -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-python/src/runtime.rs:35:42}}
```

Listing: A blocking Python call waits on the shared runtime with the interpreter's lock released.

What to notice:

- `runtime()` returns the one Tokio runtime for the process, created on first use.
- `py.detach` releases Python's global interpreter lock for as long as the closure runs.

## What goes wrong if you get this wrong

A client rewritten in another language has its own reconnect loop and its own offset arithmetic.
If that arithmetic is off by one in one direction, a resumed subscriber silently loses a record, and if it is off by one in the other, the subscriber sees a record twice.
Neither shows until a broker fails under load.

Suppose instead that a binding reported every refusal as one error type with a message.
Applications would match on the message's text, and break when a message is reworded.
Worse, "may have been written" would look like "failed", and the application would resend a write that landed.

A C caller that started a call and was never called back waits for ever, and leaks whatever it was holding for the callback.
That is why we make a type owe the callback, so that it does not depend on each function remembering to make it.

A binding that had not wired up resume could also mark that test as skipped and still report a green run.
For that reason the verifier counts a skipped required scenario as a failure.

## Proving it

The C library's boundary rules have unit tests beside them:

```sh
cargo test -p felix-capi --lib status::
cargo test -p felix-capi --lib completion::
cargo test -p felix-capi --lib boundary::
```

`dropping_an_unfinished_call_reports_it_cancelled` and `a_panic_in_the_task_reports_a_panic` cover the two ways a `Completion` is dropped.
`a_panic_becomes_a_status_and_a_message` covers `guard`.
`the_checked_in_header_is_current`, in `crates/sdk/felix-capi/tests/header.rs`, regenerates `felix.h` and compares it with the file in the repository.

The verifier's rules are tested in `crates/testing/felix-conformance/src/kit/tests.rs`:

```sh
cargo test -p felix-conformance --lib kit::
```

`skipping_a_required_scenario_is_not_conformant` and `an_unknown_scenario_id_is_reported` pin the two rules that stop a suite from looking more complete than it is.
To read the catalogue itself, run `cargo run -q -p felix-conformance -- scenarios`.

**Try breaking it.**
In `status_for_code`, stop reading the retry class, so the code alone picks the status:

```rust,broken
let _ = retry;
match code {
```

Before you run it, predict what a C# application is told when a broker answers `forbidden` with the class `outcome_unknown`.
Run the status tests again.
One fails, `outcome_unknown_wins_over_the_code`:

```text
  left: 22
 right: 27
```

22 is `FELIX_STATUS_AUTH` and 27 is `FELIX_STATUS_OUTCOME_UNKNOWN`.
Your application is told its token was refused, which reads as "nothing happened", when the broker said the write may have been applied.
Every other test passes, because every other code arrives with a class that agrees with it.
Revert the change when you are done.

**What an operator would see.** Nothing on the brokers. Applications in C and C# would treat a write of unknown outcome as a plain refusal, and some would send it again outside an idempotent producer. The Python and Node.js clients would be unaffected, because each has its own copy of this function.

A copy that goes wrong in one binding like this is what the conformance suite is for.
Its scenario `error.quorum_timeout_is_outcome_unknown` checks the same rule from outside, in every language, against a real broker.

## Operating notes

### Which client to use

<div class="in-production">

**In production:** in Rust, we recommend `Client`, on one broker or many, with `Connection` kept for tools and special cases. In every other language there is only `Client`. See [Which client to use](https://docs.getfelix.dev/clients/overview/#which-client-to-use).

**Why:** `Client` sends each record straight to the broker that leads its shard, and handles failover and reconnects. By contrast, a `Connection` in a cluster has its publishes forwarded when its broker does not lead the shard. In Felix's v0.6.0 run on three brokers with three copies, that hop cut durable, quorum-acknowledged throughput 4.4 times.

</div>

## Further reading

- [Choosing a client](https://docs.getfelix.dev/clients/overview/): why there is one implementation, the conformance suite and its fault steps, and a row for each client.
- [Errors across clients](https://docs.getfelix.dev/clients/errors/): every code and class, and the exception or status each client turns it into.
- [Browsers](https://docs.getfelix.dev/clients/browsers/): the gateway, its protocol, and what it cannot do.
- [The C client](https://docs.getfelix.dev/clients/c/): the callback model, handles and statuses, with a full program.
- [scenarios.toml](https://github.com/GetFelix/felix/blob/{{felix_ref}}/crates/testing/felix-conformance/scenarios.toml): the catalogue, with the reason behind each scenario.

## What comes next

This is the end of Part 7, which covered how an application reaches a cluster, in whichever language it is written.
[Part 8, Security](../part8/index.md), turns to what a client is allowed to do once it is connected: tokens, permissions, and how tenants are kept apart.
