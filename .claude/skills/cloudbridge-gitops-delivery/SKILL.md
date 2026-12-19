---
name: cloudbridge-gitops-delivery
description: Ship CloudBridge's Spring Boot services to both clouds - Dockerfiles, docker-compose for local dev, the GitHub Actions app pipeline (build, Trivy scan, cosign keyless sign, push to Docker Hub by digest), ECR pull-through and Artifact Registry remote mirrors, one Argo CD per cell with the root ApplicationSet, Helm charts (probes, HPA sized for evacuation, PDB, spread, NetworkPolicy, restricted security), Argo Rollouts canary analysis, and cloud-as-canary-ring promotion (GCP ring-canary, then AWS ring-main). Use for ANY work under gitops/, service Dockerfiles, docker-compose.yml, ci-app.yml or ring-promote.yml, or when the user asks how a release reaches EKS, GKE or the EC2/GCE k3s cells, how to roll back, or why Argo CD instead of helm upgrade. MANDATE - one owner per object (Terraform installs only Argo CD), images pulled by digest through mirrors, releases go to one cloud at a time. Not for Terraform infra (terraform-cells) or IaC pipelines (iac-pipeline).
---

# CloudBridge — GitOps Delivery

Two invariants make multi-cloud delivery safe:
1. **One owner per object.** Rev 1 had Terraform `helm_release` *and* a `helm upgrade` step managing the same releases; they overwrote each other and Terraform reported drift forever. Now Terraform (managed cells) or Ansible (budget cells) installs only Argo CD and the root ApplicationSet; Argo CD owns everything else.
2. **One cloud at a time.** Multi-cloud protects against a provider failure, not against your own bad deploy, which would reach both clouds at once. Releases go to the GCP cell (smaller, 30% of users) first, soak, then AWS.

Full files — compose, Dockerfile, chart templates, AnalysisTemplate, ApplicationSet template, `bump_ring.py`, `ci-app.yml`, `ring-promote.yml` — are in `references/starter-code.md`.

## Versions

| Component | Pin |
|---|---|
| Spring Boot / Java / build | 4.1.x (floating patch) / Java 21 / Maven wrapper |
| Base images | `eclipse-temurin:21-jdk-noble` build → `eclipse-temurin:21-jre-noble` run. Pin the Ubuntu codename: the bare `21-jre` tag silently moved to 26.04 and brought a vulnerable `/usr/bin/pebble` that failed the Trivy gate. When Trivy flags a Boot-managed library (Tomcat, Jackson) before a Boot patch exists, override Boot's version property (`tomcat.version`, `jackson-bom.version`, `jackson-2-bom.version`) with a dated comment, and remove it once Boot catches up |
| Postgres / Valkey (compose + budget in-cluster) | `postgres:18.4-alpine` / `valkey/valkey:9.0-alpine` |
| Argo CD | 3.5.x (chart `argo-cd` 10.10.5 = v3.5.5, 15 Oct 2026) — upgrades require Server-Side Apply (`ServerSideApply=true`) because the ApplicationSet CRD exceeds client-side annotation limits |
| Argo Rollouts, Traefik, Helm | Rollouts chart 2.43.7 (v1.10.1) and Traefik chart 41.7.1 (v3.7.14), pinned as child Applications in `platform-addons`; Helm 4.2.x (`alpine/helm:4.2.4` in `iac-check.sh gitops`) |
| Prometheus / Grafana images in compose | `v3.14.0` / `13.2.0`, never `:latest` |

## Repository shape

```
gitops/bootstrap/applicationset.yaml.tftpl   one template, rendered per cell by Terraform templatefile()
                                             (managed) or Ansible with ${ } delimiters (budget)
gitops/charts/cb-service/                    library chart: Rollout, Service, HPA, PDB, Ingress for every service
gitops/charts/{api-gateway,order-service,inventory-service}/   values + one include line each
gitops/charts/platform-addons/               NetworkPolicies, Rollouts/Traefik Applications, budget Postgres+Valkey
gitops/global/values.yaml                    shared values (domain; Terraform reads it too)
gitops/cells/<cell>/values.yaml              the ONLY per-cloud app config (ingress class, mirror prefix, secret store)
gitops/releases/ring-canary.yaml             image digests — GCP cell reads this
gitops/releases/ring-main.yaml               image digests — AWS cell reads this
```

