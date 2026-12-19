"""Exercise the public offline API on isolated databases and both ZIP generations."""

import hashlib
import json
import os
import shutil
import sqlite3
import stat
import zipfile
from contextlib import closing
from decimal import Decimal

import pytest

from investorch import api
from investorch.maintenance import backup
from tests.behavior.test_adoption import files

PRIVATE = b"private-sentinel"


def write(path, content=PRIVATE):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def host_files(config):
    write(config.root / "investorch.toml", b'[secrets]\nkey="private-sentinel"\n')
    write(config.root / "mcp.toml")
    write(config.state_dir / "skills.json", b'{"disabled":["example"]}')
    write(config.state_dir / "harness.json", b'{"version":1}')
    write(config.state_dir / "sessions/example/01.jsonl", b'{"id":"example"}\n')
    with closing(sqlite3.connect(config.state_dir / "sessions.db")) as connection:
        connection.executescript("PRAGMA user_version=2; CREATE TABLE ids(value); INSERT INTO ids VALUES('example')")
    write(config.workspace_dir / "skills/extra/SKILL.md", b"# Custom")
    write(config.workspace_dir / "MEMORY.md", b"personal")
    return api.HostBackup(
        safe_config=b"[permission]\n", background_job_dir=config.workspace_dir / "cache", version="1.2.3"
    )


async def test_business_snapshot_excludes_private_files_and_restores_economics(tmp_path):
    core = api.init_core(root=tmp_path / "app", state="data/ledger", workspace="my files")
    item = await core.portfolios.create(name="Research", base_currency="CNY")
    await core.portfolios.initialize(item.id, cash=Decimal("123.04"), source="manual")
    config = core.settings.update_many(
        {"cnequity.config_path": "my files/provider.toml", "backtest.rqalpha_bundle_dir": "my files/market"}
    )
    host_files(config)
    write(config.cnequity_config_path)
    write(config.rqalpha_bundle_dir / "bars")
    write(config.state_dir / "logs/log.txt")
    write(config.state_dir / "migration-archives/old.zip")
    for job in ("cache", "previous/job", ".investorch-processes"):
        api.reserve_workspace_path(config, job)
        write(config.workspace_dir / job / "secret")
    write(config.workspace_dir / "strategy.py", b"pass")
    write(config.backtest_artifact_dir / "run/request.json", b"{}")
    (config.workspace_dir / "link").symlink_to(config.root / "investorch.toml")
    (config.workspace_dir / "linked").symlink_to(config.state_dir, target_is_directory=True)
    os.mkfifo(config.workspace_dir / "named-pipe")
    before = files_without_links(config.root)
    for skip in (True, False):
        output = tmp_path / f"core-{skip}.zip"
        result = api.create_backup(config, output, exclude_artifacts=skip)
        assert stat.S_IMODE(output.stat().st_mode) == 0o600
        manifest = api.verify_backup(output)
        assert result["manifest"] == manifest and manifest["scope"] == "core" and manifest["format_version"] == 2
        assert "investorch-agent backup create" in manifest["warnings"][0]
        paths = {"manifest.json", "core.toml", "data/ledger/portfolio.db", "my files/strategy.py"}
        if not skip:
            paths.add("my files/backtests/run/request.json")
        with zipfile.ZipFile(output) as archive:
            assert set(archive.namelist()) == paths
            assert all(PRIVATE not in archive.read(name) for name in paths)
        restored = tmp_path / f"restored-{skip}"
        restored.mkdir()
        assert api.restore_backup(output, restored) == manifest
        opened = api.open_core(root=restored)
        assert await opened.portfolios.get_state(item.id) == await core.portfolios.get_state(item.id)
        assert await opened.portfolios.list_ledger(item.id) == await core.portfolios.list_ledger(item.id)
        assert opened.config.backtest_artifact_dir.exists() is not skip
        assert (opened.config.workspace_dir / "strategy.py").read_bytes() == b"pass"
        assert not (opened.config.state_dir / "sessions.db").exists()
        assert before == files_without_links(config.root)


def files_without_links(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file() and not p.is_symlink()}


