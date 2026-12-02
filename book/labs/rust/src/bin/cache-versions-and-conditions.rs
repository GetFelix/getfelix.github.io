//! Read a cache key with its version, and write it under a condition.
//!
//! Usage: cache-versions-and-conditions COMMAND CACHE KEY [VALUE [VERSION]]
//!
//! Commands:
//!   get             print the key's version and value, or say it is absent
//!   put-if-version  put VALUE only if the key holds VERSION
//!   put-if-absent   put VALUE only if the key has no live value
//!
//! The connection comes from three files in the current directory: lab.conf
//! (tenant, namespace and the broker addresses, one per line), token.jwt and
//! brokers.pem.

use std::net::SocketAddr;

use anyhow::{Context, Result, bail};
use felix_client::{CacheCondition, CacheConditionResult, Client, ClientConfig, quic_client_config, root_store_from_pem_file};

#[tokio::main]
async fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [command, cache, key, rest @ ..] = args.as_slice() else {
        bail!("usage: COMMAND CACHE KEY [VALUE [VERSION]]");
    };

    let conf = std::fs::read_to_string("lab.conf").context("read lab.conf")?;
    let mut lines = conf.lines();
    let tenant = lines.next().context("lab.conf: tenant")?.to_string();
    let namespace = lines.next().context("lab.conf: namespace")?.to_string();
    let brokers = lines
        .map(|line| line.parse::<SocketAddr>().context("broker address"))
        .collect::<Result<Vec<_>>>()?;
    let token = std::fs::read_to_string("token.jwt")?.trim().to_string();
    let roots = root_store_from_pem_file("brokers.pem")?;

    let mut config = ClientConfig::from_env_or_yaml(quic_client_config(Some(roots.into()), false)?, None)?;
    config.auth_tenant_id = Some(tenant.clone());
    config.auth_token = Some(token);
    let client = Client::connect(&brokers, "localhost", config).await?;

    match (command.as_str(), rest) {
        ("get", []) => match client.cache_get_versioned(&tenant, &namespace, cache, key).await? {
            Some(found) => println!("version {}, value {}", found.version, String::from_utf8_lossy(&found.value)),
            None => println!("{cache}/{key} is absent"),
        },
        ("put-if-version", [value, version]) => {
            let condition = CacheCondition::Version(version.parse().context("VERSION")?);
            let result = client
                .cache_put_if(&tenant, &namespace, cache, key, value.clone().into_bytes().into(), None, condition)
                .await?;
            report(result);
        }
        ("put-if-absent", [value]) => {
            let result = client
                .cache_put_if(&tenant, &namespace, cache, key, value.clone().into_bytes().into(), None, CacheCondition::Absent)
                .await?;
            report(result);
        }
        _ => bail!("usage: get | put-if-version VALUE VERSION | put-if-absent VALUE"),
    }
    Ok(())
}

fn report(result: CacheConditionResult) {
    let version = result.version.map_or("none".to_string(), |v| v.to_string());
    if result.applied {
        println!("written, version {version}");
    } else {
        println!("refused, current version {version}");
    }
}
