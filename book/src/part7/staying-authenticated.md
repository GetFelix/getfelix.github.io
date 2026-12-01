# Staying authenticated

> How does a client that runs for weeks keep working when its token lasts fifteen minutes?

*Terms used here:* [tenant](../appendices/glossary.md#tenant), [control stream](../appendices/glossary.md#control-stream), [event stream](../appendices/glossary.md#event-stream), [cluster client](../appendices/glossary.md#cluster-client), [entry broker](../appendices/glossary.md#entry-broker), [error code](../appendices/glossary.md#error-code), [retry class](../appendices/glossary.md#retry-class).

## The short answer

A client presents a token every time it opens a stream, and a token is short-lived.
So the client does not hold a token.
It holds a **token provider**, something it can ask for the current one, and it asks each time a stream is about to authenticate.
The usual provider replaces its token two thirds of the way through the token's life.

A broker ends every stream when the token that opened it expires.
A stream that carries writes therefore moves itself onto a new stream, under the new token, before that happens.
A subscription cannot move itself, so it ends with the code `revoked`, and the application subscribes again from its last offset.
A client certificate has no provider: when it expires, the broker closes the connection.

## How it works

### What a client presents

A client proves who it is in up to two ways.

A **token** is a signed statement, issued by the control plane, that names a tenant and a principal and lists what that principal may do.
Each fact in it is a **claim**.
One claim, `exp`, is the time the token stops being valid: its **expiry**.
A token lasts 900 seconds by default.
*Part 8* covers what the other claims mean and how a broker authorizes with them.

[Negotiation, not versions](../part4/negotiation-not-versions.md) showed that `Auth` is the first message on every control stream, and that it carries the token.
The broker checks the token there, once for that stream.
So a token is bound to a stream, not to a connection, and a client that opens streams all day presents a token all day.

A **client certificate** is the second way, and it is optional.
A broker started with `FELIX_TLS_CLIENT_CA` asks every client for one in the TLS handshake, on top of the token.
It is checked once, when the connection opens.

The client has nothing else.
A token is short-lived on purpose, so that a leaked one is useless within minutes.
The cost is that a long-running process needs a new one every few minutes, for as long as it runs.

### Where a token comes from

The Rust client takes its token in one of two settings.
`auth_token` is a fixed string, for a process that will not outlive it.
`token_provider` is an object with one job: return the token to present now.
When both are set, the provider wins.

A provider returns a token and nothing else.
It may read a file that a sidecar keeps fresh, call a secrets service, or run the control plane's refresh flow.
That flow has two calls.
An **exchange** trades a token from the organisation's identity provider for a Felix token and a **refresh token**, a longer-lived secret that lasts 30 days by default.
A **refresh** trades the refresh token for a new Felix token, and for a replacement refresh token.
A refresh token works once, so the provider must store the replacement before it returns.

The client ships one provider, `RefreshingToken`, which wraps a fetch function and adds the caching:

| Rule | Why |
| --- | --- |
| It fetches on first use, not at start | An idle client makes no calls |
| It fetches again once two thirds of the token's life has passed | The last third is left for retries |
| It never runs two fetches at once. Callers that arrive together wait on one | Two refreshes racing would each spend the same refresh token |
| A failed fetch returns the held token, if that is still valid, and tries again five seconds later | An outage of the token source shorter than the last third costs nothing |
| A fetch that takes longer than 30 seconds fails its callers, and keeps running | A late answer is still used, and the fetch is not started twice |

The client reads `exp` from the token to time the refresh, without verifying anything.
The broker does the real check.
A token with no readable `exp` is kept until a broker refuses it.

There is no timer.
`RefreshingToken` checks the clock when it is asked, and it is asked when a stream is about to authenticate.

### A broker ends what a token opened

A broker checks a token when a stream authenticates.
It also remembers when that token ends.

```mermaid
flowchart LR
    A["stream authenticates<br/>with a token"] --> E["broker notes the end:<br/>exp plus 60 seconds,<br/>or the certificate's notAfter<br/>if that is sooner"]
    E --> W{"the end passes, or the<br/>principal is revoked"}
    W --> C["control stream:<br/>error revoked, then closed"]
    W --> S["subscription or watch:<br/>error revoked as its last frame"]
```

<p class="figure-caption">No stream outlives the credential that opened it. An expiry and a revocation end a stream the same way.</p>

Every stream a token opened ends at the token's `exp`, plus 60 seconds.
The 60 seconds is the **leeway**: the allowance for clock difference under which the broker accepted the token in the first place.
On a connection with a client certificate, a stream also ends at the certificate's `notAfter`, the last moment the certificate is valid, if that comes first.

The broker ends the stream with the error code `revoked`.
On a control stream it sends the error and closes the stream.
On a subscription's event stream, `revoked` is the last frame, one of the endings [Event and ack frames](../part4/event-and-ack-frames.md#where-a-clients-error-comes-from) listed.

**Revocation** is the same ending, ordered by a person.
An administrator revokes a principal, or removes a rule that granted it something.
The control plane records a cutoff time, and brokers learn it from a feed they poll every two seconds by default.
From then on a token of that principal issued at or before the cutoff is refused, and every stream such a token opened ends with `revoked`.
A token minted after the cutoff is accepted, if the control plane will still mint one.

The broker's own clock decides when a credential has ended.
It waits on the wall clock, and checks again when it wakes, so a suspended host or a stepped clock moves the end with it.

### Moving a stream to a new token

A stream authenticates once.
The broker refuses a second `Auth` on it, so a stream cannot be given a new token.
A long-lived stream has to be replaced.

For the streams that carry writes, the client does this itself.
A publish stream and a cache stream are pooled and reused for as long as the client runs.
Before each request, such a stream asks whether a check is due, which it is at most every five seconds.
If one is due, it asks the provider for the current token.
When the answer differs from the token the stream opened with, the stream moves.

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

Three details keep the move safe.

- **Order.** The writer settles every publish in flight on the old stream first. It then waits, for up to five seconds, for the broker to end the old stream. A write sent without an acknowledgement is therefore applied before anything on the new one.
- **Failure.** A move never fails the stream. If the new stream cannot be opened, or the broker refuses the new token, the old stream stays in use and the next check tries again.
- **Cost.** A check waits at most one second for the provider. A provider that is down is not asked again for about half a minute.

The move also protects a forwarded write.
[Brokers talking to brokers](../part4/brokers-talking-to-brokers.md#a-forwarded-publish) showed that an entry broker forwards the client's own token, and that the leader verifies it again.
A stream still open on an expired token would have its forwarded writes refused by the leader.

Only a stream with a request to send makes the check.
An idle stream asks nothing, and the broker ends it at its token's end like any other.

### Subscriptions end, and are opened again

A subscription has no request path to hang a check on.
Its event stream only receives.
So a subscription lives no longer than the token it was opened with: until that token's `exp` plus the leeway.

When that moment comes, the broker delivers what it has queued and ends the event stream with `revoked`.
The Rust client returns that error from the subscription's next read.
It does not resubscribe by itself.
[Subscribing across brokers](subscribing-across-brokers.md) covers the endings the cluster client does follow, a lag report and a lost connection, and `revoked` is not one of them: its retry class is `fatal`.

So an application that reads for longer than a token lasts handles this ending itself.
It subscribes again from the offset after the last record it handled.
The new subscription's stream authenticates with whatever the provider returns now, which is a newer token.
On a durable stream nothing is lost, because the resumed subscription starts where the old one stopped.

The client cannot tell an expiry from a revocation by the code.
It learns which it was from what happens next.
After an expiry the provider has a newer token and the new stream opens.
After a revocation the control plane refuses the refresh, or the broker refuses the new token.

### When a broker refuses a token

A token can be refused at `Auth` although the client thought it valid.
The usual cause is clock difference: the client's clock says the token has a minute left, and the broker's says it ended.
The 60 seconds of leeway covers most of that, and one retry covers the rest.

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

The retry needs a new stream, because the broker closes a stream after a failed `Auth`.
If the provider returns the same token, there is nothing new to try, and the refusal is returned.
A fixed `auth_token` is always that case.

The failure reaches the application as an `AuthError`, which says which side failed.
Either the broker refused the credential, or the provider could not produce one.
The cluster client's retry loop treats both as final for that call, on every broker.
The reason is the refresh token: each provider call can spend one, so a loop of retries would be a loop of rotations.
The next operation asks the provider again.
[Unknown outcomes and retries](unknown-outcomes.md) covers the retry classes that loop works from.

### Many connections, one provider

[The cluster client](the-cluster-client.md) keeps a connection to each broker it uses, and each connection has several streams.
All of them share one set of credentials, and so one provider.
A token fetched for one stream is the token every other stream opens with, until it is due.
After a broker restart, a client reopens many streams at once.
They wait on a single fetch and share its answer.

### The certificate

A client certificate has none of this machinery.
The client is given a TLS configuration when it is built, and that configuration holds the certificate.

The broker closes a client connection at its certificate's `notAfter`, with the QUIC close code 2 and the reason `credential expired`.
Every stream on the connection has already ended by then, by the rule above.
A reconnect under the same configuration presents the same certificate, and fails in the handshake.
So an application whose certificates are shorter-lived than its process builds a new client with the renewed certificate before the old one's `notAfter`.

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

- `exp` comes from the token's own claim, read without verifying the signature. It only times the refresh.
- The life is measured from now, not from when the token was issued. A token handed to the client with five minutes left is refreshed after about three.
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
- `invalidate` names the refused token. Several streams can be refused at once, and a late report must not throw away a token fetched since.
- `fresh == token` returns the first error. A provider with nothing new ends the attempt.
- `retried` is set once and never cleared. The second refusal falls to the arm below, which returns it.

### Moving before the next request

This is in the publish stream's writer loop, in `crates/sdk/felix-client/src/publish/writer.rs`, just after it has taken the next request from its queue:

<!-- expect-end: } -->
<!-- expect: if let Some(renewal) = renewal.as_mut() -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/publish/writer.rs:281:292}}
```

Listing: A publish stream checks for a newer token before it sends, and moves if there is one.

What to notice:

- `renewal.due()` is a clock comparison. It is cheap enough to test on every request, and true at most every five seconds.
- `newer_token` returns a token only when the provider's differs from the one this stream opened with.
- `resolve_pending!()` waits for the answers still owed on the old stream. That is what keeps one publisher's batches in order across the move.
- `declared = None` forgets what the old stream had told the broker about itself. The new stream starts with nothing agreed beyond its own `Auth`.

### The broker notes the end

From the broker's `authenticate`, in `services/felix-broker-service/src/serving/auth.rs`:

<!-- expect-end: revocable = revocable.ending_at(claims.exp.saturating_add(leeway)); -->
<!-- expect: // Everything the token opens ends at its `exp`, with the same leeway -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/auth.rs:377:384}}
```

