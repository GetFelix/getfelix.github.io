# Staying authenticated

> How does a client that runs for weeks keep working when its token lasts fifteen minutes?

*Terms used here:* [tenant](../appendices/glossary.md#tenant), [control stream](../appendices/glossary.md#control-stream), [event stream](../appendices/glossary.md#event-stream), [cluster client](../appendices/glossary.md#cluster-client), [entry broker](../appendices/glossary.md#entry-broker), [error code](../appendices/glossary.md#error-code), [retry class](../appendices/glossary.md#retry-class).

## The short answer

A client presents a token every time it opens a stream, and a token is short-lived.
That is why we have a long-running client hold a **token provider** in place of a token: something it can ask for the current one, each time a stream is about to authenticate.
The usual provider replaces its token two thirds of the way through the token's life.

A broker ends every stream when the token that opened it expires.
Before that happens, a stream that carries writes moves itself onto a new stream under the new token.
A subscription can't move itself.
It ends with the code `revoked`, and your application subscribes again from its last offset.
A client certificate has no provider at all, and when it expires the broker closes the connection.

## How it works

Every request in the previous chapters was made on a stream that a token opened, and sooner or later that token runs out.

### What a client presents

We make a token short-lived on purpose, so that a leaked one is useless within minutes.
The cost is that a long-running process needs a new one every few minutes, for as long as it runs.

A client proves who it is in up to two ways.

A **token** is a signed statement, issued by the control plane, that names a tenant and a principal and lists what that principal may do.
Each fact in it is a **claim**, and one of them, `exp`, is the token's **expiry**, the time it stops being valid.
A token lasts 900 seconds by default.
[Tokens and RBAC](../part8/tokens-and-rbac.md) covers what the other claims mean and how a broker authorizes with them.

[Negotiation, not versions](../part4/negotiation-not-versions.md) showed that `Auth` is the first message on every control stream, and that it carries the token.
The broker checks the token there, once for that stream, which binds the token to the stream and not to the connection.
If your client opens streams all day, it presents a token all day.

The second way, a **client certificate**, is optional.
A broker started with `FELIX_TLS_CLIENT_CA` requires one from every client in the TLS handshake, on top of the token, and checks it once, when the connection opens.

### Where a token comes from

A fixed string is enough for a process that will not outlive its token, but not for one that will.
So the Rust client takes its token in one of two settings.
`auth_token` is that fixed string, while `token_provider` is an object whose one job is to return the token to present now.
When both are set, the provider wins.

Because a token is all a provider returns, how it gets one is up to you.
It may read a file that a sidecar keeps fresh, call a secrets service, or run the control plane's refresh flow.
That flow has two calls.
An **exchange** trades a token from the organisation's identity provider for a Felix token and a **refresh token**, a longer-lived secret that lasts 30 days by default.
A **refresh** trades the refresh token for a new Felix token and a replacement refresh token.
A refresh token works only once, which means your provider must store the replacement before it returns.

We ship one provider with the client, `RefreshingToken`, which wraps your fetch function and adds the caching:

| Rule | Why |
| --- | --- |
| It fetches on first use, not at start | An idle client makes no calls |
| It fetches again once two thirds of the token's life has passed | The last third is left for retries |
| It never runs two fetches at once. Callers that arrive together wait on one | Two refreshes racing would each spend the same refresh token |
| A failed fetch returns the held token, if that is still valid, and tries again five seconds later | An outage of the token source shorter than the last third costs nothing |
| A fetch that takes longer than 30 seconds fails its callers, and keeps running | A late answer is still used, and the fetch is not started twice |

To time the refresh, the client reads `exp` from the token without verifying anything, and leaves the real check to the broker.
A token with no readable `exp` is kept until a broker refuses it.
Nor is there a timer.
`RefreshingToken` checks the clock when it is asked, and it is asked when a stream is about to authenticate.

### A broker ends what a token opened

A leaked token would be good for as long as its holder kept a stream open, if the only check were the one made when the stream authenticates.
So the broker also remembers, from that check, when the token ends.

```mermaid
flowchart LR
    A["stream authenticates<br/>with a token"] --> E["broker notes the end:<br/>exp plus 60 seconds,<br/>or the certificate's notAfter<br/>if that is sooner"]
    E --> W{"the end passes, or the<br/>principal is revoked"}
    W --> C["control stream:<br/>error revoked, then closed"]
    W --> S["subscription or watch:<br/>error revoked as its last frame"]
```

<p class="figure-caption">No stream outlives the credential that opened it. An expiry and a revocation end a stream the same way.</p>

Every stream a token opened ends at the token's `exp`, plus 60 seconds.
Those 60 seconds are the **leeway**, the same allowance for clock difference under which the broker accepted the token in the first place.
On a connection with a client certificate, a stream also ends at the certificate's `notAfter`, the last moment the certificate is valid, if that comes first.

The broker ends the stream with the error code `revoked`.
On a control stream it sends that error and then closes the stream, whereas on a subscription's event stream `revoked` is the last frame, one of the endings [Event and ack frames](../part4/event-and-ack-frames.md#where-a-clients-error-comes-from) listed.

**Revocation** is the same ending, ordered by a person.
When an administrator revokes a principal, or removes a rule that granted it something, the control plane records a cutoff time, and brokers learn it from a feed they poll every two seconds by default.
From then on a token of that principal issued at or before the cutoff is refused, and every stream such a token opened ends with `revoked`.
A token minted after the cutoff is accepted, if the control plane will still mint one.

It is the broker's own clock that decides when a credential has ended.
The broker checks the wall clock again when it wakes, which means a suspended host or a stepped clock moves the end with it.

### Moving a stream to a new token

A publish stream and a cache stream are pooled and reused for as long as the client runs, which can be far longer than any one token lasts.
But a stream authenticates once.
The broker refuses a second `Auth` on it, so the only way for a long-lived stream to take a new token is to be replaced.

For these streams, the ones that carry writes, the client does the replacing itself.
Before each request, such a stream asks whether a check is due, which it is at most every five seconds.
If one is due, it asks the provider for the current token, and when the answer differs from the token the stream opened with, the stream moves.

```mermaid
sequenceDiagram
    participant W as Publish stream's writer
    participant P as Token provider
    participant B as Broker
    W->>B: publishes, on stream 1, opened with token A
    Note over P: two thirds of A's life has passed: fetches token B
    W->>P: before the next request: is your token still A?
    P-->>W: it is B
    Note over W: waits for the answers still owed on stream 1
    W->>B: opens stream 2 on the same connection: auth with token B
    B-->>W: auth_ok
    W->>B: finishes stream 1, and reads it to its end
    W->>B: the next publish, on stream 2
```

<p class="figure-caption">A publish stream moves to a new token between two requests. Nothing is in flight on the old stream when it is finished.</p>

A careless move could reorder writes, so the writer settles every publish in flight on the old stream first.
It then waits, for up to five seconds, for the broker to end the old stream.
That way, a write sent without an acknowledgement is applied before anything on the new one.

A move also never fails the stream.
If the new stream cannot be opened, or the broker refuses the new token, the old stream stays in use and the next check tries again.

The check sits in front of a request, so we bound what it can cost.
A check waits at most one second for a `RefreshingToken`.
A provider that is down is not asked again for about half a minute.

Forwarded writes depend on the move too.
[Brokers talking to brokers](../part4/brokers-talking-to-brokers.md#a-forwarded-publish) showed that an entry broker forwards the client's own token, and that the leader verifies it again.
So a stream still open on an expired token would have its forwarded writes refused by the leader.

Only a stream with a request to send makes the check.
An idle one asks nothing, and the broker ends it at its token's end like any other.

### Subscriptions end, and are opened again

A subscription's event stream only receives, which leaves it no request to hang a check on.
It therefore lives no longer than the token it was opened with, that is, until that token's `exp` plus the leeway.

When that moment comes, the broker stops handing the subscription records, even ones already queued for it, and ends the event stream with `revoked`.
The Rust client returns that error from the subscription's next read, and it does not resubscribe by itself.
[Subscribing across brokers](subscribing-across-brokers.md) covers the endings the cluster client does follow (a shard that moved, a lag report and a lost connection), and `revoked` is not one of them because its retry class is `fatal`.

If your application reads for longer than a token lasts, handling this ending is its job.
It subscribes again from the offset after the last record it handled, and the new subscription's stream authenticates with whatever the provider returns now, which is a newer token.
On a durable stream nothing is lost, because the resumed subscription starts where the old one stopped.

You might expect the code to say whether this was an expiry or a revocation.
It doesn't, and the client learns which it was only from what happens next.
After an expiry the provider has a newer token and the new stream opens, but after a revocation either the control plane refuses the refresh or the broker refuses the new token.

### When a broker refuses a token

A client can think a token is still valid when the broker's clock disagrees.
The 60 seconds of leeway covers most clock difference, and the rest is covered by the one more try that [A connection](a-connection.md#the-handshake-on-each-stream) showed a refused token getting.

```mermaid
flowchart TD
    R["auth refused"] --> K{"what did the broker say?"}
    K -->|"unauthenticated, forbidden,<br/>or no code"| I["tell the provider to drop that token,<br/>and ask it again"]
    K -->|"draining or overloaded"| T["keep the token.<br/>The refusal is about the broker"]
    K -->|"revoked"| F["fail"]
    I --> D{"a different token?"}
    D -->|"yes"| O["open a new stream and<br/>authenticate once more"]
    D -->|"no"| F
    O -->|"refused again"| F
```

<p class="figure-caption">A refused token is one retry, not a loop.</p>

With a fixed `auth_token` there is never a different token to offer, so the refusal comes back at once.

The failure reaches your application as an `AuthError`, which says whether the broker refused the credential or the provider could not produce one.
The cluster client's retry loop treats both as final for that call, on every broker, because of the refresh token.
Each provider call can spend one, so a loop of retries would be a loop of rotations.
The next operation asks the provider again.
[Unknown outcomes and retries](unknown-outcomes.md) covers the retry classes that loop works from.

### Many connections, one provider

After a broker restart, a client reopens many streams at once, and they all wait on a single fetch.
That works because every stream on every connection of a [cluster client](the-cluster-client.md) shares one provider, so a token fetched for one stream is the token the others open with, until it is due.

### The certificate

A client certificate gets none of this machinery, and reconnecting won't save you when it runs out.
The client is given a TLS configuration when it is built, and that configuration holds the certificate, so a reconnect under the same configuration presents the same certificate and fails in the handshake.

The broker closes a client connection at its certificate's `notAfter`, with the QUIC close code 2 and the reason `credential expired`.
Every stream on the connection has already ended by then, by the rule above.
If your certificates are shorter-lived than your process, build a new client with the renewed certificate before the old one's `notAfter`.

## The code

### When to refresh

From `crates/sdk/felix-client/src/auth.rs`:

<!-- expect-end: } -->
<!-- expect: /// Two thirds of the way to `exp`, leaving the last third for retries. -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/auth.rs:392:395}}
```

Listing: A token is due for replacement two thirds of the way through the life it has left.

What to notice:

- `exp` comes from the token's own claim, read without verifying the signature, since all it does is time the refresh.
- The life is measured from now, not from when the token was issued, so a token handed to the client with five minutes left is refreshed after about three.
- A token already past `exp` is due at once.

### One retry

This is the arm of `Credentials::open` that handles a refused `Auth`, in `crates/sdk/felix-client/src/connection/handshake.rs`:

<!-- expect-end: } -->
<!-- expect: Err(err) if !retried && is_auth_refusal(&err) => { -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/connection/handshake.rs:148:157}}
```

Listing: A refused credential is dropped, and a different token is tried once.

What to notice:

- `is_auth_refusal` is true for `unauthenticated`, `forbidden` and a refusal with no code. A draining or overloaded broker's refusal does not reach this arm, so it never costs a provider call.
- `invalidate` names the refused token, because several streams can be refused at once and a late report must not throw away a token fetched since.
- `fresh == token` returns the first error, which means a provider with nothing new ends the attempt.
- `retried` is set once and never cleared, so the second refusal falls to the arm below, which returns it.

### Moving before the next request

This is in the publish stream's writer loop, in `crates/sdk/felix-client/src/publish/writer.rs`, just after it has taken the next request from its queue:

<!-- expect-end: } -->
<!-- expect: if let Some(renewal) = renewal.as_mut() -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/publish/writer.rs:281:292}}
```

Listing: A publish stream checks for a newer token before it sends, and moves if there is one.

What to notice:

- `renewal.due()` is only a clock comparison, cheap enough to test on every request, and it is true at most every five seconds.
- `newer_token` returns a token only when the provider's differs from the one this stream opened with.
- `resolve_pending!()` waits for the answers still owed on the old stream, and that wait is what keeps one publisher's batches in order across the move.
- `declared = None` forgets what the old stream had told the broker about itself, since the new stream starts with nothing agreed beyond its own `Auth`.

### The broker notes the end

From the broker's `authenticate`, in `services/felix-broker-service/src/serving/auth.rs`:

<!-- expect-end: revocable = revocable.ending_at(claims.exp.saturating_add(leeway)); -->
<!-- expect: // Everything the token opens ends at its `exp`, with the same leeway -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/auth.rs:377:384}}
```

