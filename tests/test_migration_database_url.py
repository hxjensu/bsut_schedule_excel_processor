from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def migration_runner(monkeypatch):
    for name in (
        "DATABASE_URL",
        "DATABASE_URL_FILE",
        "DISCOVERY_ENABLED",
        "REDIS_PASSWORD_FILE",
        "MINIO_ACCESS_KEY_FILE",
        "MINIO_SECRET_KEY_FILE",
    ):
        monkeypatch.delenv(name, raising=False)

    script = Path(__file__).resolve().parents[1] / "migrations" / "apply_migrations.py"
    spec = importlib.util.spec_from_file_location("excel_apply_migrations_test", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_mounted_database_url_file_takes_precedence_over_environment(
    migration_runner, monkeypatch, tmp_path
):
    secret_file = tmp_path / "database_url"
    secret_file.write_text("postgresql://file-secret/db\n", encoding="utf-8")
    secret_file.chmod(0o600)
    monkeypatch.setenv("DATABASE_URL_FILE", str(secret_file))
    monkeypatch.setenv("DATABASE_URL", "postgresql://stale-environment/db")

    assert migration_runner.load_database_url() == "postgresql://file-secret/db"
    assert "DATABASE_URL_FILE" not in __import__("os").environ


def test_unreadable_mounted_secret_fails_closed(
    migration_runner, monkeypatch, tmp_path
):
    monkeypatch.setenv("DATABASE_URL_FILE", str(tmp_path / "missing-secret"))
    monkeypatch.setenv("DATABASE_URL", "postgresql://stale-environment/db")

    assert migration_runner.load_database_url() is None


def test_local_env_root_search_handles_shallow_script_path(
    migration_runner, monkeypatch, tmp_path
):
    monkeypatch.setattr(
        migration_runner, "__file__", str(tmp_path / "apply_migrations.py")
    )

    assert migration_runner.load_database_url() is None