Listing: Every verified token carries the time at which what it opened must end.

`revocable` travels with the stream's authenticated context.
Each long-lived piece of work on the stream waits on it beside its own work: the control stream's read loop, a subscription's feeder, a cache watch.
`TOKEN_LEEWAY_SECS` is 60.
The other branch is for a lease token, a much shorter-lived token that a cache hands out, with a leeway of its own.

## What goes wrong if you get this wrong

**Holding the token the client connected with.**
The connect succeeds, and everything works for fifteen minutes.
Then each new stream is refused: the next subscription, the next cache request, and every stream the client reopens after a broker restart.
The failure arrives long after the mistake, usually during an incident that restarted a broker.

**Refreshing at the last moment.**
A refresh at `exp` leaves no room.
One slow answer from the control plane, and streams open with a token the broker has already stopped accepting.
The exercise below removes the margin.

**Two refreshes at once.**
A refresh token works once.
Two streams that each refreshed would spend the same one, and the control plane treats a spent token presented again, outside a short grace window, as theft.
It then ends the whole chain, and the application has to sign in again.

**Streams that outlive their token.**
If a stream opened under a token lived on after the token ended, revoking a principal would stop nothing that was already running.
A leaked token would be good for as long as its holder kept a stream open.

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

`a_stream_opened_after_the_token_expires_uses_a_fresh_one` expires the server's accepted token and subscribes.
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