Listing: Every verified token carries the time at which what it opened must end.

What to notice:

- `revocable` travels with the stream's authenticated context, and each long-lived piece of work on the stream (the control stream's read loop, a subscription's feeder, a cache watch) waits on it beside its own work.
- `TOKEN_LEEWAY_SECS` is 60.
- The other branch is for a lease token, a much shorter-lived token that a broker mints for whoever wins a lease key in a cache, with a leeway of 2 seconds.

## What goes wrong if you get this wrong

**Holding the token the client connected with.**
The connect succeeds, and everything works for fifteen minutes.
Then each new stream is refused, including every stream the client reopens after a broker restart, which means the failure arrives long after the mistake, often during an incident.

**Refreshing at the last moment.**
A refresh at `exp` leaves no room: after one slow answer from the control plane, streams open with a token the broker has already stopped accepting.
The exercise below removes the margin.

**Two refreshes at once.**
Two streams that each refreshed would spend the same refresh token.
The control plane treats a spent token presented again, outside a short grace window, as theft, so it ends the whole chain and your application has to sign in again.

**Streams that outlive their token.**
If a stream opened under a token lived on after the token ended, revoking a principal would stop nothing that was already running.

## Proving it

The provider's rules are unit tests in `crates/sdk/felix-client/src/auth/tests.rs`:

