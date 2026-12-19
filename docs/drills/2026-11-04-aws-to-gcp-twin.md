# Drill report: cb-aws-local to cb-gcp-local

- **Outcome:** rolled_back (drill)
- **Environment:** local
- **Started:** 2026-11-04 00:50:40 UTC
- **Finished:** 2026-11-04 00:55:18 UTC
- **Drill id:** `01a1a409-5f4a-76c5-8f29-43c86f90a7d9`

## Measured

| What | Value |
|---|---|
| Capacity ratio before the shift | 2.09 |
| Capacity ratio after pre-warm | not measured |
| Pre-warm | not measured |
| Shift, first weight change to last gated step | 270 s |
| Failback | not measured |
| Highest burn rate on the receiving cell | 91.98 |
| Gateway requests during the drill | 1162 |
| Gateway 5xx during the drill | 586 |

## Steps

| # | Weights | Burn rate | p95 | Decision | At (UTC) |
|---|---|---|---|---|---|
| 0 | aws 50, gcp 50 | 91.98 | 8147.22 ms | abort | 00:55:15 |

## What this does and doesn't prove

This ran on the local twin: two k3s cells on one machine behind a Traefik stand-in for Cloudflare, whose monitor runs every 10 s rather than 60 s. It proves the saga, the gates and the compensation. It says nothing about Cloudflare's own timing, or about a real cloud's capacity.

## What the client saw

1955 requests over 391 s through the edge, each without a cookie, one in 20 an order. The first weight change was at second 116, and failback finished at second 389.

**Between those two: 736 failed (5xx or no answer).** Over the whole run 739 failed, 418 of them with no answer. p95 92 ms, slowest 113578 ms.

| Status | Count |
|---|---|
| order 0 | 25 |
| order 201 | 63 |
| order 409 | 1 |
| order 503 | 9 |
| read 0 | 393 |
| read 200 | 1152 |
| read 503 | 312 |

The first 200 orders not accepted and failures:

| Second | Request | Status | Cell | During the shift |
|---|---|---|---|---|
| 0 | order | no answer | none | no |
| 4 | order | 503 | cb-aws-local | no |
| 24 | order | 503 | cb-gcp-local | no |
| 318 | read | 503 | cb-gcp-local | yes |
| 318 | read | 503 | cb-gcp-local | yes |
| 318 | read | 503 | cb-gcp-local | yes |
| 318 | read | 503 | cb-gcp-local | yes |
| 318 | read | 503 | cb-gcp-local | yes |
| 317 | order | no answer | none | yes |
| 317 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | order | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | order | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | order | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 318 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | order | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 319 | read | no answer | none | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 319 | read | no answer | none | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | order | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | order | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 319 | read | no answer | none | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 319 | read | no answer | none | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | order | no answer | none | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 319 | read | no answer | none | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 319 | read | no answer | none | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | order | no answer | none | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 322 | read | 503 | cb-aws-local | yes |
| 322 | read | 503 | cb-aws-local | yes |
| 322 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | order | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 322 | read | 503 | cb-aws-local | yes |
| 322 | read | 503 | cb-aws-local | yes |
| 322 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 321 | read | 503 | cb-aws-local | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 322 | read | 503 | cb-aws-local | yes |
| 319 | order | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 319 | read | no answer | none | yes |
| 320 | read | no answer | none | yes |

Which cell answered, per 30 s:

| Second | cb-aws-local | cb-gcp-local | none |
|---|---|---|---|
| 0 | 104 | 45 | 1 |
| 30 | 104 | 46 | 0 |
| 60 | 105 | 45 | 0 |
| 90 | 103 | 47 | 0 |
| 120 | 76 | 74 | 0 |
| 150 | 75 | 75 | 0 |
| 180 | 59 | 60 | 0 |
| 300 | 98 | 99 | 434 |
| 330 | 71 | 71 | 8 |
| 360 | 78 | 72 | 0 |
| 390 | 3 | 2 | 0 |