def test_full_and_legacy_restore_preserve_their_own_configuration(tmp_path):
    config = api.init_core(root=tmp_path / "app").config
    host = host_files(config)
    api.reserve_workspace_path(config, "cache")
    write(config.workspace_dir / "cache/blob")
    write(config.cnequity_config_path)
    before = files(config.root)
    for sensitive in (True, False):
        output = tmp_path / f"full-{sensitive}.zip"
        api.create_backup(config, output, host=host, include_sensitive_config=sensitive)
        destination = tmp_path / f"restored-{sensitive}"
        manifest = api.restore_backup(output, destination)
        assert manifest["scope"] == "full" and manifest["sensitive_config_included"] == sensitive
        assert (destination / "mcp.toml").exists() == sensitive
        assert (PRIVATE in (destination / "investorch.toml").read_bytes()) == sensitive
        restored = api.open_core(root=destination).config
        for name in ("skills.json", "sessions/example/01.jsonl", "harness.json", "workspace-exclusions.json"):
            assert (restored.state_dir / name).read_bytes() == (config.state_dir / name).read_bytes()
        with closing(sqlite3.connect(restored.state_dir / "sessions.db")) as db:
            assert db.execute("SELECT * FROM ids").fetchall() == [("example",)]
        assert (restored.workspace_dir / "skills/extra/SKILL.md").read_bytes() == b"# Custom"
        assert not (restored.workspace_dir / "cache").exists() and not restored.cnequity_config_path.exists()
        assert files(config.root) == before
    # Model the pre-split manifest and membership using the same original state.
    legacy = tmp_path / "legacy.zip"
    with zipfile.ZipFile(output) as source, zipfile.ZipFile(legacy, "w") as target:
        manifest["format_version"] = 1
        del manifest["scope"], manifest["harness_version"]
        omitted = {"core.toml", "state/harness.json", "state/workspace-exclusions.json"}
        manifest["files"] = [r for r in manifest["files"] if r["path"] not in omitted]
        for record in manifest["files"]:
            target.writestr(record["path"], source.read(record["path"]))
        target.writestr("manifest.json", json.dumps(manifest))
    assert api.verify_backup(legacy) == manifest
    destination = tmp_path / "old"
    api.restore_backup(legacy, destination)
    assert not (destination / "core.toml").exists()
    assert api.migrate_instance(root=destination)["status"] == "adopted"


async def test_wal_backup_uses_committed_sidecar_without_touching_source(tmp_path):
    core = api.init_core(root=tmp_path / "live")
    db = core.config.portfolio_db
    with closing(sqlite3.connect(db)) as connection:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        connection.execute("BEGIN")
        assert connection.execute("SELECT count(*) FROM portfolios").fetchone() == (0,)
        item = await core.portfolios.create(name="WAL-only", base_currency="CNY")
        assert db.with_name("portfolio.db-wal").stat().st_size > 0
        copied = tmp_path / "offline"
        shutil.copytree(core.config.root, copied, ignore=shutil.ignore_patterns("*-shm"))
    source = api.CoreConfig.load(copied)
    before = files(copied)
    with closing(sqlite3.connect(source.portfolio_db.as_uri() + "?immutable=1", uri=True)) as main:
        assert main.execute("SELECT count(*) FROM portfolios").fetchone() == (0,)
    assert api.open_core(root=copied).config.portfolio_db == source.portfolio_db
    assert files(copied) == before
    output = tmp_path / "wal.zip"
    api.create_backup(source, output)
    assert files(copied) == before
    destination = tmp_path / "restored"
    api.restore_backup(output, destination)
    assert (await api.open_core(root=destination).portfolios.get(item.id)) == item


@pytest.mark.parametrize(
    "value",
    [
        "../secret",
        ".",
        "/tmp",
        "skills",
        "skills/child",
        "MEMORY.md",
        "backtests",
        "backtests/run",
        "BACKTESTS",
        "bad\\name",
        "",
    ],
)
def test_invalid_job_reservation_cannot_hide_business_files(tmp_path, value):
    config = api.init_core(root=tmp_path).config
    with pytest.raises(api.BackupError):
        api.reserve_workspace_path(config, value)
    assert not (config.state_dir / "workspace-exclusions.json").exists()


