# Sourced by tools/dev/twin.sh. The steering recommender from bill to recorded decision: sample days in a scratch
# database, then the real API, the real CLI and the twin's measured capacity. Dropped at the end. The twin's own
# database has no bill, and there the recommender has to refuse.
STEER_DB=steer_scratch
steer_ok() { echo "ok   $1"; }
steer_bad() { echo "FAIL $1"; STEER_FAIL=1; }
steer_sql() { compose exec -T twin-cp-db psql -v ON_ERROR_STOP=1 -q -U allocator -d "${STEER_ON:-$STEER_DB}" "$@" | tr -d '\r'; }

steer() {
  STEER_FAIL=0
  local token dsn out rc id f url="https://example.test/pull/1"
  work=$(mktemp -d); chmod 777 "$work"      # not local: the exit trap still needs it
  token=$(sed -n 's/^CB_CP_TOKEN=//p' "$TWIN_DIR/control-plane/api.env")
  dsn="postgresql://cp_writer:$(cat "$TWIN_DIR/control-plane/cp_writer_password")@twin-cp-db:5432/$STEER_DB"
  cleanup_steer() {
    docker rm -f cb-twin-steer-api cb-twin-steer-dashboard >/dev/null 2>&1 || true
    rm -rf "$work"
    STEER_ON=allocator steer_sql -c "DROP DATABASE IF EXISTS $STEER_DB WITH (FORCE)" >/dev/null 2>&1 || true
  }
  trap cleanup_steer EXIT
  steer_cli() { # API address, then the CLI's arguments
    local api=$1; shift
    docker run --rm -u "$(id -u):$(id -g)" --network cb-twin_twin -e PYTHONPATH=/app -e PYTHONDONTWRITEBYTECODE=1 -e CB_CP_URL="$api" -e CB_CP_TOKEN="$token" \
      -v "$REPO/control-plane/steering":/app:ro -v "$work":/work cloudbridge/steering:local python -m steering "$@"
  }
  steer_api() { # method, path, body
    docker run --rm -i --network cb-twin_twin cloudbridge/steering:local python -c '
import sys,urllib.request
method,path,token=sys.argv[1:4]; body=sys.stdin.buffer.read() or None
r=urllib.request.Request("http://cb-twin-steer-api:8010"+path,data=body,method=method,headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"})
try: print(urllib.request.urlopen(r,timeout=60).read().decode())
except urllib.error.HTTPError as e: print(e.code,e.read().decode())' "$1" "$2" "$token" <<<"${3:-}"
  }
  steer_run() { # API address. Sets out and rc; each run starts from the reviewed 70/30
    printf '{"weights":{"aws":70,"gcp":30},"zone_id":"kept"}' >"$work/weights.json"; chmod 666 "$work/weights.json"
    rm -rf "$work/out"; rc=0
    out=$(steer_cli "$1" propose --weights /work/weights.json --backtest /work/backtest.json --out /work/out 2>&1) || rc=$?
  }
  steer_refuses() { # label, text
    steer_run http://cb-twin-steer-api:8010
    if [ "$rc" -eq 3 ] && grep -q "$2" <<<"$out" && [ ! -e "$work/out/decision.json" ]; then steer_ok "$1: $out"; else steer_bad "$1: exit $rc, $out"; fi
  }
  steer_is() { # label, python over d (the decision) and w (the weights file)
    if python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1]+"/out/decision.json")); w=json.load(open(sys.argv[1]+"/weights.json")); sys.exit(0 if eval(sys.argv[2]) else 1)' "$work" "$2"; then
      steer_ok "$1"; else steer_bad "$1: $(cat "$work/out/decision.json" 2>/dev/null | tr -d '\n' | cut -c1-900)"; fi
  }

  printf 'FROM python:3.14-slim\nRUN pip install --no-cache-dir numpy==2.5.0 PyYAML==6.0.3\n' | docker build -q -t cloudbridge/steering:local - >/dev/null
  docker run --rm -v "$REPO":/repo:ro -e PYTHONDONTWRITEBYTECODE=1 -v "$work":/work cloudbridge/steering:local \
    python /repo/evals/steering/backtest.py --out /work/backtest.json | tail -1 | sed 's/^/     backtest: /'

  echo "== the twin's own database: no bill, so no opinion"
  steer_run http://control-plane-api:8010
  [ "$rc" -eq 3 ] && steer_ok "$out" || steer_bad "exit $rc: $out"

  echo "== 28 sample days in a scratch database, aws billed in USD and gcp in INR"
  STEER_ON=allocator steer_sql -c "DROP DATABASE IF EXISTS $STEER_DB WITH (FORCE)" -c "CREATE DATABASE $STEER_DB"
  while read -r f; do steer_sql <"$f"; done < <(printf '%s\n' "$REPO"/control-plane/migrations/V*.sql | sort -V)
  docker run --rm --network cb-twin_twin -e DATABASE_URL="$dsn" -e CB_CELLS_FILE=/parity/cells.yaml -v "$REPO/parity":/parity:ro cloudbridge/cost-collector:local cells >/dev/null
  # The truth to find. aws: 800 INR a day plus 0.30 per 1,000 requests, billed at 80 INR to the dollar.
  # gcp: 600 a day plus 0.20 per 1,000. A million requests a day, aws's share going 60, 65, 70, 75, with 0.5% noise on
  # the bill. Each day's bill arrives as two lines, and a credit that must not count.
  steer_sql <<'SQL'
