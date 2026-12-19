# Sourced by tools/dev/twin.sh. The real playbooks against the twin, from where a GitHub runner stands: a container
# outside the cells that reaches the API and Prometheus only through Access. `drill_run` writes a report into
# docs/drills/. `drill_checks` makes each way of not finishing happen for real.
drill_ok() { echo "ok   $1"; }
drill_bad() { echo "FAIL $1"; DRILL_FAIL=1; }
DRILL_DIR() { echo "$TWIN_DIR/drills"; }

drill_env_value() { sed -n "s/^$2=//p" "$TWIN_DIR/$1"; }

drill_playbook() { # playbook, then ansible-playbook arguments. Extra environment: DRILL_DOCKER_ENV.
  docker build -q -t "$TOOLBOX_IMAGE" -f "$REPO/tools/dev/ansible-toolbox.Dockerfile" "$REPO/tools/dev" >/dev/null
  local playbook=$1; shift
  # shellcheck disable=SC2086
  docker run --rm --network cb-twin_twin \
    -v "$REPO":/work:ro -v "$TWIN_DIR/edge":/twin-edge -v "$TWIN_DIR/pki/ca.crt":/usr/local/share/ca-certificates/twin.crt:ro \
    -v /var/run/docker.sock:/var/run/docker.sock \
    -e ANSIBLE_CONFIG=/work/ansible/ansible.cfg -e ANSIBLE_FORCE_COLOR=0 -e PYTHONDONTWRITEBYTECODE=1 \
    -e CB_ENV="${DRILL_ENV:-local}" -e CB_CP_API="https://cp.$DOMAIN:$EDGE_PORT/api" -e CB_PROM_URL="https://prom.$DOMAIN:$EDGE_PORT" \
    -e CB_CP_TOKEN="$(drill_env_value control-plane/api.env CB_CP_TOKEN)" \
    -e CB_CP_ACCESS_ID="$(drill_env_value access/cp.env CF_ACCESS_CLIENT_ID)" -e CB_CP_ACCESS_SECRET="$(drill_env_value access/cp.env CF_ACCESS_CLIENT_SECRET)" \
    -e CF_ACCESS_CLIENT_ID="$(drill_env_value access/prom.env CF_ACCESS_CLIENT_ID)" -e CF_ACCESS_CLIENT_SECRET="$(drill_env_value access/prom.env CF_ACCESS_CLIENT_SECRET)" \
    ${DRILL_DOCKER_ENV:-} -w /work/ansible "$TOOLBOX_IMAGE" \
    sh -c 'update-ca-certificates >/dev/null 2>&1; exec ansible-playbook -i localhost, -c local "$@"' sh "playbooks/$playbook" \
    -e traffic_backend="${DRILL_BACKEND:-twin}" \
    -e '{"kubectl_overrides":{"cb-aws-local":["docker","exec","cb-twin-cell-aws-1","kubectl"],"cb-gcp-local":["docker","exec","cb-twin-cell-gcp-1","kubectl"]}}' \
    "$@"
}

traffic_start() { # requests per second, seconds
  mkdir -p "$(DRILL_DIR)"; chmod a+rwx "$(DRILL_DIR)"
  docker rm -f cb-twin-traffic >/dev/null 2>&1 || true
  rm -f "$(DRILL_DIR)/traffic.json"
  docker run -d --name cb-twin-traffic --network cb-twin_twin -v "$REPO/tools/dev/twin":/app:ro -v "$(DRILL_DIR)":/out -v "$TWIN_DIR/pki/ca.crt":/ca.crt:ro \
    "$TOOLBOX_IMAGE" python3 -I /app/traffic.py "$HOST" "$EDGE_PORT" "$1" "$2" /out/traffic.json /ca.crt >/dev/null
}

traffic_stop() { # waits for the summary
  touch "$(DRILL_DIR)/traffic.json.stop"
  docker wait cb-twin-traffic >/dev/null 2>&1 || true
  docker logs --tail 5 cb-twin-traffic 2>&1 | grep -i -E 'error|Traceback' || true
  docker rm -f cb-twin-traffic >/dev/null 2>&1 || true
  rm -f "$(DRILL_DIR)/traffic.json.stop"
}

