# Trusting a release

> How do you know the binary you run was built from the source you read?

*Terms used here:* [broker](../appendices/glossary.md#broker), [control plane](../appendices/glossary.md#control-plane).

## The short answer

For the Linux x86_64 server archive, you can check it yourself.
The archive is built to be **reproducible**: the same commit, built again with the same tools, gives the same bytes.
The release workflow builds it twice, on two runners, from two different directories, and publishes no release if the two sha256 sums differ.
You can run the same script on a clone of the tag and compare your sum with the published one.

The release also lists each server archive's sha256 in a file called `SHA256SUMS`, and signs that file with Sigstore.
That proves the file came from Felix's release workflow.
The rebuild proves the archive came from the source.

What goes into the build is checked too.
`cargo-deny` refuses dependencies from unknown sources, licences not on a list, and crates with known security advisories.
A crate Felix patched and copied into `vendor/` is tracked so that advisories still reach it.

## How it works

### Two builds and a comparison

A **reproducible build** is one whose output depends only on its inputs: the source, the toolchain and the build tools.
Most builds are not, because of details nobody chose:
A compiler writes the absolute path of each source file into panic messages and debug information.
`tar` records the owner and modification time of each file.
`gzip` records a file name and a time in its header.
Two honest builds of one commit then differ, and a user cannot tell an honest difference from a malicious one.

Felix's release builds the x86_64 archive with `scripts/build_server_archive.sh`.
The script removes each of those sources of difference:

- The toolchain is pinned. `rust-toolchain.toml` names channel `1.100.0`, and the release jobs install the same version. `scripts/check_workflow_toolchains.py` fails CI when a workflow asks for a different toolchain from the pin.
- Dependencies come from `Cargo.lock`, because cargo runs with `--locked`.
- `SOURCE_DATE_EPOCH` is set to the commit time, so the commit time is the only clock the build sees.
- `RUSTFLAGS` rewrites the checkout to `/build/felix`, the cargo home to `/build/cargo` and the Rust sysroot to `/build/rustc`, with `--remap-path-prefix`. `CFLAGS` does the same for C code with `-ffile-prefix-map`.
- The target directory is set inside the checkout, and `CARGO_INCREMENTAL` is unset, so no cache from another path is reused.
- The archive is written with sorted names, owner and group 0, the commit time as every mtime, and `gzip -n`, which leaves the name and time out of the header.

The script refuses to run when `CARGO_ENCODED_RUSTFLAGS` is set, because cargo would use it in place of those flags.
It prints the versions of `rustc`, `cc`, `ld`, `gzip` and `tar` it used.
The archive holds the `felix-broker` and `felix-controlplane` binaries, `README.md` and `LICENSE`.

Before it packages, the script runs `scripts/check_no_fault_injection.sh` on the broker.
That script fails if the binary contains the name `FELIX_PEER_PARTITION_FILE`, a test-only switch that makes a broker drop its peers.
[Fault injection](../part9/fault-injection.md), in Part 9, explains that switch.

The release workflow, `.github/workflows/release.yml`, runs the script in two jobs.
`linux-x86_64` checks out the tag at the workspace root.
`linux-x86_64-rebuild` checks it out at `rebuild/src`, a different path, so a path that leaks into a binary shows up as a difference.
Both jobs run on `ubuntu-24.04`, because the linker and C compiler are part of the output.
Neither uses a build cache.
A third job, `reproducible-check`, compares the two sums.
The job that publishes waits for it, and so does every package upload except the container images, which build and push on their own.

```mermaid
flowchart TD
    T[release tag] --> A[linux-x86_64<br/>build at workspace root]
    T --> B[linux-x86_64-rebuild<br/>build at rebuild/src]
    T --> C[linux-aarch64<br/>build once]
    A --> R{reproducible-check<br/>sha256 equal?}
    B --> R
    R -- no --> X[stop: no release, no packages]
    R -- yes --> S[server-release]
    C --> S
    S --> S1[SHA256SUMS over both archives]
    S1 --> S2[cosign sign-blob, then verify-blob]
    S2 --> P[GitHub release]
```

Only the x86_64 archive is checked this way.
The aarch64 archive is built once, and the container images are not reproducible yet.
Felix's threat model says so in its "Supply chain" section.

### Signing what was published

The `server-release` job writes one `SHA256SUMS` over both server archives and signs it with `cosign sign-blob`.
The signature is **keyless**.
cosign trades the workflow's GitHub OIDC identity for a short-lived certificate, and the signature is recorded in Sigstore's public Rekor log.
There is no private key to guard or rotate, and the certificate names the workflow that signed.
The job then checks its own work with `cosign verify-blob` against `release.yml`'s identity, and runs `sha256sum --check`.
It publishes `SHA256SUMS` and `SHA256SUMS.sigstore.json` beside the archives.

The signature says Felix's release workflow produced the list of sums, not what the workflow compiled.
The rebuild says this source, built with these tools, gives these bytes.
Together they tie the archive you downloaded to the tag you can read.

Each kind of artifact gets its own record:

| Artifact | What the workflow produces |
|---|---|
| Server archives (x86_64, aarch64) | `SHA256SUMS`, signed keyless into `SHA256SUMS.sigstore.json` |
| `felixctl` archives | A `.sha256` file per archive, not signed |
| Container images | A BuildKit provenance attestation (`mode=max`) and an SBOM attached to the image, and a keyless cosign signature on `image@digest` |
| crates.io, PyPI, npm, NuGet | Trusted publishing, where each is switched on: the registry trades the workflow's OIDC identity for a short-lived credential, so no token is stored |

An **SBOM**, a software bill of materials, lists the packages inside an image.
Felix produces one only for container images.
The images are signed by digest and never by tag, because a tag can be moved to point at another image.

### Choosing what goes in

A binary is only as trustworthy as the code it links.
Felix checks its dependencies with `cargo-deny`, configured in `deny.toml` at the repository root.
CI runs `task deny`, which installs `cargo-deny` version `0.19.0` and runs `cargo-deny check`.
`deny.toml` has four sections.

**`[sources]`.** Every crate must come from the crates.io index.
An unknown registry or any git dependency is refused.

**`[licenses]`.** Each dependency's licence must be on an allow list: Apache-2.0, MIT, the BSD licences, ISC, MPL-2.0 and a few more.
`AGPL-3.0-only` is on the list only because Felix's own server crates use it.
The file's comment says it would not be accepted from a third party without the same review.
`confidence-threshold = 0.8` sets how sure cargo-deny must be when it reads a licence file's text.
A separate check keeps the permissive crates from linking AGPL ones; [The code map](../part1/code-map.md) explains it.

**`[bans]`.** `wildcards = "deny"` refuses a dependency with a version of `*`.
`multiple-versions = "warn"` reports two versions of one crate without failing.

**`[advisories]`.** cargo-deny reads the RustSec advisory database.
A **RUSTSEC advisory** is an entry there that names a crate, the versions affected and, where one exists, a fixed version.
A dependency with an advisory fails the check.

### What happens when an advisory lands

There are two outcomes, and the changelog and `deny.toml` show both.

Usually, Felix moves to a fixed version or drops the crate.
The 0.8.0-preview.2 changelog updates `url` to 2.5.9 for RUSTSEC-2026-0592.
An earlier entry removed the control plane's Swagger UI, which also removed the `zip` build dependency behind RUSTSEC-2026-0367 and RUSTSEC-2026-0368.
A 0.6.0 preview replaced its YAML parser because the old one pulled in `unsafe-libyaml`, unmaintained under RUSTSEC-2024-0449.

When no fix exists, the advisory goes in `deny.toml`'s `ignore` list with a reason.
At this tag there are three, and all three are "unmaintained" advisories, which have no CVE and no known exploit.
RUSTSEC-2026-0249 covers `smartstring`, which reaches Felix through `casbin` and `rhai`, the crates that evaluate RBAC rules.
The comment above it records the dependency chain, why upgrading does not help, and when to drop the entry.
RUSTSEC-2026-0543 (`chrono`, through `object_store` and the control plane) and RUSTSEC-2026-0542 (`humantime`, through `object_store`) are tracked in issue #2731.
`SECURITY.md` treats these exceptions as known: a report that one is no longer needed is welcome as a normal issue.

### Why `vendor/` exists

Felix decodes Kafka requests with the `kafka-protocol` crate.
Fuzzing found two faults in version 0.18.0: a count from the client could make it reserve gigabytes from a tiny frame, and an offset delta could overflow.
Felix fixed both in a copy of the crate in `vendor/kafka-protocol/`, and the root `Cargo.toml` points `[patch.crates-io]` at it.
[Fuzzing and conformance](../part9/fuzzing-and-conformance.md), in Part 9, tells how the faults were found.

A patched copy has a cost.
It is a path crate, with no registry source, so cargo-deny never matches advisories against it.
A future advisory on `kafka-protocol` 0.18.0 would pass silently.

`vendor/VENDORED.toml` closes that gap.
It names each vendored crate, the upstream version it was taken from, and what the patch changes.
`task deny` runs `scripts/check_vendored.py --advisory-crate`.
The script first checks that the file agrees with the vendored manifest, the `[patch.crates-io]` entry and `Cargo.lock`.
It also checks that no standalone workspace, such as a demo, reaches the crate without its own patch entry, because the root `[patch]` does not apply across workspaces.
When those pass, it writes a throwaway crate that depends on each upstream version from crates.io.
`cargo-deny` then checks advisories against that crate, so an advisory on the upstream release still fails Felix's CI.

```mermaid
flowchart LR
    V[VENDORED.toml<br/>kafka-protocol 0.18.0] --> C[check_vendored.py<br/>agrees with manifest,<br/>patch and lockfile?]
    C --> D[throwaway crate<br/>kafka-protocol = 0.18.0<br/>from crates.io]
    D --> E[cargo-deny check advisories]
    E --> F{advisory on 0.18.0?}
    F -- yes --> G[CI fails]
```

### Lints and `unsafe`

The workspace sets its lints once, in `[workspace.lints]` of the root `Cargo.toml`, and each member opts in with `[lints] workspace = true`.
There are three.
`unreachable_pub` warns on a `pub` item nothing outside the crate can reach.
`clippy::mod_module_files` enforces `foo.rs` with `foo/` instead of `foo/mod.rs`.
`unexpected_cfgs` accepts `cfg(tokio_unstable)`, which the simulator uses.
`task lint` runs clippy with `-D warnings`, so each warning fails CI.
`clippy.toml` adds one more rule: `await-holding-invalid-types` forbids holding a `tracing` span guard across an `.await`.

There is no lint on `unsafe` itself.
Felix uses `unsafe` for system calls, mostly in `felix-storage`'s file I/O and locks, and throughout `felix-capi`, the C interface the Go and C# clients link.
Most blocks carry `// SAFETY:` comments that say why the call is sound, but no lint requires them.

### Reporting a vulnerability

`SECURITY.md` asks for reports through GitHub Security Advisories, not a public issue, pull request or discussion.
A public fix branch counts as disclosure too.
The targets are acknowledgement in 3 business days, an assessment in 10, and a fix or documented mitigation for a confirmed high-severity issue within 90 days.
The project calls these targets, not a contract.
Fixes land on `main` and ship in the next patch release of the current minor line, with no backports.
A compromise of the release, container or CI publishing path is in scope.

## The code

The last step of the build script writes the archive:

<!-- expect-end: -cf - "$name" | gzip -n -9 > "$out/$name.tar.gz" -->
<!-- expect: # Sorted names, fixed owner and mtime, GNU format (no pax timestamps), and no -->
```bash
{{#include ../../../felix-src/scripts/build_server_archive.sh:59:63}}
```

Listing: The archive is written with nothing in it that depends on the machine or the moment.

What to notice:

- `--sort=name` fixes the order of entries. Without it, `tar` takes the order the file system returns.
- `--format=gnu` avoids the pax format, which adds timestamps of its own.
- `--mtime` uses `SOURCE_DATE_EPOCH`, the commit time, so rebuilding next year gives the same bytes.
- `gzip -n` leaves out the name and time gzip would otherwise put in its header.

The comparison that gates the release, from `reproducible-check`:

<!-- expect-end: fi -->
<!-- expect: - name: Compare sha256 -->
```yaml
{{#include ../../../felix-src/.github/workflows/release.yml:282:295}}
```

Listing: Two sums from two builds; any difference stops the release.

What to notice:

- The check compares whole-archive sums, not individual binaries. A difference anywhere, even in the `README.md` entry's metadata, stops the release.
- If a new runner image rolled out between the two jobs, the log shows it next to the mismatch.
- `server-release` lists this job in its `needs`, so a mismatch means no signing and no GitHub release.

Where crates may come from, in `deny.toml`:

<!-- expect-end: allow-git = [] -->
<!-- expect: [sources] -->
```toml
{{#include ../../../felix-src/deny.toml:74:78}}
```

Listing: Only the crates.io index is allowed, and no git dependency is.

What to notice:

- An empty `allow-git` means a `git = "..."` dependency fails CI, even one pinned to a commit.
- A patched crate does not need a git dependency. It is a path crate under `vendor/`, which is why it needs the tracking file.

The check that a vendored crate is tracked, in `scripts/check_vendored.py`:

<!-- expect-end: f"{TRACKING.relative_to(REPO_ROOT)}, so no advisory can match it." -->
<!-- expect: for name, spec in sorted(patches.items()): -->
```python
{{#include ../../../felix-src/scripts/check_vendored.py:44:50}}
```

Listing: Every `[patch.crates-io]` entry that points into `vendor/` must be listed in `VENDORED.toml`.

What to notice:

- The check starts from the patch table, not from the tracking file. A crate patched in and never listed is the case it exists to catch.
- Only paths that start with `vendor/` count. A patch pointing anywhere else would not be checked.

## What goes wrong if you get this wrong

Without the rebuild, the signed `SHA256SUMS` proves only that Felix's workflow published the file.
A compromised runner, a poisoned cache or a tampered action could build something other than the tag, and the signature would cover it.
With two builds on two runners and no shared cache, an attacker has to change both builds the same way.
Anyone who rebuilds on their own machine is a third, independent build.

Without the vendored-crate check, the patched `kafka-protocol` is invisible to the advisory database.
Felix would keep shipping a crate with a published vulnerability, and every check would pass.
The same is true when someone re-vendors a newer release and forgets to update `VENDORED.toml`: advisories would be checked against the wrong version.

## Proving it

The checks run as commands, not cargo tests.
From a felix checkout:

```sh
python3 scripts/check_vendored.py
python3 scripts/check_workflow_toolchains.py
task deny
```

The first prints `Vendored-crate check passed: kafka-protocol 0.18.0.`
`task deny` needs network access for the advisory database and installs `cargo-deny`.
The reproducibility check is the `reproducible-check` job in each release run; the next section shows how to repeat it.

**Try breaking it.**
Remove the `kafka-protocol` entry from `vendor/VENDORED.toml`, as if someone had decided the tracking file was redundant:

```toml,broken
# (the [[crate]] block for kafka-protocol, deleted)
```

The `[patch.crates-io]` entry and the vendored copy are unchanged, so the build still uses the patched crate.
Before you run it, predict whether the script notices anything, given that it has no entries left to compare.

Run `python3 scripts/check_vendored.py` again.
It fails with exit status 1:

```text
Vendored-crate check FAILED:

  - kafka-protocol: patched in from vendor/kafka-protocol but not listed in vendor/VENDORED.toml, so no advisory can match it.
```

The loop in [the last listing](#listing-8-5-4) starts from the patch table, so an empty tracking file is a failure and not an empty pass.
Revert the change when you are done.

**What an operator would see.** Nothing, if the check were missing.
The release would build and pass `cargo-deny`, and an advisory against `kafka-protocol` 0.18.0 would never show up in Felix's CI.

## Operating notes

### Rebuild a release you plan to run

<div class="in-production">

**In production:** clone the tag, run `scripts/build_server_archive.sh <tag> out` on Ubuntu 24.04 with `rustup`, `build-essential`, `cmake` and GNU tar, and check the result against the release's `SHA256SUMS`. Keep `CARGO_HOME` and the toolchain outside the checkout. See [Reproduce it](https://docs.getfelix.dev/security/reproducible-builds/#reproduce-it).

**Why:** The rebuild lets you compare the archive with the source instead of trusting that the published archive came from it. A different linker or C compiler version can change the bytes, so compare the tool versions in the release's build log with your own before you suspect the archive.

</div>

### Know what is not covered

<div class="in-production">

**In production:** treat the aarch64 server archive and the container images as signed but not reproducible. For images, verify the cosign signature and pin by digest. See [Supply chain](https://docs.getfelix.dev/security/threat-model/#supply-chain).

**Why:** The threat model says only the x86_64 archive is built twice and compared, and the other artifacts are not covered yet.

</div>

## Further reading

- [Reproduce a release](https://docs.getfelix.dev/security/reproducible-builds/): the steps, and what to check when the sums differ.
- [Threat model](https://docs.getfelix.dev/security/threat-model/#supply-chain): what the supply-chain protections cover and what they do not.
- [`build_server_archive.sh`](https://github.com/GetFelix/felix/blob/{{felix_ref}}/scripts/build_server_archive.sh) and [`release.yml`](https://github.com/GetFelix/felix/blob/{{felix_ref}}/.github/workflows/release.yml): the build and the jobs around it.
- [`deny.toml`](https://github.com/GetFelix/felix/blob/{{felix_ref}}/deny.toml) and [`VENDORED.toml`](https://github.com/GetFelix/felix/blob/{{felix_ref}}/vendor/VENDORED.toml): the dependency policy and its recorded exceptions.
- [`SECURITY.md`](https://github.com/GetFelix/felix/blob/{{felix_ref}}/SECURITY.md): how to report a vulnerability, and what is in scope.

## What comes next

This ends Part 8.
Its protections all rest on code that behaves as described.
Part 9, [How Felix knows it works](../part9/index.md), covers how Felix tests that: simulation, injected faults, TLA+ models, history checking, fuzzing and conformance, and performance measurement.
