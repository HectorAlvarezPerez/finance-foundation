"""Integration tests against an empty, disposable PostgreSQL database."""

import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from queue import Queue
from threading import Event
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from alembic import command
from app.core.agent_tokens import generate_agent_token, hash_agent_token
from app.core.config import settings
from app.core.security import create_session_token, hash_password
from app.db.session import get_db
from app.main import app
from app.models.account import Account
from app.models.agent import AgentBankLine, AgentBatch, AgentToken
from app.models.transaction import Transaction
from app.models.user import User
from app.models.user_credential import UserCredential
from app.repositories.transaction_repository import TransactionRepository
from app.repositories.user_repository import UserRepository

PAYFLOW = "7a1f2c3d4e5f"


@pytest.fixture
def postgres_engine(monkeypatch):
    url = os.environ.get("FINANCE_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Set FINANCE_TEST_POSTGRES_URL to a fresh disposable PostgreSQL database")
    target = sa.make_url(url)
    assert target.get_backend_name() == "postgresql"
    assert target.host in {"localhost", "127.0.0.1"}
    assert target.database and target.database.startswith("ff_test_")
    admin = sa.create_engine(target, isolation_level="AUTOCOMMIT", hide_parameters=True)
    assert not sa.inspect(admin).get_table_names(), "Use a fresh disposable database"
    name = f"ff_test_{uuid4().hex}"
    with admin.connect() as conn:
        conn.exec_driver_sql(f"CREATE DATABASE {name}")
    database = target.set(database=name)
    engine = sa.create_engine(database, hide_parameters=True)
    monkeypatch.setattr(settings, "database_url", database.render_as_string(hide_password=False))
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.exec_driver_sql(f"DROP DATABASE {name}")
        admin.dispose()


@contextmanager
def postgres_client(engine):
    def get_test_db():
        with Session(engine, autoflush=False) as db:
            yield db

    old = app.dependency_overrides[get_db]
    app.dependency_overrides[get_db] = get_test_db
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides[get_db] = old


def test_should_keep_payflow_rows_and_login_when_upgrading_a_running_postgres_database(
    postgres_engine,
):
    config = Config("alembic.ini")
    command.upgrade(config, PAYFLOW)
    metadata = sa.MetaData()
    metadata.reflect(
        postgres_engine, only=["users", "accounts", "transactions", "user_credentials"]
    )
    users, accounts, transactions, credentials = (
        metadata.tables[name] for name in ("users", "accounts", "transactions", "user_credentials")
    )
    owner, account = uuid4(), uuid4()
    password = "Synthetic passphrase 39"
    with postgres_engine.begin() as conn:
        conn.execute(
            users.insert().values(
                id=owner,
                name="Synthetic owner",
                email="upgrade@example.com",
                auth_provider_user_id=str(owner),
            )
        )
        conn.execute(
            credentials.insert().values(
                id=uuid4(), user_id=owner, password_hash=hash_password(password)
            )
        )
        conn.execute(
            accounts.insert().values(
                id=account,
                user_id=owner,
                name="Synthetic account",
                type="checking",
                currency="EUR",
            )
        )
        for amount, role, gross, net in [
            (-17, "expense", 29, 21),
            (21, "settlement", None, None),
            (-8, None, None, None),
        ]:
            conn.execute(
                transactions.insert().values(
                    id=uuid4(),
                    user_id=owner,
                    account_id=account,
                    date=date(2025, 6, 12),
                    amount=amount,
                    currency="EUR",
                    description="Synthetic entry",
                    payflow_role=role,
                    payflow_gross_amount=gross,
                    payflow_full_net_amount=net,
                )
            )

    def read_rows_and_totals():
        with postgres_engine.connect() as conn:
            rows = {
                table.name: conn.execute(sa.select(table).order_by(table.c.id)).all()
                for table in metadata.sorted_tables
            }
            totals = conn.execute(
                sa.select(
                    sa.func.count(),
                    sa.func.sum(transactions.c.amount),
                    sa.func.sum(transactions.c.payflow_gross_amount),
                    sa.func.sum(transactions.c.payflow_full_net_amount),
                )
            ).one()
            return rows, totals

    before = read_rows_and_totals()
    assert before[1] == (3, Decimal("-4"), Decimal("29"), Decimal("21"))
    command.upgrade(config, "head")
    assert read_rows_and_totals() == before
    untagged_amounts = (
        transactions.update()
        .where(transactions.c.payflow_role.is_(None))
        .values(payflow_gross_amount=25, payflow_full_net_amount=20)
    )
    with pytest.raises(IntegrityError, match="payflow_state"), postgres_engine.begin() as conn:
        conn.execute(untagged_amounts)
    with postgres_engine.connect() as conn:
        assert MigrationContext.configure(conn).get_current_heads() == ("ab72c194e603",)
    fk = next(
        fk
        for fk in sa.inspect(postgres_engine).get_foreign_keys("transactions")
        if fk["name"] == "fk_transactions_batch_id_agent_batches"
    )
    assert fk["options"] == {"ondelete": "SET NULL"}

    with postgres_client(postgres_engine) as client:
        response = client.post(
            "/api/v1/auth/login", json={"email": "upgrade@example.com", "password": password}
        )
        assert response.status_code == 200, response.text
        assert client.get("/api/v1/auth/me").json()["id"] == str(owner)

    command.downgrade(config, PAYFLOW)
    assert read_rows_and_totals() == before
    with postgres_engine.connect() as conn:
        conn.execute(untagged_amounts)
        conn.rollback()
    command.upgrade(config, "head")
    assert read_rows_and_totals() == before
    with pytest.raises(IntegrityError, match="payflow_state"), postgres_engine.begin() as conn:
        conn.execute(untagged_amounts)
    command.check(config)