cp_sql() { compose exec -T twin-cp-db psql -U allocator -d controlplane -Atc "$1" | tr -d '\r'; }
edge_weights() { python3 -I -c '
import json,sys
w={s["name"].split("-")[1]:s["weight"] for s in json.load(open(sys.argv[1]))["http"]["services"]["weighted"]["weighted"]["services"]}
print(" ".join(f"{k}={w[k]}" for k in sorted(w)))' "$TWIN_DIR/edge/lb.yaml"; }
reviewed_weights() { python3 -I -c '
import json,sys
w=json.load(open(sys.argv[1]))["weights"]
print(" ".join(f"{k}={w[k]}" for k in sorted(w) if w[k]))' "$REPO/infra/live/global/30-traffic/terraform.tfvars.json"; }

top_up_stock() { # a drill's orders must not end it by selling out. Too much is as bad: past max_cell_grant (10000), a cell's grant is refused
  compose exec -T twin-cp-db psql -q -U allocator -d allocator -c "UPDATE stock SET total_qty = LEAST(GREATEST(total_qty, 4000), 8000) WHERE sku = 'SKU-1'" >/dev/null
}

wait_for_grants() { # the grant a cell needs for orders; the allocator runs every 20 s
  local cloud deadline=$(( $(date +%s) + 90 ))
  source "$REPO/tools/dev/twin/leases.sh"
  for cloud in $CELLS; do
    until [ "$(psql_cell "$cloud" "SELECT count(*) FROM inventory.inventory_lease WHERE sku='SKU-1' AND expires_at > now()" | tr -d '[:space:]')" = 1 ]; do
      [ "$(date +%s)" -lt "$deadline" ] || { drill_bad "cb-$cloud-local has no live lease for SKU-1"; return 1; }
      sleep 5
    done
  done
}

drill_readable() { curl -sG -m 15 "http://127.0.0.1:${CB_TWIN_PROM_PORT:-9090}/api/v1/query" --data-urlencode "query=$1" | grep -q '"value"'; }

drill_client_section() { # drill id. What users saw, from the generator rather than from any cell
  local window
  window=$(cp_sql "SELECT extract(epoch FROM shift_started_at), extract(epoch FROM finished_at) FROM drills WHERE id='$1'")
  python3 -I - "$(DRILL_DIR)/traffic.json" "${window%%|*}" "${window##*|}" <<'PY'
import json, sys
t = json.load(open(sys.argv[1]))
shift_from = float(sys.argv[2])
shift_to = float(sys.argv[3])
second = lambda at: round(at - t["started"])
failed_inside = [at for at in t["failed_at"] if shift_from <= at <= shift_to]
print("\n## What the client saw\n")
print(f"{t['requests']} requests over {t['seconds']} s through the edge, each without a cookie, one in 20 an order. "
      f"The first weight change was at second {second(shift_from)}, and failback finished at second {second(shift_to)}.\n")
print(f"**Between those two: {len(failed_inside)} failed (5xx or no answer).** "
      f"Over the whole run {t['failed']} failed, {t['no_answer']} of them with no answer. p95 {t['p95_ms']} ms, slowest {t['max_ms']} ms.\n")
print("| Status | Count |\n|---|---|")
for status, count in t["statuses"].items():
    print(f"| {status} | {count} |")
if t["not_served"]:
    limit = "The first 200 orders not accepted and failures" if len(t["not_served"]) == 200 else "Every order not accepted and every failure"
    print(f"\n{limit}:\n\n| Second | Request | Status | Cell | During the shift |\n|---|---|---|---|---|")
    for n in t["not_served"]:
        print(f"| {second(n['at'])} | {n['kind']} | {n['status'] or 'no answer'} | {n['cell'] or 'none'} | {'yes' if shift_from <= n['at'] <= shift_to else 'no'} |")
cells = sorted({c for row in t["timeline"].values() for c in row})
print("\nWhich cell answered, per 30 s:\n")
print("| Second | " + " | ".join(cells) + " |\n|---|" + "---|" * len(cells))
for at, row in t["timeline"].items():
    print(f"| {at} | " + " | ".join(str(row.get(c, 0)) for c in cells) + " |")
PY
}

drill_run() { # from-cell, optional hold and step wait for a shorter rehearsal
  DRILL_FAIL=0
  local from=$1 to hold=${CB_DRILL_HOLD_MINUTES:-10} wait=${CB_DRILL_STEP_WAIT:-150} before id report rate=${CB_DRILL_RPS:-5}
  case "$from" in aws) to=gcp ;; gcp) to=aws ;; *) echo "drill aws|gcp"; exit 2 ;; esac
  drill_reset() { traffic_stop || true; weights >/dev/null 2>&1 || true; }
  trap drill_reset EXIT
  weights >/dev/null
  before=$(edge_weights)
  top_up_stock; wait_for_grants
  traffic_start "$rate" 7200
  echo "traffic: $rate requests a second through the edge. 90 s first, so the gates have something to read"
  sleep 90
  # The gate reads 5 minutes back, and a cold JVM's first answers are in that window: wait them out rather than test them.
  # The capacity check needs a peak from the last 7 days, sampled every 5 minutes: a twin that sat idle for longer has none.
  local clean=$(( $(date +%s) + 420 ))
  until drill_readable "cb:error_ratio:rate5m{cb_cell=\"cb-$to-local\"} / 0.005 < 1" && drill_readable 'max_over_time(sum(cb:requests:rate5m{service="api-gateway"})[7d:5m]) > 0' \
    || [ "$(date +%s)" -ge "$clean" ]; do sleep 15; done
  local rc=0
  drill_playbook drill.yml -e from_cell="$from" -e to_cell="$to" -e hold_minutes="$hold" -e step_wait_s="$wait" >"$(DRILL_DIR)/playbook.log" 2>&1 || rc=$?
  grep -E 'PLAY RECAP|fatal|failed=|"msg":' "$(DRILL_DIR)/playbook.log" | tail -30 | cut -c1-400
  traffic_stop; trap - EXIT
  id=$(cp_sql "SELECT id FROM drills ORDER BY started_at DESC LIMIT 1")
  echo "drill $id: playbook exit $rc, outcome $(cp_sql "SELECT outcome FROM drills WHERE id='$id'")"
  [ "$rc" -eq 0 ] && drill_ok "the playbook finished" || drill_bad "the playbook exited $rc"
  [ "$(cp_sql "SELECT outcome FROM drills WHERE id='$id'")" = completed ] && drill_ok "the drill is recorded as completed" || drill_bad "outcome is not completed"
  [ "$(edge_weights)" = "$before" ] && drill_ok "the edge is back to $before" || drill_bad "the edge is at $(edge_weights), it began at $before"
  git -C "$REPO" -c safe.directory='*' diff --quiet -- infra/live/global/30-traffic/terraform.tfvars.json && drill_ok "the reviewed weights file was never touched" || drill_bad "the drill changed terraform.tfvars.json"
  curl -sS -m 10 "http://127.0.0.1:${CB_TWIN_API_PORT:-8010}/metrics" | grep -q cb_last_drill_success_timestamp && drill_ok "the API publishes the drill's time, which clears ExitPlanEvidenceStale" || drill_bad "no drill timestamp in /metrics"
  mkdir -p "$REPO/docs/drills"
  report="$REPO/docs/drills/$(date -u +%F-%H%M)-$from-to-$to-twin.md"
  curl -sS -m 15 -H "Authorization: Bearer $(drill_env_value control-plane/api.env CB_CP_TOKEN)" "http://127.0.0.1:${CB_TWIN_API_PORT:-8010}/drills/$id/report.md" >"$report"
  [ -z "$(cp_sql "SELECT shift_started_at FROM drills WHERE id='$id'")" ] || drill_client_section "$id" >>"$report"
  echo "report: $report"
  python3 -I -c '