```sh
cargo test -p felix-client --lib auth::
```

`a_token_past_two_thirds_of_its_life_is_replaced` and `a_token_with_life_left_is_reused` pin when a fetch happens.
`overlapping_refreshes_share_one_call` starts several callers together and counts one fetch.
`a_failed_fetch_falls_back_to_a_token_that_is_still_valid` checks the fallback, and that the next call does not fetch again at once.

The refusal and the move are tested against a small broker inside the test process:

```sh
cargo test -p felix-client --lib connection::handshake::
cargo test -p felix-client --lib connection::renewal::
```

`a_stream_opened_after_the_token_expires_uses_a_fresh_one` expires the server's accepted token, then subscribes.
It expects the subscribe to succeed with the second token, after exactly two fetches.
`a_draining_or_overloaded_refusal_keeps_the_token` checks that such a refusal costs no fetch.
`a_publish_stream_writes_with_the_renewed_token` sends four publishes and swaps the token after two.
It expects the broker to have seen `old, old, new, new`.

On the broker, `a_waiter_wakes_when_its_token_ends`, in `services/felix-broker-service/src/serving/revocation/tests.rs`, checks that work waiting on a token is woken at the token's end with no revocation at all.

**Try breaking it.**
In `refresh_at`, in `auth.rs`, wait for the whole of the token's life:

