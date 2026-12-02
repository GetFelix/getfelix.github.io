# The book's labs

A lab is the "Try it" section of a chapter: commands the reader runs against a
local Felix cluster, with the output they should see. Every command and every
sample output the chapter shows is included from this directory, and
`book/run_labs.py` runs the same commands against a real cluster and checks
the output. A Felix release that renames a flag or changes what it prints
fails the check, not a reader.

## Running the labs

This is the reader's setup. The book's introduction quotes it from
`setup.sh` (section "Running the labs"), and `run_labs.py` runs that file's
`build` and `context` steps, so the book and the checker cannot differ. The
copies below are for reading here; change `setup.sh` first, then them. You need a
felix checkout at the tag in `book/FELIX_REF`, its Rust toolchain, and `jq`.
Nothing runs in a container.

**Build once**, from the root of the felix checkout (a release build of the
broker, the cluster tool and the CLI):

```sh
cargo build --release -p felix-broker-service -p felix-cluster -p felixctl \
  --bin felix-broker --bin felix-cluster --bin felixctl
```

The binaries land in `<target directory>/release/`. Cargo reports the target
directory, so put them on `PATH` in every terminal you use:

```sh
export PATH="$(cargo metadata --no-deps --format-version 1 | jq -r .target_directory)/release:$PATH"
```

`felix-cluster` runs the `felix-broker` beside its own binary, which is why
all three are built together.

**Start a cluster** in one terminal and leave it running:

```sh
export FELIX_DURABLE_SEGMENT_BYTES=1048576 FELIX_DURABLE_PREALLOCATE=false
felix-cluster up --nodes 1
```

`felix-cluster up` starts an in-process control plane and the brokers on free
loopback ports, mints the credentials, creates tenant `t1`, namespace `ns`, a
durable stream `orders` (one shard, one copy) and a cache `users`, and holds
the cluster until Ctrl-C. It prints the control plane's URL, each broker's
client and metrics address, the shard owners, and the path of its session
file, `$TMPDIR/felix-cluster.json`, which holds the broker addresses, each
broker's generated certificate, a client token and an admin token. The
brokers keep their data under a temporary directory in `$TMPDIR`, which `up`
deletes when it stops. The two settings make each segment 1 MiB and turn off
preallocation; a default segment is 256 MiB and is reserved when it is
created. The brokers inherit both from `felix-cluster`'s environment.

**Point felixctl at it**, in a second terminal, from a directory of your
choice (the commands write two files there). These
are the commands from Felix's felixctl guide
(`docs-site/src/content/docs/getting-started/felixctl.md`), with the context
named `lab` and `--replace --use` so they can be rerun:

```sh
S=${TMPDIR:-/tmp}/felix-cluster.json
cat $(jq -r '.nodes[].cert_file' "$S") > brokers.pem
jq -r .client_token "$S" > token.jwt

felixctl context add lab --replace --use \
  --brokers "$(jq -r '[.nodes[].client_addr] | join(",")' "$S")" \
  --tenant "$(jq -r .tenant_id "$S")" \
  --namespace "$(jq -r .namespace "$S")" \
  --token-file token.jwt \
  --ca-file brokers.pem \
  --controlplane-url "$(jq -r .control_plane "$S")" \
  --controlplane-token "$(jq -r .admin_token "$S")"
```

The tokens last an hour. `up` rewrites the session file with fresh ones every
half hour; rerun these lines if a command stops authenticating.

**Stop and clean up**: Ctrl-C in the first terminal stops the brokers and
deletes their data. Then, in the directory the setup ran in:

```sh
felixctl context rm lab
rm brokers.pem token.jwt
```

Each lab expects a fresh cluster.

**Why not a standalone broker?** A broker with no node id still needs a
control plane (`FELIX_CONTROLPLANE_URL` is required) and a node token to read
its metadata (`docs-site/.../deployment/local.md`, "Running a broker by hand").
That token comes from the control plane's day-0 bootstrap: a token exchange
with an identity provider, or a development token from its bootstrap
listener. That is several more steps than `felix-cluster up`, which does all
of it. So every
lab uses `felix-cluster up`, with `--nodes 1` unless it needs more.