Per-cell values may differ only in: `cell`, `cloud`, `ingress.className` + annotations (`alb` on EKS, `gce` on GKE, `traefik` on k3s), `imageRegistryMirror`, `secretStore`, `network` sources, and for the budget profile the replica floors, `resourceOverrides` and `budgetData`. Anything else that differs is parity drift (see cloudbridge-parity-contract).

Check every change offline with `bash tools/dev/iac-check.sh gitops`: `helm lint --strict` and `helm template` for every chart × cell, then kubeconform (Argo CRD schemas from the datreeio catalog) over the output and both rendered root ApplicationSets.

## Images

- Build with layered jars (`java -Djarmode=tools -jar app.jar extract --layers --launcher`), non-root UID 10001, `-XX:MaxRAMPercentage=70 -XX:+ExitOnOutOfMemoryError`. Code-only changes ship a tiny layer — faster pulls during an evacuation scale-up.
- Push to Docker Hub tagged with the commit SHA; **reference by digest everywhere** (`@sha256:…`). A tag can move; a digest is exactly what was scanned and signed. The parity checker compares digests across cells.
- Trivy scan (fail on HIGH/CRITICAL with a fix available), SBOM + provenance from buildx, `cosign sign` keyless via GitHub OIDC.
- Pods pull through mirrors, never Docker Hub directly: ECR pull-through cache rule (`<acct>.dkr.ecr.ap-south-1.amazonaws.com/dockerhub/<you>/cb-…@sha256`), Artifact Registry remote repository (`asia-south1-docker.pkg.dev/<project>/dockerhub/<you>/cb-…@sha256`), k3s `registries.yaml` with an authenticated Docker Hub token. Rate limits and a third-party outage must not sit in the pod-start path during a scale-up.

The brief's "GitHub Actions → Docker Hub → EC2" path exists: the AWS budget cell is an EC2 instance and receives releases through Argo CD — pull-based GitOps, not SSH-and-restart. Say that explicitly in interviews.

## Chart essentials (every service)

| Concern | Setting | Reason |
|---|---|---|
| Probes | On the **management port 9080** (actuator never shares the routed port): `startupProbe` liveness path, 30 × 2 s; `livenessProbe` `/actuator/health/liveness`; `readinessProbe` `/actuator/health/readiness` | JVM start on small nodes takes 15–25 s; liveness must not kill a starting pod |
| HPA | CPU 65% + request rate; `minReplicas` 2 managed / 1 budget; **`maxReplicas = ceil(1.2 × peak_gateway_rps_all_cells × fanout / per_pod_rps)`** so this cell can take 100% of traffic (show the arithmetic in the PR; if per-pod RPS isn't measured yet, say so and leave a TODO, don't invent it); always ship the `ignoreDifferences` entry for `/spec/minReplicas` in the ApplicationSet template, and show that YAML snippet whenever pre-warm or HPA is discussed — never just assert it exists | Evacuation capacity is reviewed like code; pre-warm overrides mins without Argo reverting them |
| PDB | `minAvailable: 1` | GKE auto-upgrades and node drains can't take a service to zero |
| Spread | zone `topologySpreadConstraints`, `ScheduleAnyway` | Zone loss inside a cell |
| Security | non-root, `readOnlyRootFilesystem`, drop ALL, `seccompProfile: RuntimeDefault`, `automountServiceAccountToken: false` unless needed | Same restricted posture on all clouds |
| NetworkPolicy | default-deny in `cb-app`; explicit allows | Enforced by Dataplane V2 (GKE), VPC CNI network policy (EKS), k3s built-in controller |
| Rollout | Argo Rollouts canary 10 → 50 → 100 with `AnalysisTemplate` (error rate < 1%, p95 < 300 ms over 5 m) | In-cell progressive delivery |
| Resources | Start: gateway 200m/320Mi, order 300m/448Mi, inventory 200m/384Mi requests | Replace with k6-measured numbers; record per-pod RPS in `gitops/cells/<cell>/capacity.yaml` for the capacity check |

