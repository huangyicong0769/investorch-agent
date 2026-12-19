import json
import stat
import subprocess
import sys

import pytest

from investorch.api import ConfigChangedError, ConfigError, CoreConfig, InstanceError, init_core, open_core


def test_business_defaults_and_snapshot_isolation(tmp_path):
    root = tmp_path / "new"
    with pytest.raises(InstanceError):
        open_core(root=root)
    assert not root.exists()
    core = init_core(root=root)
    assert {p.relative_to(root).as_posix() for p in root.rglob("*")} == {
        "core.toml",
        "state",
        "state/portfolio.db",
        "workspace",
    }
    defaults = core.config.public()
    assert set(defaults) == {"paths", "cnequity", "backtest", "portfolio_tools"}
    assert defaults["paths"] == {"state": "state", "workspace": "workspace"}
    assert defaults["portfolio_tools"] == {"default_ledger_limit": 200, "max_ledger_limit": 1000}
    assert defaults["backtest"]["default_initial_cash"] == 1_000_000
    assert defaults["backtest"]["use_cnequity"] is False
    assert defaults["cnequity"]["config_path"] == "configs/cnequity.toml"
    assert stat.S_IMODE((root / "core.toml").stat().st_mode) == 0o600
    assert stat.S_IMODE(core.config.portfolio_db.stat().st_mode) == 0o600
    newer = core.settings.update_many({"portfolio_tools.default_ledger_limit": 42})
    assert newer["portfolio_tools.default_ledger_limit"] == 42
    assert core.config["portfolio_tools.default_ledger_limit"] == 200
    assert open_core(root=root).config.public() == newer.public()


def test_concurrent_initializers_and_missing_database(tmp_path):
    root = tmp_path / "nested" / "new"
    processes = [
        subprocess.Popen(
            [sys.executable, "-m", "investorch", "init", "--root", str(root), "--json"],
            stdout=subprocess.PIPE,
            text=True,
        )
        for _ in range(4)
    ]
    for process in processes:
        result = json.loads(process.communicate(timeout=30)[0])
        assert result["ok"] and process.returncode == 0
    path = open_core(root=root).config.portfolio_db
    path.unlink()
    for action in (open_core, init_core):
        with pytest.raises(InstanceError):
            action(root=root)
    assert not path.exists()


def test_custom_paths_config_and_outside_edits(tmp_path):
    config = init_core(root=tmp_path, workspace="research/files", state="db").config
    assert config.portfolio_db == tmp_path / "db" / "portfolio.db"
    file = config.root_config_path
    file.write_text(file.read_text() + "\n# private local comment\n")
    client = open_core(root=tmp_path)
    stale = open_core(root=tmp_path)
    client.settings.update_many({"backtest.stock_t1": False, "backtest.slippage": 0.1})
    assert "# private local comment" in file.read_text()
    with pytest.raises(ConfigChangedError):
        stale.settings.update_many({"backtest.stock_t1": True})
    with pytest.raises(ConfigError):
        client.settings.update_many({"backtest.stock_t1": "false"})
    with pytest.raises(ConfigError):
        client.settings.update_many({"paths.state": "new"})
    assert CoreConfig.load(tmp_path)["backtest.stock_t1"] is False


@pytest.mark.parametrize("state", ["/absolute", "../outside", "workspace", "workspace/sub", "."])
def test_state_must_be_inside_root_and_separate(tmp_path, state):
    with pytest.raises(ConfigError):
        init_core(root=tmp_path / "blank", state=state)
    assert not list(tmp_path.iterdir())


def test_links_and_old_evidence_never_become_empty_instances(tmp_path):
    root = tmp_path / "new"
    root.mkdir()
    (root / "state").symlink_to(tmp_path)
    with pytest.raises(ConfigError):
        init_core(root=root)
    assert not (tmp_path / "portfolio.db").exists()
    (root / "state").unlink()
    legacy = root / "investorch.toml"
    legacy.write_text('[paths]\nworkspace = "old"\n')
    with pytest.raises(InstanceError):
        init_core(root=root)
    assert set(root.iterdir()) == {legacy}
    assert init_core(root=root, from_config_only=True).config.workspace_dir == root / "old"


@pytest.mark.parametrize(
    "workspace",
    ["State", "STATE/results", "État/child", "core.toml/sub", "INVESTORCH.TOML", "mcp.toml", "manifest.json"],
)
def test_case_and_normalization_aliases_rejected_before_writing(tmp_path, workspace):
    state = "E\u0301tat" if workspace.startswith("É") else "state"
    with pytest.raises(ConfigError):
        init_core(root=tmp_path / "empty", workspace=workspace, state=state)
    assert not list(tmp_path.iterdir())


async def test_old_service_cannot_be_redirected_to_another_database(tmp_path):
    from investorch.api import PortfolioSchemaError

    a = init_core(root=tmp_path / "a")
    b = init_core(root=tmp_path / "b")
    original = a.config.state_dir
    original.rename(tmp_path / "safe")
    original.symlink_to(b.config.state_dir, target_is_directory=True)
    with pytest.raises(PortfolioSchemaError):
        await a.portfolios.create(name="wrong target", base_currency="CNY")
    with pytest.raises(PortfolioSchemaError):
        await a.portfolios.list()
    assert not await b.portfolios.list()


def test_configuration_only_mode_never_falls_through_to_existing_storage(tmp_path):
    root = tmp_path / "root"
    init_core(root=root)
    with pytest.raises(InstanceError, match="sole existing file"):
        init_core(root=root, from_config_only=True)
    assert init_core(root=root).config.portfolio_db.is_file()


def test_interrupted_publication_cleans_only_owned_empty_directories(tmp_path, monkeypatch):
    from investorch.maintenance import instance

    root = tmp_path / "root"

    def fail(*args):
        raise OSError("cannot publish")

    monkeypatch.setattr(instance, "write_private", fail)
    settings = dict(root=root, workspace="common/work", state="common/data")
    with pytest.raises(OSError, match="cannot publish"):
        init_core(**settings)
    assert not list(root.iterdir())

    def concurrent(*args):
        (root / "common/work/notes.md").write_text("user")
        raise OSError("forced failure")

    monkeypatch.setattr(instance, "write_private", concurrent)
    with pytest.raises(OSError, match="forced"):
        init_core(**settings)
    assert (root / "common/work/notes.md").read_text() == "user"
    assert not (root / "common/data").exists()
    with pytest.raises(InstanceError):
        init_core(**settings)
