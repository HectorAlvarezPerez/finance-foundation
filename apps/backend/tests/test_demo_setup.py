import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]


def test_should_keep_the_development_database_when_demo_setup_runs(tmp_path):
    if not shutil.which("npm") or not shutil.which("uv"):
        pytest.skip("This test requires npm and uv.")

    backend = tmp_path / "apps" / "backend"
    backend.mkdir(parents=True)
    shutil.copyfile(REPO / "package.json", tmp_path / "package.json")
    for item in ("alembic", "alembic.ini", "app", "pyproject.toml", "scripts", "uv.lock"):
        (backend / item).symlink_to(REPO / "apps" / "backend" / item)

    dev_database = backend / "dev-app.db"
    with closing(sqlite3.connect(dev_database)) as db:
        db.execute("CREATE TABLE marker (name TEXT)")
        db.execute("INSERT INTO marker VALUES ('development')")
        db.commit()

    result = subprocess.run(
        ["npm", "run", "demo:db"],
        cwd=tmp_path,
        env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(Path(sys.prefix)), "UV_NO_SYNC": "1"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    with closing(sqlite3.connect(dev_database)) as db:
        assert db.execute("SELECT name FROM marker").fetchall() == [("development",)]
    with closing(sqlite3.connect(backend / "demo-app.db")) as db:
        assert db.execute("SELECT email FROM users").fetchall() == [
            ("demo@finance-foundation.app",)
        ]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize(
    "path",
    ["local.db-wal", "local.db-shm", "local.db-journal", "bank.pdf", "bank.csv", "bank.xlsx"],
)
def test_should_ignore_sidecars_and_statements_when_stored_outside_test_fixtures(path):
    result = subprocess.run(
        ["git", "check-ignore", "--no-index", "-q", f"apps/backend/{path}"],
        cwd=REPO,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0


def test_should_keep_statement_fixtures_when_they_are_under_tests():
    result = subprocess.run(
        ["git", "check-ignore", "--no-index", "-q", "apps/backend/tests/fixtures/import_test.csv"],
        cwd=REPO,
        timeout=10,
        check=False,
    )
    assert result.returncode == 1


@pytest.mark.parametrize(
    ("environment", "filename", "message"),
    [
        ("production", "demo-app.db", "cannot be seeded in production"),
        ("development", "dev-app.db", "requires a dedicated demo-app.db or e2e-app.db"),
    ],
)
def test_should_refuse_to_seed_when_the_target_is_not_a_local_demo(
    tmp_path, environment, filename, message
):
    database = tmp_path / filename
    result = subprocess.run(
        [sys.executable, "scripts/seed_demo.py"],
        cwd=REPO / "apps" / "backend",
        env={
            **os.environ,
            "APP_ENV": environment,
            "DATABASE_URL": f"sqlite:///{database}",
            "SESSION_SECRET_KEY": "generated-solely-for-this-synthetic-demo-test-key",
            "SESSION_COOKIE_SECURE": "true",
            "ALLOW_DEV_USER_HEADER": "false",
        },
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode != 0
    assert message in result.stderr
    assert not database.exists()
