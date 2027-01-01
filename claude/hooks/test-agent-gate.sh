#!/bin/bash
# Regression checks for agent-gate.sh: feed it a tool call and compare allow (exit 0)
# or block (exit 2) with the expectation.
set -uo pipefail
HOOK="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/agent-gate.sh"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
fails=0

# check <name> <expect allow|block> <tool> <tool_input json>
# Optional arguments: latest message, session model, prior Fable launches, worker ID.
check() {
  local name=$1 expect=$2 tool=$3 tinput=$4 said=${5:-} model=${6:-claude-opus-5-5} earlier=${7:-0}
  local t="$TMP/$name.jsonl"
  python3 -c 'import json,sys
print(json.dumps({"type":"assistant","message":{"model":sys.argv[2],"content":[{"type":"text","text":"hi"}]}}))
for i in range(int(sys.argv[3])): print(json.dumps({"type":"assistant","message":{"model":sys.argv[2],"content":[{"type":"tool_use","id":"toolu_%d"%i,"name":"Agent","input":{"model":"fable","effort":"high"}}]}}))
if sys.argv[1]: print(json.dumps({"type":"user","message":{"role":"user","content":sys.argv[1]}}))' "$said" "$model" "$earlier" > "$t"
  python3 -c 'import json,sys
payload={"tool_name":sys.argv[1],"tool_input":json.loads(sys.argv[2]),"transcript_path":sys.argv[3]}
if sys.argv[4]: payload["agent_id"]=sys.argv[4]
print(json.dumps(payload))' "$tool" "$tinput" "$t" "${8:-}" | "$HOOK" >/dev/null 2>&1
  local code=$? got=allow
  [ "$code" = 2 ] && got=block
  [ "$code" != 0 ] && [ "$code" != 2 ] && got="error($code)"
  if [ "$got" = "$expect" ]; then echo "ok   $name"; else echo "FAIL $name: expected $expect, got $got"; fails=$((fails + 1)); fi
}

check agent-bare            block Agent '{"description":"x","prompt":"y"}'
check agent-model-only      block Agent '{"description":"x","prompt":"y","model":"sonnet"}'
check agent-effort-only     block Agent '{"description":"x","prompt":"y","effort":"low"}'
check agent-both            allow Agent '{"description":"x","prompt":"y","model":"sonnet","effort":"medium"}'
check agent-typed-bare      block Agent '{"description":"x","prompt":"y","subagent_type":"web-fetch"}'
check agent-typed-both      allow Agent '{"description":"x","prompt":"y","subagent_type":"web-fetch","model":"haiku","effort":"low"}'
check agent-fork            allow Agent '{"description":"x","prompt":"y","subagent_type":"fork"}'
check agent-fable-first     allow Agent '{"description":"x","prompt":"y","model":"fable","effort":"high"}' "review the gate"
check agent-fable-second    block Agent '{"description":"x","prompt":"y","model":"fable","effort":"high"}' "review the gate" claude-opus-5-5 1
check agent-fable-asked     allow Agent '{"description":"x","prompt":"y","model":"fable","effort":"high"}' "use Fable for this review" claude-opus-5-5 3
check agent-opus-high       allow Agent '{"description":"x","prompt":"y","model":"opus","effort":"high"}' "" claude-opus-5-5 3
check agent-max-first       allow Agent '{"description":"x","prompt":"y","model":"opus","effort":"max"}' "review the gate"
check agent-max-after-fable block Agent '{"description":"x","prompt":"y","model":"opus","effort":"xhigh"}' "" claude-opus-5-5 1
check agent-max-asked       allow Agent '{"description":"x","prompt":"y","model":"opus","effort":"max"}' "ultrathink on this one" claude-opus-5-5 2
check fork-on-fable         block Agent '{"description":"x","prompt":"y","subagent_type":"fork"}' "carry on" claude-fable-5-2
check fork-on-fable-asked   allow Agent '{"description":"x","prompt":"y","subagent_type":"fork"}' "fork this off" claude-fable-5-2
check task-legacy-name      block Task  '{"description":"x","prompt":"y"}'
check bash-short            allow Bash  '{"command":"ls"}'
check bash-two-minutes      allow Bash  '{"command":"npm test","timeout":120000}'
check bash-three-minutes    allow Bash  '{"command":"npm test","timeout":180000}'
check bash-ten-foreground   block Bash  '{"command":"npm run build","timeout":600000}'
check bash-ten-background   allow Bash  '{"command":"npm run build","timeout":600000,"run_in_background":true}'
check bash-bad-timeout      allow Bash  '{"command":"ls","timeout":"soon"}'
check workflow-plain        allow Workflow '{"scriptPath":"x.js","args":{"profile":"blog","targets":["a.md"],"maxRounds":2}}'
check workflow-fable-arg    block Workflow '{"scriptPath":"x.js","args":{"models":{"find":"fable"}}}' "run the review"
check workflow-max-arg      block Workflow '{"scriptPath":"x.js","args":{"efforts":{"find":"max"}}}' "run the review"
check workflow-fable-asked  allow Workflow '{"scriptPath":"x.js","args":{"models":{"find":"fable"}}}' "run it with Fable critics"
check workflow-fable-script block Workflow '{"script":"await agent(p, { model: \u0027fable\u0027, effort: \u0027high\u0027 })"}' "go"
check workflow-notes-prose  allow Workflow '{"scriptPath":"x.js","args":{"notes":"the post compares Fable and Opus pricing in its second section, at length"}}'
check other-tool            allow Read  '{"file_path":"/tmp/x"}'

