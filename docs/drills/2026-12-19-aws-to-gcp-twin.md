# Drill report: cb-aws-local to cb-gcp-local

- **Outcome:** completed (drill)
- **Environment:** local
- **Started:** 2026-12-19 14:59:02 UTC
- **Finished:** 2026-12-19 15:22:08 UTC
- **Drill id:** `01a28ed0-40bf-72ef-847a-3973cddede0e`

## Measured

| What | Value |
|---|---|
| Capacity ratio before the shift | 11.85 |
| Capacity ratio after pre-warm | not measured |
| Pre-warm | not measured |
| Shift, first weight change to last gated step | 469 s |
| Failback | 308 s |
| Highest burn rate on the receiving cell | 0.00 |
| Gateway requests during the drill | 6906 |
| Gateway 5xx during the drill | 0 |

## Steps

| # | Weights | Burn rate | p95 | Decision | At (UTC) |
|---|---|---|---|---|---|
| 0 | aws 50, gcp 50 | 0.00 | 35.58 ms | advance | 15:01:42 |
| 1 | aws 25, gcp 75 | 0.00 | 46.76 ms | advance | 15:04:19 |
| 2 | aws 0, gcp 100 | 0.00 | 46.24 ms | advance | 15:06:56 |
| 100 | aws 0, gcp 100 | 0.00 | 22.70 ms | hold | 15:16:59 |

## What this does and doesn't prove

This ran on the local twin: two k3s cells on one machine behind a Traefik stand-in for Cloudflare, whose monitor runs every 10 s rather than 60 s. It proves the saga, the gates and the compensation. It says nothing about Cloudflare's own timing, or about a real cloud's capacity.

## What the client saw

7449 requests over 1492 s through the edge, each without a cookie, one in 20 an order. The first weight change was at second 105, and failback finished at second 1488.

**Between those two: 0 failed (5xx or no answer).** Over the whole run 0 failed, 0 of them with no answer. p95 44 ms, slowest 1475 ms.

| Status | Count |
|---|---|
| order 201 | 373 |
| read 200 | 7076 |

Which cell answered, per 30 s:

| Second | cb-aws-local | cb-gcp-local |
|---|---|---|
| 0 | 105 | 45 |
| 30 | 105 | 45 |
| 60 | 105 | 45 |
| 90 | 92 | 58 |
| 120 | 75 | 75 |
| 150 | 75 | 75 |
| 180 | 75 | 75 |
| 210 | 75 | 75 |
| 240 | 66 | 84 |
| 270 | 38 | 112 |
| 300 | 37 | 113 |
| 330 | 38 | 112 |
| 360 | 37 | 113 |
| 390 | 38 | 112 |
| 420 | 0 | 150 |
| 450 | 0 | 150 |
| 480 | 0 | 150 |
| 510 | 0 | 150 |
| 540 | 0 | 150 |
| 570 | 0 | 150 |
| 600 | 0 | 150 |
| 630 | 0 | 150 |
| 660 | 0 | 150 |
| 690 | 0 | 150 |
| 720 | 0 | 150 |
| 750 | 0 | 150 |
| 780 | 0 | 150 |
| 810 | 0 | 150 |
| 840 | 0 | 150 |
| 870 | 0 | 150 |
| 900 | 0 | 150 |
| 930 | 0 | 150 |
| 960 | 0 | 150 |
| 990 | 0 | 150 |
| 1020 | 0 | 150 |
| 1050 | 0 | 150 |
| 1080 | 0 | 150 |
| 1110 | 0 | 150 |
| 1140 | 0 | 150 |
| 1170 | 33 | 117 |
| 1200 | 53 | 97 |
| 1230 | 53 | 97 |
| 1260 | 53 | 97 |
| 1290 | 53 | 97 |
| 1320 | 83 | 67 |
| 1350 | 106 | 44 |
| 1380 | 104 | 46 |
| 1410 | 105 | 45 |
| 1440 | 106 | 44 |
| 1470 | 69 | 30 |
