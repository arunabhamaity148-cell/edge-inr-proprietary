#!/bin/bash
# Exit on any error during script parsing
set -e

# Read JSON payload from stdin. The payload contains details about the tool call.
input_json=$(cat)

# Extract the proposed shell command. Depending on the engine version,
# the command might be under .toolCall.args.CommandLine or .tool_input.command
command_to_run=$(echo "$input_json" | jq -r '.toolCall.args.CommandLine // .tool_input.command // empty')

# Check if the agent is attempting to run a git commit
if [[ "$command_to_run" == *"git commit"* ]]; then
  # Run pytest to verify code integrity before allowing the commit
  if ! pytest tests/ > /dev/null 2>&1; then
    # Pytest failed. We must block the tool execution.
    # Emitting a JSON payload with permissionDecision: "deny" to inform the agent.
    cat <<EOF
{
  "hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "deny",
    "permissionDecisionReason": "Commit Blocked: Pytest failed. You are operating in a Zero-Bug framework. You must fix the failing tests using mcp-debugger and analyzer before attempting to commit again."
  }
}
EOF
    # Exit with 0 so the JSON is successfully parsed by the Antigravity harness,
    # but the decision itself remains 'deny'.
    exit 0
  fi
fi

# If it's not a git commit, or if it is and the tests passed, allow the command to proceed.
cat <<EOF
{
  "hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "allow",
    "permissionDecisionReason": "Safety checks passed."
  }
}
EOF
exit 0