import json,sys
t=json.load(open(sys.argv[1]))
print("     client: requests",t["requests"],"failed",t["failed"],"no answer",t["no_answer"],"p95",t["p95_ms"],"ms; statuses",t["statuses"])' "$(DRILL_DIR)/traffic.json"
  [ "$DRILL_FAIL" -eq 0 ] && echo "TWIN DRILL PASSED" || { echo "TWIN DRILL FAILED"; exit 1; }
}

expect_refused() { # label, expected outcome, expected text, then playbook arguments
  local label=$1 outcome=$2 text=$3 out rc=0 id before; shift 3
  before=$(edge_weights)
  out=$(drill_playbook "$@" 2>&1) || rc=$?
  id=$(cp_sql "SELECT id FROM drills ORDER BY started_at DESC LIMIT 1")
  if [ "$rc" -ne 0 ] && grep -q "$text" <<<"$out" && [ "$(cp_sql "SELECT outcome FROM drills WHERE id='$id'")" = "$outcome" ]; then
    drill_ok "$label: exit $rc, outcome $outcome, \"$text\""
  else
    drill_bad "$label: exit $rc, outcome $(cp_sql "SELECT outcome FROM drills WHERE id='$id'")"; grep -E 'fatal|msg' <<<"$out" | tail -5 | cut -c1-300
  fi
  [ "$(edge_weights)" = "$before" ] && drill_ok "$label: weights in force unchanged ($before)" || drill_bad "$label: the edge moved to $(edge_weights)"
}

