# Sourced by tools/dev/twin.sh. The real rulebook in the image the control plane's VM runs, fed the way Alertmanager
# feeds it. The sink stands in for GitHub: it records the workflow the rulebook starts.
eda_ok() { echo "ok   $1"; }
eda_bad() { echo "FAIL $1"; EDA_FAIL=1; }
eda_stop() { compose --profile eda rm -sf twin-eda >/dev/null 2>&1 || true; }

eda_started() { # what GitHub was asked to start since line $1
  tail -n +$(( $1 + 1 )) "$TWIN_DIR/observability/alerts/received.jsonl" 2>/dev/null | python3 -I -c '
import json,sys
for line in sys.stdin:
    r=json.loads(line)
    if "/dispatches" in r["path"] and "/workflows/" in r["path"]:
        b=json.loads(r["body"]); print(r["path"].split("/workflows/")[1].split("/")[0], b["ref"], json.dumps(b["inputs"],sort_keys=True), r["authorization"])'
}

eda_alert() { # alertname, status, env (- for none), cloud
  python3 -I -c '
import json,sys
name,status,env,cloud=sys.argv[1:]
labels={"alertname":name,"cb_cloud":cloud,"cb_cell":f"cb-{cloud}-{env}"}
if env!="-": labels["cb_env"]=env
print(json.dumps({"receiver":"slack-and-eda","status":status,"alerts":[{"status":status,"labels":labels,"annotations":{},"startsAt":"2026-01-01T00:00:00Z","endsAt":"0001-01-01T00:00:00Z"}]}))' "$@" \
    | compose exec -T twin-alert-sink python3 -I -c '
import sys,urllib.request
urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:5000/endpoint",data=sys.stdin.buffer.read(),headers={"Content-Type":"application/json"}),timeout=10)'
}

eda_expect() { # label, line before, seconds, the exact output wanted ("" for nothing)
  local got deadline=$(( $(date +%s) + $3 ))
  if [ -z "$4" ]; then sleep "$3"; got=$(eda_started "$2")
  else until got=$(eda_started "$2"); [ -n "$got" ] || [ "$(date +%s)" -ge "$deadline" ]; do sleep 2; done; fi
  if [ "$got" = "$4" ]; then eda_ok "$1: ${got:-nothing started}"; else eda_bad "$1: got \"$got\", want \"$4\""; fi
}

eda() { # `eda` sends made-up alerts; `eda burn aws|gcp` breaks a cell for real and runs the drill that follows
  local sink="$TWIN_DIR/observability/alerts/received.jsonl" before deadline token=" Bearer twin-token"
  EDA_FAIL=0
  trap eda_stop EXIT
  compose --profile eda up -d --build --force-recreate twin-eda >/dev/null 2>&1 || { echo "the EDA container didn't start"; exit 1; }
  deadline=$(( $(date +%s) + 120 ))
  until compose exec -T twin-alert-sink python3 -I -c 'import socket;socket.create_connection(("eda-rulebook",5000),2)' 2>/dev/null; do
    [ "$(date +%s)" -lt "$deadline" ] || { eda_bad "the rulebook isn't listening"; compose --profile eda logs --tail 20 twin-eda; exit 1; }
    sleep 3
  done
  echo "the rulebook listens; its container holds: $(compose --profile eda exec -T twin-eda sh -c 'env | cut -d= -f1 | grep "^CB_" | sort | tr "\n" " "')"
  touch "$sink"; before=$(wc -l <"$sink")
  if [ "${1:-}" = burn ]; then eda_burn "$2" "$before"; else eda_rules "$sink" "$before" "$token"; fi
  eda_stop; trap - EXIT
  [ "$EDA_FAIL" -eq 0 ] && echo "TWIN EDA PASSED" || { echo "TWIN EDA FAILED"; exit 1; }
}

eda_rules() { # sink, line count, the token as the stand-in sees it
  local sink=$1 before=$2 token=$3
  echo "== what must start nothing"
  eda_alert CellSLOBurnFast resolved local aws
  eda_alert CellSLOBurnSlow firing local aws
  eda_alert CellSLOBurnFast firing local azure
  eda_alert CellSLOBurnFast firing - aws
  eda_expect "resolved, slow burn, an unknown cloud, no environment" "$before" 15 ""
  echo "== outside prod: a drill, once"
  eda_alert CellSLOBurnFast firing local aws
  eda_expect "a fast burn on cb-aws-local" "$before" 60 'drill.yml main {"from_cell": "aws"}'"$token"
  before=$(wc -l <"$sink")
  eda_alert CellSLOBurnFast firing local aws
  eda_alert CellSLOBurnFast firing local gcp      # the cell the drill moved the traffic to
  eda_expect "the same alert again, then the other cell" "$before" 20 ""
  echo "== prod: a proposal, and never a drill"
  before=$(wc -l <"$sink")
  eda_alert CellSLOBurnFast firing prod aws
  eda_expect "a prod target nobody has measured" "$before" 25 ""
  local why; why=$(compose --profile eda logs twin-eda 2>/dev/null | grep -oE 'HTTP Error 4[0-9]+[^"]*' | tail -1 | cut -c1-160 || true)
  [ -n "$why" ] && eda_ok "and the log says why: $why" || eda_bad "no reason in the log"
  # There's no prod cell here to burn, so the same playbook on the measured cells shows what a reviewer would get.
  before=$(wc -l <"$sink")
  compose --profile eda exec -T -e ANSIBLE_LOCAL_TEMP=/tmp/a twin-eda ansible-playbook -i rulebooks/inventory.yml playbooks/propose_evacuation.yml \
    -e from_cell=aws -e to_cell=gcp -e cb_env=local >/dev/null 2>&1 || true
  eda_started "$before" | grep -qE '^evacuate.yml main \{"from_cell": "aws", "reason": "proposed at capacity ratio [0-9.]+"\}' \
    && eda_ok "a measured target: $(eda_started "$before" | cut -d'}' -f1)}, which then waits for a person" || eda_bad "no proposal: $(eda_started "$before")"
}

eda_burn() { # cloud, line count
  local cloud=$1 before=$2 to want
  case "$cloud" in aws) to=gcp ;; gcp) to=aws ;; *) echo "eda burn aws|gcp"; exit 2 ;; esac
  source "$REPO/tools/dev/twin/observe.sh"; source "$REPO/tools/dev/twin/drill.sh"
  ( burn "$cloud" ) || { eda_bad "the burn itself failed"; return; }
  trap eda_stop EXIT
  want="drill.yml main {\"from_cell\": \"$cloud\"} Bearer twin-token"
  eda_expect "Prometheus, Alertmanager, rulebook: CellSLOBurnFast on cb-$cloud-local" "$before" 60 "$want"
  echo "playing GitHub's part: the drill that was started, $cloud to $to"
  ( CB_DRILL_HOLD_MINUTES=${CB_DRILL_HOLD_MINUTES:-2} CB_DRILL_STEP_WAIT=${CB_DRILL_STEP_WAIT:-60} drill_run "$cloud" ) || eda_bad "the drill"
}