FABLE=claude-fable-5-2
for tool in Write Edit MultiEdit NotebookEdit; do
  check "fable-$tool" block "$tool" '{}' "fix it" "$FABLE"
  check "worker-$tool" allow "$tool" '{}' "fix it" "$FABLE" 0 a1
  check "opus-$tool" allow "$tool" '{}' "fix it"
done
check fable-read          allow Read '{"file_path":"/tmp/test"}' "" "$FABLE"
check fable-inspect       allow Bash '{"command":"git status --short"}' "" "$FABLE"
check fable-redirect      block Bash '{"command":"git diff > patch"}' "" "$FABLE"
check fable-compound      block Bash '{"command":"pwd && make"}' "" "$FABLE"
check fable-shell         block Bash '{"command":"npm test","run_in_background":true}' "" "$FABLE"
check fable-worker-shell  allow Bash '{"command":"npm test"}' "" "$FABLE" 0 a1
check worker-still-timed  block Bash '{"command":"npm test","timeout":181000}' "" "$FABLE" 0 a1
check fable-delegate      allow Agent '{"model":"sonnet","effort":"medium"}' "" "$FABLE"
check fable-inherit       block Agent '{"model":"inherit","effort":"medium"}' "" "$FABLE"
check fable-empty-effort  block Agent '{"model":"sonnet","effort":" "}' "" "$FABLE"
check fable-no-fork       block Agent '{"subagent_type":"fork"}' "Fable is costly" "$FABLE"
check fable-mentioned     block Agent '{"model":"fable","effort":"high"}' "Fable is costly" "$FABLE" 1
check fable-lead-only     block Agent '{"model":"fable","effort":"high"}' "Use Fable as the orchestrator" "$FABLE" 1
check fable-negated       block Agent '{"model":"fable","effort":"high"}' "Don't use Fable" "$FABLE" 1
check fable-opt-out       allow Edit '{}' "No agents. Edit this yourself." "$FABLE"
check fable-no-opt-out    block Edit '{}' "Why were there no agents?" "$FABLE"
check fable-no-bypass     block Agent '{"model":"sonnet"}' "No agents." "$FABLE"

if python3 - "$HOOK" <<'PY'
import json, pathlib, re, sys
root = pathlib.Path(sys.argv[1]).parent.parent
settings = json.loads((root / "settings.json").read_text())
patterns = [entry["matcher"] for entry in settings["hooks"]["PreToolUse"]
            if any(h.get("command", "").endswith("/agent-gate.sh") for h in entry["hooks"])]
for tool in ["Agent", "Task", "Workflow", "Bash", "Write", "Edit", "MultiEdit", "NotebookEdit"]:
    assert any(re.search(p, tool) for p in patterns), tool
PY
then echo "ok   agent-gate-routing"; else echo "FAIL agent-gate-routing"; fails=$((fails + 1)); fi

# A workflow agent with no model inherits the session's, which may be Fable; the gate does not
# see workflow agents, so every agent() call in a workflow names its model.
bare=$(grep -nE 'agent\(.*\{' "$(dirname "$HOOK")"/../workflows/*.js | grep -vE "model|tier\(|\.\.\.opts" || true)
if [ -z "$bare" ]; then echo "ok   workflows-name-a-model"; else echo "FAIL workflows-name-a-model: $bare"; fails=$((fails + 1)); fi

exit $fails