check_refusals() {
  echo "== refusals: no traffic may move"
  expect_refused "an undersized target" aborted "evacuating would cascade" evacuate.yml -e from_cell=aws -e to_cell=gcp -e min_capacity_ratio=100000
  [ -z "$(cp_sql "SELECT 1 FROM drill_steps s JOIN drills d ON d.id=s.drill_id WHERE d.id=(SELECT id FROM drills ORDER BY started_at DESC LIMIT 1)")" ] && drill_ok "and no step was recorded" || drill_bad "a refused drill recorded a step"
  DRILL_ENV=budget expect_refused "a target never measured (cb-gcp-budget's capacity.yaml holds zeros)" aborted "per-pod RPS or fanout not measured\|never measured" evacuate.yml -e from_cell=aws -e to_cell=gcp
  expect_refused "a cell with nothing to evacuate" aborted "nothing to evacuate" evacuate.yml -e from_cell=aws -e to_cell=gcp -e '{"steps":[90]}'
}

check_gate_aborts() { # the gateway cut off from inventory-service: pods up, capacity fine, /healthz/cell green, users failing
  echo "== a gate that aborts: cb-gcp-local's gateway can't reach inventory-service, and still passes its health check"
  restore_policy() { kc gcp -n argocd scale statefulset argocd-application-controller --replicas=1 >/dev/null 2>&1 || true; }
  trap 'restore_policy; traffic_stop; weights >/dev/null 2>&1 || true' EXIT
  local before rc=0 out id
  before=$(edge_weights)
  kc gcp -n argocd scale statefulset argocd-application-controller --replicas=0 >/dev/null
  kc gcp -n cb-app delete networkpolicy inventory-ingress >/dev/null
  traffic_start 8 1800
  sleep 100
  origin_ok gcp && drill_ok "cb-gcp-local still passes /healthz/cell, so only the gate can catch this" || drill_bad "cb-gcp-local failed its health check, which proves nothing about the gate"
  out=$(drill_playbook evacuate.yml -e from_cell=aws -e to_cell=gcp -e step_wait_s=60 2>&1) || rc=$?
  traffic_stop; restore_policy; trap - EXIT
  id=$(cp_sql "SELECT id FROM drills ORDER BY started_at DESC LIMIT 1")
  grep -E 'Gate failed|rolled back' <<<"$out" | tail -2 | cut -c1-220 | sed 's/^/     /'
  [ "$rc" -ne 0 ] && drill_ok "the playbook failed loudly" || drill_bad "the playbook exited 0"
  [ "$(cp_sql "SELECT outcome FROM drills WHERE id='$id'")" = rolled_back ] && drill_ok "outcome rolled_back" || drill_bad "outcome $(cp_sql "SELECT outcome FROM drills WHERE id='$id'")"
  [ "$(cp_sql "SELECT decision FROM drill_steps WHERE drill_id='$id' ORDER BY seq DESC LIMIT 1")" = abort ] && drill_ok "its last step says abort (burn|p95 ms): $(cp_sql "SELECT burn_rate, p95_ms FROM drill_steps WHERE drill_id='$id' ORDER BY seq DESC LIMIT 1")" || drill_bad "no abort step"
  [ "$(edge_weights)" = "$before" ] && drill_ok "compensated: the edge is back to $before" || drill_bad "the edge is at $(edge_weights)"
  cp_sql "SELECT weights, source FROM traffic_changes WHERE drill_id='$id' ORDER BY applied_at" | sed 's/^/     audit: /'
  local deadline=$(( $(date +%s) + 240 ))
  until [ -n "$(kc gcp -n cb-app get networkpolicy inventory-ingress -o name 2>/dev/null)" ]; do
    [ "$(date +%s)" -lt "$deadline" ] || { drill_bad "Argo CD didn't restore the policy"; break; }
    sleep 5
  done
}

