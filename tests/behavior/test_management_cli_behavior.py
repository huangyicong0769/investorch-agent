import json
import os
import subprocess
import sys

import pytest


def run_cli(tmp_path, *arguments, stdin=None):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return subprocess.run(
        [sys.executable, "-m", "investorch", *arguments],
        env={**os.environ, "HOME": str(home)},
        capture_output=True,
        input=stdin,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize(
    "args,redirect",
    [
        (["--plain"], "investorch-agent --plain"),
        (["--update"], "investorch-agent --update"),
        (["web", "--port", "1234"], "investorch-agent web --port"),
        (["migrate", "sessions", "--dry-run"], "investorch-agent migrate sessions"),
    ],
)
def test_moved_clients_never_create_an_instance(tmp_path, args, redirect):
    result = run_cli(tmp_path, *args, "--json")
    assert result.returncode == 2
    assert redirect in json.loads(result.stdout)["error"]["message"]
    assert not (tmp_path / "home/.investorch").exists()


def test_discovery_never_loads_clients_or_writes_an_instance(tmp_path):
    for args in ([], ["--help"], ["config", "schema", "--json"], ["version", "--json"]):
        result = run_cli(tmp_path, *args)
        assert result.returncode == 0, result.stderr
        if "--json" in args:
            assert json.loads(result.stdout)["schema_version"] == 1
        else:
            assert "investorch-agent" in result.stdout
    assert not (tmp_path / "home/.investorch").exists()
    code = """
import investorch.api, investorch.application.portfolios, investorch.cli,sys
assert {'agents','openai','textual','fastapi','rqalpha','pandas','investorch_harness'}.isdisjoint(sys.modules)
"""
    subprocess.run([sys.executable, "-I", "-c", code], env={**os.environ, "HOME": str(tmp_path / "home")}, check=True)


def test_cli_invalid_json_and_config_changes_are_safe(tmp_path):
    root = tmp_path / "instance"
    assert run_cli(tmp_path, "init", "--json", "--root", str(root)).returncode == 0
    for args in (
        ["config", "set", "backtest.stock_t1", "--value-json", "false"],
        ["config", "reset", "backtest.stock_t1"],
    ):
        result = run_cli(tmp_path, *args, "--json", "--root", str(root))
        assert json.loads(result.stdout)["data"]["value"] == (args[1] == "reset")
    before = (root / "core.toml").read_bytes()
    for args in (
        ["config", "set", "paths.root", "--value-json", '"sentinel"'],
        ["config", "set", "backtest.stock_t1", "--value-json", "sentinel"],
        ["config", "show", "--sentinel"],
    ):
        result = run_cli(tmp_path, *args, "--json", "--root", str(root))
        assert not json.loads(result.stdout)["ok"] and result.returncode == 2
        assert "sentinel" not in result.stdout + result.stderr
    assert (root / "core.toml").read_bytes() == before