```rust,broken
now + exp.saturating_sub(now).max(0)
```

Before you run it, predict which of the provider's rules still hold, and which one has lost its purpose.
Run the first command again.
One test fails, `refresh_is_due_two_thirds_through_the_remaining_life`:

```text
  left: 1900
 right: 1600
```

Every other test passes, because the provider still caches, still shares one fetch, and still falls back to a held token when a fetch fails.
But the fallback only helps while the held token is valid, and a refresh that starts at `exp` has no such time left.
Revert the change when you are done.

**What an operator would see.** In normal running you would see nothing, because tokens are still replaced, only a little late, and the broker's leeway hides it. On the first slow or failed refresh, clients would fail to open streams with an auth error, where the margin would have carried them through.

## Operating notes

### Give a long-running client a token provider

<div class="in-production">

**In production:** pass a token provider, not a fixed token, to any process that outlives one token. See [Authentication that lasts](https://docs.getfelix.dev/clients/resilient-clients/#authentication-that-lasts).

**Why:** A token lasts 15 minutes by default, and the broker checks it each time a stream authenticates, including the streams a reconnect opens. Rotating a refresh token inside the provider is safe, because the client calls it only when it needs a token and never runs two calls at once.

</div>

### Refresh from one place

<div class="in-production">

**In production:** refresh a principal's token from one place at a time, and store the replacement refresh token before the provider returns. See [Lifetime and refreshing](https://docs.getfelix.dev/clients/overview/#lifetime-and-refreshing).

**Why:** Refresh tokens rotate, and presenting a spent one again is treated as theft and ends the whole chain. The exception is a grace window of 30 seconds (`FELIX_REFRESH_REUSE_GRACE_SECONDS`) that covers a retry after a lost answer.

</div>

### Watch the revocation feed

<div class="in-production">

**In production:** alert on `time() - felix_revocation_feed_last_success_seconds`, and keep the control-plane members' clocks in sync. See [Revocation](https://docs.getfelix.dev/security/authentication/#revocation).

**Why:** Revocation fails open: a broker that cannot reach the feed accepts a revoked token until it expires, at most one token lifetime, and leaves open streams running. Cutoffs and issue times come from the control-plane members' clocks.

</div>

## Further reading

- [Authentication that lasts](https://docs.getfelix.dev/clients/resilient-clients/#authentication-that-lasts): a provider in each client language, and [what to do with a refused token](https://docs.getfelix.dev/clients/resilient-clients/#when-a-broker-rejects-the-token).
- [Getting a token](https://docs.getfelix.dev/clients/overview/#getting-a-token): the exchange and refresh calls, and their lifetimes.
- [Auth and TLS](https://docs.getfelix.dev/clients/auth-and-tls/): the settings each client takes, including a client certificate.
- [Authentication](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/auth.md), "Revoking a principal" and "When a credential expires": the broker's side in full.

## What comes next

So far, everything in this part has described the Rust client.
[One implementation, several bindings](bindings.md) shows how the Python, Node.js, C and C# clients get the same behaviour, the token provider included.