check_blind_gate() { # no traffic at all: nothing can be read, which must not pass for health
  echo "== a gate with nothing to read"
  local deadline=$(( $(date +%s) + 420 ))
  until [ "$(prom_quiet)" = quiet ]; do
    [ "$(date +%s)" -lt "$deadline" ] || { echo "     cells still report traffic after 7 min, skipped"; return; }
    sleep 15
  done
  expect_blind
}
prom_quiet() { # the 5-minute rate has to reach zero, not just stop rising
  local answer
  answer=$(curl -sG -m 15 "http://127.0.0.1:${CB_TWIN_PROM_PORT:-9090}/api/v1/query" --data-urlencode 'query=sum(cb:requests:rate5m{cb_cell="cb-gcp-local",service="api-gateway"})' \
    | python3 -I -c 'import json,sys;r=json.load(sys.stdin)["data"]["result"];print(r[0]["value"][1] if r else "0")')
  python3 -I -c 'import sys;print("quiet" if float(sys.argv[1])==0 else "busy")' "$answer"
}
expect_blind() {
  local before rc=0 out id
  before=$(edge_weights)
  out=$(drill_playbook evacuate.yml -e from_cell=aws -e to_cell=gcp -e step_wait_s=5 -e min_capacity_ratio=0 2>&1) || rc=$?
  id=$(cp_sql "SELECT id FROM drills ORDER BY started_at DESC LIMIT 1")
  [ "$rc" -ne 0 ] && [ "$(cp_sql "SELECT outcome FROM drills WHERE id='$id'")" = rolled_back ] && drill_ok "no requests to measure: aborted and compensated" || { drill_bad "blind gate: exit $rc"; grep -E 'fatal|msg' <<<"$out" | tail -4 | cut -c1-240; }
  [ "$(edge_weights)" = "$before" ] && drill_ok "the edge is back to $before" || drill_bad "the edge is at $(edge_weights)"
}

