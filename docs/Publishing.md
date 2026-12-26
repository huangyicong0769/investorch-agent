# Publishing InvestOrch

The primary repository retains the history, `investorch` distribution and `investorch` command. The optional Harness and portable Skills have separate repositories, build inputs and releases. This guide describes the manual release sequence. A local candidate has no release tag.

## Review the candidate

Run the following from the Core checkout on Python 3.12 with the pinned uv toolchain. The tag argument validates text only.

```bash
uv lock --check
uv sync --locked --dev
uv run --locked ruff format --check .
uv run --locked ruff check .
uv run --locked pytest
uv run --no-project python scripts/check_release.py --tag v0.4.1
OUT="$(mktemp -d)"
uv build --no-sources --out-dir "$OUT"
uv run --no-project python scripts/check_distributions.py "$OUT"
cp scripts/package_smoke.py "$OUT/"
cd "$OUT"
for dist in "$OUT"/*.whl "$OUT"/*.tar.gz
do
  uv run --isolated --no-project --python 3.12 --with "$dist" python -I package_smoke.py
done
```

Repeat the isolated installs with Python 3.13 and 3.14. `check_distributions.py` compares packaged source bytes and license files, validates each wheel RECORD hash and rejects extra files. The smoke test uses a separate working directory and home. It verifies distribution metadata, lightweight imports, the installed command and the ledger and recovery examples.

Record the commit and both artifact digests. Keep user data, market data, secrets and local paths out of public artifacts. Verify each command from an empty working directory with a fresh home. The `CI / Gate` check requires both Python quality checks and package installation checks.

## Release

1. Confirm that the PyPI Trusted Publisher for `investorch` authorizes the intended repository, `publish.yml` and protected `pypi` environment. Check branch protection and tag rules.
2. Once CI passes on main, use a stable `vX.Y.Z` tag matching `pyproject.toml` and both language versions of the release notes. The release workflow checks main ancestry and the tag SHA, builds from that commit, verifies each distribution and produces a draft prerelease with checksums.
3. Review the draft, commit and checksums. Publishing a stable release starts the independent PyPI build. It checks the release event SHA, main ancestry and package contents. Only the final publishing job gets OIDC token permission.
4. Record the hashes from each channel. Confirm that a fresh installation shows the expected version, then repeat the [quick start](../README.md) and [offline recovery](Backup_and_Recovery.md) in disposable directories.