Every other test passes.
The provider still caches, still shares one fetch, and still falls back to a held token when a fetch fails.
But the fallback only helps while the held token is valid, and a refresh that starts at `exp` has no such time left.
Revert the change when you are done.

**What an operator would see.** In normal running, nothing: tokens are replaced, a little late, and the broker's leeway hides it. On the first slow or failed refresh, clients would fail to open streams with an auth error, where the margin would have carried them through.

## Operating notes

Felix's production advice on this chapter's topics, kept here so it does not interrupt the explanation.

### Give a long-running client a token provider

<div class="in-production">

**In production:** pass a token provider, not a fixed token, to any process that outlives one token. See [Authentication that lasts](https://docs.getfelix.dev/clients/resilient-clients/#authentication-that-lasts).

**Why:** A token lasts 15 minutes by default, and the broker checks it each time a stream authenticates, including the streams a reconnect opens. The client calls the provider only when it needs a token, and never runs two calls at once, so rotating a refresh token inside it is safe.

</div>

### Refresh from one place

<div class="in-production">

**In production:** refresh a principal's token from one place at a time, and store the replacement refresh token before the provider returns. See [Lifetime and refreshing](https://docs.getfelix.dev/clients/overview/#lifetime-and-refreshing).

**Why:** Refresh tokens rotate. Presenting a spent one again is treated as theft and ends the whole chain, apart from a grace window of 30 seconds (`FELIX_REFRESH_REUSE_GRACE_SECONDS`) that covers a retry after a lost answer.

</div>

### Watch the revocation feed

<div class="in-production">

**In production:** alert on `time() - felix_revocation_feed_last_success_seconds`, and keep the control-plane members' clocks in sync. See [Revocation](https://docs.getfelix.dev/security/authentication/#revocation).

**Why:** Revocation fails open. A broker that cannot reach the feed accepts a revoked token until it expires, at most one token lifetime, and leaves open streams running. Cutoffs and issue times come from the control-plane members' clocks.

</div>

## Further reading

- [Authentication that lasts](https://docs.getfelix.dev/clients/resilient-clients/#authentication-that-lasts): a provider in each client language, and [what to do with a refused token](https://docs.getfelix.dev/clients/resilient-clients/#when-a-broker-rejects-the-token).
- [Getting a token](https://docs.getfelix.dev/clients/overview/#getting-a-token): the exchange and refresh calls, and their lifetimes.
- [Auth and TLS](https://docs.getfelix.dev/clients/auth-and-tls/): the settings each client takes, including a client certificate.
- [Authentication](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/auth.md), "Revoking a principal" and "When a credential expires": the broker's side in full.

## What comes next

Everything in this part so far described the Rust client.
[One implementation, several bindings](bindings.md) shows how the Python, TypeScript, C# and C clients get the same behaviour, the token provider included.