check_break_glass() { # the real script and a stand-in for Cloudflare's API, in place of Terraform, both ways
  echo "== break-glass: the same saga through the Cloudflare API path"
  docker rm -f cb-twin-cf >/dev/null 2>&1 || true
  local token before rc=0 out id
  token=$(openssl rand -hex 16)
  docker run -d --name cb-twin-cf --network cb-twin_twin -v "$REPO":/repo:ro -v "$TWIN_DIR/edge":/twin-edge -e CF_API_TOKEN="$token" \
    "$TOOLBOX_IMAGE" python3 -I /repo/tools/dev/twin/cloudflare_standin.py >/dev/null
  trap 'docker rm -f cb-twin-cf >/dev/null 2>&1 || true; traffic_stop; weights >/dev/null 2>&1 || true' EXIT
  traffic_start 5 1200
  # The gate reads a 5-minute window, which still holds whatever failed just before this: past it, under clean traffic.
  sleep 330
  before=$(edge_weights)
  # shellcheck disable=SC2034
  local pools='{"aws":"pool-aws","gcp":"pool-gcp"}'
  # Its pool IDs hold quotes, so they go through a file docker reads rather than through DRILL_DOCKER_ENV's word splitting.
  printf 'CF_API_TOKEN=%s\nCF_ZONE_ID=twin-zone\nCF_LB_ID=twin-lb\nCF_API_BASE=http://cb-twin-cf:8000\nCF_POOL_IDS=%s\nPYTHONDONTWRITEBYTECODE=1\n' "$token" "$pools" >"$(DRILL_DIR)/cf.env"
  chmod 600 "$(DRILL_DIR)/cf.env"
  export DRILL_DOCKER_ENV="--env-file $(DRILL_DIR)/cf.env"
  DRILL_BACKEND=break_glass
  out=$(drill_playbook drill.yml -e from_cell=aws -e to_cell=gcp -e step_wait_s=20 -e hold_minutes=1 2>&1) || rc=$?
  unset DRILL_DOCKER_ENV DRILL_BACKEND
  rm -f "$(DRILL_DIR)/cf.env"
  traffic_stop; docker rm -f cb-twin-cf >/dev/null 2>&1 || true; trap - EXIT
  id=$(cp_sql "SELECT id FROM drills ORDER BY started_at DESC LIMIT 1")
  [ "$rc" -eq 0 ] && drill_ok "the drill finished through the API path" || { drill_bad "exit $rc"; grep -E 'fatal|msg' <<<"$out" | tail -5 | cut -c1-400; }
  local n; n=$(cp_sql "SELECT count(*) FROM traffic_changes WHERE drill_id='$id' AND source='break_glass'")
  [ "${n:-0}" -ge 5 ] && drill_ok "$n changes recorded as break_glass, each naming the drill" || drill_bad "$n break_glass changes recorded, want 5"
  [ "$(edge_weights)" = "$before" ] && drill_ok "the edge is back to $before" || drill_bad "the edge is at $(edge_weights)"
  weights >/dev/null
}

check_prewarm() { # the twin's max of 1 leaves nothing to raise, so one HPA is opened up by hand for the test
  echo "== pre-warm: inventory-service on cb-gcp-local raised to 2 and lowered again"
  restore_hpa() {
    kc gcp -n cb-app patch hpa inventory-service --type=merge -p '{"spec":{"minReplicas":1,"maxReplicas":1}}' >/dev/null 2>&1 || true
    kc gcp -n argocd scale statefulset argocd-application-controller --replicas=1 >/dev/null 2>&1 || true
  }
  trap restore_hpa EXIT
  kc gcp -n argocd scale statefulset argocd-application-controller --replicas=0 >/dev/null
  kc gcp -n cb-app patch hpa inventory-service --type=merge -p '{"spec":{"maxReplicas":2}}' >/dev/null
  local out rc=0
  out=$(drill_playbook prewarm.yml -e to_cell=gcp -e '{"prewarm_services":[{"service":"inventory-service","min_replicas":2}]}' 2>&1) || rc=$?
  [ "$rc" -eq 0 ] && drill_ok "$(grep -oE 'cb-gcp-local pre-warmed in [0-9]+ s' <<<"$out")" || { drill_bad "pre-warm exit $rc"; grep -E 'fatal|msg' <<<"$out" | tail -4 | cut -c1-300; }
  [ "$(kc gcp -n cb-app get rollout inventory-service -o jsonpath='{.status.availableReplicas}')" = 2 ] && drill_ok "2 replicas available" || drill_bad "pre-warm didn't reach 2 replicas"
  restore_hpa; trap - EXIT
  kc gcp -n cb-app get hpa inventory-service -o jsonpath='     HPA back to min {.spec.minReplicas} max {.spec.maxReplicas}{"\n"}'
}

drill_checks() { # all of them, or those named: refusals gate_aborts break_glass prewarm blind_gate
  DRILL_FAIL=0
  weights >/dev/null
  source "$REPO/tools/dev/twin/observe.sh"
  top_up_stock; wait_for_grants
  local check
  for check in ${*:-refusals gate_aborts break_glass prewarm blind_gate}; do "check_$check"; done
  [ "$DRILL_FAIL" -eq 0 ] && echo "TWIN DRILL CHECKS PASSED" || { echo "TWIN DRILL CHECKS FAILED"; exit 1; }
}
