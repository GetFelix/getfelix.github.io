# K. Labs

Every chapter's "Try it" section, with the cluster it needs and what it drives the cluster with.
Each lab is checked against a real cluster at the release this edition describes, so its commands and outputs are the ones Felix prints.

Before the first lab, build Felix's binaries and learn to start a cluster, as [Running the labs](../introduction.md#running-the-labs) explains.
In short, from the root of a felix checkout:

```sh
{{#include ../../labs/setup.sh:build}}
{{#include ../../labs/setup.sh:path}}
```

Then start a cluster in one terminal and leave it running:

```sh
{{#include ../../labs/setup.sh:up}}
```

And point `felixctl` at it from a second terminal:

```sh
{{#include ../../labs/setup.sh:context}}
```

A lab that needs three brokers says so, and gives the flags to add.
Each lab starts from a fresh cluster: press Ctrl-C to stop the cluster between labs, and start it again.

{{felix_index labs}}
