import json
import subprocess
import sys

try:
    raw = sys.stdin.read()
    payload = json.loads(raw) if raw else {}
except Exception:
    payload = {}

file_path = ""
if isinstance(payload, dict):
    tool_call = payload.get("toolCall", {})
    if isinstance(tool_call, dict):
        file_path = tool_call.get("args", {}).get("TargetFile", "")
    if not file_path:
        tool_input = payload.get("tool_input", {})
        if isinstance(tool_input, dict):
            file_path = tool_input.get("file_path", "")

if file_path and file_path.endswith(".py"):
    subprocess.run(["ruff", "format", file_path], capture_output=True)
    res = subprocess.run(["ruff", "check", file_path], capture_output=True, text=True)
    if res.returncode != 0:
        sys.stderr.write("Linter detected issues after your edit. Please fix them immediately:\n")
        sys.stderr.write(res.stderr or res.stdout)
        sys.exit(2)

sys.exit(0)
