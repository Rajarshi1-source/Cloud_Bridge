# IaC pipeline: what to configure, and how it behaves

The workflows are safe to merge before any cloud exists: a stack whose identity isn't configured shows
"not planned" in the PR comment and fails nothing. This page is the switch-on list.

## Which stacks the pipeline runs

| Stack | Plan on PR | Apply on merge | Environment |
|---|---|---|---|
| `aws-budget/10-foundation` | yes | yes | `aws-budget` |
| `gcp-budget/10-foundation` | yes | yes | `gcp-budget` |
| `global/30-traffic` | yes | yes | `traffic-prod` |

Left out on purpose:

- `*-dev`: ephemeral, run by `ephemeral-up.yml` and the TTL reaper.
- `global/00-ci-identity`: creates the identities the pipeline would need, so a person applies it.
- `global/20-origin-tls`: its state holds a private key, and the plan identity is refused access to it.
- `global/40-control-plane`: its state holds the tunnel token and the Access secrets, so a person applies it (below).

## Switching it on

1. Apply the identities yourself, once:

   ```bash
   cd infra/live/global/00-ci-identity && terraform init && terraform apply
   ```

2. Set these from `terraform output`, under Settings > Secrets and variables > Actions.

   Repository variables:

   | Name | Value |
   |---|---|
   | `AWS_PLAN_ROLE` | output `AWS_PLAN_ROLE` |
   | `GCP_PLAN_SA` | output `GCP_PLAN_SA` |
   | `GCP_WIF_PROVIDER` | the existing Workload Identity provider |
   | `CLOUDFLARE_ZONE_ID`, `CLOUDFLARE_ACCOUNT_ID` | your zone and account |

   Repository secrets:

   | Name | Value |
   |---|---|
   | `CB_PLAN_KEY` | a long random string (`openssl rand -hex 32`): encrypts saved plans between jobs |
   | `INFRACOST_API_KEY` | optional: without it the cost delta reads "not measured", never zero |
   | `CLOUDFLARE_READ_TOKEN` | read-only token, for planning `30-traffic` |

3. Create three environments, each with required reviewers. Without reviewers, an apply runs unattended.

   | Environment | Variable or secret |
   |---|---|
   | `aws-budget` | variable `AWS_APPLY_ROLE` (output `apply_identities`) |
   | `gcp-budget` | variable `GCP_APPLY_SA` (output `apply_identities`) |
   | `traffic-prod` | variable `GCP_APPLY_SA`, secret `CLOUDFLARE_API_TOKEN` |

## Switching on the control plane, drills and the ring

Built in Week 7, and never run on a real account. Each workflow reports "not measured" until its variable is set.

1. Apply `infra/live/global/40-control-plane`, with `TF_VAR_gcp_project_id`, `TF_VAR_account_id`, `TF_VAR_zone_id` and `TF_VAR_dashboard_emails` set. It creates the VM, the tunnel and four Access applications. The VM has no inbound port except SSH through IAP.

   ```bash
   cd infra/live/global/40-control-plane && terraform init && terraform plan -out=tfplan && terraform apply tfplan
   ```

2. Configure the VM. The playbook's header lists the environment it reads.

   ```bash
   cd ansible && ansible-playbook -i inventories/control_plane_gcp.yml playbooks/control_plane.yml
   ```

3. Set the workflows' variables and secrets:

   | Name | Kind | Value |
   |---|---|---|
   | `CB_DRILL_ENV` | variable | the cells' environment, such as `budget` |
   | `CB_CP_URL`, `CB_PROM_URL` | variable | outputs `cp_api_url` and `prom_url` |
   | `CLOUDFLARE_LB_ID`, `CLOUDFLARE_POOL_IDS` | variable | from `30-traffic`; the pools as `{"aws":"...","gcp":"..."}`, for break-glass |
   | `CB_CP_TOKEN` | secret | the API's token, in the VM's `secrets/api_token` |
   | `CB_CP_ACCESS_ID`, `CB_CP_ACCESS_SECRET` | secret | Secret Manager, `cb-cp-cp-client` |
   | `CB_PROM_ACCESS_ID`, `CB_PROM_ACCESS_SECRET` | secret | Secret Manager, `cb-cp-prom-reader` |
   | `CLOUDFLARE_API_TOKEN` | secret | in `traffic-dev` and `traffic-prod`: Load Balancing on one zone |
   | `CB_BOT_TOKEN` | secret | optional: without it, checks don't start by themselves on the PRs these workflows open |

