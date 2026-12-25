import json
import os
import shlex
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
    "args,expected",
    [
        (["--plain"], ["--plain"]),
        (["--json", "web"], ["web"]),
        (["--root", "/example", "migrate", "sessions"], ["migrate", "sessions", "--dry-run", "--root", "/example"]),
        (["--update", "--root=/example"], ["--update", "--root", "/example"]),
        (["web", "--port", "1234"], ["web", "--port", "1234"]),
        (["web", "--port=4321", "--root", "/test path"], ["web", "--port", "4321", "--root", "/test path"]),
        (["web", "--port", "private-sentinel"], ["web", "--help"]),
        (["web", "--port=1234", "--port=4321"], ["web", "--help"]),
        (["--update", "--root", "relative"], ["--update", "--help"]),
        (["--plain", "--other", "private-sentinel"], ["--plain", "--help"]),
        (["migrate", "sessions", "--dry-run"], ["migrate", "sessions", "--dry-run"]),
        (["migrate", "sessions", "--database", "one", "--database=two"], ["migrate", "sessions", "--help"]),
        (["migrate", "sessions", "--database"], ["migrate", "sessions", "--help"]),
        (
            ["migrate", "--root=/copy's test", "sessions", "--database", "trial $(echo test).db", "--dry-run"],
            ["migrate", "sessions", "--dry-run", "--root", "/copy's test", "--database", "trial $(echo test).db"],
        ),
    ],
)
def test_moved_clients_never_create_an_instance(tmp_path, args, expected):
    result = run_cli(tmp_path, *args, "--json")
    assert result.returncode == 2
    assert "private-sentinel" not in result.stdout + result.stderr
    error = json.loads(result.stdout)["error"]
    assert error["code"] == "MOVED_TO_HARNESS"
    assert error["details"]["argv"] == ["investorch-agent", *expected]
    assert shlex.split(error["message"].split("Use ", 1)[1]) == error["details"]["argv"]
    assert not (tmp_path / "home/.investorch").exists()


def test_ambiguous_database_is_rejected_before_migration(tmp_path):
    db = tmp_path / "test.db"
    result = run_cli(tmp_path, "migrate", "portfolio", "--database", str(db), f"--database={db}", "--json")
    assert result.returncode == 2 and json.loads(result.stdout)["error"]["code"] == "USAGE"
    assert not db.exists()


def test_discovery_never_loads_clients_or_writes_an_instance(tmp_path):
    for args in ([], ["--help"], ["config", "schema", "--json"], ["version", "--json"]):
        result = run_cli(tmp_path, *args)
        assert result.returncode == 0, result.stderr
        if "--json" in args:
            assert json.loads(result.stdout)["schema_version"] == 1
        else:
            assert "investorch-agent" in result.stdout
            assert "web" not in result.stdout.partition("}")[0]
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


@pytest.mark.parametrize("command", [("doctor",), ("upgrade", "check")])
def test_management_checks_new_root_without_creating_it(tmp_path, command):
    root = tmp_path / "not-initialized"
    result = run_cli(tmp_path, *command, "--root", str(root), "--json")
    assert result.returncode == 1
    report = json.loads(result.stdout)
    assert report["exit_code"] == 1 and report["scope"] == "core"
    assert any(check["code"] == "config" and check["status"] == "warning" for check in report["checks"])
    assert not root.exists()


def test_doctor_invalid_configuration_reports_error_without_secret_values(tmp_path):
    root = tmp_path / "invalid"
    root.mkdir()
    file = root / "core.toml"
    original = b'format_version=1\n[secrets]\nkey="secret-sentinel"\n'
    file.write_bytes(original)
    result = run_cli(tmp_path, "doctor", "--root", str(root), "--json")
    assert result.returncode == 2 and json.loads(result.stdout)["exit_code"] == 2
    assert "secret-sentinel" not in result.stdout + result.stderr
    assert file.read_bytes() == original and list(root.iterdir()) == [file]


def test_backup_cli_creates_and_verifies_without_touching_default_home(tmp_path):
    from investorch.api import init_core

    root = tmp_path / "source"
    init_core(root=root)
    output = tmp_path / "backup.zip"
    created = run_cli(tmp_path, "backup", "create", "--root", str(root), "--output", str(output))
    assert created.returncode == 0, created.stderr
    assert "investorch-agent backup create" in created.stderr
    assert json.loads(created.stdout)["path"] == str(output)
    verified = run_cli(tmp_path, "backup", "verify", str(output))
    assert verified.returncode == 0, verified.stderr
    assert json.loads(verified.stdout)["verified"] is True
    destination = tmp_path / "separate"
    restored = run_cli(tmp_path, "backup", "restore", str(output), "--destination", str(destination))
    assert restored.returncode == 0 and json.loads(restored.stdout)["restored"]
    assert (destination / "state/portfolio.db").is_file()
    assert not (tmp_path / "home/.investorch").exists()


def test_sensitive_config_option_requires_the_full_client(tmp_path):
    output = tmp_path / "business.zip"
    result = run_cli(tmp_path, "backup", "create", "--output", str(output), "--include-sensitive-config", "--json")
    assert result.returncode == 2
    assert "investorch-agent backup create --help" in json.loads(result.stdout)["error"]["message"]
    assert not output.exists()


def test_locale_cannot_turn_a_committed_write_into_an_encoding_error(tmp_path, monkeypatch):
    from investorch.api import init_core

    monkeypatch.setenv("PYTHONIOENCODING", "ascii")
    root = tmp_path / "组合"
    init_core(root=root)
    created = run_cli(
        tmp_path, "--root", str(root), "--json", "portfolio", "create", "--name", "测试", "--base-currency", "CNY"
    )
    assert created.returncode == 0 and json.loads(created.stdout)["data"]["portfolio"]["name"] == "测试"
    listed = run_cli(tmp_path, "portfolio", "list", "--root", str(root), "--json")
    rows = json.loads(listed.stdout)["data"]["portfolios"]
    assert [(row["portfolio_id"], row["name"]) for row in rows] == [
        (json.loads(created.stdout)["data"]["portfolio"]["portfolio_id"], "测试")
    ]
    repeated = run_cli(tmp_path, "--root", str(root), "init", "--root", str(tmp_path / "other"), "--json")
    assert repeated.returncode == 2 and not (tmp_path / "other").exists()


@pytest.mark.parametrize("instance", ["ready", "empty", "invalid-ledger"])
def test_data_uses_child_cwd_and_forwards_all_provider_flags(tmp_path, monkeypatch, instance):
    from investorch.api import init_core

    root = tmp_path / "app"
    root.mkdir()
    if instance != "empty":
        core = init_core(root=root)
        if instance == "invalid-ledger":
            core.config.portfolio_db.write_bytes(b"unavailable")
    provider = tmp_path / "cnequity"
    provider.mkdir()
    (provider / "__init__.py").touch()
    (provider / "__main__.py").write_text(
        "import json,os,sys\nprint(json.dumps([os.getcwd(),sys.argv[1:]]))\nraise SystemExit(7)\n"
    )
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    options = ["list", "--root", "provider-argument", "--json"]
    result = run_cli(tmp_path, "--root", str(root), "data", *options)
    assert result.returncode == 7 and json.loads(result.stdout) == [str(root), options]
    assert not (tmp_path / "home/.investorch").exists()
    if instance == "empty":
        assert not list(root.iterdir())
    if instance == "invalid-ledger":
        assert core.config.portfolio_db.read_bytes() == b"unavailable"
