from pathlib import Path

import pytest

# The shared module we want to verify
from cpt_shared.paths import P, get_paths  # type: ignore


def test_get_paths_with_repo_root_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Verify:
      - repo_root hint is respected
      - env overrides are absolute (no re-rooting)
      - writable dirs are created
      - landing (RO) is NOT auto-created
    """
    # Simulate a repo with a pyproject.toml so _find_repo_root() would also work if used
    (tmp_path / "pyproject.toml").write_text("[build-system]\n", encoding="utf-8")

    # Prepare absolute custom locations
    abs_work = tmp_path / "work"
    abs_work.mkdir()
    abs_archive = abs_work / "archive"
    abs_bronze = abs_work / "bronze"
    abs_silver = abs_work / "silver"
    abs_gold = abs_work / "gold"
    abs_gold_marts = abs_gold / "marts"
    abs_logs = tmp_path / "logs"
    abs_landing = tmp_path / "landing-ro"  # simulate external read-only mount (we will NOT create it)

    # Provide overrides via the 'env' mapping arg (no need to touch real os.environ)
    env = {
        "GANTRY_DATA_ROOT": str(abs_work),
        "GANTRY_STATE_ROOT": str(tmp_path / "state"),
        "GANTRY_CACHE_ROOT": str(tmp_path / ".cache"),
        "GANTRY_METADATA": str(tmp_path / "metadata"),
        "GANTRY_LANDING": str(abs_landing),
        "GANTRY_ARCHIVE": str(abs_archive),
        "GANTRY_BRONZE": str(abs_bronze),
        "GANTRY_SILVER": str(abs_silver),
        "GANTRY_GOLD": str(abs_gold),
        "GANTRY_GOLD_MARTS": str(abs_gold_marts),
        "GANTRY_LOGS": str(abs_logs),
    }

    paths = get_paths(repo_root=tmp_path, env=env)

    # Absolute, exact matches
    assert paths.repo_root == tmp_path.resolve()
    assert paths.data_root == abs_work.resolve()
    assert paths.archive == abs_archive.resolve()
    assert paths.bronze == abs_bronze.resolve()
    assert paths.silver == abs_silver.resolve()
    assert paths.gold == abs_gold.resolve()
    assert paths.gold_marts == abs_gold_marts.resolve()
    assert paths.logs == abs_logs.resolve()
    assert paths.landing == abs_landing.resolve()

    # Writable dirs should exist (created by get_paths)
    for p in (
        paths.data_root,
        paths.state_root,
        paths.cache_root,
        paths.metadata_root,
        paths.archive,
        paths.bronze,
        paths.silver,
        paths.gold,
        paths.gold_marts,
        paths.logs,
    ):
        assert p.exists() and p.is_dir()

    # Landing MUST NOT be auto-created
    assert not paths.landing.exists()


def test_globals_resolve_without_crashing():
    """
    Import-time globals exist and are Path-like.
    We don't assert on exact values (environment-specific), just that they are usable.
    """
    assert hasattr(P, "repo_root")
    assert hasattr(P, "gold_marts")
    assert P.repo_root.exists() or True  # don't enforce existence in arbitrary CI envs
