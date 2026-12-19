"""Load one immutable business snapshot. Only explicit commands write core.toml."""

from __future__ import annotations

import os
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import tomlkit
from pydantic import ValidationError

from investorch.config_schema import BusinessConfig, resolve_under_root
from investorch.filesystem import identity, within

FORMAT_VERSION = 1
FILENAME = "core.toml"


class ConfigError(ValueError):
    """A configuration error safe to display without the original TOML."""

    def __init__(self, message: str, *, errors: list[dict[str, str]] | None = None):
        super().__init__(message)
        self.errors = errors or []


class ConfigChangedError(ConfigError):
    """A caller tried to overwrite a newer configuration."""


class InstanceError(RuntimeError):
    """An explicit initialization, repair or migration is needed."""


def resolve_root(root: str | Path | None) -> Path:
    directory = Path.home() / ".investorch" if root is None else Path(root).expanduser()
    if not directory.is_absolute():
        raise ConfigError("The instance root must be an absolute directory.")
    if directory.is_symlink():
        raise ConfigError("Use the actual instance directory instead of a symbolic link.")
    directory = directory.resolve()
    if directory.exists() and not directory.is_dir():
        raise ConfigError("The instance root must be a directory.")
    return directory


def read_bytes(path: Path) -> bytes | None:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ConfigError(f"Expected a regular file for {path.name}.")
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def parse_toml(contents: bytes) -> dict[str, Any]:
    try:
        return tomllib.loads(contents.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        raise ConfigError("Invalid TOML. Check syntax and UTF-8 encoding.") from None


def _validate(data: dict[str, Any]) -> BusinessConfig:
    try:
        return BusinessConfig.model_validate(data)
    except ValidationError as exc:
        errors = []
        for error in exc.errors(include_input=False, include_context=False, include_url=False):
            path = ".".join(map(str, error["loc"]))
            if error["type"] == "extra_forbidden":
                # Unknown keys may themselves contain sensitive text.
                path = "configuration"
            errors.append({"path": path, "message": error["msg"]})
        raise ConfigError("; ".join(f"{e['path']}: {e['message']}" for e in errors), errors=errors) from None


def write_private(path: Path, data: bytes, *, replace: bool = False) -> None:
    """Publish a flushed, owner-only file. New instances never overwrite a racing creator."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(name, path)
        else:
            os.link(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


@dataclass(frozen=True, slots=True)
class CoreConfig:
    """Business paths and defaults resolved against one explicit root."""

    root: Path
    _values: BusinessConfig
    _source: bytes | None = field(repr=False)
    archive_exclusions: tuple[str, ...] = ()

    @classmethod
    def load(cls, root: str | Path | None = None) -> CoreConfig:
        root = resolve_root(root)
        return cls.from_bytes(root, read_bytes(root / FILENAME))

    @classmethod
    def from_bytes(cls, root: Path, source: bytes | None) -> CoreConfig:
        raw = parse_toml(source) if source is not None else {}
        version = raw.pop("format_version", None)
        if source is not None and (type(version) is not int or version != FORMAT_VERSION):
            raise ConfigError("Expected format_version = 1 in core.toml.")
        exclusions = raw.pop("archive_exclusions", [])
        if not isinstance(exclusions, list) or not all(isinstance(path, str) and path.strip() for path in exclusions):
            raise ConfigError("Invalid archive exclusions.")
        return cls(root, _validate(raw), source, tuple(exclusions))

    def __post_init__(self):
        try:
            workspace, state = self.workspace_dir, self.state_dir
            if self.root in (workspace, state) or within(workspace, state) or within(state, workspace):
                raise ConfigError("Workspace and state must be separate strict subdirectories of the instance root.")
            for key, resolved in (("paths.workspace", workspace), ("paths.state", state)):
                if identity(resolved.relative_to(self.root).parts[0]) in (
                    FILENAME,
                    "investorch.toml",
                    "mcp.toml",
                    "manifest.json",
                ):
                    raise ConfigError(f"{key} conflicts with a reserved instance or archive file.")
                if Path(os.path.abspath(self.root / self[key])) != resolved or (
                    resolved.exists() and not resolved.is_dir()
                ):
                    raise ConfigError(f"{key} must point to a directory inside the instance.")
            if self.portfolio_db.is_symlink():
                raise ConfigError("Refusing a symbolic link for portfolio.db.")
            # Resolve lazily derived directories now so invalid settings cannot be saved.
            _ = self.cnequity_config_path, self.rqalpha_bundle_dir, self.backtest_artifact_dir
            for value in self.archive_exclusions:
                if resolve_under_root(workspace, value, "archive_exclusions") == workspace:
                    raise ConfigError("An exclusion would hide the entire workspace.")
        except ConfigError:
            raise
        except (ValueError, RuntimeError, OSError):
            raise ConfigError("A configured path is invalid or escapes its parent directory.") from None

    def __getitem__(self, key: str) -> Any:
        section, _, leaf = key.partition(".")
        if section not in BusinessConfig.model_fields:
            raise ConfigError("Unknown configuration section.")
        group = getattr(self._values, section)
        if leaf not in type(group).model_fields:
            raise ConfigError("Unknown configuration field.")
        return getattr(group, leaf)

    @property
    def root_config_path(self) -> Path:
        return self.root / FILENAME

    @property
    def workspace_dir(self) -> Path:
        return resolve_under_root(self.root, self["paths.workspace"], "paths.workspace")

    @property
    def state_dir(self) -> Path:
        return resolve_under_root(self.root, self["paths.state"], "paths.state")

    @property
    def portfolio_db(self) -> Path:
        return self.state_dir / "portfolio.db"

    @property
    def cnequity_config_path(self) -> Path:
        return resolve_under_root(self.root, self["cnequity.config_path"], "cnequity.config_path")

    @property
    def rqalpha_bundle_dir(self) -> Path:
        return resolve_under_root(self.root, self["backtest.rqalpha_bundle_dir"], "backtest.rqalpha_bundle_dir")

    @property
    def backtest_artifact_dir(self) -> Path:
        return resolve_under_root(self.workspace_dir, self["backtest.artifact_dir"], "backtest.artifact_dir")

    def public(self) -> dict[str, Any]:
        return self._values.model_dump()

    def override_keys(self) -> list[str]:
        data = parse_toml(self._source) if self._source is not None else {}
        return [f"{k}.{name}" for k in BusinessConfig.model_fields for name in data.get(k, {})]

    def snapshot(self) -> CoreConfig:
        return self

    def secret_values(self) -> list[str]:
        return []

    def check_current(self):
        if read_bytes(self.root_config_path) != self._source:
            raise ConfigChangedError("core.toml changed outside this instance. Reopen the instance before saving.")


class CoreSettings:
    """Validate the entire change before atomically publishing it."""

    def __init__(self, config: CoreConfig):
        self.config = config

    @staticmethod
    def schema() -> dict:
        return BusinessConfig.model_json_schema()

    def update_many(self, changes: dict[str, Any], *, reset_keys: list[str] | None = None) -> CoreConfig:
        from investorch.maintenance.lock import maintenance_lock

        config = self.config
        if config._source is None:
            raise InstanceError("Initialize or adopt the instance before saving settings.")
        keys = [*changes, *(reset_keys or [])]
        if not keys or len(keys) != len(set(keys)):
            raise ConfigError("Provide distinct fields to set or reset.")
        updated = config.public()
        defaults = BusinessConfig().model_dump()
        for key in keys:
            section, _, leaf = key.partition(".")
            if section not in updated or leaf not in updated[section]:
                raise ConfigError("Unknown configuration field.")
            if section == "paths":
                raise ConfigError("Workspace and state changes require an offline data move.")
            updated[section][leaf] = changes[key] if key in changes else defaults[section][leaf]
        validated = _validate(updated)
        document = tomlkit.parse(config._source.decode("utf-8"))
        for key in keys:
            section, leaf = key.split(".")
            if key in changes:
                if section not in document:
                    document[section] = tomlkit.table()
                document[section][leaf] = changes[key]
            elif section in document and leaf in document[section]:
                del document[section][leaf]
        encoded = tomlkit.dumps(document).encode("utf-8")
        result = CoreConfig.from_bytes(config.root, encoded)
        if result._values != validated:
            raise ConfigError("Settings failed the TOML round-trip check.")
        with maintenance_lock(config.root):
            config.check_current()
            write_private(config.root_config_path, encoded, replace=True)
        self.config = result
        return result