## Release flow (cloud as canary ring)

```
merge services/** → build, test (Testcontainers), push, scan, sign → digests artifact
  → bot PR: releases/ring-canary.yaml (labels: release, ring-canary)
  → merge → Argo CD in GCP cell syncs → Rollouts canary with analysis
  → ring-promote.yml: after Rollout Healthy + 30 min soak + burn < 1 + p95 within 10% of AWS
  → bot PR: copy digests to releases/ring-main.yaml → merge → AWS cell syncs
```

Rollback = `git revert` of the ring file; Argo syncs the previous digest. The parity contract allows a `ring-window` exception for at most 2 hours, so a stuck canary becomes a CI failure rather than a silent split-brain release.

Database migrations follow **expand → migrate → contract** (Flyway). Two cells run adjacent versions for up to two hours, so every migration must be backward compatible with the previous app version; contract steps ship only after both rings run the new code.

## docker-compose (local)

Whole system on a laptop: three services, Postgres 18, Valkey 9, control-plane API with `COST_SOURCE=fixtures` (replays sample FOCUS files, no cloud credentials), dashboard, Prometheus with the remote-write receiver, Grafana, and a `k6` service behind the `load` profile. No top-level `version:` key (obsolete in the Compose spec). Note PG18 images mount data at `/var/lib/postgresql` (version-specific subdirectory layout) — verify the volume path on build day.

## Argo CD placement

One Argo CD per cell, each pulling from Git. A hub Argo CD would need cluster-admin credentials for both clouds and become a cross-cloud single point of failure. The cross-cell view comes from the parity checker, not from a hub.

## Local twin (no cloud account)

Service code from the working tree: `tools/dev/twin.sh images` builds the three images into the twin's own registry and overlays their digests on the ring files in the twin's snapshot only (`images off` returns to the rings); `twin.sh promote` then replaces the old pods, which do not fit alongside the new ones. `twin.sh leases` is Week 4's end-to-end check, with an Access stand-in in front of the admin hosts and the real allocator. Managed cells (`cb-<cloud>-dev`) get their Secrets from External Secrets and their ingress from ALB or GCE, both added by `platform-addons`.

Week 6 on the twin: `twin.sh parity` injects real drift into one cell, one check at a time, with Argo CD and Argo Rollouts stopped on that cell so nothing heals it or starts a canary, then restores it. `twin.sh cost` runs the ledger on sample files in a scratch database. The API (127.0.0.1:8010) and dashboard (127.0.0.1:3001) are published like Grafana, and `cp.<domain>` is their path through the Access stand-in.

