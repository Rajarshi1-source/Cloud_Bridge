# Sourced by tools/dev/twin.sh. Week 7's progressive delivery, on real Rollouts and the real analysis template.
# A release isn't built here: the Rollout's pod template is patched, with Argo CD's controller stopped so it isn't
# put straight back, and one service at a time, because old and new of all three don't fit a 2 GiB cell.
source "$REPO/tools/dev/twin/drill.sh"
CANARY_CELL=gcp
CANARY_SERVICE=order-service

rollout_field() { kc "$CANARY_CELL" -n cb-app get rollout "$CANARY_SERVICE" -o jsonpath="$1"; }

latest_analysis_phase() {
  kc "$CANARY_CELL" -n cb-app get analysisrun --sort-by=.metadata.creationTimestamp -o jsonpath='{range .items[-1:]}{.status.phase}{" "}{.status.message}{end}' 2>/dev/null
}

rollout_wait() { # phase wanted, minutes. Prints each change of state as it happens.
  local want=$1 deadline=$(( $(date +%s) + $2 * 60 )) phase seen="" state
  while :; do
    phase=$(rollout_field '{.status.phase}')
    state="$phase step $(rollout_field '{.status.currentStepIndex}'), canary pods $(rollout_field '{.status.updatedReplicas}'), analysis: $(latest_analysis_phase | cut -c1-120)"
    [ "$state" = "$seen" ] || { echo "     $(date -u +%T) $state"; seen=$state; }
    [ "$phase" = "$want" ] && return 0
    [ "$phase" = Degraded ] && return 1
    [ "$(date +%s)" -lt "$deadline" ] || return 1
    sleep 10
  done
}

canary_cleanup() {
  kc "$CANARY_CELL" -n argocd scale statefulset argocd-application-controller --replicas=1 >/dev/null 2>&1 || true
  traffic_stop || true
}

canary_restore() { # Argo CD puts back the fields it owns, not an annotation it never set: that one is ours to remove
  if [ -n "$(rollout_field '{.spec.template.metadata.annotations.cb-canary-test}')" ]; then
    kc "$CANARY_CELL" -n cb-app patch rollout "$CANARY_SERVICE" --type=json -p '[{"op":"remove","path":"/spec/template/metadata/annotations/cb-canary-test"}]' >/dev/null
  fi
  local deadline=$(( $(date +%s) + 300 ))
  until [ "$(rollout_field '{.status.phase}')" = Healthy ]; do
    [ "$(date +%s)" -lt "$deadline" ] || return 1
    # If the stable ReplicaSet held the test's annotation, this is one more release: no reason to step through it.
    [ "$(rollout_field '{.status.phase}')" = Paused ] || [ "$(rollout_field '{.status.phase}')" = Progressing ] && \
      kc "$CANARY_CELL" -n cb-app patch rollout "$CANARY_SERVICE" --subresource=status --type=merge -p '{"status":{"promoteFull":true}}' >/dev/null 2>&1
    sleep 5
  done
}

check_good_canary() {
  echo "== a healthy release: 10%, analysis, 50%, 100%"
  local before after
  before=$(rollout_field '{.status.stableRS}')
  kc "$CANARY_CELL" -n cb-app patch rollout "$CANARY_SERVICE" --type=json \
    -p '[{"op":"add","path":"/spec/template/metadata/annotations/cb-canary-test","value":"good-'"$(date +%s)"'"}]' >/dev/null
  if rollout_wait Healthy 20; then
    after=$(rollout_field '{.status.stableRS}')
    [ "$before" != "$after" ] && drill_ok "promoted: stable went from $before to $after" || drill_bad "Healthy, but the stable ReplicaSet never changed"
    [[ "$(latest_analysis_phase)" == Successful* ]] && drill_ok "the analysis run succeeded" || drill_bad "analysis: $(latest_analysis_phase)"
  else
    drill_bad "the good canary didn't finish: $(rollout_field '{.status.phase} {.status.message}')"
  fi
}

check_bad_canary() {
  echo "== a broken release: order-service with a wrong INVENTORY_URL"
  local before at
  before=$(rollout_field '{.status.stableRS}')
  at=$(rollout_field '{range .spec.template.spec.containers[0].env[*]}{.name}{"\n"}{end}' | grep -n '^INVENTORY_URL$' | cut -d: -f1)
  kc "$CANARY_CELL" -n cb-app patch rollout "$CANARY_SERVICE" --type=json \
    -p '[{"op":"replace","path":"/spec/template/spec/containers/0/env/'"$((at - 1))"'/value","value":"http://inventory-service:1"}]' >/dev/null
  rollout_wait Degraded 15 || drill_bad "the bad canary wasn't aborted in 15 min: $(rollout_field '{.status.phase} {.status.message}')"
  [[ "$(latest_analysis_phase)" == Failed* ]] && drill_ok "the analysis failed it: $(latest_analysis_phase | cut -c1-160)" || drill_bad "analysis: $(latest_analysis_phase)"
  [ "$(rollout_field '{.status.stableRS}')" = "$before" ] && drill_ok "stable is still $before" || drill_bad "stable moved to $(rollout_field '{.status.stableRS}')"
  [ "$(rollout_field '{.status.canary.weights.canary.weight}{.status.currentStepIndex}')" != 3 ] || drill_bad "the canary went past 50%"
}

