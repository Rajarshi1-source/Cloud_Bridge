# CloudBridge

The same Spring Boot services on AWS and GCP, from one Terraform codebase, with Cloudflare splitting traffic 70/30. On top of that sits the part most multi-cloud setups skip: proof. CloudBridge checks that the two clouds still match, that the smaller one can really take all the traffic, and which one costs less per request.

> **Where this stands.** Everything marked "twin" below has run on the local two-cell twin, on one machine. **Nothing has run on a real cloud account yet, so there's no live link and no real bill behind any number.** Every figure is labelled with where it was measured. All eight weeks of the plan are built. See [What's built and what isn't](#whats-built-and-what-isnt).

| Measured on the twin | Result | Where |
|---|---|---|
| Latest evacuation drill, AWS to GCP | All traffic on GCP after 476 s (three gated steps), held 10 minutes, back in 314 s. **0 of 7,527 client requests failed** | [report](docs/drills/2026-12-19-2029-aws-to-gcp-twin.md) |
| A cell broken on purpose | Its burn alert started a drill with nobody involved, and the drill completed | [report](docs/drills/2026-12-19-1855-aws-to-gcp-twin.md) |
| Parity: a chart version changed in one cell | Score falls to 0.842 in CI and 0.914 live, and the check fails | [runbook](docs/runbooks/local-twin.md) |
| Evacuation into a failing cell | Aborted at 50/50 with burn 155, and the edge returned to 70/30 | `twin.sh drill-checks` |
| A broken release reaching the canary | Stopped 86 s into its first pause, by the canary pod's own error rate. 7 of 7,140 requests failed | [runbook](docs/runbooks/local-twin.md) |
| Plan-risk rules on 73 labelled plans | Every one of the 33 destructive plans blocked, and no false alarms. CI fails on one miss | [evals/plan-risk](evals/plan-risk/cases.yaml) |
| Steering policy, replayed over 600 synthetic histories | 0 latency or capacity breaches, and 0 reversals. Synthetic: it tests the policy, and says nothing about real savings | [evals/steering](evals/steering/scenarios.yaml) |
| Capacity held at p95 < 300 ms | AWS cell 40 RPS, GCP cell 20 RPS (lower bounds; they don't compare the clouds) | [scaling.md](docs/scaling.md) |

## Screenshots

From the running twin (`twin.sh screenshots`), so they show recorded data. The steering one is the exception, and says so.

| | |
|---|---|
| ![Overview: both cells' health with the configured and observed split](docs/images/dashboard-overview.png) **Overview:** configured split against the observed one | ![Drill report with its measured shift time and errors](docs/images/dashboard-drill.png) **Drill report:** shift time, errors, each step |
| ![Parity score and its checks](docs/images/dashboard-parity.png) **Parity:** the score and each check | ![Weight history with the source of each change](docs/images/dashboard-traffic.png) **Traffic:** every weight change and who made it |
| ![Grafana multi-cloud overview](docs/images/grafana-overview.png) **Grafana:** the latest drill, as traffic leaves AWS and returns | ![Cost page saying what isn't measured yet](docs/images/dashboard-cost.png) **Cost:** says "no measurement yet" rather than inventing one |
| ![Steering recommendation from sample bills](docs/images/dashboard-steering-sample.png) **Steering, on sample bills:** what it would move, why, and how sure it is. With no real bill, the live page says so instead | |

## Architecture

Everything here is built. Dotted lines are calls that go out from a cell or the control plane, or work a person has to approve.

- **Cells** are EKS and GKE, or k3s on one VM in each cloud.
- **The control plane** is one GCP VM with no inbound port, off the request path.
- **GitHub Actions** runs outside both clouds, with OIDC instead of stored cloud keys.
- **Git** is the source of truth for all of it.

```mermaid
flowchart TB
  users([Users]) --> cf

  subgraph edge[Cloudflare]
    cf[Load Balancer<br/>pool weights 70/30, cookie affinity<br/>/healthz/cell monitor]
    access[Access<br/>service tokens and allowed people]
  end

  cf -->|70%| aws_gw
  cf -->|30%| gcp_gw

  subgraph aws[AWS cell]
    aws_gw[api-gateway] --> aws_order[order-service] --> aws_inv[inventory-service]
    aws_order --> aws_db[(Postgres 18)]
    aws_inv --> aws_db
    aws_inv --> aws_cache[(Valkey 9)]
    aws_argo[Argo CD and Rollouts]
    aws_agent[Prometheus agent and query proxy<br/>OpenCost, optional]
  end

  subgraph gcp[GCP cell, canary ring]
    gcp_gw[api-gateway] --> gcp_order[order-service] --> gcp_inv[inventory-service]
    gcp_order --> gcp_db[(Postgres 18)]
    gcp_inv --> gcp_db
    gcp_inv --> gcp_cache[(Valkey 9)]
    gcp_argo[Argo CD and Rollouts]
    gcp_agent[Prometheus agent and query proxy<br/>OpenCost, optional]
  end

  subgraph cp[Control plane]
    tunnel[cloudflared]
    prom[Prometheus, Alertmanager, Grafana]
    api[FastAPI: capacity, drills,<br/>traffic, parity, steering]
    dash[Next.js dashboard]
    ledger[(Postgres: FOCUS ledger,<br/>drills, parity, decisions)]
    allocator[Lease allocator]
    collector[Cost collector]
    parity[Parity checker]
    eda[Event-Driven Ansible<br/>can only start a workflow]
  end

  subgraph ci[GitHub Actions]
    planrisk[Plan-risk gate<br/>rules, graded by an eval]
    iac[Terraform: saved-plan apply]
    rec[Weekly steering recommender<br/>backtested, opens a PR]
    drill[Ansible: drill, evacuate, failback]
    ring[Ring promotion]
    release[Build, Trivy, cosign]
  end

  subgraph git[Git]
    tf[infra/ and terraform.tfvars.json]
    rings[gitops/releases: ring files]
  end

  aws_agent -. metrics and queries, through Access .-> access
  gcp_agent -. metrics and queries, through Access .-> access
  access --> tunnel --> prom
  tunnel --> api
  tunnel --> dash
  allocator -. grants leases through Access .-> access
  aws_argo -. pulls .-> rings
  gcp_argo -. pulls .-> rings
  gcp_argo -. synced: repository_dispatch .-> ring
  release --> rings
  ring --> rings
  tf --> planrisk --> iac
  iac --> cf
  drill --> cf
  drill --> api
  drill --> prom
  api --> ledger
  collector --> ledger
  parity --> api
  api --> rec
  rec -. pull request .-> tf
  planrisk --> api
  prom -- fast burn --> eda
  eda -. "starts a drill, or in prod<br/>asks for an evacuation" .-> drill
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
- **An alert starts the rehearsal:** a fast burn starts a drill by itself outside production. In production it only proposes, and a person approves.
- **Break-glass:** one audited way around Terraform for when its state backend is down.

**Delivery**
- **Cloud as canary ring:** a release reaches GCP first through a Rollouts canary with analysis, then a gate on soak, burn and latency opens the PR for AWS, and a person merges it.
- **Supply chain:** images pulled by digest through mirrors, scanned with Trivy, signed with cosign, with an SBOM and provenance.

**Proof**
- **Parity score:** 12 weighted checks between cells. An unreadable fact counts against the score, and exceptions expire.
- **Cost ledger:** FOCUS columns, cost per 1k requests, credits excluded, freshness on every panel.
- **Steering recommender:** once a week, fits each cell's fixed and per-request cost and opens a PR if a better split is significant, safe and worth it. Otherwise it says why not.
- **SLOs:** multi-window burn-rate alerts, and an alert when the last drill goes stale.

**Application**
- **Escrow stock leases:** two cells sell one stock pool with fencing epochs. It never oversells, and may briefly undersell.
- **Safe retries:** `Idempotency-Key` saga, transactional outbox, RFC 9457 errors, rate limiting, load shedding.
- **Admin API:** Cloudflare Access JWT validated at the gateway and again in the service, with bounded grants.

**Infrastructure**
- **One facade:** one variable picks the cloud and another the profile (managed EKS or GKE, budget k3s). A contract test proves they match on Terraform and OpenTofu.
- **Plan-risk gate:** rules block a plan that destroys data, removes the load balancer or opens a port to the world. Letting it through takes a label, and the label's author is named and recorded.
- **Pipeline:** saved-plan apply behind approvals, read-only plan roles, drift detection, Conftest, a TTL reaper for demo environments.

## What sets it apart

| | Differentiator | Status |
|---|---|---|
| D1 | **Parity between cells**, not a stack against its own code | Twin and CI |
| D2 | **Evacuation that can refuse**, with a dated drill report | Twin |
| D3 | **Steering recommender** that opens a PR, never acts alone, and has a backtest | Twin on sample bills, backtest in CI |
| D4 | **Cost per request** from FOCUS, with fairness rules | Sample files only |
| D5 | **One cloud as the canary** for the other | Twin |
| D6 | **Plan-risk gate** with recall on destructive changes pinned at 1.0 | Eval in CI. No real plan yet |
| D7 | **Managed and budget profiles** behind one interface | Contract test |
| D8 | **[Leaky-abstraction register](docs/leaky-abstractions.md)**, naming what isn't portable | Written, with the code for each row |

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
| [CAST AI](https://docs.cast.ai/docs/autoscaler) | Acting on cost inside a cluster: bin-packing, cheaper nodes, [scheduled rebalancing](https://docs.cast.ai/docs/scheduled-rebalancing) | Which cloud should serve the next request | Your waste is idle nodes, which is most people's waste |
| [Overmind](https://github.com/overmindtech/terraform-example) | Working out what a Terraform change could reach, and [commenting on the pull request](https://github.com/overmindtech) | It maps dependencies CloudBridge's rules can't see. CloudBridge's answer is narrower: a fixed list, graded in CI | You want to find unknown risks, not block known ones |
| [Cloudflare Load Balancing](https://www.cloudflare.com/products/load-balancing.md) | [Steering, affinity](https://developers.cloudflare.com/load-balancing/understand-basics/session-affinity/) and health-based failover | "Is it up?", not "can it take the load?" | Always: CloudBridge runs on it, and its outage is a named single point of failure |

**The real difference is the loop.** Parity says the cells match, a drill says the smaller one holds, the ledger says what that costs, and the recommender may move traffic only as far as the other three allow. Each one fails loudly when it can't tell. No single tool above joins these across two clouds.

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
| Steering | NumPy least squares and a grid search | Two cells are one dimension, so every answer can be explained in a PR. No solver, no autopilot |
| Plan risk | About 150 lines of Python rules | Testable, and graded on labelled plans. A language model may add a summary, and never decides |
| Alerts to action | ansible-rulebook 1.3 | It holds a token that starts workflows, and no cloud credentials |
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
| `twin.sh steer` | The recommender finds planted costs in sample bills, and refuses on missing, stale or mixed data |
| `twin.sh eda` | What an alert starts, what it doesn't, and that it starts once |
| `twin.sh eda burn aws` | A cell broken for real: the alert starts its own drill |
| `twin.sh outage aws` | A cell paused, and traffic moves |

The full list and known limits are in the [twin runbook](docs/runbooks/local-twin.md).

### Offline checks, with no account

```bash
bash tools/dev/iac-check.sh
```

```bash
pip install numpy==2.5.0 PyYAML==6.0.3 && python evals/plan-risk/run_eval.py && python evals/steering/backtest.py
```

The first runs Terraform and OpenTofu tests, chart rendering, parity, policy, Molecule and rule tests, all in containers. The second runs the two evals that CI gates on.

### On real clouds

Start with the [beginner's go-live guide](docs/GO_LIVE_BEGINNER_GUIDE.md), then the [switch-on list](docs/runbooks/iac-pipeline.md) for the workflows. Those steps haven't been run against real accounts, so expect the first run to find things.

## What's built and what isn't

| Area | State |
|---|---|
| Services, charts, Ansible roles, drills, canary, notifications, parity, observability | **Run on the twin** |
| Terraform stacks, including the control-plane VM and Access apps | **Built, and tested offline with mock providers.** Never applied |
| Workflows (`drill`, `evacuate`, `steer`, `ring-promote`, `parity`, `iac-*`) | **Built and linted.** Each reports "not measured" until its account exists |
| Cost ledger | **Run on sample files.** No real bill has been read, so **this project makes no claim about which cloud is cheaper** |
| OpenCost | **Tested on the twin, then switched off there:** with it, a cell had no room for a canary's extra JVM. Cells now have a query path to the central Prometheus, and it ran through that on both |
| Parity on real cells | **Waiting on a real cell.** The trigger is wired, and until then it reports "not measured" |
| Steering recommender | **Run on the twin on sample bills**, from ledger to recorded decision. Its backtest is synthetic, and it has never seen a real bill |
| Plan-risk gate | **Graded on 73 labelled plans**, seven of them unedited from Terraform's mock providers. The label override hasn't run on a real PR that plans. The optional language-model summary has never met a real model |
| Event-Driven Ansible | **Run on the twin**, with a stand-in for GitHub |
| Demo video and a live link | **Not made.** Both need the real environment |

**Known limits:**

- The twin proves behaviour, never cloud APIs, Cloudflare's schema or real failover timing.
- A cell here gets 3 GiB, so fitting a real 2 GiB VM isn't proven.
- Cloudflare is a single point of failure, with a runbook rather than a pretend failover.

## Repository

```
services/        api-gateway, order-service, inventory-service
infra/           Terraform: the cell facade, stacks per cloud, environment and layer
ansible/         VM roles, the drill, evacuate and failback playbooks, and the alert rulebook
gitops/          Helm charts, per-cell values, ring files
control-plane/   API, dashboard, allocator, cost collector, parity checker, steering, plan risk, EDA image, migrations
evals/           What parity, steering and plan risk have to pass in CI
observability/   Prometheus rules and tests, Alertmanager, Grafana dashboards
parity/          The contract and its exceptions
tools/           Twin, load test, break-glass, ring gate, ring bump
docs/            Plan, ADRs, scaling decisions, runbooks, drill reports
```
