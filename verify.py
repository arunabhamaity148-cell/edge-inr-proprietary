"""Universal Iron Cage Gate (Python + Web/JS). Exit 0 = Clean."""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SKIP = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "build"}
STUB_RE = re.compile(r"\b(TODO|FIXME|PLACEHOLDER|DUMMY_DATA|MOCK_DATA)\b", re.IGNORECASE)


def find_files(exts: tuple[str, ...]) -> list[Path]:
    return [
        p
        for p in ROOT.rglob("*")
        if p.is_file()
        and p.suffix.lower() in exts
        and p.name != "verify.py"
        and not any(part in SKIP for part in p.parts)
    ]


def is_ellipsis(stmt: ast.stmt) -> bool:
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and stmt.value.value is Ellipsis
    )


def dec_name(dec: ast.expr) -> str:
    if isinstance(dec, ast.Name):
        return dec.id
    if isinstance(dec, ast.Attribute):
        return dec.attr
    return ""


def scan_python(files: list[Path]) -> list[str]:
    errs: list[str] = []
    for fp in files:
        rel = fp.relative_to(ROOT)
        is_test = "tests" in rel.parts or rel.name.startswith("test_")
        text = fp.read_text(encoding="utf-8", errors="replace")
        if not is_test:
            errs.extend(
                f"[STUB] {rel}:{i} -> {ln.strip()}"
                for i, ln in enumerate(text.splitlines(), 1)
                if STUB_RE.search(ln)
            )
        try:
            tree = ast.parse(text, filename=str(rel))
        except SyntaxError as exc:
            errs.append(f"[SYNTAX] {rel}:{exc.lineno} -> {exc.msg}")
            continue

        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ExceptHandler)
                and len(node.body) == 1
                and (isinstance(node.body[0], ast.Pass) or is_ellipsis(node.body[0]))
            ):
                errs.append(f"[SILENT-EXCEPT] {rel}:{node.lineno} -> silent except forbidden")
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "suppress"
            ):
                errs.append(f"[SILENT-SUPPRESS] {rel}:{node.lineno} -> suppress() forbidden")
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not is_test:
                decs = {dec_name(d) for d in node.decorator_list}
                if "abstractmethod" not in decs:
                    body = node.body
                    if (
                        body
                        and isinstance(body[0], ast.Expr)
                        and isinstance(body[0].value, ast.Constant)
                        and isinstance(body[0].value.value, str)
                    ):
                        body = body[1:]
                    if len(body) == 1:
                        st = body[0]
                        if isinstance(st, ast.Pass) or is_ellipsis(st):
                            errs.append(f"[STUB-FUNC] {rel}:{node.lineno} -> '{node.name}' empty")
                        elif (
                            isinstance(st, ast.Raise)
                            and isinstance(st.exc, ast.Call)
                            and isinstance(st.exc.func, ast.Name)
                            and st.exc.func.id == "NotImplementedError"
                        ):
                            errs.append(f"[STUB-FUNC] {rel}:{node.lineno} -> NotImplementedError")
            if isinstance(node, ast.AsyncFunctionDef):
                errs.extend(
                    f"[ASYNC-BLOCK] {rel}:{sub.lineno} -> time.sleep in async"
                    for sub in ast.walk(node)
                    if isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Attribute)
                    and sub.func.attr == "sleep"
                    and isinstance(sub.func.value, ast.Name)
                    and sub.func.value.id == "time"
                )
    return errs


def run_gate(name: str, cmd: list[str], extra: dict[str, str] | None = None) -> bool:
    print(f"\n=== [GATE] {name} ===")
    env = os.environ.copy()
    if extra:
        env.update(extra)
    rc = subprocess.run(cmd, cwd=ROOT, env=env, check=False).returncode
    print(f"{'OK' if rc == 0 else 'FAILED'}: {name}")
    return rc == 0


def main() -> int:
    py = find_files((".py",))
    web = find_files((".js", ".ts", ".jsx", ".tsx", ".css", ".html"))
    ok = True

    if py:
        errs = scan_python(py)
        if errs:
            print("\n=== [GATE] AST & Anti-Stub FAILED ===")
            for e in errs:
                print(" ", e)
            ok = False
        else:
            print("OK: AST & Anti-Stub Gate")

        if shutil.which("ruff"):
            ok = run_gate("Ruff", ["ruff", "check", "."]) and ok
        if shutil.which("basedpyright"):
            ok = run_gate("basedpyright", ["basedpyright"]) and ok
        src_py = [p for p in py if "src" in p.relative_to(ROOT).parts]
        if src_py and shutil.which("vulture"):
            ok = run_gate("Vulture", ["vulture", "src", "--min-confidence", "80"]) and ok
        if src_py and shutil.which("xenon"):
            xenon_cmd = ["xenon", "--max-absolute", "C", "--max-average", "B", "src"]
            ok = run_gate("Xenon", xenon_cmd) and ok
        test_py = [p for p in py if "tests" in p.relative_to(ROOT).parts]
        if test_py and shutil.which("pytest"):
            ok = run_gate("Pytest", ["pytest", "-W", "error"], {"PYTHONASYNCIODEBUG": "1"}) and ok

    if web and shutil.which("biome"):
        ok = run_gate("Biome", ["biome", "check", "."]) and ok

    msg = "ALL GATES PASSED (EXIT CODE 0)" if ok else "VERIFICATION FAILED (EXIT CODE 1)"
    print("\n" + msg)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