4. Create the environments `traffic-dev` (scheduled drills, no reviewers, or the Sunday run waits forever) and `traffic-prod` (real evacuations, **with** reviewers).
5. Turn each one on when its part is ready: `CB_DRILL_ENABLED`, `CB_RING_PROMOTE_ENABLED` and `CB_PARITY_ENABLED`, all `true`.
6. Give the cells `CB_ARGO_DISPATCH_TOKEN`, a fine-grained token with Contents write on this repository only, and configure them again. Argo CD then reports each finished sync, which starts a parity run and, for the canary ring, the soak.

7. Give the cells `CF_PROM_CLIENT_ID` and `CF_PROM_CLIENT_SECRET` (Secret Manager, `cb-cp-prom-reader`) when you configure them. That is how a canary's analysis reaches the central Prometheus through Access. Then set `observability.enabled` and `analysis.enabled` to `true` in **both** budget cells' values, in one PR.
8. Alerts can start work once the control-plane playbook ran with `CB_GITHUB_TOKEN`, a fine-grained token with Actions write on this repository only. A fast burn then starts `drill.yml` outside prod, at most once an hour. In prod it starts `evacuate.yml`, which waits for a reviewer in `traffic-prod`.
9. The steering recommender needs nothing switched on: `steer.yml` runs every Monday once `CB_CP_URL` is set, and refuses until both clouds have 21 days of bills, requests and latency. A bill in dollars also needs a rate, recorded at least weekly:

   ```bash
   docker compose -f control-plane/deploy/compose.yaml --profile jobs run --rm collector fx --currency USD --rate <rate> --source "RBI reference rate"
   ```

Still to do with the first real cell: **parity can't reach it yet.** `parity.yml` needs a cloud login and a kubeconfig. Until then, turning it on reports every check as unknown and fails.

## What a PR shows

One sticky comment, updated in place, with a row per affected stack: change counts, plan risk, cost delta and the
Conftest result. Both clouds sit side by side, and a change that plans on only one cloud is called out.
The static checks (tflint, Trivy, Conftest's own tests) are in the same comment.

### When plan risk says block

A block means the plan destroys something that holds data, removes the load balancer, or opens a port other than 80 or 443 to the world. The rules are in `control-plane/plan-risk/rules.py`, and they decide alone.

If the change is meant:

1. Read the plan in the comment.
2. Add the `allow-destructive` label. Every check runs again, and the comment names you as the one who allowed it. With a control plane, `plan_risk_reports` keeps that too, and an override that couldn't be recorded doesn't count.

The label only counts if it was added after a plan of the newest commit had finished, since nobody could have read it before. So a new commit needs the label taken off and put on again. A stack with no verdict at all can't be overridden.

At apply, the fresh plan is judged again, and a block is refused unless the merged PR carried the label.

**What this doesn't stop:** anyone who can label can allow, including the PR's author. The rules run from the PR's own code, so a PR that edits them needs a careful reader. Required reviewers on the apply environments are the second pair of eyes.

**Optional summary.** With `CB_LLM_BASE_URL` and `CB_LLM_MODEL` (variables) and `CB_LLM_API_KEY` (secret), a language model adds three sentences to the comment, from any endpoint that speaks the OpenAI chat format. It gets resource addresses and never values, has no say in the verdict, and is dropped if it names a resource that isn't in the plan. It hasn't been tried against a real model.

## What happens on merge

For each affected stack, in dependency order:

1. The plan job runs outside any environment with the read-only plan identity, and
   uploads the plan encrypted (kept 1 day) with its SHA-256 in the job summary.
2. The apply job waits in the environment for a reviewer.
3. After approval it decrypts the plan, checks the hash against the plan job's output, and applies exactly
   that file. If state moved in between, Terraform refuses the saved plan: re-run the workflow.

`concurrency: tf-<stack>` queues a second run instead of cancelling a running apply.

## Drift

`drift.yml` plans every pipeline stack nightly at 02:30 IST with the plan identity. Changes open or update
one issue per stack, labelled `drift`, listing the changed resource addresses but no values.

## Not yet proven

None of this has run against a real cloud (the drill, ring and control-plane parts included):

- the OIDC and Workload Identity trust conditions
- the apply identities' permissions, which may turn out too narrow on the first real apply
- Conftest on a real `plan.json`: its rules are tested only against fixtures, so the first real plan could
  show a false positive
- the Infracost output, which needs an API key

Expect small fixes on first use, and record them in `.claude/skills/cloudbridge-iac-pipeline`.
