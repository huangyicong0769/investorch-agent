"""Check one installed distribution from an empty directory, with no provider or host."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from decimal import Decimal
from importlib.metadata import distribution
from pathlib import Path


def check_package() -> str:
    import investorch
    from investorch import api, cli

    package = distribution("investorch")
    metadata = package.metadata
    location = Path(package.locate_file("investorch")).resolve()
    assert Path(investorch.__file__).resolve().parent == location
    assert location.parent.name == "site-packages" and not (location / "pyproject.toml").is_file()
    assert metadata["Name"] == "investorch" and metadata["Author"] == "InvestOrch contributors"
    assert metadata["License-Expression"] == "Apache-2.0"
    assert set(metadata.get_all("License-File") or []) == {"LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md"}
    urls = dict(value.split(", ", 1) for value in metadata.get_all("Project-URL") or [])
    homepage = "https://github.com/huangyicong0769/investorch"
    assert urls == dict(
        Homepage=homepage, Documentation=homepage + "#readme", Issues=homepage + "/issues", Repository=homepage + ".git"
    )
    assert {e.name: e.value for e in package.entry_points if e.group == "console_scripts"} == {
        "investorch": "investorch.cli:entrypoint"
    }
    assert {re.split(r"[<=>!~; ]", item, maxsplit=1)[0].lower() for item in package.requires or []} == {
        "logbook",
        "numpy",
        "pydantic",
        "pyyaml",
        "rqalpha",
        "tomlkit",
    }
    assert not any(
        importlib.util.find_spec(name)
        for name in ("agents", "openai", "fastapi", "textual", "investorch_harness", "cnequity")
    )
    assert {"rqalpha", "pandas", "numpy"}.isdisjoint(sys.modules)
    assert all(hasattr(api, key) for key in api.__all__)
    assert callable(cli.entrypoint) and api.LATEST_SCHEMA_VERSION == 6
    assert importlib.util.find_spec("investorch.backtest.rqalpha_mod")
    assert importlib.util.find_spec("investorch.backtest.runtime_mod")
    members = {str(entry) for entry in package.files or []}
    assert "investorch/__main__.py" in members
    assert all(name.endswith((".py", ".pyc")) for name in members if name.startswith("investorch/"))
    assert not {p.name for p in location.iterdir()} & {
        "agents",
        "llm",
        "runtime",
        "journal",
        "storage",
        "ui",
        "web",
        "commands",
        "output",
        "skills",
        "resources",
    }
    return package.version


def qualify(directory: Path) -> dict:
    home = directory / "home"
    home.mkdir()
    root = home / ".investorch"
    executable = shutil.which("investorch")
    assert executable and Path(executable).name == "investorch"
    env = {"HOME": str(home), "PATH": str(Path(executable).parent) + os.pathsep + os.defpath, "PYTHONUTF8": "1"}
    assert shutil.which("investorch-agent", path=env["PATH"]) is None

    def run(*args: str, data=None, module=False):
        command = [sys.executable, "-I", "-m", "investorch"] if module else [executable]
        result = subprocess.run(
            [*command, *args],
            input=json.dumps(data) if data is not None else "",
            text=True,
            capture_output=True,
            env=env,
            cwd=directory,
            timeout=45,
        )
        assert result.returncode == 0, (args, result.returncode, result.stdout, result.stderr)
        return result.stdout

    def business(*args, data=None):
        result = json.loads(run(*args, "--json", data=data))
        assert result["schema_version"] == 1 and result["ok"]
        return result["data"]

    def portfolio(command, *args, data=None):
        return business("portfolio", command, *args, *(["--input", "-"] if data is not None else []), data=data)

    assert "investorch-agent" in run() and "migrate instance" in run(module=True)
    version = business("version")
    assert version["version"] == check_package()
    assert set(version["capabilities"]) >= {"portfolio", "backtest", "config", "migrate", "doctor", "backup"}
    assert business("config", "schema")["properties"].keys() == {"paths", "backtest", "cnequity", "portfolio_tools"}
    assert not root.exists()
    assert business("init")["portfolio_schema_version"] == 6
    item = portfolio("create", "--name", "Fixture", "--base-currency", "CNY")["portfolio"]
    pid = item["portfolio_id"]
    portfolio("initialize", pid, data=dict(cash="10000.00", effective_at="2025-01-03T15:00:00+08:00"))
    trade = dict(
        code="600000", market="SH", side="BUY", quantity="100", price="10.20", commission="5.00", tax="0", other_fee="0"
    )
    posted = portfolio("trade", pid, data={**trade, "effective_at": "2025-01-06T15:00:00+08:00"})
    state = portfolio("show", pid)["state"]
    assert state == posted["states"][pid]
    assert Decimal(state["cash"]["CNY"]) == Decimal("8975.00")
    assert state["holdings"][0]["quantity"] == "100" and Decimal(state["holdings"][0]["total_cost"]) == Decimal("1025")
    entry = posted["entries"][0]
    corrected = portfolio(
        "correct",
        pid,
        data=dict(
            target_entry_id=entry["entry_id"],
            reason="fixture fee",
            replacement={**trade, "type": "trade", "commission": "4.99"},
        ),
    )
    assert [e["entry_type"] for e in corrected["entries"]] == ["VOID", "TRADE"]
    assert portfolio("archive", pid)["portfolio"]["status"] == "ARCHIVED"
    assert not portfolio("list")["portfolios"]
    assert portfolio("restore", pid)["portfolio"]["status"] == "ACTIVE"
    latest = portfolio("ledger", pid, "--limit", "2")
    assert latest["total"] == 4 and latest["has_older"] and [e["sequence"] for e in latest["entries"]] == [3, 4]
    assert all(e["operation_id"] == corrected["operation_id"] and e["source"] == "cli" for e in latest["entries"])
    cash = portfolio("show", pid)["state"]["cash"]["CNY"]
    assert Decimal(cash) == Decimal("8975.01")
    target = portfolio("create", "--name", "Target", "--base-currency", "CNY")["portfolio"]["portfolio_id"]
    moved = portfolio("transfer-position", pid, target, data=dict(code="600000", market="SH", quantity="50"))
    for identity in (pid, target):
        assert moved["states"][identity]["holdings"][0]["total_cost"] == "512.495"
        assert portfolio("ledger", identity)["entries"][-1]["payload"]["transferred_cost"] == "512.495"
    latest = portfolio("ledger", pid, "--limit", "2")
    output = directory / "business.zip"
    assert json.loads(run("backup", "create", "--output", str(output)))["manifest"]["scope"] == "core"
    assert json.loads(run("backup", "verify", str(output)))["verified"] is True
    recovered = directory / "restored"
    assert json.loads(run("backup", "restore", str(output), "--destination", str(recovered)))["restored"]
    assert portfolio("ledger", pid, "--limit", "2", "--root", str(recovered)) == latest
    assert portfolio("show", target, "--root", str(recovered))["state"] == moved["states"][target]
    assert {p.relative_to(root).as_posix() for p in root.rglob("*")} == {
        "state",
        "workspace",
        "core.toml",
        "state/portfolio.db",
    }
    return dict(
        status="passed", version=version["version"], python=sys.version.split()[0], cash=cash, entries=latest["total"]
    )


def main():
    assert not (Path.cwd() / "pyproject.toml").exists() and not (Path.cwd() / "src").exists()
    with tempfile.TemporaryDirectory(prefix="investorch-smoke-") as temp:
        print(json.dumps(qualify(Path(temp).resolve()), sort_keys=True))


if __name__ == "__main__":
    main()
