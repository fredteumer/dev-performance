import pytest

from devperf import config


@pytest.fixture(autouse=True)
def settings(tmp_path, monkeypatch):
    """🔧 Tests never read this machine's settings: no config file (DEVPERF_CONFIG points at a
    missing one under tmp_path), no DEVPERF_* setting from the shell, and a fixed zone and
    backfill start rather than this machine's zone and this year (the calendar tests pin the zone
    their fixtures were written for)."""
    for s in config.SETTINGS.values():
        monkeypatch.delenv(s.env, raising=False)
    monkeypatch.setenv("DEVPERF_CONFIG", str(tmp_path / "settings" / "config.toml"))
    monkeypatch.setenv("DEVPERF_WORK_TZ", "Europe/Berlin")
    monkeypatch.setenv("DEVPERF_BACKFILL_SINCE", "2026-01-01")
    config.reload()
    config.FLAGS.clear()
    yield
    config.reload()
    config.FLAGS.clear()


@pytest.fixture(autouse=True)
def scope_file(tmp_path, monkeypatch):
    """📚 Tests never read this machine's repo scope file: it's a missing file under tmp_path
    unless a test writes it."""
    path = tmp_path / "scope" / "repos.txt"
    monkeypatch.setattr(config, "repos_file", lambda: path)
    return path
