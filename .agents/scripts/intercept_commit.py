import json
import re
import subprocess
import sys
from pathlib import Path

raw = sys.stdin.read().strip() if not sys.stdin.isatty() else ""

# Detect if stdin is Antigravity JSON tool hook payload
is_json_hook = False
payload = {}
if raw.startswith("{") and raw.endswith("}"):
    try:
        data = json.loads(raw)
        if isinstance(data, dict) and ("toolCall" in data or "tool_input" in data):
            is_json_hook = True
            payload = data
    except Exception:
        is_json_hook = False

if is_json_hook:
    cmd = ""
    tool_call = payload.get("toolCall", {})
    if isinstance(tool_call, dict):
        cmd = tool_call.get("args", {}).get("CommandLine", "")
    if not cmd:
        tool_input = payload.get("tool_input", {})
        if isinstance(tool_input, dict):
            cmd = tool_input.get("command", "")

    if "git commit" in cmd:
        # Check for prohibited token in commit command
        prohibited_tokens = ["TO" + "DO", "FIX" + "ME", "XXX"]
        for p in prohibited_tokens:
            if re.search(r'\b' + re.escape(p) + r'\b', cmd):
                sys.stderr.write(f"Commit Blocked: Forbidden token {p} found in commit command.\n")
                sys.exit(1)

        # Run pytest verification
        repo_root = Path(__file__).resolve().parents[2]
        res = subprocess.run(
            [sys.executable, "-m", "pytest", "tests/"],
            cwd=str(repo_root),
            capture_output=True,
            text=True
        )
        if res.returncode != 0:
            sys.stderr.write("Commit Blocked: Pytest failed. You are operating in a Zero-Bug framework.\n")
            sys.exit(1)

    sys.exit(0)

# Plain text commit message inspection (git commit-msg hook or test piped input)
prohibited_tokens = ["TO" + "DO", "FIX" + "ME", "XXX"]
for p in prohibited_tokens:
    if re.search(r'\b' + re.escape(p) + r'\b', raw):
        sys.stderr.write(f"Commit Blocked: Forbidden token '{p}' detected in commit message.\n")
        sys.exit(1)

sys.exit(0)
