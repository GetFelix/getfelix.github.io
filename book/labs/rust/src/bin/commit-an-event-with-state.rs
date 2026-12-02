//! Commit an order's event together with its state on the stream `orders`,
//! read the state back, make two conditional commits from one read, and retry
//! a refused one.
//!
//! Usage: commit-an-event-with-state BROKER place|read|race|retry
//!
//! Reads token.jwt and brokers.pem from the current directory.

use anyhow::{Context, Result};
use felix_client::{
    Client, ClientConfig, CommitOp, ConditionalWrite, quic_client_config, root_store_from_pem_file,
};

const TENANT: &str = "t1";
const NAMESPACE: &str = "ns";
const STREAM: &str = "orders";
const ORDER: &str = "order-42";

/// One commit: the event "order-42 STATUS", the order's new status, and the
/// removal of the cart it came from.
fn change(status: &str) -> Vec<CommitOp> {
    vec![
        CommitOp::publish(STREAM, format!("{ORDER} {status}")),
        CommitOp::put(STREAM, ORDER, status.to_string()),
        CommitOp::delete(STREAM, "cart-42"),
    ]
}

#[tokio::main]
async fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [broker, verb] = args.as_slice() else {
        anyhow::bail!("usage: BROKER place|read|race|retry");
    };
    let roots = root_store_from_pem_file("brokers.pem")?;
    let mut config =
        ClientConfig::from_env_or_yaml(quic_client_config(Some(roots.into()), false)?, None)?;
    config.auth_tenant_id = Some(TENANT.to_string());
    config.auth_token = Some(std::fs::read_to_string("token.jwt")?.trim().to_string());
    let client = Client::connect(&[broker.parse().context("broker")?], "localhost", config).await?;

    // The entity key, ORDER, picks the shard for commits and state reads.
    let read = || client.state_get(TENANT, NAMESPACE, STREAM, ORDER.as_bytes(), ORDER);
    let commit_if = |status: &str, expected: u64| {
        client.commit_if(TENANT, NAMESPACE, ORDER.as_bytes(), change(status), expected)
    };
    let show = |n: Option<u64>| n.map_or("none".to_string(), |n| n.to_string());

    match verb.as_str() {
        "place" => {
            let receipt = client
                .commit(TENANT, NAMESPACE, ORDER.as_bytes(), change("placed"))
                .await?;
            println!("committed \"{ORDER} placed\" at offset {}", receipt.offset);
        }
        "read" => {
            let state = read().await?;
            let value = state.value.as_deref().map(String::from_utf8_lossy);
            println!(
                "{ORDER} = {}, version {}, as_of {}",
                value.as_deref().unwrap_or("none"),
                show(state.version),
                show(state.as_of),
            );
        }
        "race" => {
            // Two writers act on the same read: both expect the next commit
            // to land right after the last one they saw.
            let as_of = read().await?.as_of.context("place the order first")?;
            let expected = as_of + 1;
            println!("both writers read as_of {as_of}, and expect offset {expected}");
            for status in ["paid", "cancelled"] {
                let answer = commit_if(status, expected).await?;
                println!("{status}: {}", describe(&answer));
            }
        }
        "retry" => {
            // A refused writer reads again and expects as_of + 1, then tries
            // the offset the refusal named.
            let as_of = read().await?.as_of.context("place the order first")?;
            let expected = as_of + 1;
            let answer = commit_if("shipped", expected).await?;
            println!("expecting offset {expected}: {}", describe(&answer));
            if let ConditionalWrite::Refused { tail } = answer {
                let answer = commit_if("shipped", tail).await?;
                println!("expecting offset {tail}: {}", describe(&answer));
            }
        }
        other => anyhow::bail!("unknown verb {other}"),
    }
    Ok(())
}

fn describe(answer: &ConditionalWrite) -> String {
    match *answer {
        ConditionalWrite::Written { offset } => format!("written at offset {offset}"),
        ConditionalWrite::Refused { tail } => format!("refused, the shard's next offset is {tail}"),
    }
}