CREATE TEMP TABLE sample AS
  SELECT current_date - n AS day, 0.60 + 0.05 * (n % 4) AS aws_share, 1 + 0.005 * sin(n * 2.1) AS wobble FROM generate_series(1, 28) n;
INSERT INTO request_volume_daily (day, cell_id, service, requests, errors, p95_ms)
  SELECT day, 'cb-aws-local', 'api-gateway', round(1000000 * aws_share), 0, 90 + 60 * aws_share FROM sample
  UNION ALL SELECT day, 'cb-gcp-local', 'api-gateway', round(1000000 * (1 - aws_share)), 0, 80 + 60 * (1 - aws_share) FROM sample;
CREATE TEMP TABLE bill AS
  SELECT day, 'cb-aws-local' AS cell, 'USD' AS ccy, 'AWS' AS provider, (800 + 300 * aws_share) * wobble / 80 AS cost FROM sample
  UNION ALL SELECT day, 'cb-gcp-local', 'INR', 'Google Cloud', (600 + 200 * (1 - aws_share)) * wobble FROM sample;
INSERT INTO cost_line_items (provider_name, billing_account_id, charge_period_start, charge_period_end, charge_category, billed_cost,
                             effective_cost, billing_currency, tags, source_file)
  SELECT provider, 'sample', day, day + 1, category, amount, amount, ccy, jsonb_build_object('cb-cell', cell), 'sample'
  FROM bill, LATERAL (VALUES ('Usage', cost * 0.6), ('Usage', cost * 0.4), ('Credit', -cost)) line(category, amount);
