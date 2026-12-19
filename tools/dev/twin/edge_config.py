#!/usr/bin/env python3
"""Render the twin edge's Traefik config from the same files the Cloudflare stack reads.

The weights come from infra/live/global/30-traffic/terraform.tfvars.json and the hostname from
gitops/global/values.yaml, so a weight change is made exactly as in production (edit the tfvars
file) and the edge follows within seconds (Traefik watches the output file).

Cloudflare behaviour it reproduces:
  - random steering by pool weight; a 0-weight cell gets no traffic (it is drained)
  - cookie affinity (__cflb, Secure, SameSite=Lax): a user's reads stay on the cell of their writes
  - the /healthz/cell monitor with the app hostname as Host header; an unhealthy cell leaves the
    rotation, and when every weighted cell is down the fallback cell takes everything
  - Full (strict) TLS to the origin, verified against the twin's origin CA
  - admin-<cloud> hosts that go straight to one cell, behind Access (access_standin.py)
  - metrics.<domain>, the central receiver's write path only, behind Access
  - cp.<domain>, the control plane's dashboard and (under /api) its API, behind Access
  - prom.<domain>, the central Prometheus's query path only, behind Access: what a runner outside
    both clouds gates a drill or a ring promotion on
Differences, on purpose: the monitor runs every 10 s instead of 60 s and from one place instead of
two regions, so drills finish in seconds.

    python3 edge_config.py <repo> <out.yaml> [--weights aws=0,gcp=100]
--weights stands for `terraform apply -var`: an evacuation applies a step without changing the reviewed file.
Output is JSON, which Traefik's file provider reads as YAML.
"""
import json
import re
import sys
from pathlib import Path

CELLS = {"aws": "cb-aws-local", "gcp": "cb-gcp-local"}
FALLBACK = "gcp"  # var.fallback_cell default in 30-traffic/variables.tf


def load(repo: Path, override: dict[str, int] | None = None) -> tuple[str, dict[str, int]]:
    values = (repo / "gitops/global/values.yaml").read_text()
    domain = re.search(r"^domain:\s*(\S+)", values, re.M).group(1)
    weights = override or json.loads((repo / "infra/live/global/30-traffic/terraform.tfvars.json").read_text())["weights"]
    # The same three rules as variable "weights" in 30-traffic: a file Terraform would reject must
    # not quietly work in the twin.
    if set(weights) != set(CELLS):
        sys.exit(f"weights need exactly the keys {sorted(CELLS)}, got {sorted(weights)}")
    if sum(weights.values()) != 100:
        sys.exit(f"weights must sum to 100, got {sum(weights.values())}")
    if any(w != 0 and w < 10 for w in weights.values()):
        sys.exit("each cell must be 0 (drained) or >= 10 (warm floor)")
    return domain, weights


