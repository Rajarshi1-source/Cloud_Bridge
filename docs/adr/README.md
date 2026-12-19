# Architecture decisions

Each entry says what forced the decision, what was chosen, what was turned down and what it costs. Newest last.

## 1. Cells, not a stretched cluster

**Forces.** The point of two clouds is to survive losing one. A shared database or a cross-cloud call on the request path makes each cloud depend on the other, so losing one takes both.

**Decision.** Each cloud runs a complete cell: gateway, services, Postgres, Valkey. Cells never call each other while serving a request. A cookie pins each user to a home cell.

**Turned down.** Multi-primary databases across clouds (latency on every write, and a failure mode shared by both clouds); one Kubernetes cluster stretched over both.

**Cost.** An order lives in the cell that took it. After a failover, a user can't see an order made on the other cell until that cell returns. Idempotency keys are per cell, so a retry that crosses cells during a failover can create a duplicate, detectable by its reservation id.

## 2. Escrow leases for stock

**Forces.** Two cells sell from one stock pool with no synchronous coordination, and overselling is the one error that can't be undone.

**Decision.** A control-plane allocator grants each cell a lease of stock in proportion to its traffic share, with a fencing epoch and an expiry. A cell sells only from its lease, in one SQL statement, with a CHECK constraint behind it. It stops by itself when the lease expires.

**Turned down.** A central stock service (a cross-cloud call on every order), and distributed transactions.

**Cost.** It never oversells, and may briefly undersell: stock can be stranded in an unreachable cell until its lease expires. The allocator also has to know the weights in force, not only the reviewed ones. An evacuated-to cell holding 30% of the stock would sell out half way through a drill, so the last applied traffic change wins over the file.

## 3. One Terraform facade with a contract test

**Forces.** "Same cell on either cloud" only stays true if something fails when it stops being true.

**Decision.** `infra/modules/cell` selects the implementation from `cloud` and `profile` and returns exactly four outputs. A mock-provider test, run on Terraform 1.15 and OpenTofu 1.12, asserts every implementation exposes the same keys and that shapes match. One state per cloud × environment × layer.

**Turned down.** CLI workspaces as the cloud boundary (they share a backend and credentials); Crossplane (a control-plane cluster to run and secure before the first cell exists); Terragrunt or Terramate today (the switch point is about 25 stacks or a third cloud).

**Cost.** Real differences stay real, and the leaky-abstraction register is due in Week 8.

## 4. One owner per object

**Forces.** Terraform and a Helm step both managing the same release fight forever and report drift forever.

**Decision.** Terraform owns cloud resources. Ansible owns VM configuration and multi-step procedures. Argo CD owns everything inside a cluster, with one Argo CD per cell pulling from Git. Terraform or Ansible installs only Argo CD and the root ApplicationSet.

**Turned down.** A hub Argo CD (it needs admin on both clouds, so it becomes the shared failure the architecture exists to avoid); Terraform provisioners (a failed provisioner taints the resource).

**Cost.** No single pane for sync status. The cross-cell view is the parity check's job.

## 5. Parity is measured between cells, and unknown is not a match

**Forces.** Terraform drift compares a stack with its code. Argo CD compares a cluster with Git. Neither compares cell A with cell B, and that is the drift that breaks a failover.

**Decision.** A weighted contract of 12 checks, a score that must equal 1.0, and exceptions that carry an owner and expire. A fact the checker can't read counts against the score. It only reports. Fixing a divergence is a normal PR.

**Cost.** Every new cloud or profile needs a facts adapter. The managed adapters have only run on fixtures so far.

## 6. Evacuation is a saga that can refuse

**Forces.** Health-based failover asks whether a cell is up. It can't ask whether the other cell can take the load, and moving everything onto an undersized cell turns one incident into two.

**Decision.** Ansible playbooks, run from outside both clouds: record the weights, check capacity from measured per-pod numbers, pre-warm, shift in steps, gate each step on burn rate and p95 on the receiving cell, compensate on failure, report. A gate with nothing to read aborts, because silence isn't health. Every applied weight is recorded with its source.

**Turned down.** A direct 0/100 apply, and an automatic shift in production (automation there only proposes, and a person approves).

**Cost.** Stepped shifts are slower than a flip: with the 150 s wait, about 8 minutes. Cloudflare's own monitor still handles a cell that is hard down, in 2 to 3 minutes. This path is for the slow burn a health check can't see.

## 7. Weights live in one reviewed file, with one recorded bypass

**Forces.** Traffic is the most dangerous thing to change, and the tool that changes it may be down when it matters most.

