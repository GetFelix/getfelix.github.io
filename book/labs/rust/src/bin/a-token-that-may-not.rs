//! Lab 8.1: a one-broker cluster with two streams and an RBAC administrator.
//!
//! `felix-cluster up` creates one stream, and its session file holds no token
//! that may write RBAC rules. This program starts the same kind of cluster
//! through the harness's library, with streams `orders` and `payments`, and
//! writes the rule writer's control-plane token to `rbac.jwt`.
//!
//! It runs the `felix-broker` it finds beside or above its own binary.

use anyhow::Result;
use felix_cluster::{Cluster, ClusterConfig, StreamSpec, session};

#[tokio::main]
async fn main() -> Result<()> {
    let cluster = Cluster::start(ClusterConfig {
        nodes: 1,
        streams: vec![StreamSpec::new("orders", 1), StreamSpec::new("payments", 1)],
        ..Default::default()
    })
    .await?;

    let session = cluster.session();
    let path = session::default_path();
    session.write(&path)?;
    // rbac.view, rbac.policy.manage and rbac.assignment.manage on tenant t1.
    std::fs::write("rbac.jwt", cluster.credentials().rbac_admin_token())?;
    std::fs::write("host.pid", std::process::id().to_string())?;

    println!("control plane  {}", session.control_plane);
    println!("session        {}", path.display());
    println!("RBAC token     rbac.jwt");
    println!("holding the cluster. press Ctrl-C to tear it down.");

    tokio::signal::ctrl_c().await?;
    println!("tearing down...");
    session.remove_if_ours(&path);
    std::fs::remove_file("host.pid")?;
    std::fs::remove_file("rbac.jwt")?;
    cluster.shutdown().await;
    Ok(())
}