## Where the checker puts things

`book/run_labs.py` runs each lab with its own run directory under
`$BOOK_LABS_ROOT`, by default `/Volumes/External/felix-book-labs/<lab>-<pid>-<random>/`
(or the system temp directory if `/Volumes/External` does not exist):

- `tmp/`: `TMPDIR` for `felix-cluster`, so its session file and the brokers'
  data are here, not in the internal disk's temp directory;
- `work/`: where the steps run (`brokers.pem`, `token.jwt`);
- `felixctl/config.toml`: the run's own felixctl config (`FELIX_CLI_CONFIG`),
  so it never touches yours;
- `cluster.out` and `step-<name>.out`: the raw output.

The directory is deleted when the lab ends, however it ends; `--keep` keeps
it. Each cluster takes free ports, and nothing is shared between runs, so
several runs (several people writing labs) can work at once. The log of each
run is `felix-labs/<lab>-<pid>.log` in the system temp directory. Felix itself
builds into cargo's target directory (`CARGO_TARGET_DIR` if set).

## A lab's files

One directory per lab, `<chapter id>-<slug>/`, for example `1.1-first-stream/`:

- `steps.sh`: the commands, as bash, in named steps marked with mdBook
  anchors. Write each command exactly as the reader types it, assuming the
  setup above: the `lab` context is current, the binaries are on `PATH`.
- `lab.toml`: the lab's title, its chapter, the cluster it needs, and its
  steps in the order they run, each with the patterns its output must match.
- `sample/<step>.txt`: the output the chapter shows for that step, copied
  from a real run. The checker tests every pattern of the step against the
  sample too, so the sample cannot drift from what Felix prints.

From `1.1-first-stream/`:

```sh
# ANCHOR: subscribe
felixctl sub orders --from earliest --format offsets --count 5
# ANCHOR_END: subscribe

# ANCHOR: publish-live
felixctl pub orders 'order-4'
# ANCHOR_END: publish-live
```

```toml
title = "A first durable stream"
chapter = "part1/what-felix-is-for.md"
brokers = 1

[[step]]
name = "subscribe"
background = true          # keeps running while the next steps run
timeout = 30               # seconds; for a background step, until it is stopped
ready = 'order-3$'         # the next step waits for this in its output
expect = ['^0\t\d+\torder-1\n0\t\d+\torder-2\n0\t\d+\torder-3\n0\t\d+\torder-4$']

[[step]]
name = "publish-live"
expect = ['^published 1 to orders at offset \d+$']
```

The fields:

- `title`, `chapter` (path under `book/src/`), `brokers` (1 or 3, default 1).
- `cluster_args`: more arguments for `felix-cluster up`, such as
  `["--shards", "4", "--replication-factor", "3"]` or `["--stream", "events"]`.
  The chapter must tell the reader to add them.
- `env`: a table of `FELIX_*` settings for the brokers and the control
  plane, such as `{ FELIX_DURABLE_RETENTION_INTERVAL_SECONDS = "2" }`. The
  chapter must tell the reader to set the same, in its setup step.
- `rust`: the name of a program in `rust/src/bin/<name>.rs` (below).
- `[[step]]`: `name` (its anchor), `timeout` (default 30), `background`
  (default false), `ready` (a background step's pattern before the next step
  starts), `expect` (Python regular expressions, MULTILINE, that must each
  match). A foreground step must exit 0. A background step should end by
  itself (`--count`); otherwise the lab stops it at its timeout and checks
  what it printed.

The chapter's "Try it" section includes the steps and samples
(`book/chapter-template.md` shows how). Write patterns that pin what the
chapter says, and leave out what changes from run to run: offsets, ports,
broker numbers, timings. `check_excerpts.py` (in `book/check.sh`) fails an
included anchor that `steps.sh` lacks, a step with no anchor, and a lab whose
chapter does not include its `steps.sh`; `check_style.py` fails a chapter a
lab names that has no "Try it", or one whose "Try it" is not directly after
"How it works".