**Decision.** `infra/live/global/30-traffic/terraform.tfvars.json` is the source of truth, its state lives in GCS (AWS is the larger cell and so the likelier one to fail), and each share is 0 or at least 10. `tools/cf_break_glass.py` is the only bypass: it records itself, opens an issue, and the next plan shows the drift until the file is corrected.

**Cost.** Cloudflare is a single point of failure, and is named as one. Its outage has a runbook entry, not a pretend failover.

## 8. The smaller cloud is the canary

**Forces.** Two clouds protect against a provider's failure, not against your own bad release, which would reach both at once.

**Decision.** A release goes to the GCP cell first (ring-canary), through a Rollouts canary with background analysis against Prometheus: errors from the canary pod itself, p95 from the whole service once a cold JVM's first requests have aged out. After 30 minutes of soak, burn under 1 and p95 within 10% of the main ring, a bot opens the PR for AWS. A person merges it. Parity allows the difference for at most 2 hours.

**Turned down.** Query-capable Prometheus in each cell (it doesn't fit 2 GiB); analysis reads the central one, and if that's unreachable the canary stops, which is the safe way round.

**Cost.** On budget cells a service has one replica and no traffic router, so "10%" is one canary pod next to one stable pod, and connections decide the real share: measured at about a tenth of orders before the gateway's idle connections were shortened. A canary pod that gets no requests can't fail its error check, so the ring gate reads the whole cell again after promotion. Weighted precision needs a traffic router and more replicas.

## 9. Metrics go out, never in

**Forces.** Federating cell Prometheuses means exposing both cells and tying dashboards to the slowest link.

**Decision.** Prometheus in agent mode in each cell, `remote_write` outbound through Access to one central receiver. Argo CD's notifications and OpenCost's numbers leave the same way. The control plane is off the request path: if it dies, users are still served.

**Cost.** The central receiver is a single store. Past about 1M active series or 30 days of retention, the same protocol moves to Mimir or Thanos Receive with no change in the cells. OpenCost is the exception to "nothing needs a way in": it exits without a Prometheus to query, and its chart can't send Access headers, so it has run only on the twin, where it's off by default because a canary doesn't fit beside it in 3 GiB. Real cells need a query path first, and a query-capable Prometheus in the cell doesn't fit 2 GiB.

## 10. Unit cost from FOCUS, in Postgres

**Forces.** Comparing cloud totals mostly measures the traffic split. A claim that one cloud is cheaper has to survive being pushed on.

**Decision.** A ledger with FOCUS column names, cost per 1k requests per service per cell over the same window, credits excluded, effective and list cost both shown, untagged cost shown as unallocated, every panel saying how old its data is. Monthly partitioned Postgres 18.

**Turned down.** TimescaleDB (not offered on RDS or Cloud SQL, and the control plane has to be able to move clouds like everything else); Cosmos DB (Azure only).

**Cost.** Nothing has read a real bill yet, so the project makes no claim about which cloud is cheaper.

## 11. No number without a measurement

**Forces.** A multi-cloud project is easy to fake with confident numbers, and the first draft of this plan did exactly that.

**Decision.** Per-pod capacity comes from k6 runs recorded in `capacity.yaml`. Dashboard panels show "no measurement yet" rather than a placeholder. Workflows with nothing to act on report "not measured", never a pass. Drill reports hold only what was recorded during the drill.

**Cost.** Parts of this project read as unfinished until a real environment exists, because they are.

## 12. A local twin before any cloud bill

**Forces.** Saga, NetworkPolicy, Pod Security and routing bugs show up only at runtime, and a cloud test loop costs money each round.

**Decision.** `tools/dev/twin.sh` runs two k3s cells built by the same Ansible roles, with the same charts and ring files, behind a Traefik stand-in for Cloudflare, an Access stand-in, the real allocator and the real central stack. Twin values may differ from the budget cell's only in listed fields.

**Cost.** It proves behaviour, never cloud APIs, Cloudflare's schema or real failover timing. Its edge probes every 10 s rather than 60 s. Its results are always labelled as twin results.

## 13. The control plane has no inbound port

**Forces.** The API can move traffic and the dashboard shows the whole estate, so neither should be reachable directly. A VM with no public port also has less to patch in a hurry.

**Decision.** One GCP VM running Compose, with `cloudflared` dialling out, and Access in front of every hostname. Each machine caller has its own service token and sees only its own path: cells get Prometheus's write path, runners its query path. Only IAP's SSH range has a firewall rule.

**Turned down.** Kubernetes for the control plane (a third cluster, for a handful of containers).

**Cost.** One VM is one failure domain for dashboards, the recommender and lease renewal. Cells keep serving, and sell until their leases expire. Built and checked offline only, because no account exists yet.
