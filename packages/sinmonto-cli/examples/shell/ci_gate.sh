#!/usr/bin/env bash
# Fail a CI job when one of the tool calls an AI agent plans is denied.
# Usage: ci_gate.sh [POLICY] [EVENTS]   (run from packages/sinmonto-cli)
set -u
policy="${1:-examples/policies/agent_tools.py}"
events="${2:-examples/events/agent_calls.jsonl}"

sinmonto eval "$policy" "$events" --batch --format text --fail-on DENY
status=$?

case "$status" in
  0) echo "gate: passed" ;;
  1) echo "gate: at least one call is denied" ;;
  7) echo "gate: a rule could not decide on a call (unknown)" ;;
  *) echo "gate: error, exit code $status" ;;
esac
exit "$status"
