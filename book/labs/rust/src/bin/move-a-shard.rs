//! Lab 5.9: a three-broker cluster that can move shards.
//!
//! `felix-cluster up` places shards while it starts and then stops, and its
//! session file holds no token that may move or drain. This program starts the
//! same kind of cluster through the harness's library, leaves the placement
//! loop running, and writes a session file whose control-plane token is an
//! operator's.
//!
//! It runs the `felix-broker` it finds beside or above its own binary.

use std::time::Duration;

use anyhow::Result;
use felix_cluster::{Cluster, ClusterConfig, StreamSpec, session};
use tracing_subscriber::filter::{LevelFilter, Targets};
use tracing_subscriber::prelude::*;

/// The control plane's placement loop, which logs every step it writes.
const PLACEMENT: &str = "felix_controlplane_service::cluster::placement::reconciler";

#[tokio::main]
async fn main() -> Result<()> {
    let lines = tracing_subscriber::fmt::layer()
        .without_time()
        .with_target(false)
        .with_ansi(false);
    tracing_subscriber::registry()
        .with(lines)
        .with(Targets::new().with_target(PLACEMENT, LevelFilter::INFO))
        .init();

    let cluster = Cluster::start(ClusterConfig {
        nodes: 3,
        streams: vec![StreamSpec::quorum("orders", 3, 2)],
        ..Default::default()
    })
    .await?;
    // The control plane's placement loop, as a deployment runs it.
    cluster.run_placement(Duration::from_millis(500));

    let mut session = cluster.session();
    // node.manage and node.view on the whole cluster.
    session.admin_token = cluster.credentials().operator_token();
    let path = session::default_path();
    session.write(&path)?;
    std::fs::write("host.pid", std::process::id().to_string())?;

    println!("control plane  {}", session.control_plane);
    for node in &session.nodes {
        println!("{}       {}", node.node_id, node.client_addr);
    }
    println!("session        {}", path.display());
    println!("holding the cluster. press Ctrl-C to tear it down.");

    tokio::signal::ctrl_c().await?;
    println!("tearing down...");
    session.remove_if_ours(&path);
    std::fs::remove_file("host.pid")?;
    cluster.shutdown().await;
    Ok(())
}