check_ring_gate() { # the gate on what the cells just measured, through Access as ring-promote.yml reaches it
  echo "== the ring gate, on those numbers"
  local gate rc=0
  gate() {
    docker run --rm --network cb-twin_twin -v "$REPO/tools":/tools:ro -v "$TWIN_DIR/pki/ca.crt":/usr/local/share/ca-certificates/twin.crt:ro \
      -e CB_PROM_URL="https://prom.$DOMAIN:$EDGE_PORT" \
      -e CF_ACCESS_CLIENT_ID="$(drill_env_value access/prom.env CF_ACCESS_CLIENT_ID)" -e CF_ACCESS_CLIENT_SECRET="$(drill_env_value access/prom.env CF_ACCESS_CLIENT_SECRET)" \
      -e PYTHONDONTWRITEBYTECODE=1 "$TOOLBOX_IMAGE" sh -c 'update-ca-certificates >/dev/null 2>&1; SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt exec python3 -I /tools/ring_gate.py "$@"' sh "$@" 2>&1
  }
  local out
  out=$(gate --canary cb-gcp-local --main cb-aws-local --window 10m --max-burn 1000 --max-p95-ratio 1000) && drill_ok "the gate reads real numbers: $out" || drill_bad "the gate with a lenient burn limit: $out"
  out=$(gate --canary cb-gcp-local --main cb-aws-local --window 10m --max-p95-ratio 0.0001) && drill_bad "an impossible latency limit passed: $out" || drill_ok "and refuses past its limit: $(tail -1 <<<"$out" | cut -c1-160)"
  out=$(gate --canary cb-nowhere-local --main cb-aws-local --window 10m) && drill_bad "a cell with no data passed: $out" || drill_ok "and a cell with no data: $(tail -1 <<<"$out" | cut -c1-160)"
}

canary_checks() {
  DRILL_FAIL=0
  source "$REPO/tools/dev/twin/observe.sh"
  trap canary_cleanup EXIT
  top_up_stock; wait_for_grants
  canary_restore || { echo "$CANARY_SERVICE isn't Healthy, so a canary would prove nothing: $(rollout_field '{.status.message}')"; exit 1; }
  kc "$CANARY_CELL" -n argocd scale statefulset argocd-application-controller --replicas=0 >/dev/null
  traffic_start "${CB_CANARY_RPS:-8}" 7200
  echo "traffic through the edge. 120 s first, so the analysis has something to read"
  sleep 120
  check_good_canary
  check_bad_canary
  check_ring_gate
  traffic_stop
  python3 -I -c '
import json,sys
t=json.load(open(sys.argv[1]))
print("     client: requests",t["requests"],"failed",t["failed"],"p95",t["p95_ms"],"ms; statuses",t["statuses"])' "$(DRILL_DIR)/traffic.json"
  canary_cleanup; trap - EXIT
  canary_restore && drill_ok "$CANARY_SERVICE is back on Git's template: $(rollout_field '{.status.phase}')" || drill_bad "$CANARY_SERVICE didn't come back: $(rollout_field '{.status.phase} {.status.message}')"
  [ "$DRILL_FAIL" -eq 0 ] && echo "TWIN CANARY CHECKS PASSED" || { echo "TWIN CANARY CHECKS FAILED"; exit 1; }
}

notify_check() { # a new revision reaches the stand-in for GitHub's dispatches API, once per Application per cell
  DRILL_FAIL=0
  local sink="$TWIN_DIR/observability/alerts/received.jsonl" before deadline cell
  [ -f "$sink" ] || touch "$sink"
  before=$(wc -l <"$sink")
  bash "$REPO/tools/dev/twin.sh" sync >/dev/null
  deadline=$(( $(date +%s) + 420 ))
  until [ "$(tail -n +"$((before + 1))" "$sink" | grep -c dispatches)" -ge 8 ] || [ "$(date +%s)" -ge "$deadline" ]; do sleep 10; done
  local new; new=$(tail -n +"$((before + 1))" "$sink" | grep dispatches || true)
  for cell in cb-aws-local cb-gcp-local; do
    grep -q "\\\\\"cell\\\\\": \\\\\"$cell\\\\\"" <<<"$new" && drill_ok "$cell told GitHub it synced" || drill_bad "nothing arrived from $cell"
  done
  grep -q 'ring-canary' <<<"$new" && grep -q 'ring-main' <<<"$new" && drill_ok "each names its ring, which ring-promote.yml filters on" || drill_bad "the ring is missing"
  grep -q 'Bearer twin-dispatch' <<<"$new" && drill_ok "with the cell's token" || drill_bad "no token in the request"
  grep -m1 . <<<"$new" | cut -c1-260 | sed 's/^/     /'
  local count; count=$(grep -c . <<<"$new")
  sleep 60
  local after; after=$(tail -n +"$((before + 1))" "$sink" | grep -c dispatches)
  [ "$after" = "$count" ] && drill_ok "$count deliveries, and none more in the next minute: once per revision" || drill_bad "$count became $after: it repeats"
  for cell in aws gcp; do
    kc "$cell" -n argocd top pod -l app.kubernetes.io/component=notifications-controller --no-headers 2>/dev/null | sed "s/^/     cb-$cell-local memory: /"
  done
  [ "$DRILL_FAIL" -eq 0 ] && echo "TWIN NOTIFY CHECK PASSED" || { echo "TWIN NOTIFY CHECK FAILED"; exit 1; }
}

screenshots() { # Playwright's image holds its own browser, so the twin's cells never see it
  mkdir -p "$REPO/docs/images"
  trap 'traffic_stop || true' EXIT
  traffic_start 5 1200
  echo "traffic through the edge. 6 min first: the panels read 5-minute rates"
  sleep 360
  docker run --rm --network host --ipc=host -v "$REPO/tools/dev/twin":/app:ro -v "$REPO/docs/images":/out \
    -e CB_CP_TOKEN="$(drill_env_value control-plane/api.env CB_CP_TOKEN)" mcr.microsoft.com/playwright/python:v1.56.0-noble \
    sh -c 'pip install --quiet --disable-pip-version-check playwright==1.56.0 && python /app/screenshots.py /out'
  traffic_stop; trap - EXIT
}
