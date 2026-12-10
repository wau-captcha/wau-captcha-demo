#!/usr/bin/env python3
"""Run syntax checks (Python + embedded JS) and the full unit test suite."""

import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def check_python():
    for path in [ROOT / "app.py", ROOT / "tests" / "test_demo.py"]:
        py_compile.compile(str(path), doraise=True)
    print("[OK] Python syntax check passed.")


def check_embedded_js():
    node = shutil.which("node")
    if not node:
        print("[SKIP] node not found; skipping embedded JS syntax check.")
        return
    code = (ROOT / "app.py").read_text(encoding="utf-8")
    match = re.search(r"<script>(.*?)</script>", code, re.S)
    if not match:
        raise RuntimeError("Embedded <script> block not found in app.py")
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(match.group(1))
        js_path = Path(f.name)
    try:
        subprocess.run([node, "--check", str(js_path)], check=True)
        print("[OK] Embedded JS syntax check passed.")
    finally:
        js_path.unlink(missing_ok=True)


def run_tests():
    subprocess.run(
        [sys.executable, "-W", "error::ResourceWarning", "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=str(ROOT),
        check=True,
    )


if __name__ == "__main__":
    check_python()
    check_embedded_js()
    run_tests()
