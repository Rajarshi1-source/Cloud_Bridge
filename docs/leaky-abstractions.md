# Leaky abstractions

`cloud = "gcp"` really does build the same cell as `cloud = "aws"`: the facade returns the same four outputs, and a contract test fails if it stops doing so. Underneath, these twelve things are different. This is the honest answer to "so there's no lock-in?": there is, here it is, and this is what each one costs to move.

Row numbers are stable, because comments in the code refer to them ("leaky #5").

| # | What leaks | AWS | GCP | How it's handled, and where |
|---|---|---|---|---|
| 1 | How a pod gets cloud credentials | Pod Identity association per service account | Workload Identity binding per service account | Each cluster module makes its own kind, for the same Kubernetes service account names. `infra/modules/cluster/{aws-eks,gcp-gke}`, `infra/modules/secret-store` |
| 2 | When a managed cell's address is known | A load balancer **hostname**, only after its controller has run | A static **IP**, reserved up front | The origin comes from the bootstrap stack on AWS and the foundation stack on GCP. `infra/modules/cluster/gcp-gke/outputs.tf` |
| 3 | What "burstable" means | t3 spends CPU credits, then drops to a baseline | e2 shares a core and bursts for a while | The shape table pairs vCPU, memory and class, and costs are compared only within a class. `infra/modules/cell/shapes.tf` |
| 4 | Who decides when Kubernetes upgrades | You do. Falling behind is billed as extended support | The release channel upgrades by itself | Standard support only on EKS, the Regular channel on GKE, and a `patch-only` parity exception, which the checker honours only while the minor versions match. `control-plane/parity-checker/parity/engine.py` |
| 5 | Whether a NetworkPolicy does anything | Ignored until the VPC CNI is told to enforce it | Enforced by Dataplane V2 | The add-on's flag is set in Terraform. Without it the policies exist, count as equal, and block nothing. `infra/modules/cluster/aws-eks/main.tf` |
| 6 | Tuning managed Postgres | Parameter groups | Database flags | Parity compares an allowlist of settings by value, not by how they were set (`pg.params`). `parity/contract.yaml` |
| 7 | How Ansible reaches a VM with no public SSH | SSM Session Manager, with a bucket for file transfer | IAP TCP forwarding and OS Login | The only per-cloud connection settings. `ansible/inventories/group_vars/cloud_{aws,gcp}.yml` |
| 8 | What leaving the network costs | NAT gateway, per hour and per GB | Cloud NAT, priced differently | It lands in the ledger as the provider bills it, and per-request cost carries the difference. Not measured yet: no real bill has been read |
| 9 | What a label may contain | Tags take nearly any character | Labels take lowercase letters, digits, `-` and `_` | One key style valid on both (`cb-cell`), required by policy on every resource. `infra/policy/tags.rego` |
| 10 | How a registry mirror is addressed | A path prefix on your ECR, with credentials in a specially named secret | A separate repository hostname | One per-cell value, `imageRegistryMirror`. `infra/modules/registry-mirror` |
| 11 | What a load balancer calls healthy | Target health, checked from inside the region | Checked from Google's own probers | Neither decides. Cloudflare's monitor on `/healthz/cell` is the only judge of a cell. `infra/live/global/30-traffic` |
| 12 | What's free | Account credits | Trial credit, and a management credit for one zonal cluster | Credits never enter a unit cost. They're shown beside it. `control-plane/api/cpapi/queries.py` |

## What moving would actually take

- **To the other cloud we already run:** traffic weights. That's what the drills rehearse.
- **To a third cloud:** new implementations of rows 1, 2, 5, 6, 7 and 10, matching shapes for row 3, and a facts adapter for the parity check. The services, charts, playbooks and dashboards don't change.
- **Off Cloudflare:** the hardest one. Weighted steering with session affinity, health monitors, Access and the tunnel are all its features, and nothing here abstracts them. [ADR 7](adr/README.md) names it as the single point of failure.

## What isn't in the table, because it's the same

Kubernetes 1.36, PostgreSQL 18 and Valkey 9 were each chosen as the newest version both clouds offer as a managed service. That's a real cost too: whichever cloud ships a version first, the project waits for the other.