def test_errors_never_publish_or_overwrite(tmp_path, monkeypatch):
    config = api.init_core(root=tmp_path / "app").config
    output = tmp_path / "archive.zip"
    write(output, b"existing")
    with pytest.raises(api.BackupError):
        api.create_backup(config, output)
    assert output.read_bytes() == b"existing"
    output.unlink()
    for path in (config.root / "archive.zip", tmp_path / "missing/archive.zip"):
        with pytest.raises(api.BackupError):
            api.create_backup(config, path)
    for options in (
        {"include_sensitive_config": True},
        {"host": api.HostBackup(b"", config.workspace_dir / "cache", "1.2.3")},
    ):
        with pytest.raises(api.BackupError):
            api.create_backup(config, output, **options)
    for suffix in ("-wal", "-shm", "-journal"):
        link = config.state_dir / ("portfolio.db" + suffix)
        link.symlink_to(tmp_path / "missing")
        with pytest.raises(api.BackupError):
            api.create_backup(config, output)
        link.unlink()

    def concurrent_edit(archive):
        api.verify_backup(archive)
        write(config.workspace_dir / "new.py")

    monkeypatch.setattr(backup, "verify_backup", concurrent_edit)
    with pytest.raises(api.BackupError, match="changed"):
        api.create_backup(config, output)
    assert not output.exists() and not list(tmp_path.glob(".investorch-backup-*"))


def test_corrupt_archives_never_extract(tmp_path):
    config = api.init_core(root=tmp_path / "app").config
    output = tmp_path / "archive.zip"
    api.create_backup(config, output)
    with zipfile.ZipFile(output) as archive:
        original = {name: archive.read(name) for name in archive.namelist()}
    bad = tmp_path / "bad.zip"
    destination = tmp_path / "recover"
    destination.mkdir()
    for defect in (
        "scope",
        "schema",
        "traversal",
        "missing",
        "hash",
        "size",
        "extra",
        "outside",
        "layout",
        "duplicate",
        "alias",
        "link",
        "credentials",
        "bad-json",
    ):
        members = original.copy()
        manifest = json.loads(members.pop("manifest.json"))
        database = next(record for record in manifest["files"] if record["path"].endswith(".db"))
        if defect == "scope":
            manifest["scope"] = "unexpected"
        elif defect == "schema":
            database["sqlite_schema_version"] = 7
        elif defect == "traversal":
            members["../escape"] = b""
        elif defect == "missing":
            del members["core.toml"]
            manifest["files"] = [database]
        elif defect == "hash":
            members["core.toml"] = members["core.toml"].replace(b" = ", b"=  ", 1)
        elif defect == "size":
            database["size"] += 1
        elif defect == "extra":
            members["workspace/extra"] = b""
        elif defect == "outside":
            members["workspace/skills/secret"] = b""
            manifest["files"].append(
                dict(path="workspace/skills/secret", size=0, sha256=hashlib.sha256(b"").hexdigest())
            )
        elif defect == "layout":
            manifest["layout"]["portfolio_db"] = "other.db"
        elif defect == "duplicate":
            manifest["files"].append(database)
        elif defect == "alias":
            members["CORE.toml"] = b""
        elif defect == "link":
            link = zipfile.ZipInfo("workspace/link")
            link.external_attr = stat.S_IFLNK << 16
            members[link] = b"../outside"
        elif defect == "credentials":
            manifest["sensitive_config_included"] = True
        with zipfile.ZipFile(bad, "w") as target:
            for name, data in members.items():
                target.writestr(name, data)
            target.writestr("manifest.json", "{" if defect == "bad-json" else json.dumps(manifest))
        with pytest.raises(api.BackupError):
            api.verify_backup(bad)
        with pytest.raises(api.BackupError):
            api.restore_backup(bad, destination)
        assert not list(destination.iterdir()) and not (tmp_path / "escape").exists()
    write(destination / "existing")
    with pytest.raises(api.BackupError):
        api.restore_backup(output, destination)
    assert (destination / "existing").read_bytes() == PRIVATE
