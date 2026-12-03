# Encryption and keys

> What is encrypted, with which keys, and who holds them?

*Terms used here:* [ALPN](../appendices/glossary.md#alpn), [control plane](../appendices/glossary.md#control-plane), [tenant](../appendices/glossary.md#tenant), [token](../appendices/glossary.md#token), [lease token](../appendices/glossary.md#lease-token), [segment](../appendices/glossary.md#segment), [snapshot](../appendices/glossary.md#snapshot).

## The short answer

Felix encrypts traffic, but not what it writes to disk.
Every client connection and every link between brokers is TLS, whatever you configure, while the control plane's API and Raft ports are plain unless you give them certificates.
Most certificates and keys are PEM files, re-read every 30 seconds, so a renewal needs no restart.
On disk, a broker's segments and the control plane's Raft store are plaintext, and the Raft store holds every tenant's private signing key.
That is why you have to protect three things above the rest: the data directories, the internal CA's key, and the files that hold secrets.
We have designs for wrapping the signing keys and for signing records, and have built neither at this release.

## How it works

### What each listener encrypts, by default

You can't assume that because one port is protected the next one is.
A broker has up to four listeners and a control-plane member up to three, each with its own settings, and they don't all start in the same state:

| Listener | Encrypted by default? | What turns on full protection |
| --- | --- | --- |
| Client QUIC | Always: QUIC cannot run without TLS 1.3 | `FELIX_TLS_CERT`, `FELIX_TLS_KEY`, and `FELIX_TLS_REQUIRE_CERT=true` |
| Kafka | Yes, when the listener is on | The same certificate. `FELIX_KAFKA_TLS=false` turns TLS off |
| MQTT | Yes, when the listener is on | The same certificate. `FELIX_MQTT_TLS=false` turns TLS off |
| Broker internal | Always, but unauthenticated | `FELIX_INTERNAL_TLS_CERT`, `_KEY` and `_CA` for mutual TLS |
| Control-plane API | No: plain HTTP | `FELIX_CONTROLPLANE_TLS_CERT` and `_KEY` |
| Control-plane Raft | No: plain HTTP with a shared peer token | `FELIX_RAFT_TLS_CERT`, `_KEY` and `_CA` |
| Control-plane bootstrap | No | `FELIX_BOOTSTRAP_TLS_CERT`, `_KEY` and `_CLIENT_CA` |

`FELIX_KAFKA_TLS` and `FELIX_MQTT_TLS` default to `true`.
If you set only part of a two or three file setting from that table, you believe the listener is using it.
So Felix doesn't read a partial set as "TLS off": every such setting refuses one at startup, with an error that names the variables.

```mermaid
flowchart LR
    C["client"] -->|"QUIC, TLS 1.3, felix/1"| Q["client listener"]
    K["Kafka or MQTT client"] -->|"TLS 1.2 or 1.3"| KM["Kafka and MQTT listeners"]
    subgraph broker
      Q
      KM
      I["internal listener"]
    end
    O["other broker"] <-->|"QUIC, felix-internal/1,<br/>mutual TLS when configured"| I
    broker -->|"HTTPS when configured"| API["control-plane API"]
    API --- R["Raft port, between members"]
```

<p class="figure-caption">The listeners and what protects each link. The links into the broker are encrypted by default. The links to and between control-plane members are encrypted only when given certificates.</p>

### The client listeners share one certificate

The QUIC, Kafka and MQTT listeners present the same certificate.
Felix builds it once and hands every client listener the same certificate source, which means a renewal reaches all three at the same handshake.

The certificate to worry about is the one you didn't configure.
With `FELIX_TLS_CERT` and `FELIX_TLS_KEY` set, the broker serves those files, but without them it generates a self-signed certificate for `localhost` at every start, and logs a warning.
No client can verify that certificate unless it was handed that exact one, so a client that connects anyway sends its token to whoever answers.
For development, `FELIX_TLS_CERT_EXPORT` writes the generated certificate to a file that a client can trust.
To rule the generated one out, `FELIX_TLS_REQUIRE_CERT=true` makes a broker refuse to start without real files.

QUIC uses TLS 1.3 only.
On the Kafka and MQTT listeners we also allow TLS 1.2, because Kafka clients and device firmware still use it.
On QUIC, the client and broker agree on the `felix/1` ALPN, as [A connection](../part7/a-connection.md) showed.
The internal listener asks for `felix-internal/1`, so a client that dials the wrong port fails in the handshake.

`FELIX_TLS_CLIENT_CA` makes the client listeners ask for a client certificate as well, chained to that bundle.
`FELIX_TLS_CLIENT_CERT_BIND_SUBJECT=true` then requires the certificate to be issued to the token's subject.
What a client may do once the broker knows who it is belongs to [Tokens and RBAC](tokens-and-rbac.md).

### Between brokers, and between control-plane members

An encrypted link can still have anyone at the other end.
The internal listener always runs TLS, but without certificates each broker generates its own and the dialling broker accepts any certificate, so anything that reaches the port is treated as a broker.
We don't let a broker join a cluster like that by accident: it refuses to start in that state unless `FELIX_INTERNAL_ALLOW_UNAUTHENTICATED=true` says the network alone is the boundary.
With the three `FELIX_INTERNAL_TLS_*` settings, the link is mutual TLS, as [Trust inside the cluster](trust-inside-the-cluster.md) showed.

The control plane is the other way round.
Its API is plain HTTP until `FELIX_CONTROLPLANE_TLS_CERT` and `FELIX_CONTROLPLANE_TLS_KEY` are set, and it says so at startup.
Once they are, brokers reach it on an `https://` `FELIX_CONTROLPLANE_URL`, trusting `FELIX_CONTROLPLANE_CA` beside the public roots.
A broker refuses `FELIX_CONTROLPLANE_CA` with an `http://` URL, because the CA would never be used.

On the Raft port between control-plane members, a member won't start without one of two credentials, as [Trust inside the cluster](trust-inside-the-cluster.md#the-peer-token-and-why-it-is-not-enough) showed.
The stronger is mutual TLS, with a certificate per member.
The weaker is a shared peer token, `FELIX_RAFT_PEER_TOKEN`, at least 32 characters long, and without the TLS settings both the token and every Raft entry cross the network in cleartext.
For a throwaway local group, `FELIX_RAFT_INSECURE_PEERS=true` starts a member with neither.

### Certificate reload

A renewal can leave a missing, half written or invalid file where a good certificate used to be, and peers would refuse a bad certificate at every handshake.
So a reload checks before it swaps.
Every certificate in this chapter is a pair of PEM files, a chain with its leaf first and a private key.
A service checks its files every 30 seconds.
When the certificate has changed, the new one is checked and then used for the next handshake, while connections already open keep the certificate they started with.

```mermaid
flowchart TD
    T["every 30 seconds"] --> R["read the certificate file"]
    R -->|"unchanged"| T
    R -->|"missing or half written"| W["warn, keep the current one"] --> T
    R -->|"changed"| V{"valid now? key matches?<br/>passes this listener's checks?"}
    V -->|"no"| E["log it, keep the current one"] --> T
    V -->|"yes"| S["swap in: the next handshake uses it"] --> T
```

<p class="figure-caption">One reload. A bad file never replaces a good certificate.</p>

How much gets checked depends on the listener.
Every listener refuses a certificate that is not valid yet or has expired, and a key that does not match the certificate.
A broker's internal certificate must also verify against `FELIX_INTERNAL_TLS_CA`.
On the control plane, a rotated certificate must also cover every DNS name and IP address the current one does, since peers may be dialling any of them.
A Raft member's certificate must also name the same member and not be revoked.
In each case, keeping the current certificate when the new one fails is what keeps the listener reachable.

CA bundles are another matter.
The control plane re-reads its CA bundles too, but a broker reads `FELIX_TLS_CLIENT_CA` and `FELIX_INTERNAL_TLS_CA` once, at start.
If you are rolling out a new root, it reaches a broker only through a restart.

A resumed TLS session carries the client identity it started with, so a rotated or revoked client certificate would go on being accepted.
For that reason, when clients must present certificates, we have the client listeners turn off TLS session resumption.

<div class="in-production">

**In production:** we recommend rotating a certificate by writing the new pair to temporary files and renaming them over the old paths. See [Rotating credentials](https://docs.getfelix.dev/security/hardening/#rotating-credentials).

**Why:** The files are re-read every 30 s and the next handshake uses them, with no restart. With a rename, a check never reads half a file. The new certificate must also be valid now by the local clock, so leave some slack before `notBefore`.

</div>

### Token signing keys

A client's token is signed with its tenant's Ed25519 key, as [Tokens and RBAC](tokens-and-rbac.md) showed, so where the private half lives matters.
The control plane generates each key as a 32-byte random seed, signs with it, and keeps it in its Raft store.
We let only the public halves leave the control plane, so a broker holds no tenant's private key.

Brokers do hold one key.
A [lease token](../part6/caches.md) is minted by a broker, so every broker reads the same lease key file, `FELIX_LEASE_TOKEN_KEY_FILE`.
It holds one base64 Ed25519 seed per line, where the first signs and every line verifies.
Because the file is read once at start, a lease key rotates in three restarts: add the new seed last, move it first, then remove the old one.
A lease token lives at most 300 seconds unless `FELIX_LEASE_TOKEN_MAX_TTL_SECONDS` says otherwise, which bounds the wait before the last step.

### What is on disk, and what is not encrypted

Anyone who reads one control-plane member's store can mint any token for any tenant, cluster scope included.
That is possible because at this release Felix encrypts nothing at rest.
There is no encryption code in its storage crates, and its own threat model lists "No encryption at rest" as open.

A broker's `FELIX_DURABLE_STORAGE_DIR` holds its segments, in plaintext.
Each record carries a CRC-32, which catches a torn write but proves nothing about who wrote it.

The metadata store lives in a control-plane member's `FELIX_RAFT_DATA_DIR`.
The seed of every tenant's current, staged and previous signing keys is inside the commands that stored it.
So the seeds sit in the Raft log entries until they are purged, in every snapshot, in any whole-store export, and in any backup of the directory.

We have decided how to change both the readable seeds and the unproven authorship, in two design documents, each marked "decided, not built".
In [tenant key custody](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/tenant-key-custody-design.md), seeds are stored wrapped under a key-encryption key and used only by designated signer members.
In [producer signatures](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/producer-signatures-design.md), a producer signs its batches with a key no broker holds, so a reader can tell forged records from real ones.
Neither exists in the code at this release.

<div class="in-production">

**In production:** we recommend encrypting the volumes that hold `FELIX_DURABLE_STORAGE_DIR` and `FELIX_RAFT_DATA_DIR` with filesystem or block encryption. See [Disks](https://docs.getfelix.dev/security/hardening/#disks).

**Why:** Felix does not encrypt at rest, and the Raft store holds every tenant's signing keys, so treat its volume and its backups like a key store.

</div>

### Secrets in configuration

A secret passed as an environment variable can show up in a process listing.
So we have Felix read secrets from files where it can, and from environment variables where it must.
The file form exists so a secret can arrive as a mounted Kubernetes Secret instead.

| Secret | How it is supplied |
| --- | --- |
| Certificate private keys | PEM files, named by `*_KEY` variables |
| A broker's node token | `FELIX_NODE_TOKEN_FILE`, re-read every 30 seconds, or `FELIX_NODE_TOKEN` |
| A broker's refresh token | `FELIX_NODE_REFRESH_TOKEN_FILE` only. A value is refused, since refreshing writes a replacement back |
| The lease key | `FELIX_LEASE_TOKEN_KEY_FILE` |
| The Raft peer token | `FELIX_RAFT_PEER_TOKEN`, with `_NEXT` and `_PREVIOUS` during a rotation |
| The bootstrap token | `FELIX_BOOTSTRAP_TOKEN`, with `FELIX_BOOTSTRAP_TOKEN_PREVIOUS` during a rotation |
| The operator token | Never. Members hold only its SHA-256 digest, `FELIX_OPERATOR_TOKEN_SHA256` |

We have the Helm chart create none of these: every value that holds a secret names an `existingSecret` the operator made.
The chart mounts the broker's credential Secret as a file and points `FELIX_NODE_TOKEN_FILE` at it, and passes the peer and bootstrap tokens as variables read from their Secrets.
Certificates come from `kubernetes.io/tls` Secrets, as cert-manager writes them, while broker internal certificates come from cert-manager's CSI driver, one per pod.
Every TLS setting in the chart is off by default.

## The code

### One server config for Kafka and MQTT, with or without client certificates

<!-- expect-end: .with_cert_resolver(Arc::clone(&self.resolver)), -->
<!-- expect: fn rustls_config( -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/tls.rs:183:206}}
```

Listing: The client listeners' TLS config, in `services/felix-broker-service/src/serving/tls.rs`.

What to notice:

- `resolver` is the shared certificate source, and with configured files it is the reloading identity, so every listener built from it sees a rotation together.
- The QUIC listener calls this with TLS 1.3 alone, and the Kafka and MQTT listeners with every version.
- With client certificates required, both session tickets and the session cache are turned off, for the resumption reason above.

### The validity check on a rotated certificate

<!-- expect-end: the certificate expired at -->
<!-- expect: let now = crate::clock::unix_now().as_secs() as i64; -->
```rust
{{#include ../../../felix-src/crates/server/felix-common/src/tls/rotation.rs:22:32}}
```

Listing: Part of `refusal`, which every reloaded certificate passes before it is used.

What to notice:

- The clock is the local one, so a certificate issued a moment ago on a machine whose clock is ahead can be refused here until this clock catches up.
- A `Some` is a reason to refuse, which the caller logs before carrying on with the certificate it has.

### The control plane says when its API is plain

<!-- expect-end: FELIX_CONTROLPLANE_TLS_KEY, or terminate TLS in front of it -->
<!-- expect: if api_tls.is_none() { -->
```rust
{{#include ../../../felix-src/services/felix-controlplane-service/src/server.rs:213:219}}
```

Listing: The startup warning when the control-plane API has no certificate.

According to the warning, what crosses the network in the clear is brokers' node tokens, token exchange and the tenants' public keys.
It offers you two fixes, a certificate on the API or a proxy in front of it that ends TLS.

### A token from a file or a variable

<!-- expect-end: .unwrap_or_default()), -->
<!-- expect: fn controlplane_token_from_env() -> std::io::Result<String> { -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/config/env.rs:611:630}}
```

Listing: How a broker reads its node token at startup.

What to notice:

- When both are set, the file wins.
- A blank value counts as no credential at all, which makes a templated `FELIX_NODE_TOKEN=` harmless.
- The error names the variable and the path, never the contents.

## What goes wrong if you get this wrong

If you serve the generated certificate, a client either cannot verify it and fails, or is configured to skip verification.
In the second case, anyone who can answer on the broker's address receives every client's token.

A reload that served whatever was on disk would let an expired certificate fail every handshake.
On the internal port a broker would be cut off from its peers, and on the Raft port a member from its group.

On a plain Raft port the peer token crosses the network with every request, and anyone who reads it can speak to the group as a member.

It is easy to think of a backup as just data, but a copy of `FELIX_RAFT_DATA_DIR` is a copy of every tenant's signing keys.
Encrypting the live volume does not protect a backup copied elsewhere.

### What an operator must protect, and what losing it costs

| Asset | If it leaks | If it is destroyed |
| --- | --- | --- |
| A control-plane member's data directory, or a backup or export of it | Anyone can mint any token for any tenant. Recovery is rotating every tenant's key | The other members still hold the store. The tenants' private keys exist nowhere outside the members |
| A broker's data directory | Every record on it is readable | The broker's copies of its shards are lost, and are copied again from the other members of each group, as [Snapshots and catching up](../part5/snapshots-and-catching-up.md) showed |
| The internal CA's private key | Anyone can issue a certificate the brokers accept as a broker | No new broker certificate can be issued. A new root reaches brokers only through restarts |
| The Raft CA's private key | Anyone can issue a certificate the members accept as a member | As above, for control-plane members |
| The lease key file | Anyone can mint lease tokens, though a broker still refuses one that carries a wildcard, a long life or another tenant | Running brokers keep the keys they read at start. A broker that restarts refuses to start until a new key file is rolled out |
| A broker's node token | The holder acts as that broker toward the control plane, until the token expires | The broker cannot reach the control plane until it gets a new one |

## Proving it

The reload rules are tested in `felix-common`, which needs its `tls` feature:

```sh
cargo test -p felix-common --features tls --lib tls::
```

`reload_swaps_in_a_rotated_certificate_and_only_reports_a_change`, `a_failed_reload_keeps_the_current_identity` and `a_rotated_certificate_that_is_expired_or_drops_a_name_is_refused` are the three halves of the reload diagram.
`a_key_for_another_certificate_is_refused_without_printing_it` checks that an error never prints key bytes.

For the broker's client certificate we have end to end tests, over a real QUIC handshake in one process:

```sh
cargo test -p felix-broker-service --lib serving::tls::
cargo test -p felix-broker-service --lib config::tests::
```

`a_rotated_certificate_is_served_on_the_next_handshake` swaps the files and connects again, and `requiring_a_certificate_refuses_the_generated_one`, `defaults_are_tls_on_and_advertise_the_bind_address` and `a_cluster_member_without_peer_mtls_is_refused_unless_opted_out` pin the defaults in the table at the top.

**Try breaking it.**
In `crates/server/felix-common/src/tls/rotation.rs`, give the expiry check a century of grace, as if to allow for clock skew:

```rust,broken
if now > validity.not_after.timestamp() + 100 * 365 * 86_400 {
```

Before you run it, predict which tests fail.
Does any test that loads a certificate at startup notice?

Run the `felix-common` command again.
One test fails: `a_rotated_certificate_that_is_expired_or_drops_a_name_is_refused`.
Its first case writes a certificate that expired at the start of 2020 over the files, with the same names.
The reload now accepts it, and the test's `expect_err("refused")` panics with `refused: true`.
The other cases still pass, because a dropped name is refused by a check further down.
Revert the change when you are done.

With that change in a running broker, a renewal job that wrote an old certificate by mistake would be taken without a word.
The broker would serve it at the next handshake, and every client and peer would refuse the connection.

## Operating notes

### Turn on TLS for the control-plane API

<div class="in-production">

**In production:** we recommend setting `FELIX_CONTROLPLANE_TLS_CERT` and `FELIX_CONTROLPLANE_TLS_KEY` on the control plane, an `https://` `FELIX_CONTROLPLANE_URL` on every broker, and `FELIX_CONTROLPLANE_CA` when the certificate comes from a private CA. See [Certificates and TLS](https://docs.getfelix.dev/security/hardening/#certificates-and-tls).

**Why:** Without it, node tokens, token exchange and tenant JWKS cross the network unencrypted.

</div>

### Use one CA per job

<div class="in-production">

**In production:** we recommend separate CAs for client certificates, broker internal certificates, and control-plane Raft certificates. See [Certificates and TLS](https://docs.getfelix.dev/security/hardening/#certificates-and-tls).

**Why:** Any certificate from the internal CA is treated as a broker, so neither the internal CA nor the Raft CA should issue anything else.

</div>

### Keep secret files to the service user

<div class="in-production">

**In production:** we recommend making private keys, `FELIX_NODE_TOKEN_FILE`, `FELIX_NODE_REFRESH_TOKEN_FILE` and the lease key file readable by the service user only. See [Disks](https://docs.getfelix.dev/security/hardening/#disks).

**Why:** These files are credentials in their own right, and Felix's threat model says to protect them like the signing keys.

</div>

## Further reading

- [Hardening a deployment](https://docs.getfelix.dev/security/hardening/): every setting in this chapter, the rotation table, and the network exposure of each port.
- [Threat model](https://docs.getfelix.dev/security/threat-model/), "Disks": what Felix does and does not protect on disk.
- [Tenant signing-key custody](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/tenant-key-custody-design.md): the decided design for wrapping the seeds.
- [Producer signatures on records](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/producer-signatures-design.md): the decided design for records a broker cannot forge.

## What comes next

Every key in this chapter protects Felix from the network, from a disk, or from another tenant, and none of them says whether the binary holding them is the one Felix released.
[Trusting a release](trusting-a-release.md) covers how to check that.
