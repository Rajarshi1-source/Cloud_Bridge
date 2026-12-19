# CloudBridge

The same Spring Boot services on AWS and GCP, from one Terraform codebase, with Cloudflare splitting traffic 70/30. On top of that sits the part most multi-cloud setups skip: proof. CloudBridge checks that the two clouds still match, that the smaller one can really take all the traffic, and which one costs less per request.

> **Where this stands.** Everything marked "twin" below has run on the local two-cell twin, on one machine. **Nothing has run on a real cloud account yet, so there's no live link and no real bill behind any number.** Every figure is labelled with where it was measured. Week 8 isn't built. See [What's built and what isn't](#whats-built-and-what-isnt).

| Measured on the twin | Result | Where |
|---|---|---|
| Latest evacuation drill, AWS to GCP | All traffic on GCP after 469 s (three gated steps), held 10 minutes, back in 308 s. **0 of 7,449 client requests failed** | [report](docs/drills/2026-12-19-aws-to-gcp-twin.md) |
| Parity: a chart version changed in one cell | Score falls to 0.842 in CI and 0.914 live, and the check fails | [runbook](docs/runbooks/local-twin.md) |
| Evacuation into a failing cell | Aborted at 50/50 with burn 155, and the edge returned to 70/30 | `twin.sh drill-checks` |
| A broken release reaching the canary | Stopped 86 s into its first pause, by the canary pod's own error rate. 7 of 7,140 requests failed | [runbook](docs/runbooks/local-twin.md) |
| Capacity held at p95 < 300 ms | AWS cell 40 RPS, GCP cell 20 RPS (lower bounds; they don't compare the clouds) | [scaling.md](docs/scaling.md) |

## Screenshots

From the running twin (`twin.sh screenshots`), so they show recorded data.

| | |
|---|---|
| ![Overview: both cells' health with the configured and observed split](docs/images/dashboard-overview.png) **Overview:** configured split against the observed one | ![Drill report with its measured shift time and errors](docs/images/dashboard-drill.png) **Drill report:** shift time, errors, each step |
| ![Parity score and its checks](docs/images/dashboard-parity.png) **Parity:** the score and each check | ![Weight history with the source of each change](docs/images/dashboard-traffic.png) **Traffic:** every weight change and who made it |
| ![Grafana multi-cloud overview](docs/images/grafana-overview.png) **Grafana:** golden signals per cell | ![Cost page saying what isn't measured yet](docs/images/dashboard-cost.png) **Cost:** says "no measurement yet" rather than inventing one |

## Architecture

Solid lines are built. Dashed lines marked "Week 8" are not.

```mermaid
flowchart TB
  users([Users]) --> cf

  subgraph edge[Cloudflare]
    cf[Load Balancer<br/>pool weights 70/30, cookie affinity<br/>/healthz/cell monitor]
    access[Access<br/>service tokens and allowed people]
  end

  cf -->|70%| aws_gw
  cf -->|30%| gcp_gw

  subgraph aws[AWS cell: EKS, or k3s on EC2]
    aws_gw[api-gateway] --> aws_order[order-service] --> aws_inv[inventory-service]
    aws_order --> aws_db[(Postgres 18)]
    aws_inv --> aws_db
    aws_inv --> aws_cache[(Valkey 9)]
    aws_argo[Argo CD and Rollouts]
    aws_agent[Prometheus agent<br/>OpenCost, optional]
  end

  subgraph gcp[GCP cell: GKE, or k3s on GCE. The canary ring]
    gcp_gw[api-gateway] --> gcp_order[order-service] --> gcp_inv[inventory-service]
    gcp_order --> gcp_db[(Postgres 18)]
    gcp_inv --> gcp_db
    gcp_inv --> gcp_cache[(Valkey 9)]
    gcp_argo[Argo CD and Rollouts]
    gcp_agent[Prometheus agent<br/>OpenCost, optional]
  end

  subgraph cp[Control plane: one GCP VM, no inbound port, off the request path]
    tunnel[cloudflared]
    prom[Prometheus, Alertmanager, Grafana]
    api[FastAPI: capacity, drills,<br/>traffic, parity]
    dash[Next.js dashboard]
    ledger[(Postgres: FOCUS ledger,<br/>drills, parity)]
    allocator[Lease allocator]
    collector[Cost collector]
    parity[Parity checker]
    rec[Steering recommender<br/>Week 8]:::todo
    planrisk[Plan-risk gate<br/>Week 8]:::todo
    eda[Event-Driven Ansible<br/>Week 8]:::todo
  end

  subgraph ci[GitHub Actions: outside both clouds, OIDC, no static keys]
    iac[Terraform: saved-plan apply]
    drill[Ansible: drill, evacuate, failback]
    ring[Ring promotion]
    release[Build, Trivy, cosign]
  end

  subgraph git[Git: the source of truth]
    tf[infra/ and terraform.tfvars.json]
    rings[gitops/releases: ring files]
  end

  aws_agent -. remote_write through Access .-> access
  gcp_agent -. remote_write through Access .-> access
  access --> tunnel --> prom
  tunnel --> api
  tunnel --> dash
  allocator -. grants leases through Access .-> access
  aws_argo -. pulls .-> rings
  gcp_argo -. pulls .-> rings
  gcp_argo -. synced: repository_dispatch .-> ring
  release --> rings
  ring --> rings
  iac --> tf
  iac --> cf
  drill --> cf
  drill --> api
  drill --> prom
  rec -.-> tf
  planrisk -.-> iac
  prom -.-> eda
  eda -.-> drill

  classDef todo stroke-dasharray: 5 5,fill:none
```

**The rules that shape it:**

- Cells never call each other on the request path, which is what makes losing a cloud survivable.
- Metrics, notifications and tunnels all dial out, so nothing reaches into a cell.
- Each object has one owner: Terraform for cloud resources, Ansible for VM setup and procedures, Argo CD for everything in a cluster.
- If the control plane dies, users are still served. Cells keep selling until their stock leases expire.

## Features

**Traffic and failure**
- **Weighted split:** Cloudflare pool weights, cookie affinity to a home cell, and a warm floor of 0 or at least 10%.
- **Evacuation saga:** records the weights, checks capacity, pre-warms, shifts in steps, gates each step on burn and p95, compensates on failure, and writes a report.
- **Drills:** a real shift and failback under traffic, with the client's view recorded beside the server's.
- **Break-glass:** one audited way around Terraform for when its state backend is down.

**Delivery**
- **Cloud as canary ring:** a release reaches GCP first through a Rollouts canary with analysis, then a gate on soak, burn and latency opens the PR for AWS, and a person merges it.
- **Supply chain:** images pulled by digest through mirrors, scanned with Trivy, signed with cosign, with an SBOM and provenance.

**Proof**
- **Parity score:** 12 weighted checks between cells. An unreadable fact counts against the score, and exceptions expire.
- **Cost ledger:** FOCUS columns, cost per 1k requests, credits excluded, freshness on every panel.
- **SLOs:** multi-window burn-rate alerts, and an alert when the last drill goes stale.

**Application**
- **Escrow stock leases:** two cells sell one stock pool with fencing epochs. It never oversells, and may briefly undersell.
- **Safe retries:** `Idempotency-Key` saga, transactional outbox, RFC 9457 errors, rate limiting, load shedding.
- **Admin API:** Cloudflare Access JWT validated at the gateway and again in the service, with bounded grants.

**Infrastructure**
- **One facade:** one variable picks the cloud and another the profile (managed EKS or GKE, budget k3s). A contract test proves they match on Terraform and OpenTofu.
- **Pipeline:** saved-plan apply behind approvals, read-only plan roles, drift detection, Conftest, a TTL reaper for demo environments.

## What sets it apart

| | Differentiator | Status |
|---|---|---|
| D1 | **Parity between cells**, not a stack against its own code | Twin and CI |
| D2 | **Evacuation that can refuse**, with a dated drill report | Twin |
| D3 | **Steering recommender** that opens a PR, never acts alone, and has a backtest | Week 8 |
| D4 | **Cost per request** from FOCUS, with fairness rules | Sample files only |
| D5 | **One cloud as the canary** for the other | Twin |
| D6 | **Plan-risk gate** with recall on destructive changes pinned at 1.0 | Week 8 |
| D7 | **Managed and budget profiles** behind one interface | Contract test |
| D8 | **Leaky-abstraction register**, naming what isn't portable | Week 8 |

## How it compares

These are mature products with teams behind them, and CloudBridge is a portfolio project that hasn't met a real cloud. It's a different kind of thing: it wires open tools into one loop for one specific claim, "this application can move clouds, and here's the evidence". The product details come from each source below, and several of those are vendor or third-party pages, so check them before relying on them.

| Tool | What it does well | The question it leaves open | Prefer it when |
|---|---|---|---|
| [AWS Application Recovery Controller](https://docs.aws.amazon.com/r53recovery/latest/dg/recovery-readiness.html) | Readiness checks on capacity and limits across cells, and [routing controls](https://docs.aws.amazon.com/r53recovery/latest/dg/multi-region.html) for failover | It's within AWS, so it can't speak to a second cloud | You're on AWS alone, and want a supported service |
| [Gremlin](https://www.gremlin.com/compare/gremlin-vs-aws-fis) and [AWS FIS](https://reintech.io/blog/aws-fault-injection-service-vs-gremlin-comparison) | Injecting faults to see how a system copes | Whether cells match, or whether the other one has the capacity | You need chaos experiments beyond traffic shifts |
| [Spacelift, env0](https://www.peerspot.com/products/comparisons/env-zero_vs_spacelift), [HCP Terraform](https://scalr.com/learning-center/terraform-drift-detection-how-to-prevent-and-remediate) | Running Terraform at scale, and drift of each stack against its code | Cell A against cell B | You have many teams and stacks. CloudBridge's GitHub workflows are far simpler |
| Argo CD alone | One cluster against Git | Differences that are in Git, and anything outside it | Always: CloudBridge runs it in each cell |
| [Crossplane](https://oneuptime.com/blog/post/2026-02-09-crossplane-multiple-clouds/view) | One [Kubernetes-style API](https://www.infracost.io/resources/glossary/crossplane) over several clouds | Needs a cluster running first, and doesn't test failover | You want a platform API for other teams |
| [Kubecost](https://www.finout.io/blog/kubecost-vs-opencost) and [OpenCost](https://cast.ai/blog/opencost-vs-kubecost/) | Kubernetes cost allocation | Cost per request across clouds, on the bill's own columns | You want allocation only. CloudBridge can read [OpenCost's numbers](https://opencost.io/docs/installation/prometheus), tested on the twin |
| [Cloudflare Load Balancing](https://www.cloudflare.com/products/load-balancing.md) | [Steering, affinity](https://developers.cloudflare.com/load-balancing/understand-basics/session-affinity/) and health-based failover | "Is it up?", not "can it take the load?" | Always: CloudBridge runs on it, and its outage is a named single point of failure |

**The real difference is the loop.** Parity says the cells match, a drill says the smaller one holds, and the ledger says what that costs, and each one fails loudly when it can't tell. No single tool above covers all three across two clouds.

**Where others clearly win:** support, scale, security review, and anything needing more than two clouds today.

## Tech stack, and why

| Layer | Choice | Why this over the alternative |
|---|---|---|
| Services | Spring Boot 4.1, Java 21, Maven | Virtual threads, and a current supported line |
| Gateway | Spring Cloud Gateway (WebMVC) | Servlet flavour matches the rest, rather than a second, reactive model |
| Cell data | Postgres 18, Valkey 9 | The newest each cloud offers as a managed service: versions by intersection, because parity is the product |
| Control-plane data | Postgres 18, monthly partitions | Relational and small. TimescaleDB isn't on RDS or Cloud SQL, and Cosmos DB is Azure only |
| Kubernetes | EKS, GKE, k3s, all 1.36 | Same minor on all three. k3s keeps an always-on cell on a 2 GiB VM |
| Infrastructure | Terraform 1.15, checked on OpenTofu 1.12 | State per cloud, environment and layer. Crossplane needs a cluster first |
| Configuration and procedures | Ansible 2.21 | A drill is a saga with branches and compensation, with no resource to declare |
| Delivery | Argo CD per cell, Argo Rollouts, Helm 4 | Pull-based. A hub would hold admin on both clouds, making a shared failure |
| Edge | Cloudflare LB, Access, Tunnel | Per-request steering sees both clouds, and weights apply in seconds. It's also the named single point of failure |
| Observability | Prometheus agent to a central receiver, Grafana 13 | Outbound only. Federation would expose both cells |
| Control plane | FastAPI, Next.js 16 | A small typed API, and server components with an "as of" on every panel |
| Cost | FOCUS exports, OpenCost | A vendor-neutral billing schema instead of per-cloud parsers |
| CI | GitHub Actions with OIDC | No static keys. Apply roles are reachable only inside an approved environment |

The reasoning, the alternatives and the costs are in the [architecture decisions](docs/adr/README.md), and the capacity arithmetic is in [scaling decisions](docs/scaling.md).

## How to run it

### One cell on a laptop

Needs Docker with Compose.

```bash
docker compose up --build
```

```bash
curl -i http://localhost:8080/healthz/cell
```

### The two-cell twin

This is what the numbers above came from: two k3s cells built by the real Ansible roles, charts and ring files, behind a stand-in for Cloudflare and Access, with the real allocator and central stack. It needs Docker Engine, git, python3, openssl and curl, and about 6.5 GiB of memory. On Windows, run it in WSL2.

```bash
bash tools/dev/twin.sh up
```

```bash
bash tools/dev/twin.sh check
```

Then open the dashboard at http://localhost:3001, Grafana at http://localhost:3000 and Prometheus at http://localhost:9090. To exercise it:

| Command | What it proves |
|---|---|
| `twin.sh drill aws` | A full drill with traffic, and a report in `docs/drills/` |
| `twin.sh drill-checks` | Refusals, an abort that compensates, break-glass, pre-warm, a blind gate |
| `twin.sh canary` | A good canary is promoted, a bad one aborted, and the ring gate reads real numbers |
| `twin.sh parity` | Drift injected one check at a time, and each must fail |
| `twin.sh leases` | Forged grants refused, and no overselling across restarts |
| `twin.sh outage aws` | A cell paused, and traffic moves |

The full list and known limits are in the [twin runbook](docs/runbooks/local-twin.md).

### Offline checks, with no account

```bash
bash tools/dev/iac-check.sh
```

This runs Terraform and OpenTofu tests, chart rendering, parity, policy, Molecule and rule tests, all in containers.

### On real clouds

Start with the [beginner's go-live guide](docs/GO_LIVE_BEGINNER_GUIDE.md), then the [switch-on list](docs/runbooks/iac-pipeline.md) for the workflows. Those steps haven't been run against real accounts, so expect the first run to find things.

## What's built and what isn't

| Area | State |
|---|---|
| Services, charts, Ansible roles, drills, canary, notifications, parity, observability | **Run on the twin** |
| Terraform stacks, including the control-plane VM and Access apps | **Built, and tested offline with mock providers.** Never applied |
| Workflows (`drill`, `evacuate`, `ring-promote`, `parity`, `iac-*`) | **Built and linted.** Each reports "not measured" until its account exists |
| Cost ledger | **Run on sample files.** No real bill has been read, so **this project makes no claim about which cloud is cheaper** |
| OpenCost | **Tested on the twin, then switched off there:** with it, a cell had no room for a canary's extra JVM. It exits without a Prometheus to query, and real cells have no query path yet |
| Parity on real cells | **Waiting on a real cell.** The trigger is wired, and until then it reports "not measured" |
| Week 8: steering recommender, plan-risk gate, Event-Driven Ansible, leaky-abstraction register | **Not built** |

**Known limits:**

- The twin proves behaviour, never cloud APIs, Cloudflare's schema or real failover timing.
- A cell here gets 3 GiB, so fitting a real 2 GiB VM isn't proven.
- Cloudflare is a single point of failure, with a runbook rather than a pretend failover.

## Repository

```
services/        api-gateway, order-service, inventory-service
infra/           Terraform: the cell facade, stacks per cloud, environment and layer
ansible/         VM roles, and the drill, evacuate and failback playbooks
gitops/          Helm charts, per-cell values, ring files
control-plane/   API, dashboard, allocator, cost collector, parity checker, migrations
observability/   Prometheus rules and tests, Alertmanager, Grafana dashboards
parity/          The contract and its exceptions
tools/           Twin, load test, break-glass, ring gate, ring bump
docs/            Plan, ADRs, scaling decisions, runbooks, drill reports
```