INSERT INTO traffic_changes (weights, source) VALUES ('{"aws":70,"gcp":30}', 'manual');
SQL
  docker rm -f cb-twin-steer-api >/dev/null 2>&1 || true
  docker run -d --name cb-twin-steer-api --network cb-twin_twin --env-file "$TWIN_DIR/control-plane/api.env" -e DATABASE_URL="$dsn" \
    -e CB_REPO_DIR=/repo -e CB_PROM_URL=http://prometheus:9090 -e CB_ENV=local -v "$REPO/gitops":/repo/gitops:ro \
    -v "$REPO/infra/live/global/30-traffic":/repo/infra/live/global/30-traffic:ro cloudbridge/cp-api:local >/dev/null
  for _ in $(seq 20); do steer_api GET /healthz 2>/dev/null | grep -q . && break; sleep 1; done

  steer_refuses "dollars with no recorded rate" "USD"
  docker run --rm --network cb-twin_twin -e DATABASE_URL="$dsn" -e CB_CELLS_FILE=/parity/cells.yaml -v "$REPO/parity":/parity:ro cloudbridge/cost-collector:local \
    fx --currency USD --rate 80 --source "sample" --day "$(date -u -d '30 days ago' +%F)" | sed 's/^/     /'
  steer_refuses "a rate more than a week older than the bill" "USD"
  steer_sql -c "INSERT INTO fx_daily (day, from_ccy, rate, source) SELECT current_date - n, 'USD', 80, 'sample' FROM generate_series(1, 35, 5) n ON CONFLICT DO NOTHING"

  steer_run http://cb-twin-steer-api:8010
  echo "     $out" | cut -c1-400
  [ "$rc" -eq 0 ] && steer_ok "a decision" || { steer_bad "exit $rc"; docker logs --tail 15 cb-twin-steer-api; }
  steer_is "it finds aws's marginal cost, 0.30 per 1,000, within 3 standard errors" "abs(d['model']['aws']['marginal_per_1k']-0.30) < 3*d['model']['aws']['marginal_se_per_1k'] and d['model']['aws']['marginal_per_1k'] > 0.25"
  steer_is "and gcp's, 0.20: the credits never counted" "abs(d['model']['gcp']['marginal_per_1k']-0.20) < 3*d['model']['gcp']['marginal_se_per_1k'] and d['model']['gcp']['marginal_per_1k'] > 0.15"
  steer_is "the newest day is left out of the fit: 27 days" "d['model']['days'] == 27"
  steer_is "it moves traffic to the cheaper cell, at most 20 points" "50 <= d['proposed']['aws'] < 70 and sum(d['proposed'].values()) == 100"
  steer_is "only the weights changed in the reviewed file" "w == {'weights': d['proposed'], 'zone_id': 'kept'}"
  cp "$work/out/decision.json" "$work/move.json"

  echo "== what the control plane keeps of it"
  if steer_cli http://cb-twin-steer-api:8010 record --out /work/out >/dev/null 2>&1; then steer_bad "a move was recorded with no pull request"; else steer_ok "a move with no pull request isn't recorded"; fi
  id=$(steer_cli http://cb-twin-steer-api:8010 record --out /work/out --pr-url "$url" | tr -d '\r')
  [ "$(steer_sql -Atc "SELECT decided FROM steering_recommendations WHERE id='$id'")" = pending ] && steer_ok "recorded as pending, with its pull request" || steer_bad "not recorded as pending"
  steer_cli http://cb-twin-steer-api:8010 record --out /work/out --pr-url "$url-2" >/dev/null
  [ "$(steer_sql -Atc "SELECT decided FROM steering_recommendations WHERE id='$id'")" = closed ] && steer_ok "the next one closes it" || steer_bad "the older one stayed open"
  steer_api POST /traffic-changes "{\"weights\":$(python3 -I -c 'import json,sys;print(json.dumps(json.load(open(sys.argv[1]))["proposed"]))' "$work/move.json"),\"source\":\"recommender\",\"pr_url\":\"$url-2\"}" >/dev/null
  [ "$(steer_sql -Atc "SELECT string_agg(decided, ' ' ORDER BY created_at) FROM steering_recommendations")" = "closed merged" ] && steer_ok "applying that pull request marks it merged" || steer_bad "$(steer_sql -Atc 'SELECT decided FROM steering_recommendations')"
  steer_api GET /steering/inputs | python3 -I -c 'import json,sys; sys.exit(json.load(sys.stdin)["last_direction"] != -1)' && steer_ok "and the next run knows which way it last moved" || steer_bad "last_direction isn't -1"

  echo "== when it must not decide"
  steer_refuses "the edge isn't at the reviewed weights" "in flight"
  steer_sql -c "INSERT INTO traffic_changes (weights, source) VALUES ('{\"aws\":70,\"gcp\":30}', 'manual')"
  steer_sql -c "UPDATE cost_line_items SET charge_period_start = charge_period_start - interval '5 days', charge_period_end = charge_period_end - interval '5 days'"
  steer_refuses "a bill that stopped five days ago" "h old"
  steer_sql -c "DELETE FROM cost_line_items WHERE tags->>'cb-cell' = 'cb-gcp-local'"
  steer_refuses "a bill from one cloud only" "no billing data from both clouds"

  echo "== plan-risk reports"
  local sha report
  sha=$(printf 'a%.0s' {1..64})
  report() { echo "{\"pr_number\":7,\"stack\":\"aws-budget/10-foundation\",\"plan_sha256\":\"$sha\",\"verdict\":\"block\",\"findings\":[],\"overridden\":$1,\"approver\":$2}"; }
  steer_api POST /plan-risk/reports "$(report false null)" >/dev/null
  steer_api POST /plan-risk/reports "$(report true '"someone"')" >/dev/null
  [ "$(steer_sql -Atc "SELECT count(*), bool_and(overridden), max(approver) FROM plan_risk_reports")" = "1|t|someone" ] && steer_ok "an override updates its plan's one row and names who allowed it" || steer_bad "$(steer_sql -Atc 'TABLE plan_risk_reports')"
  steer_sql -c "UPDATE plan_risk_reports SET approver = NULL" >/dev/null 2>&1 && steer_bad "the database took an override with no name" || steer_ok "the database itself refuses an override with no name"

  echo "== the dashboard, reading the scratch database"
  local page text want
  docker run -d --name cb-twin-steer-dashboard --network cb-twin_twin --env-file "$TWIN_DIR/control-plane/api.env" \
    -e CP_API_URL=http://cb-twin-steer-api:8010 cloudbridge/cp-dashboard:local >/dev/null
  for page in "steering|aws 70, gcp 30 to aws 50, gcp 50" "steering|27 days fitted" "plan-risk|someone"; do
    want=${page#*|}; page=${page%%|*}
    for _ in $(seq 20); do
      text=$(docker run --rm --network cb-twin_twin cloudbridge/steering:local python -c '
import re,sys,urllib.request
html=urllib.request.urlopen("http://cb-twin-steer-dashboard:3001/"+sys.argv[1],timeout=30).read().decode()
print(re.sub(r"<script.*?</script>|<[^>]*>","",html,flags=re.S))' "$page" 2>/dev/null) && break; sleep 1
    done
    grep -qF "$want" <<<"$text" && steer_ok "/$page shows \"$want\"" || steer_bad "/$page doesn't show \"$want\": $(cut -c1-300 <<<"$text")"
  done
  if [ -n "${CB_STEER_IMAGE:-}" ]; then      # the README's picture of it, which its caption calls a sample
    docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp --network cb-twin_twin --ipc=host -v "$(dirname "$CB_STEER_IMAGE")":/out mcr.microsoft.com/playwright/python:v1.56.0-noble \
      sh -c 'pip install --quiet --disable-pip-version-check playwright==1.56.0 && python -c "
import sys
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    page = p.chromium.launch().new_page(viewport={\"width\": 1280, \"height\": 800})
    page.goto(\"http://cb-twin-steer-dashboard:3001/steering\", wait_until=\"networkidle\")
    page.screenshot(path=\"/out/\" + sys.argv[1], full_page=True)" "$1"' sh "$(basename "$CB_STEER_IMAGE")"
  fi

  [ "$(STEER_ON=controlplane steer_sql -Atc 'SELECT (SELECT count(*) FROM steering_recommendations) + (SELECT count(*) FROM plan_risk_reports) + (SELECT count(*) FROM cost_line_items)')" = 0 ] \
    && steer_ok "the twin's own database holds none of this" || steer_bad "sample data reached the twin's own database"
  cleanup_steer; trap - EXIT
  [ "$STEER_FAIL" -eq 0 ] && echo "TWIN STEER PASSED" || { echo "TWIN STEER FAILED"; exit 1; }
}