def render(domain: str, weights: dict[str, int]) -> dict:
    host = f"app.{domain}"
    services = {
        f"cell-{cloud}": {
            "loadBalancer": {
                "servers": [{"url": f"https://cell-{cloud}:443"}],
                "passHostHeader": True,
                "serversTransport": "origin",
                "healthCheck": {
                    "path": "/healthz/cell",
                    "hostname": host,
                    "interval": "10s",
                    "timeout": "5s",
                },
            }
        }
        for cloud in CELLS
    }
    weighted = [{"name": f"cell-{c}", "weight": w} for c, w in sorted(weights.items()) if w > 0]
    services["weighted"] = {
        "weighted": {
            "services": weighted,
            "sticky": {
                "cookie": {"name": "__cflb", "secure": True, "httpOnly": True, "sameSite": "lax"}
            },
            "healthCheck": {},  # report down when every weighted cell is down, so failover kicks in
        }
    }
    # Cloudflare's fallback pool takes traffic whatever its health says. With a health check here, one
    # missed probe on the last cell standing left the edge answering 503 by itself for 10 seconds.
    services["fallback"] = {
        "loadBalancer": {k: v for k, v in services[f"cell-{FALLBACK}"]["loadBalancer"].items() if k != "healthCheck"}
    }
    services["app"] = {"failover": {"service": "weighted", "fallback": "fallback"}}
    routers = {
        "app": {
            "rule": f"Host(`{host}`)",
            "entryPoints": ["websecure"],
            "service": "app",
            "tls": {},
        }
    }
    transports = {"origin": {"serverName": host, "rootCAs": ["/pki/ca.crt"]}}
    for cloud in CELLS:  # proxied straight to one origin, never through the load balancer
        admin = f"admin-{cloud}.{domain}"
        routers[f"admin-{cloud}"] = {
            "rule": f"Host(`{admin}`)",
            "entryPoints": ["websecure"],
            "middlewares": ["access"],
            "service": f"admin-{cloud}",
            "tls": {},
        }
        services[f"admin-{cloud}"] = {
            "loadBalancer": {
                "servers": [{"url": f"https://cell-{cloud}:443"}],
                "passHostHeader": True,
                "serversTransport": f"admin-{cloud}",
            }
        }
        transports[f"admin-{cloud}"] = {"serverName": admin, "rootCAs": ["/pki/ca.crt"]}
    routers["metrics"] = {
        "rule": f"Host(`metrics.{domain}`) && Path(`/api/v1/write`)",
        "entryPoints": ["websecure"],
        "middlewares": ["access"],
        "service": "central-prometheus",
        "tls": {},
    }
    services["central-prometheus"] = {"loadBalancer": {"servers": [{"url": "http://twin-prometheus:9090"}]}}
    routers["cp"] = {
        "rule": f"Host(`cp.{domain}`)",
        "entryPoints": ["websecure"],
        "middlewares": ["access"],
        "service": "cp-dashboard",
        "tls": {},
    }
    routers["cp-api"] = {
        "rule": f"Host(`cp.{domain}`) && PathPrefix(`/api`)",
        "entryPoints": ["websecure"],
        "middlewares": ["access", "cp-api-prefix"],
        "service": "cp-api",
        "tls": {},
    }
    routers["prom"] = {
        "rule": f"Host(`prom.{domain}`) && Path(`/api/v1/query`)",
        "entryPoints": ["websecure"],
        "middlewares": ["access"],
        "service": "central-prometheus",
        "tls": {},
    }
    services["cp-dashboard"] = {"loadBalancer": {"servers": [{"url": "http://twin-dashboard:3001"}]}}
    services["cp-api"] = {"loadBalancer": {"servers": [{"url": "http://control-plane-api:8010"}]}}
    return {
        "http": {
            "routers": routers,
            "middlewares": {
                "access": {
                    "forwardAuth": {
                        "address": "http://twin-access:443/auth",
                        "authResponseHeaders": ["Cf-Access-Jwt-Assertion"],
                    }
                },
                "cp-api-prefix": {"stripPrefix": {"prefixes": ["/api"]}},
            },
            "services": services,
            "serversTransports": transports,
        },
        "tls": {
            "certificates": [
                {"certFile": "/pki/edge.crt", "keyFile": "/pki/edge.key"},
                {"certFile": "/pki/edge-admin.crt", "keyFile": "/pki/edge-admin.key"},
                {"certFile": "/pki/edge-metrics.crt", "keyFile": "/pki/edge-metrics.key"},
                {"certFile": "/pki/edge-cp.crt", "keyFile": "/pki/edge-cp.key"},
                {"certFile": "/pki/edge-prom.crt", "keyFile": "/pki/edge-prom.key"},
            ],
        },
    }


def main() -> None:
    repo, out = Path(sys.argv[1]), Path(sys.argv[2])
    override = None
    if len(sys.argv) > 4 and sys.argv[3] == "--weights":
        override = {cell: int(share) for cell, share in (pair.split("=") for pair in sys.argv[4].split(","))}
    domain, weights = load(repo, override)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(render(domain, weights), indent=2) + "\n")
    tmp.replace(out)  # atomic: Traefik never reads a half-written file
    print(f"edge: app.{domain} " + " ".join(f"{c}={w}" for c, w in sorted(weights.items())))


if __name__ == "__main__":
    main()
