#!/bin/bash
# Read the JSON payload from stdin to clear the buffer
input_json=$(cat)

# Extract the file path that was just edited or written
file_path=$(echo "$input_json" | jq -r '.toolCall.args.TargetFile // .tool_input.file_path // empty')

# We only care about Python files for Ruff
if [[ "$file_path" == *.py ]]; then
  # Automatically run Ruff formatter to fix layout issues (silently)
  ruff format "$file_path" > /dev/null 2>&1

  # Check for remaining semantic or lint errors using Ruff check
  lint_output=$(ruff check "$file_path" 2>&1)
  if [ $? -ne 0 ]; then
    # Ruff found issues. Return them to the agent as stderr feedback.
    # Exiting with a non-zero code ensures this feedback reaches the model context.
    echo "Linter detected issues after your edit. Please fix them immediately:" >&2
    echo "$lint_output" >&2
    exit 2
  fi
fi

# If everything is clean, exit gracefully.
exit 0
