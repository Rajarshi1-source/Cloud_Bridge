# Scaling decisions

Each decision says what it was chosen against, what it costs, and the number that would change it. Every figure here was measured on the local twin (two k3s containers sharing one 7.6 GiB WSL machine) unless it says otherwise. None was measured on a cloud.

## 1. Failover capacity: warm standby that can grow, not twice the machines

With a 70/30 split, the GCP cell normally carries about 30% of the load and has to be able to carry all of it.

| Option | Cost | Time to take everything |
|---|---|---|
| Both cells sized for 100% all the time | Roughly double the compute | Nothing to wait for |
| **Sized for the current share, HPA max sized for 100%, pre-warm before a planned shift (chosen)** | Current load plus headroom | The pre-warm, which a drill measures |
| Cold standby, scaled to zero | Lowest | Long, and it breaks the warm floor |

An unplanned failover relies on how fast autoscaling reacts. If drills on a real cell show that's too slow, the answer is a higher `minReplicas` on the smaller cell, and that cost shows up in cost per request before anyone commits to it.

**Change it when:** a managed-cell drill shows the pre-warm takes longer than the failure it's protecting against.

## 2. Capacity is measured per pod, and divided by fan-out

```
capacity_rps(cell)  = min over services( hpa_max x per_pod_rps / fanout )
capacity_ratio      = capacity_rps(cell) / peak gateway RPS across all cells
maxReplicas         = ceil(1.2 x peak_gateway_rps_all_cells x fanout / per_pod_rps)
```

Dividing by fan-out matters. Each gateway request makes 1.17 inventory calls, so an inventory pod serves fewer *gateway* requests than its own rate suggests. The first draft of the plan multiplied here, which overstates capacity. The formula lives only in the control-plane API (`control-plane/api/cpapi/capacity.py`), so the playbook, the dashboard and the recommender can't disagree.

What k6 recorded (`gitops/cells/<cell>/capacity.yaml`, on 3 Nov 2026, p95 < 300 ms and errors < 0.5%):

| Cell | Held | p95 | Gateway per pod | Order per pod (fan-out) | Inventory per pod (fan-out) | Capacity at 1 replica each |
|---|---|---|---|---|---|---|
| `cb-aws-local` | 40 RPS | 27 ms | 40.2 | 7.7 (0.19) | 47.8 (1.19) | 40.2 RPS |
| `cb-gcp-local` | 20 RPS | 29 ms | 20.2 | 3.9 (0.19) | 23.7 (1.17) | 20.2 RPS |

**These are lower bounds, and they don't compare the clouds.** The two cells are identical containers on one machine, yet they measured 20 and 40 RPS, and one cell measured 10 and 20 across runs. The step above failed with low latency, on a breaker opened by a stall in the other cell sharing the machine. Nothing here says one cloud is faster.

**The saga refuses at a ratio below 1.2.** The refusal is tested on the twin, for an undersized cell and for a cell that was never measured. A cell with no measurement refuses rather than guesses.

## 3. Evacuation shifts in steps, and each step can stop it

Moving from 70/30 goes through 50, 25 and 0 on the leaving cell, waiting 150 s at each (two monitor intervals plus drain) and then reading burn rate and p95 on the receiving cell. The limits are burn 6 and p95 600 ms.

| Option | Time | What happens if the receiving cell can't cope |
|---|---|---|
| Flip straight to 0/100 | Seconds | Every user hits it at once, and one incident becomes two |
| **Steps with a gate (chosen)** | 469 s measured at the defaults | The gate stops it at the first bad step and restores the recorded weights |

Measured: a deliberate fault at 50/50 aborted with burn 155, and the edge returned to 70/30. A gate with nothing to read also aborts, because silence isn't health. That check found that the allocator's own calls were keeping a cell with no users looking healthy, so the SLIs now leave out `/admin`.

Cloudflare's own monitor still handles a cell that's hard down, in about 2 to 3 minutes. This path is for the slow burn a health check can't see. The latest full drill moved all traffic in 476 s and back in 314 s, with 0 of 7,527 client requests failed ([report](drills/2026-12-19-2029-aws-to-gcp-twin.md)).

Since Week 8 such an alert starts this path by itself. Outside production it starts a drill, at most once an hour per environment. In production it only asks, and a person approves. Tested on the twin by breaking a cell: the alert started its own drill, which completed ([report](drills/2026-12-19-1855-aws-to-gcp-twin.md)).

## 4. Budget cells run one replica of everything

A starting JVM pegs its CPU, so the HPA used to add a second replica of every service at each restart. That didn't fit, and the twin's cell ran out of memory and looped. `replicas.max` is 1 on budget cells, which has three effects:

- `capacity_rps` is exactly one pod's number.
- A rolling update replaces pods rather than running old and new together for long.
- Canary "10%" is really one new pod beside one old pod, with connections deciding the real share. With the JDK client's 30 s idle connections, the old pod took about ten times the new one's orders, so idle connections are now closed after a second.