## Rust programs

`rust/` is one crate, `felix-book-labs`, with one program per lab that needs
one, `rust/src/bin/<name>.rs`, named in that lab's `rust` field. A cargo bin
name cannot contain a dot, so the program is named by the lab's slug
(`publish-through-any-broker`), not by its directory (`2.1-publish-through-any-broker`). The checker
builds it with `cargo build --release --manifest-path book/labs/rust/Cargo.toml --bin <name>`
and puts its release directory first on `PATH`, so a step runs it by name.
Its `felix-client` dependency is a path into `felix-src/`, the checkout at
the tag, and `Cargo.lock` starts from felix's own, so it builds against the
same versions. Pass the connection settings to it from the step: the
session file has the
broker addresses, the tenant and namespace, and the client token, and
`work/brokers.pem` is the CA bundle.

A reader builds the same program in a new crate of their own, with a git
dependency on felix at the tag:

```toml
[dependencies]
felix-client = { git = "https://github.com/GetFelix/felix", tag = "<the tag in book/FELIX_REF>" }
tokio = { version = "1", features = ["macros", "rt-multi-thread"] }
anyhow = "1"
```

`felix-client`'s manifest allows this: its own dependencies are
workspace-inherited or paths with versions inside felix's repository, which
cargo resolves from the git checkout. The chapter shows that dependency with
`{{felix_ref}}` for the tag.

## Writing a lab: what to know

- `felix-cluster up` places shards only while it starts. A stream or cache
  created afterwards with `felixctl stream create` is accepted by the control
  plane, but no broker is ever assigned to it, and a publish is refused with
  "shard is not assigned to any broker". So a lab uses `orders` and `users`,
  shaped with `--stream`, `--shards` and `--replication-factor`. It cannot
  show creating a stream, a namespace or a second stream, or a queue's group
  on a stream it made. For the same reason no move or drain progresses: a
  lab can ask for one and read its state, but the shard does not leave its
  broker.
- The tokens in the session file are narrow. The client token only publishes,
  subscribes and reads or writes caches in tenant `t1`: it lacks
  `group.manage`, `node.view` and `stream.trim`, so a lab cannot redrive or
  discard dead letters, view nodes or trim a stream with it. The admin token
  is for the control plane only (its audience is the control plane, so a
  broker refuses it), and it manages tenant `t1`, so a lab cannot create a
  tenant. `felix-cluster client-fixture` is another command: it writes a
  session file with a `group_operator_token` (and a trimmer and an inspector
  token), which a lab can use where it needs `group.manage`.
- `up` publishes one unkeyed `harness-probe` record while it starts, so it
  lands on shard 0 only (`probe_publish` in
  `crates/testing/felix-cluster/src/cluster/startup.rs`). A read from the
  start of shard 0 begins with it, and the other shards of a multi-shard
  stream start empty. (`await_every_shard_serving` writes one to each shard
  past 0, but only Felix's own tests call it.)
- `felix-cluster` creates `orders` with modulo routing, as `felixctl stream
  create` does by default, whatever the book says a new stream gets.
- A Raft shard's offsets do not start at 1 and can skip numbers: in 1.1 the
  first record a reader sees is at offset 2 and the next at 4. Do not pin
  offsets; show them in the sample, and say only that they rise.
- `felixctl topology` shows a shard of a fresh cluster in state `assigning`;
  explain that before a chapter shows it.
- Replication, a leader on another broker, failover and quorum need
  `brokers = 3` and `cluster_args = ["--replication-factor", "3"]`.
  `--replication-factor` above 1 makes the stream quorum-acknowledged.
- `felixctl sub` prints nothing until a record arrives, so a background
  subscriber's `ready` pattern is a record it reads, not a banner. To wait
  for live records, publish one first and read `--from earliest`.
- `context add` stores its file paths made absolute, so felixctl works from
  any directory once the context is saved.
