"""Exercise the English and Chinese quick start, settings and recovery instructions."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from investorch.api import open_core

PROJECT = Path(__file__).resolve().parents[2]


def examples(stem):
    source = (PROJECT / f"{stem}.md").read_text(encoding="utf-8")
    translation = (PROJECT / f"{stem}.zh-CN.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```bash\n(.*?)```", source, re.S)
    assert blocks == re.findall(r"```bash\n(.*?)```", translation, re.S)
    return blocks


def test_documented_business_examples(tmp_path):
    (quick,) = examples("README")
    (settings,) = examples("docs/Configuration")
    backup, _ = examples("docs/Backup_and_Recovery")
    if not shutil.which("uv"):
        quick = quick.replace("uv run --no-project python", '"$DEMO_PYTHON"')
    shell = (
        "set -eu\n"
        + quick
        + backup
        + 'printf "%s\\n" "$ROOT" "$P" "$SAVE" > values\n'
        + settings
        + 'printf "%s\\n" "$ROOT" >> values\n'
    )
    result = subprocess.run(
        ["/bin/bash", "-c", shell],
        cwd=tmp_path,
        env={
            "HOME": str(tmp_path),
            "TMPDIR": str(tmp_path),
            "PATH": os.pathsep.join((str(Path(sys.executable).parent), os.environ["PATH"])),
            "UV_OFFLINE": "1",
            "UV_PYTHON": sys.executable,
            "DEMO_PYTHON": sys.executable,
            "PYTHONUTF8": "1",
        },
        timeout=90,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    root, pid, save, changed = (tmp_path / "values").read_text().splitlines()
    for location in (Path(root), Path(save) / "recovered"):
        data = subprocess.check_output(
            [sys.executable, "-m", "investorch", "portfolio", "show", pid, "--root", str(location), "--json"], text=True
        )
        state = json.loads(data)["data"]["state"]
        assert state["cash"] == {"CNY": "8975.00"}
        assert state["holdings"][0]["total_cost"] == "1025.00"
    config = open_core(root=changed).config
    assert config["portfolio_tools.default_ledger_limit"] == 200
    assert config.state_dir == Path(changed).resolve() / "local/book"
    assert not (tmp_path / ".investorch").exists()


def test_documented_python_example(tmp_path):
    source = (PROJECT / "docs/API.md").read_text(encoding="utf-8")
    (code,) = re.findall(r"```python\n(.*?)```", source, re.S)
    subprocess.run([sys.executable, "-I", "-c", code], cwd=tmp_path, check=True, timeout=30)
