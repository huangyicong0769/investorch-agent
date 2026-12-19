import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from investorch import api
from investorch.portfolio import migration
from tests.behavior.test_management_cli_behavior import run_cli
from tests.support.portfolio_migration import load_legacy_portfolio_fixture, portfolio_semantic_snapshot

LEGACY = """
[paths]
workspace = "my files"
state = "local/db"
[execution]
background_job_dir = "old jobs"
[models.invalid]
token = "private-sentinel"
[secrets]
key = "private-sentinel"
[cnequity]
mcp_cache_tools_list = false
config_path = "configs/provider.toml"
[backtest]
stock_t1 = false
slippage = 0
[portfolio_tools]
default_ledger_limit = 70
"""


def legacy(root, version=5):
    db = root / "local/db/portfolio.db"
    db.parent.mkdir(parents=True)
    load_legacy_portfolio_fixture(db, version)
    (root / "my files").mkdir()
    (root / "investorch.toml").write_text(LEGACY)
    (db.parent / "sessions.db").write_bytes(b"private-sentinel")
    return db


def files(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize(("version", "count"), [(1, 3), (2, 7), (3, 7), (4, 7), (5, 8), (6, 8)])
def test_legacy_adoption_and_schema_upgrade_are_independent(tmp_path, version, count):
    root = tmp_path / "root"
    db = legacy(root, min(version, 5))
    if version == 6:
        api.migrate_portfolio(db)
    initial = portfolio_semantic_snapshot(db)
    original = files(root)
    dry = api.migrate_instance(root=root, dry_run=True)
    assert dry["safe"] and dry["source_schema_version"] == version
    assert dry["ledger_entry_count"] == count and not dry["bindings"][0]["source_available"]
    assert "private-sentinel" not in json.dumps(dry) and files(root) == original
    assert api.migrate_instance(root=root)["status"] == "adopted"
    converted = files(root)
    assert converted.pop(Path("core.toml")).count(b"private-sentinel") == 0 and converted == original
    assert api.migrate_instance(root=root)["status"] == "already_adopted"
    config = api.CoreConfig.load(root)
    assert config.archive_exclusions == ("old jobs",) and config["portfolio_tools.default_ledger_limit"] == 70
    assert config["backtest.stock_t1"] is False and config.portfolio_db == db
    if version < 6:
        with pytest.raises(api.InstanceError):
            api.open_core(root=root)
        if version < 3:
            api.init_core(root=root)
            archive = next((db.parent / "migration-archives").glob("*/*"))
        else:
            with pytest.raises(api.LegacyPortfolioMigrationRequiredError):
                api.init_core(root=root)
            archive = Path(api.migrate_portfolio(db).archive_path)
        for line in (archive / "SHA256SUMS").read_text().splitlines():
            digest, name = line.split("  ")
            assert hashlib.sha256((archive / name).read_bytes()).hexdigest() == digest
        assert portfolio_semantic_snapshot(archive / "portfolio.db.bak") == initial
    assert api.migrate_portfolio(db).archive_path is None
    assert portfolio_semantic_snapshot(db) == initial
    api.open_core(root=root).settings.update_many({"backtest.slippage": 0.005})
    saved = files(root)
    conflict = api.migrate_instance(root=root)
    assert conflict["status"] == "conflict" and conflict["diff"] == ["backtest.slippage"]
    assert files(root) == saved


def test_read_only_wal_and_live_blockers(tmp_path):
    db = legacy(tmp_path)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE live_deployments SET status='ACTIVE' WHERE status='STOPPED'")
        conn.commit()
    before = files(tmp_path)
    assert not api.migrate_instance(root=tmp_path, dry_run=True)["safe"]
    assert not api.migrate_instance(root=tmp_path)["safe"]
    with pytest.raises(api.LegacyLiveDeploymentActiveError):
        api.migrate_portfolio(db)
    assert files(tmp_path) == before
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
    before = files(tmp_path)
    assert api.migrate_instance(root=tmp_path, dry_run=True)["status"] == "unknown"
    assert files(tmp_path) == before


def test_unknown_core_fields_missing_config_and_ambiguous_evidence(tmp_path):
    db = legacy(tmp_path)
    old = tmp_path / "investorch.toml"
    old.write_text(LEGACY + "\nunknown=1")
    with pytest.raises(api.ConfigError):
        api.migrate_instance(root=tmp_path)
    old.write_text("[broken")
    with pytest.raises(api.ConfigError):
        api.migrate_instance(root=tmp_path)
    old.unlink()
    with pytest.raises(api.InstanceError):
        api.migrate_instance(root=tmp_path)
    options = dict(workspace="my files", state="local/db")
    extra = tmp_path / "portfolio.db"
    extra.write_bytes(db.read_bytes())
    with pytest.raises(api.InstanceError):
        api.migrate_instance(root=tmp_path, **options)
    extra.unlink()
    assert api.migrate_instance(root=tmp_path, **options)["safe"]
    assert api.CoreConfig.load(tmp_path).portfolio_db == db


def test_changed_source_after_archive_is_detected(tmp_path, monkeypatch):
    path = legacy(tmp_path)
    original = migration._write_archive

    def change(connection, report):
        original(connection, report)
        # A WAL writer can commit while the old read snapshot is pinned.
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("UPDATE portfolios SET name='separate writer'")
            conn.commit()

    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
    monkeypatch.setattr(migration, "_write_archive", change)
    with pytest.raises(api.PortfolioSchemaError, match="changed after backup"):
        api.migrate_portfolio(path)
    assert portfolio_semantic_snapshot(path)["portfolios"][0]["name"] == "separate writer"
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 5


def test_archive_and_transaction_failures_keep_database_intact(tmp_path, monkeypatch):
    path = legacy(tmp_path)
    before = path.read_bytes()

    def fail(connection, version):
        connection.execute("DELETE FROM portfolios")
        raise RuntimeError("fault")

    with monkeypatch.context() as patch:
        patch.setattr(migration, "_fingerprint", lambda conn: id(conn))
        with pytest.raises(api.PortfolioSchemaError, match="does not match"):
            api.migrate_portfolio(path)
        assert path.read_bytes() == before
    with monkeypatch.context() as patch:
        patch.setattr(migration, "upgrade_schema", fail)
        with pytest.raises((RuntimeError, sqlite3.IntegrityError)):
            api.migrate_portfolio(path)
        assert path.read_bytes() == before


def test_doctor_and_adoption_cli_preserve_separate_owners(tmp_path):
    root = tmp_path / "root"
    path = legacy(root)
    before = files(root)
    for command in (["doctor"], ["upgrade", "check"]):
        result = run_cli(tmp_path, *command, "--root", str(root), "--json")
        assert result.returncode == 2 and json.loads(result.stdout)["scope"] == "core"
    assert files(root) == before
    for options in (["--dry-run"], []):
        result = run_cli(tmp_path, "migrate", "instance", "--root", str(root), "--json", *options)
        assert json.loads(result.stdout)["data"]["safe"] and "private-sentinel" not in result.stdout + result.stderr
    result = run_cli(tmp_path, "migrate", "portfolio", "--root", str(root), "--dry-run")
    assert json.loads(result.stdout)["database_path"] == str(path)
    result = run_cli(tmp_path, "doctor", "--root", str(root), "--json")
    assert result.returncode == 1
    checks = {item["code"]: item for item in json.loads(result.stdout)["checks"]}
    assert checks["portfolio_schema"]["source_schema_version"] == 5
    assert "credentials" not in checks and "sessions" not in checks


@pytest.mark.parametrize("damage", ["unknown", "corrupt", "missing", "schema", "projection", "wal"])
def test_doctor_does_not_repair_or_touch_files(tmp_path, damage):
    db = legacy(tmp_path)
    api.migrate_instance(root=tmp_path)
    api.migrate_portfolio(db)
    if damage == "corrupt":
        db.write_bytes(b"bad")
    elif damage == "missing":
        db.unlink()
    else:
        with closing(sqlite3.connect(db)) as conn:
            conn.execute(
                {
                    "unknown": "PRAGMA user_version=999",
                    "wal": "PRAGMA journal_mode=WAL",
                    "schema": "DROP TABLE portfolio_account_holdings",
                    "projection": "UPDATE portfolio_cash SET amount='555'",
                }[damage]
            )
            conn.commit()
    before = files(tmp_path)
    checks = api.doctor_checks(root=tmp_path)
    assert api.doctor_exit_code(checks) == (1 if damage == "wal" else 2)
    assert files(tmp_path) == before