`tools/dev/twin.sh up` runs `cb-aws-local` and `cb-gcp-local`: two k3s v1.36 containers built by the budget roles (`ansible/playbooks/twin.yml` → `cell_secrets`, `origin_tls`, `argocd_autodeploy`, plus the `k3s_server` config template), each with its own Argo CD following the same ApplicationSet, charts and ring files. A Traefik edge reproduces the Cloudflare LB from `terraform.tfvars.json` (pool weights, `__cflb` cookie, `/healthz/cell` monitor, fallback cell, Full strict). Rules:
- `gitops/cells/cb-<cloud>-local/values.yaml` stays identical to `cb-<cloud>-budget` except `cell` and `secretStore`; otherwise the twin proves nothing about the budget cell.
- Argo CD in the twin follows a snapshot of the working tree (`twin` branch on the twin's git server), so chart and values changes are tested before a push; `twin.sh sync` republishes.
- Cells run the ring files' signed digests. Unreleased service code is tested with `docker-compose.yml`, not the twin.
- It proves runtime behaviour (sync, NetworkPolicies, Pod Security, routing, affinity, failover), never cloud APIs, Cloudflare's provider schema or real failover timing (the edge monitor runs every 10 s, not 60 s). Runbook: `docs/runbooks/local-twin.md`.

## When asked to…

| Request | Do |
|---|---|
| "Deploy to prod" | Merge the ring PRs; never `kubectl apply` or `helm upgrade` by hand |
| "Hotfix only AWS" / "helm upgrade by hand" | Push back twice: a manual `helm upgrade` creates a second owner that Argo will revert (or fight), and a hotfix on one cloud is a **cross-cloud parity divergence** the nightly parity check will fail on. If truly urgent: ring-main PR + a parity exception with an expiry |
| "Use :latest" | No — digests only |
| "Test this chart change without a cloud" | `bash tools/dev/twin.sh sync`, then `twin.sh check`; add the same change to both `cb-*-local` and `cb-*-budget` values if it is per-cell |
| "Add a service" | New chart from the template, add to ApplicationSet list generator, add to `bump_ring.py`, add to parity `images.digests`, add capacity entry |
| "Speed up the pipeline" | Cache Maven via setup-java, buildx GHA cache, keep matrix per service |

## As built (Week 7, on the twin)

- **Canary analysis** is a `ClusterAnalysisTemplate` reading the central Prometheus, run as **background analysis** from step 1 until promotion. It asks `http://prom-query.<monitoring namespace>:9090`, the cell's own proxy, which adds the token from Secret `prom-reader` (Ansible writes it from `CF_PROM_CLIENT_ID/SECRET`) and calls out through Access. With `analysis.enabled` off, the steps are plain pauses.
- **Errors are read from the canary pod** (`podTemplateHashValue: Latest`, `pod=~"<service>-<hash>-.*"`). Read across the service, a broken release measured 0, 0, 0, 7% and 0 and was promoted. A pod with no requests gives an empty answer, which is an error, not a failure, and errors retry every 10 s, not every interval: `consecutiveErrorLimit` 30 was only 5 minutes and aborted healthy releases, so it's 200.
- **p95 waits for warm-up.** `initialDelay: 2m` on the latency metric: a healthy release went from 41 ms to 405 ms on its cold JVM and was aborted.
- **A canary pod needs requests.** The JDK client's connections stay open for 30 s idle, so at low rates the old pod took about ten times the new one's orders, and in some runs the new pod got none. `-Djdk.httpclient.keepalive.timeout=1` on the gateway and order-service makes quiet traffic spread; at high rates connections stay pinned until idle, so no weight here is exact.
- **"10%" on a budget cell is one new pod beside one old pod,** with no traffic router, so Rollouts' weight is only a replica count.
- **Argo CD uses server-side apply,** so it reverts the fields it owns but leaves an annotation it never set. A test that patches an annotation must remove it itself.
- **Notifications:** `argocd-notifications.yaml.tftpl` sends `repository_dispatch` `argocd-synced` with `cell`, `ring` and `app`, once per revision per Application (`oncePer: app.status.sync.revisions`). Secret `argocd-notifications-secret` holds `dispatch-token`. Controller memory on the twin: 27 to 43 MiB.
- **An optional add-on needs `resources-finalizer.argocd.argoproj.io` on its Application.** Without it, switching the flag off removes the Application and leaves what it installed running, owned by nobody (OpenCost did this). The required add-ons go without, so a mistake can't take the ingress down.
- Test with `twin.sh canary` and `twin.sh notify`.

## Interview soundbites

- "My smaller cloud is my canary — multi-cloud doesn't protect you from yourself; staged rollout across clouds does."
- "Terraform installs Argo CD and nothing else in the cluster. One owner per object."
- "Everything is pulled by digest through each cloud's registry cache — Docker Hub is where I publish, not where production pulls from."