def test_should_page_by_id_when_postgres_rows_share_a_date(postgres_engine):
    command.upgrade(Config("alembic.ini"), "head")
    with Session(postgres_engine) as db:
        user = User(
            name="Pagination test", email="paging@example.com", auth_provider_user_id=str(uuid4())
        )
        db.add(user)
        db.flush()
        account = Account(
            user_id=user.id, name="Synthetic account", type="checking", currency="EUR"
        )
        db.add(account)
        db.flush()
        ids = [uuid4() for _ in range(121)]
        for row_id in ids:
            db.add(
                Transaction(
                    id=row_id,
                    user_id=user.id,
                    account_id=account.id,
                    date=date(2025, 6, 12),
                    amount=Decimal("-9.00"),
                    currency="EUR",
                    description="Synthetic purchase",
                )
            )
        db.commit()
        repository = TransactionRepository(db)
        observed: list[UUID] = []
        for offset in range(0, len(ids), 17):
            rows, total = repository.list_for_user(user_id=user.id, limit=17, offset=offset)
            assert total == len(ids)
            observed.extend(row.id for row in rows)
        assert observed == sorted(ids)


@pytest.mark.parametrize("payflow", [False, True])
def test_should_book_only_once_when_the_same_postgres_batch_is_submitted_concurrently(
    postgres_engine,
    payflow,
):
    command.upgrade(Config("alembic.ini"), "head")
    token = generate_agent_token()
    with Session(postgres_engine) as db:
        user = User(
            name="Concurrent writer",
            email="concurrent@example.com",
            auth_provider_user_id=str(uuid4()),
        )
        db.add(user)
        db.flush()
        account = Account(
            user_id=user.id, name="Synthetic account", type="checking", currency="EUR"
        )
        db.add(account)
        db.add(
            AgentToken(
                user_id=user.id,
                name="Synthetic token",
                token_hash=hash_agent_token(token),
                scope="write",
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
        db.flush()
        account_id = str(account.id)
        db.commit()

    batch = {
        "id": str(uuid4()),
        "dry_run": False,
        "statement": {
            "account_id": account_id,
            "from": "2025-03-01",
            "to": "2025-03-31",
            "opening_balance": "0.00",
            "closing_balance": "-4.00",
        },
        "bank_lines": [
            {"ref": "a", "date": "2025-03-14", "amount": "-4.00", "description": "Synthetic debit"}
        ],
        "transactions": [
            {
                "action": "check",
                "line_refs": ["a"],
                "date": "2025-03-14",
                "amount": "-4.00",
                "description": "Synthetic debit",
            }
        ],
    }
    if payflow:
        batch["transactions"][0].update(
            payflow_role="expense", payflow_gross_amount="9.00", payflow_full_net_amount="7.00"
        )
    headers = {"Authorization": f"Bearer {token}"}
    with postgres_client(postgres_engine) as client, ThreadPoolExecutor(max_workers=2) as pool:
        if payflow:
            invalid_transaction = {**batch["transactions"][0], "payflow_gross_amount": "6.00"}
            invalid = client.post(
                "/api/v1/agent-batches",
                headers=headers,
                json={**batch, "transactions": [invalid_transaction]},
            )
            assert invalid.status_code == 422, invalid.text
            assert invalid.json()["detail"]["code"] == "invalid_payflow_amounts"

        def submit():
            return client.post("/api/v1/agent-batches", headers=headers, json=batch)

        one, two = pool.submit(submit), pool.submit(submit)
        first, second = one.result(), two.result()
        assert first.status_code == second.status_code == 200
        assert first.json() == second.json()

    with Session(postgres_engine) as db:
        for table in (Transaction, AgentBankLine, AgentBatch):
            assert db.scalar(sa.select(sa.func.count()).select_from(table)) == 1

    if payflow:
        expense = first.json()["summary"]["payflow_movements"][0]
        assert expense["payflow_reimbursement_amount"] == "3.00"
        correction_id = str(uuid4())
        correction = {
            "id": correction_id,
            "dry_run": False,
            "statement": {
                "account_id": account_id,
                "from": "2025-04-01",
                "to": "2025-04-30",
                "opening_balance": "-4.00",
                "closing_balance": "-3.00",
            },
            "bank_lines": [
                {
                    "ref": "b",
                    "date": "2025-04-04",
                    "amount": "1.00",
                    "description": "Synthetic share",
                }
            ],
            "transactions": [
                {
                    "action": "attach",
                    "line_refs": ["b"],
                    "amount": "-3.00",
                    "transaction_id": expense["id"],
                }
            ],
        }
        with postgres_client(postgres_engine) as client:
            response = client.post("/api/v1/agent-batches", headers=headers, json=correction)
            assert response.status_code == 200, response.text
            updated = response.json()["summary"]["payflow_movements"][0]
            assert (updated["date"], updated["payflow_reimbursement_amount"]) == (
                expense["date"],
                "4.00",
            )
            overlap = client.post(
                "/api/v1/agent-batches",
                headers=headers,
                json={**batch, "id": str(uuid4()), "dry_run": True},
            )
            assert overlap.status_code == 200, overlap.text
            assert overlap.json()["summary"]["bank_lines"][0]["status"] == "known"
            for batch_id, count in [
                (correction_id, "restored_movements"),
                (batch["id"], "removed_movements"),
            ]:
                undone = client.post(
                    f"/api/v1/agent-batches/{batch_id}/undo",
                    headers=headers,
                    json={"dry_run": False},
                )
                assert undone.status_code == 200, undone.text
                assert undone.json()[count] == 1


@pytest.mark.parametrize("method", ["DELETE", "PATCH"])
def test_should_keep_transfer_legs_consistent_when_a_web_mutation_waits_for_agent_pairing(
    postgres_engine, monkeypatch, method
):
    command.upgrade(Config("alembic.ini"), "head")
    token = generate_agent_token()
    with Session(postgres_engine) as db:
        user = User(
            name="Synthetic owner", email="pairing@example.com", auth_provider_user_id=str(uuid4())
        )
        db.add(user)
        db.flush()
        source = Account(user_id=user.id, name="Source", type="checking", currency="EUR")
        destination = Account(user_id=user.id, name="Destination", type="checking", currency="EUR")
        db.add_all([source, destination])
        db.flush()
        posted = Transaction(
            user_id=user.id,
            account_id=destination.id,
            date=date(2025, 6, 12),
            amount=Decimal("10.00"),
            currency="EUR",
            description="Synthetic credit",
        )
        db.add_all(
            [
                posted,
                AgentToken(
                    user_id=user.id,
                    name="Synthetic token",
                    token_hash=hash_agent_token(token),
                    scope="write",
                    expires_at=datetime.now(UTC) + timedelta(days=1),
                ),
            ]
        )
        db.flush()
        owner_id, source_id, destination_id, posted_id = (
            user.id,
            source.id,
            destination.id,
            posted.id,
        )
        db.commit()

    pairing_session: Queue[int] = Queue()
    finish_pairing = Event()
    original_update = TransactionRepository.update

    def pause_pairing_after_update(
        repository: TransactionRepository, transaction: Transaction, *, payload: dict[str, object]
    ) -> Transaction:
        updated = original_update(repository, transaction, payload=payload)
        if updated.id == posted_id and "transfer_group_id" in payload:
            pairing_session.put(
                repository.db.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
            )
            assert finish_pairing.wait(timeout=15), "Timed out waiting to commit the pair"
        return updated

    monkeypatch.setattr(TransactionRepository, "update", pause_pairing_after_update)
    batch = {
        "id": str(uuid4()),
        "dry_run": False,
        "account_id": str(source_id),
        "transactions": [
            {
                "action": "create",
                "date": "2025-06-12",
                "amount": "-10.00",
                "description": "Synthetic transfer",
                "transfer_account_id": str(destination_id),
                "transfer_transaction_id": str(posted_id),
            }
        ],
    }

    with postgres_client(postgres_engine) as client, ThreadPoolExecutor(max_workers=2) as pool:
        pairing = pool.submit(
            client.post,
            "/api/v1/agent-batches",
            headers={"Authorization": f"Bearer {token}"},
            json=batch,
        )
        try:
            pairing_pid = pairing_session.get(timeout=10)
            mutation = pool.submit(
                client.request,
                method,
                f"/api/v1/transactions/{posted_id}",
                headers={"X-User-Id": str(owner_id)},
                json={"amount": "50.00"} if method == "PATCH" else None,
            )
            # Confirm PostgreSQL is blocking the web request before the pair commits.
            with postgres_engine.connect().execution_options(
                isolation_level="AUTOCOMMIT"
            ) as observer:
                blocked_by_pairing = sa.text(
                    "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
                    "WHERE datname = current_database() "
                    "AND :pairing_pid = ANY(pg_blocking_pids(pid)))"
                )
                deadline = monotonic() + 10
                while not observer.scalar(blocked_by_pairing, {"pairing_pid": pairing_pid}):
                    assert not mutation.done() and monotonic() < deadline, (
                        "Web request did not wait for the in-flight agent pairing"
                    )
                    sleep(0.01)
        finally:
            finish_pairing.set()
        applied, edited = pairing.result(timeout=10), mutation.result(timeout=10)

    assert applied.status_code == 200, applied.text
    with Session(postgres_engine) as db:
        legs = db.scalars(sa.select(Transaction).order_by(Transaction.amount)).all()
        if method == "DELETE":
            assert edited.status_code == 204, edited.text
            assert len(legs) == 0, "Deleting a paired leg must remove the entire transfer"
        else:
            assert edited.status_code == 409, edited.text
            assert [leg.amount for leg in legs] == [Decimal("-10.00"), Decimal("10.00")]
            assert legs[0].transfer_group_id == legs[1].transfer_group_id is not None


def test_should_delete_the_account_without_deadlock_when_a_transaction_patch_is_in_flight(
    postgres_engine, monkeypatch
):
    command.upgrade(Config("alembic.ini"), "head")
    with Session(postgres_engine) as db:
        user = User(
            name="Synthetic owner",
            email="delete-race@example.com",
            auth_provider_user_id=str(uuid4()),
        )
        db.add(user)
        db.flush()
        account = Account(
            user_id=user.id, name="Synthetic account", type="checking", currency="EUR"
        )
        db.add(account)
        db.flush()
        movement = Transaction(
            user_id=user.id,
            account_id=account.id,
            date=date(2025, 6, 12),
            amount=Decimal("10.00"),
            currency="EUR",
            description="Synthetic credit",
        )
        db.add(movement)
        db.flush()
        owner_id, movement_id = user.id, movement.id
        cookie = create_session_token(user.id, user.session_version)
        db.commit()
    headers = {"Cookie": f"{settings.session_cookie_name}={cookie}"}

    patch_session: Queue[int] = Queue()
    resume_patch, patch_finished = Event(), Event()
    sqlstates: list[str] = []
    lock_for_write, delete_user = UserRepository.lock_for_write, UserRepository.delete

    def mark_user_deletion(repository: UserRepository, *, user: User) -> None:
        repository.db.info["deleting_user"] = True
        delete_user(repository, user=user)

    def pause_after_user_lock(repository: UserRepository, *, user_id: UUID) -> None:
        lock_for_write(repository, user_id=user_id)
        if repository.db.info.get("deleting_user"):
            # Keep the rows available until PATCH serializes its response after commit.
            assert patch_finished.wait(timeout=15), "PATCH did not finish"
        else:
            patch_session.put(
                repository.db.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
            )
            assert resume_patch.wait(timeout=15), "Timed out waiting to resume PATCH"

    def record_postgres_error(context: sa.engine.ExceptionContext) -> None:
        code = getattr(context.original_exception, "sqlstate", None)
        if code is not None:
            sqlstates.append(code)

    monkeypatch.setattr(UserRepository, "delete", mark_user_deletion)
    monkeypatch.setattr(UserRepository, "lock_for_write", pause_after_user_lock)
    event.listen(postgres_engine, "handle_error", record_postgres_error)

    with postgres_client(postgres_engine) as client, ThreadPoolExecutor(max_workers=2) as pool:

        def patch_movement():
            try:
                return client.patch(
                    f"/api/v1/transactions/{movement_id}",
                    headers=headers,
                    json={"notes": "Synthetic edit"},
                )
            finally:
                patch_finished.set()

        patched = pool.submit(patch_movement)
        try:
            patch_pid = patch_session.get(timeout=10)
            deleted = pool.submit(client.delete, "/api/v1/auth/me", headers=headers)
            with postgres_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                blocked_by_patch = sa.text(
                    "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
                    "WHERE datname = current_database() "
                    "AND :patch_pid = ANY(pg_blocking_pids(pid)))"
                )
                deadline = monotonic() + 10
                while not conn.scalar(blocked_by_patch, {"patch_pid": patch_pid}):
                    assert not deleted.done() and monotonic() < deadline, (
                        "Account deletion did not wait for the in-flight PATCH"
                    )
                    sleep(0.01)
        finally:
            resume_patch.set()
        _, pending = wait((patched, deleted), timeout=15)
        assert not pending
        assert "40P01" not in sqlstates, "Account deletion and PATCH deadlocked"
        assert patched.result().status_code == 200
        assert deleted.result().status_code == 204

    with Session(postgres_engine) as db:
        assert db.get(User, owner_id) is None
        assert db.get(Transaction, movement_id) is None
        assert db.scalar(sa.select(sa.func.count()).select_from(Account)) == 0


def test_should_run_alembic_when_the_database_password_uses_url_escapes(
    postgres_engine, monkeypatch
):
    url = postgres_engine.url
    if not url.password:
        pytest.skip("This test requires password authentication")
    prefix, destination = url.render_as_string(hide_password=False).rsplit("@", 1)
    credentials = prefix.rsplit(":", 1)[0]
    encoded = "".join(f"%{byte:02X}" for byte in url.password.encode())
    monkeypatch.setattr(settings, "database_url", f"{credentials}:{encoded}@{destination}")
    command.upgrade(Config("alembic.ini"), PAYFLOW)
    with postgres_engine.connect() as conn:
        assert MigrationContext.configure(conn).get_current_heads() == (PAYFLOW,)


@pytest.fixture
def run_documented_rollback(postgres_engine, tmp_path):
    psql = shutil.which("psql")
    assert psql, "PostgreSQL rollback integration tests require psql on PATH"
    guide = Path(__file__).resolve().parents[3] / "docs" / "upgrade-payflow.md"
    script = (
        guide.read_text().split("## Vuelta atrás", 1)[1].split("```bash\n", 1)[1].split("```", 1)[0]
    )
    # Route Compose commands to the test's actual PostgreSQL and Alembic.
    # The Bash block itself runs verbatim with only the documented BACKUP_DIR.
    docker = tmp_path / "docker"
    docker.write_text(
        f"#!{sys.executable}\n"
        + """import os
import sys
from pathlib import Path

Path(__file__).with_name("compose.called").touch()
args = sys.argv[1:]
if args == ["compose", "stop", "gateway", "frontend", "backend"]:
    sys.exit(0)
if args[:4] == ["compose", "exec", "-T", "postgres"]:
    os.execvp("sh", args[4:])
if args == ["compose", "run", "--rm", "--no-deps", "backend", "alembic",
            "downgrade", "7a1f2c3d4e5f"]:
    os.execv(sys.executable, [sys.executable, "-m", "alembic", *args[6:]])
sys.exit(f"Unexpected Compose invocation: {args}")
"""
    )
    docker.chmod(0o700)
    (tmp_path / "totals.before").write_text("0|||\n")
    url = postgres_engine.url
    env = {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "BACKUP_DIR": str(tmp_path),
        "DATABASE_URL": url.render_as_string(hide_password=False),
        "PGHOST": str(url.host),
        "PGPORT": str(url.port),
        "PGPASSWORD": url.password or "",
        "POSTGRES_USER": str(url.username),
        "POSTGRES_DB": str(url.database),
    }

    def run(origin: str | None = PAYFLOW):
        if origin is not None:
            (tmp_path / "revision.before").write_text(f"{origin}\n")
        return subprocess.run(
            ["bash", "--noprofile", "--norc", "-c", script],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    return run


@pytest.mark.parametrize("state", ["payflow", "head_empty", "head_with_data", "head_incomplete"])
def test_should_guard_the_documented_rollback_when_started_from_a_fresh_shell(
    postgres_engine, run_documented_rollback, tmp_path, state
):
    # Exercise the exact revision supported by docs/upgrade-payflow.md.
    target = PAYFLOW if state == "payflow" else "893e654a2e8b"
    command.upgrade(Config("alembic.ini"), target)
    if state == "head_with_data":
        with Session(postgres_engine) as db:
            user = User(
                name="Synthetic owner",
                email="guard@example.com",
                auth_provider_user_id=str(uuid4()),
            )
            db.add(user)
            db.flush()
            db.add(
                AgentToken(
                    user_id=user.id,
                    name="Synthetic token",
                    token_hash=hash_agent_token(generate_agent_token()),
                    scope="read",
                    expires_at=datetime.now(UTC) + timedelta(days=1),
                )
            )
            db.commit()
    elif state == "head_incomplete":
        with postgres_engine.begin() as conn:
            conn.execute(sa.text("DROP TABLE agent_bank_lines"))

    result = run_documented_rollback()
    assert (tmp_path / "compose.called").exists()
    blocked = state in {"head_with_data", "head_incomplete"}
    with postgres_engine.connect() as conn:
        revision = MigrationContext.configure(conn).get_current_revision()
    rotation_files = list(tmp_path.glob("session-secret.rollback.*"))
    if blocked:
        assert result.returncode == 1
        assert (
            "Hay datos del agente" if state == "head_with_data" else "incompleto"
        ) in result.stderr
        assert revision == "893e654a2e8b"
        assert not rotation_files
    else:
        assert result.returncode == 0, result.stderr
        assert revision == PAYFLOW
        assert len(rotation_files) == 1
        assert rotation_files[0].stat().st_mode & 0o777 == 0o600
        assert re.fullmatch(r"[a-f0-9]{96}", rotation_files[0].read_text().strip())


@pytest.mark.parametrize("origin", [None, "893e654a2e8b"], ids=["missing", "agent"])
def test_should_refuse_rollback_before_calling_compose_without_a_payflow_origin(
    postgres_engine, run_documented_rollback, tmp_path, origin
):
    # The current revision alone would allow a downgrade with empty agent tables.
    command.upgrade(Config("alembic.ini"), "893e654a2e8b")

    result = run_documented_rollback(origin)

    assert result.returncode == 1
    assert "Falta la revisión de origen o no corresponde a Payflow" in result.stderr
    assert not (tmp_path / "compose.called").exists()
    assert not (tmp_path / "totals.rollback").exists()
    assert not list(tmp_path.glob("session-secret.rollback.*"))
    with postgres_engine.connect() as conn:
        assert MigrationContext.configure(conn).get_current_revision() == "893e654a2e8b"


def test_should_keep_a_cookie_revoked_when_reinstalling_after_rollback_with_a_new_secret(
    postgres_engine, run_documented_rollback, tmp_path, monkeypatch
):
    config = Config("alembic.ini")
    command.upgrade(config, "893e654a2e8b")
    monkeypatch.setattr(settings, "session_secret_key", "synthetic-old-session-key" * 4)
    password = "Synthetic login phrase 57"
    email = "rollback@example.com"
    with Session(postgres_engine) as db:
        user = User(name="Synthetic test owner", email=email, auth_provider_user_id=str(uuid4()))
        db.add(user)
        db.flush()
        db.add(UserCredential(user_id=user.id, password_hash=hash_password(password)))
        db.commit()

    with postgres_client(postgres_engine) as client:
        login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert login.status_code == 200
        revoked = login.cookies[settings.session_cookie_name]
        cookie = {"Cookie": f"{settings.session_cookie_name}={revoked}"}
        assert client.get("/api/v1/auth/me", headers=cookie).status_code == 200
        assert client.post("/api/v1/auth/logout").status_code == 204
        assert client.get("/api/v1/auth/me", headers=cookie).status_code == 401

    result = run_documented_rollback()
    assert result.returncode == 0, result.stderr
    rotated_key = next(tmp_path.glob("session-secret.rollback.*")).read_text().strip()
    monkeypatch.setattr(settings, "session_secret_key", rotated_key)
    command.upgrade(config, "head")
    with postgres_client(postgres_engine) as client:
        assert client.get("/api/v1/auth/me", headers=cookie).status_code == 401
        assert (
            client.post(
                "/api/v1/auth/login", json={"email": email, "password": password}
            ).status_code
            == 200
        )
        assert client.get("/api/v1/auth/me").status_code == 200


def test_upgrade_preserves_postgres_budget_ids_and_leaves_future_years_empty(postgres_engine):
    config = Config("alembic.ini")
    command.upgrade(config, "893e654a2e8b")
    metadata = sa.MetaData()
    metadata.reflect(postgres_engine, only=["users", "categories", "budgets"])
    owner, category, original = uuid4(), uuid4(), uuid4()
    with postgres_engine.begin() as conn:
        conn.execute(
            metadata.tables["users"]
            .insert()
            .values(
                id=owner,
                name="Synthetic owner",
                email="budget@example.org",
                auth_provider_user_id=str(owner),
            )
        )
        conn.execute(
            metadata.tables["categories"]
            .insert()
            .values(id=category, user_id=owner, name="Travel", type="expense")
        )
        conn.execute(
            metadata.tables["budgets"]
            .insert()
            .values(
                id=original,
                user_id=owner,
                category_id=category,
                period_type="annual",
                currency="EUR",
                amount=900,
                position=2,
            )
        )

    command.upgrade(config, "head")
    budgets = sa.Table("budgets", sa.MetaData(), autoload_with=postgres_engine)
    with postgres_engine.connect() as conn:
        rows = conn.execute(sa.select(budgets).order_by(budgets.c.year)).all()
        assert [row.year for row in rows] == list(range(2000, 2027))
        assert rows[-1].id == original
        assert all(row.amount == 900 and row.position == 2 for row in rows)
    command.check(config)


def test_postgres_concurrent_copies_claim_a_category_once(postgres_engine):
    from threading import Barrier

    from app.models.budget import Budget
    from app.models.category import Category

    command.upgrade(Config("alembic.ini"), "head")
    owner, category = uuid4(), uuid4()
    with Session(postgres_engine) as db:
        db.add(
            User(
                id=owner,
                name="Synthetic owner",
                email="copy@example.org",
                auth_provider_user_id=str(owner),
            )
        )
        db.add(Category(id=category, user_id=owner, type="expense", name="Travel"))
        for period in ("monthly", "annual"):
            db.add(
                Budget(
                    user_id=owner,
                    category_id=category,
                    year=2026,
                    period_type=period,
                    currency="EUR",
                    amount=50,
                )
            )
        db.commit()

    ready = Barrier(2, timeout=10)
    with postgres_client(postgres_engine) as client:

        def copy():
            ready.wait()
            response = client.post(
                "/api/v1/budgets/copy-previous",
                headers={"X-User-Id": str(owner)},
                json={"year": 2027, "dry_run": False},
            )
            assert response.status_code == 200, response.text
            return [item["status"] for item in response.json()["items"]]

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(copy) for _ in range(2)]
            assert sorted(job.result() for job in jobs) == [["copy", "copy"], ["skip", "skip"]]
    with Session(postgres_engine) as db:
        rows = db.scalars(sa.select(Budget).where(Budget.year == 2027)).all()
        assert sorted(row.period_type for row in rows) == ["annual", "monthly"]