Managed cells keep the chart's minimum of 2 and maximums of 6, 10 and 10. **Those maximums are still placeholders**, because per-pod numbers from a 2 GiB budget pod don't describe a managed node. Running `tools/load/measure_capacity.py` against the first managed cell gives the real inputs to the formula above.

**A question costs 25 MiB.** Canary analysis and OpenCost need to query a Prometheus, and one that can answer doesn't fit. Each cell runs a 25 MiB proxy to the central one instead. OpenCost itself takes 75 to 105 MiB, the room a canary's extra JVM needs, so it stays off.

**Fit is not proven on a real 2 GiB VM.** A cell here has a 3 GiB limit and used about 2.7 GiB including page cache. If it doesn't fit, the fallback is a larger budget shape on both clouds in the same change, since the parity contract compares shape class.

## 5. Stock scales by lease, not by a shared counter

The allocator gives each cell a share of stock in proportion to the weights in force, and a cell sells from its lease in one SQL statement. Selling never crosses clouds, so adding traffic to a cell adds no cross-cloud calls.

The allocator follows the last *applied* traffic change, not only the reviewed file: during a rehearsal drill, the GCP grant for one SKU rose from 803 to 2642 units as weights moved. Otherwise a cell evacuated-to with 30% of the stock would sell out half way through.

**The cost:** it never oversells and may briefly undersell. Stock stays stranded in an unreachable cell until its 15-minute lease expires, plus 60 s.

## 6. Each cell scales alone, so adding cells stays linear

Cells share nothing on the request path, and each has its own Argo CD pulling from Git. A third cell adds one Argo CD, one Prometheus agent and one set of stacks, and leaves the others untouched.

| Today | When | Change to | What the cells notice |
|---|---|---|---|
| One central Prometheus, 30 days | About 1M active series, or longer retention | Grafana Mimir or Thanos Receive | Nothing: same `remote_write` protocol |
| Cost ledger in partitioned Postgres | About 50M line items | Same, plus DuckDB over archived Parquet | Nothing |
| 10 stacks, one directory each | About 25 stacks, or a third cloud | Terramate or Terragrunt | Nothing: they formalise this layout |
| One control-plane VM (`e2-medium`) | Its failure hurts more than a dashboard outage | A second instance or managed Postgres | Nothing: cells keep serving, and sell until leases expire |
| One Argo CD per cell | Stays | A read-only aggregator for viewing | Nothing |

The Prometheus and ledger thresholds are published rules of thumb from the plan, not measured here.

## 7. Terraform state: one stack per cloud, environment and layer

| Option | Good | Bad |
|---|---|---|
| One state per environment, holding both clouds | One apply | A bad apply can reach both clouds, and one credential needs admin on both |
| One directory, CLI workspaces per cloud | Little code | Shared backend and credentials: not an isolation boundary, and easy to aim wrongly |
| **Directory per stack, sharing modules (chosen)** | Own backend, identity and approval per stack | More directories, and CI needs the dependency order |
| Terragrunt or Terramate now | Less boilerplate | Another tool, not yet needed at 10 stacks |

Workspaces appear only for short-lived `pr-<n>` previews in the dev account.

## 8. A cell is warm or drained, never in between

A cell is at 0 or at least 10%. At 3% a cell has cold caches, unJITed code and a scaled-in node pool, and it fails the moment real traffic arrives. Terraform validation, the break-glass script and the database's trigger all enforce the rule, so no path can skip it.

## 9. Cost may move traffic only as far as the evidence goes

The steering recommender looks for a cheaper split each week, and every limit on it is a scaling limit first:

| Limit | Value | Why |
|---|---|---|
| Headroom | Peak RPS at the new share x 1.2 stays within measured capacity | The same margin an evacuation needs |
| Latency | Predicted p95 up to 300 ms, with a steeper slope past the data | Latency bends upwards near a limit, so a straight line is too kind |
| Range | At most 10 points beyond the highest share seen | Nobody has measured what's past it |
| Step | 20 points a week | One surprise at a time |
| Significance | Marginal costs 3 standard errors apart | Two let pure noise move traffic in 22% of replays |

An unsafe split is corrected even when that costs more, and the step limit doesn't apply to a correction.

**Change it when:** real history exists. The backtest replays six synthetic scenarios, 100 seeds each, with 0 breaches of latency or capacity. That tests the policy. It can't say what the bills will do.

## What hasn't been tested

- Any of this on a real cloud, or Cloudflare's real timing. The twin's monitor runs every 10 s rather than 60 s.
- A managed cell's HPA reacting to load. Budget cells stop at one replica.
- A sustained rate above 40 RPS on one cell, or anything near the thresholds in section 6.
