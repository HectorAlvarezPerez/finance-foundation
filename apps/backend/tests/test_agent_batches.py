from copy import deepcopy
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from conftest import TestingSessionLocal
from sqlalchemy import func, select

from app.core.agent_tokens import generate_agent_token, hash_agent_token
from app.models.agent import AgentBankLine, AgentBatch, AgentToken
from app.models.budget import Budget
from app.models.transaction import Transaction
from app.models.user import User
from app.schemas.agent_batches import AgentBatchRequest
from app.services.agent_batch_service import _payload_hash

ROUTE = "/api/v1/agent-batches"


@pytest.fixture
def batch_api(client, user_id, agent_headers):
    class BatchAPI:
        headers = agent_headers()
        session = {"X-User-Id": str(user_id)}

        def account(self, name="Synthetic account", currency="EUR"):
            response = client.post(
                "/api/v1/accounts",
                headers=self.session,
                json={
                    "name": name,
                    "type": "checking",
                    "currency": currency,
                    "initial_balance": "0",
                },
            )
            assert response.status_code == 201, response.text
            return response.json()["id"]

        def category(self, category_type="expense"):
            response = client.post(
                "/api/v1/categories",
                headers=self.session,
                json={"name": f"Synthetic {category_type}", "type": category_type},
            )
            assert response.status_code == 201, response.text
            return response.json()["id"]

        def post(self, payload, headers=None):
            return client.post(
                ROUTE, json=payload, headers=self.headers if headers is None else headers
            )

        def get(self, batch_id, headers=None):
            return client.get(
                f"{ROUTE}/{batch_id}", headers=self.headers if headers is None else headers
            )

        def undo(self, batch_id, *, dry_run=False, force=False, headers=None):
            return client.post(
                f"{ROUTE}/{batch_id}/undo",
                json={"dry_run": dry_run, "force": force},
                headers=self.headers if headers is None else headers,
            )

        def transaction(self, account_id, amount, description="Legacy purchase"):
            response = client.post(
                "/api/v1/transactions",
                headers=self.session,
                json={
                    "account_id": account_id,
                    "amount": amount,
                    "description": description,
                    "date": "2026-11-02",
                    "currency": "EUR",
                },
            )
            assert response.status_code == 201, response.text
            return response.json()["id"]

    return BatchAPI()


def make_batch(batch_api, account_id=None):
    account_id = account_id or batch_api.account()
    return {
        "id": str(uuid4()),
        "dry_run": False,
        "statement": {
            "account_id": account_id,
            "from": "2026-11-01",
            "to": "2026-11-30",
            "opening_balance": "1000.00",
            "closing_balance": "990.00",
        },
        "bank_lines": [
            {"ref": "a", "date": "2026-11-02", "amount": "-10.00", "description": "Synthetic café"},
        ],
        "transactions": [
            {
                "action": "check",
                "line_refs": ["a"],
                "date": "2026-11-02",
                "amount": "-10.00",
                "description": "Synthetic café",
            }
        ],
    }


def database_counts():
    with TestingSessionLocal() as db:
        return tuple(
            db.scalar(select(func.count()).select_from(model))
            for model in (Transaction, AgentBankLine, Budget, AgentBatch)
        )


def test_should_book_once_when_the_same_batch_is_sent_twice(batch_api):
    payload = make_batch(batch_api)
    first = batch_api.post(payload)
    assert first.status_code == 200, first.text
    repeat = batch_api.post(payload)
    assert repeat.json() == first.json()
    assert database_counts() == (1, 1, 0, 1)
    assert batch_api.get(payload["id"]).json() == first.json()
    changed = deepcopy(payload)
    changed["transactions"][0]["description"] = "Another description"
    assert batch_api.post(changed).status_code == 409


def test_should_preserve_the_hash_of_batches_recorded_before_payflow_support():
    payload = AgentBatchRequest.model_validate(
        {
            "id": "00000000-0000-4000-8000-000000000001",
            "account_id": "00000000-0000-4000-8000-000000000002",
            "transactions": [
                {
                    "action": "create",
                    "date": "2026-11-02",
                    "amount": "-10.00",
                    "description": "Synthetic entry",
                },
                {
                    "action": "attach",
                    "transaction_id": "00000000-0000-4000-8000-000000000003",
                    "amount": "-7.00",
                    "line_refs": ["a"],
                },
            ],
        }
    )
    assert (
        _payload_hash(payload) == "fee1395dfadd64c01126835fee42ac87751f54fa1d3e6dd31f3e43b051aea0ca"
    )


def test_should_keep_both_lines_when_the_bank_reports_two_identical_purchases(batch_api):
    payload = make_batch(batch_api)
    payload["bank_lines"].append({**payload["bank_lines"][0], "ref": "b"})
    payload["transactions"].append({**payload["transactions"][0], "line_refs": ["b"]})
    payload["statement"]["closing_balance"] = "980.00"
    response = batch_api.post(payload)
    assert response.status_code == 200, response.text
    with TestingSessionLocal() as db:
        lines = list(db.scalars(select(AgentBankLine).order_by(AgentBankLine.external_id)))
        assert [line.external_id.rsplit(":", 1)[-1] for line in lines] == ["1", "2"]
        assert lines[0].transaction_id != lines[1].transaction_id


def test_should_skip_known_lines_when_an_overlapping_statement_is_loaded(batch_api):
    payload = make_batch(batch_api)
    payload["bank_lines"][0]["bank_id"] = "bank-a"
    assert batch_api.post(payload).status_code == 200
    payload["id"] = str(uuid4())
    payload["bank_lines"][0]["ref"] = "overlap"
    payload["transactions"][0]["line_refs"] = ["overlap"]
    payload["bank_lines"].append(
        {
            "ref": "new",
            "amount": "-20.00",
            "date": "2026-11-03",
            "description": "New café",
        }
    )
    payload["transactions"].append(
        {
            **payload["transactions"][0],
            "line_refs": ["new"],
            "amount": "-20.00",
        }
    )
    payload["statement"]["closing_balance"] = "970.00"
    result = batch_api.post(payload)
    assert result.status_code == 200, result.text
    assert [line["status"] for line in result.json()["summary"]["bank_lines"]] == [
        "known",
        "created",
    ]
    assert database_counts() == (2, 2, 0, 2)


def test_should_require_a_resolution_when_a_bank_line_may_match_a_legacy_movement(batch_api):
    payload = make_batch(batch_api)
    account_id = payload["statement"]["account_id"]
    legacy_id = batch_api.transaction(account_id, "-10.00")
    rejected = batch_api.post(payload)
    assert rejected.status_code == 409
    assert rejected.json()["detail"]["transaction_ids"] == [legacy_id]

    payload["transactions"] = [
        {
            "action": "link",
            "transaction_id": legacy_id,
            "amount": "-10.00",
            "line_refs": ["a"],
        }
    ]
    linked = batch_api.post(payload)
    assert linked.status_code == 200, linked.text
    assert database_counts() == (1, 1, 0, 1)
    assert batch_api.undo(payload["id"]).status_code == 200
    assert database_counts() == (1, 0, 0, 1)


def test_should_link_the_second_leg_when_the_other_account_statement_arrives(batch_api, client):
    payload = make_batch(batch_api)
    other_account = batch_api.account("Second account")
    payload["transactions"][0]["transfer_account_id"] = other_account
    result = batch_api.post(payload)
    assert result.status_code == 200, result.text
    assert result.json()["summary"]["created_transfer_legs"] == 2

    transactions = client.get(
        "/api/v1/transactions",
        headers=batch_api.headers,
        params={"account_id": other_account},
    ).json()["items"]
    assert len(transactions) == 1
    incoming = make_batch(batch_api, other_account)
    incoming["statement"]["closing_balance"] = "1010.00"
    incoming["bank_lines"][0]["amount"] = "10.00"
    incoming["transactions"] = [
        {
            "action": "link",
            "transaction_id": transactions[0]["id"],
            "amount": "10.00",
            "line_refs": ["a"],
        }
    ]
    linked = batch_api.post(incoming)
    assert linked.status_code == 200, linked.text
    assert database_counts() == (2, 2, 0, 2)
    assert batch_api.undo(payload["id"], force=True).json()["detail"]["code"] == "dependent_batches"
    assert batch_api.undo(incoming["id"]).status_code == 200
    assert batch_api.undo(payload["id"]).status_code == 200
    assert database_counts() == (0, 0, 0, 2)


def test_should_persist_nothing_when_the_last_movement_is_invalid(batch_api):
    payload = make_batch(batch_api)
    payload["bank_lines"].append({**payload["bank_lines"][0], "ref": "b"})
    payload["transactions"].append(
        {**payload["transactions"][0], "line_refs": ["b"], "category_id": str(uuid4())}
    )
    payload["statement"]["closing_balance"] = "980.00"
    response = batch_api.post(payload)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["movement_number"] == 2
    assert database_counts() == (0, 0, 0, 0)


def test_should_persist_nothing_when_the_batch_is_a_dry_run(batch_api):
    payload = make_batch(batch_api)
    payload.pop("dry_run")
    payload["statement"]["create_opening_balance"] = True
    payload["budgets"] = [
        {
            "year": 2026,
            "category_id": batch_api.category(),
            "currency": "EUR",
            "amount": "200.00",
        }
    ]
    response = batch_api.post(payload)
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "dry_run"
    assert response.json()["summary"]["reconciliation"]["app_open_after"] == "1000.00"
    assert response.json()["summary"]["reconciliation"]["app_close_after"] == "990.00"
    assert database_counts() == (0, 0, 0, 0)
    assert batch_api.get(payload["id"]).status_code == 404


def test_should_reject_the_batch_when_the_bank_balances_do_not_match(batch_api):
    payload = make_batch(batch_api)
    payload["statement"]["closing_balance"] = "991.00"
    response = batch_api.post(payload)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "statement_does_not_balance"
    assert database_counts() == (0, 0, 0, 0)


@pytest.mark.parametrize("problem", ["unassigned", "assigned_twice", "unknown_ref_count"])
def test_should_reject_the_batch_when_line_assignments_are_invalid(batch_api, problem):
    payload = make_batch(batch_api)
    if problem == "unassigned":
        payload["transactions"] = []
    elif problem == "assigned_twice":
        payload["ignored_lines"] = [{"ref": "a", "reason": "Synthetic ignored line"}]
    else:
        payload["transactions"][0]["line_refs"] = ["invalid"]
    response = batch_api.post(payload)
    assert response.status_code == 422
    assert response.json()["detail"][problem]
    assert database_counts() == (0, 0, 0, 0)


def test_should_reject_the_batch_when_a_clean_amount_does_not_match_its_lines(batch_api):
    payload = make_batch(batch_api)
    payload["transactions"][0]["amount"] = "-9.00"
    response = batch_api.post(payload)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "movement_amount_mismatch"
    assert database_counts() == (0, 0, 0, 0)


def test_should_reconcile_bank_amounts_when_a_clean_movement_has_an_adjustment(batch_api, client):
    payload = make_batch(batch_api)
    payload["statement"]["create_opening_balance"] = True
    payload["statement"]["closing_balance"] = "995.00"
    payload["bank_lines"].extend(
        [
            {
                "ref": "bizum",
                "amount": "3.00",
                "date": "2026-11-04",
                "description": "Synthetic Bizum",
            },
            {
                "ref": "refund",
                "amount": "2.00",
                "date": "2026-11-05",
                "description": "Synthetic refund",
            },
        ]
    )
    payload["transactions"][0].update(
        line_refs=["a", "bizum", "refund"],
        amount="-4.00",
        adjustment={"amount": "1.00", "reason": "Synthetic share pending"},
    )
    response = batch_api.post(payload)
    assert response.status_code == 200, response.text
    summary = response.json()["summary"]
    assert summary["adjustments"][0]["reason"] == "Synthetic share pending"
    assert summary["adjustment_effect"] == "1.00"
    assert summary["reconciliation"]["bank_line_total"] == "-5.00"
    assert summary["reconciliation"]["closing_gap_after"] == "1.00"
    visible = client.get("/api/v1/transactions", headers=batch_api.headers).json()["items"]
    assert sorted(Decimal(row["amount"]) for row in visible) == [Decimal("-4"), Decimal("1000")]
    assert "bank_lines" not in visible[0]


def test_should_record_the_reason_when_a_bank_line_is_ignored(batch_api):
    payload = make_batch(batch_api)
    payload["transactions"] = []
    payload["ignored_lines"] = [{"ref": "a", "reason": "Already accounted externally"}]
    response = batch_api.post(payload)
    assert response.status_code == 200, response.text
    assert response.json()["summary"]["bank_lines"][0]["status"] == "ignored"
    with TestingSessionLocal() as db:
        line = db.scalars(select(AgentBankLine)).one()
        assert line.transaction_id is None
        assert line.ignored_reason == "Already accounted externally"
    assert database_counts() == (0, 1, 0, 1)


def test_should_restore_the_previous_amount_when_a_late_refund_is_attached_and_undone(batch_api):
    original = make_batch(batch_api)
    original["transactions"][0].update(
        amount="-8.00", adjustment={"amount": "2.00", "reason": "Pending synthetic refund"}
    )
    first = batch_api.post(original)
    assert first.status_code == 200, first.text
    movement_id = first.json()["summary"]["bank_lines"][0]["transaction_id"]

    later = {
        "id": str(uuid4()),
        "dry_run": False,
        "statement": {
            "account_id": original["statement"]["account_id"],
            "from": "2026-12-01",
            "to": "2026-12-31",
            "opening_balance": "990.00",
            "closing_balance": "993.00",
        },
        "bank_lines": [
            {
                "ref": "r",
                "amount": "3.00",
                "date": "2026-12-05",
                "description": "Synthetic refund",
            }
        ],
        "transactions": [
            {
                "action": "attach",
                "transaction_id": movement_id,
                "amount": "-7.00",
                "line_refs": ["r"],
            }
        ],
    }
    second = batch_api.post(later)
    assert second.status_code == 200, second.text
    assert second.json()["summary"]["adjustment_effect"] == "-2.00"
    assert database_counts() == (1, 2, 0, 2)
    assert batch_api.undo(original["id"], force=True).status_code == 409
    assert batch_api.undo(later["id"], dry_run=True).json()["state"] == "dry_run"
    assert database_counts() == (1, 2, 0, 2)
    assert batch_api.undo(later["id"]).json()["restored_movements"] == 1
    with TestingSessionLocal() as db:
        assert db.scalars(select(Transaction)).one().amount == Decimal("-8.00")
    assert database_counts() == (1, 1, 0, 2)
    assert batch_api.undo(original["id"]).status_code == 200
    assert database_counts() == (0, 0, 0, 2)


def test_should_restore_the_previous_budget_when_a_batch_is_undone(batch_api, client):
    category = batch_api.category()
    original = client.post(
        "/api/v1/budgets",
        headers=batch_api.session,
        json={
            "year": 2026,
            "category_id": category,
            "currency": "EUR",
            "amount": "120.00",
        },
    )
    assert original.status_code == 201, original.text
    original_id = original.json()["id"]
    payload = {
        "id": str(uuid4()),
        "dry_run": False,
        "budgets": [{"year": 2026, "category_id": category, "currency": "GBP", "amount": "180.00"}],
    }
    result = batch_api.post(payload)
    assert result.status_code == 200, result.text
    summary = result.json()["summary"]
    assert summary["budgets"][0]["id"] == original_id
    assert summary["budgets"][0]["previous_amount"] == "120.00"
    assert len(summary["warnings"]) == 1
    undone = batch_api.undo(payload["id"])
    assert undone.status_code == 200, undone.text
    assert undone.json()["restored_budgets"] == 1
    assert batch_api.undo(payload["id"]).json() == undone.json()
    assert batch_api.post(payload).status_code == 409
    assert batch_api.get(payload["id"]).json()["state"] == "undone"
    current = client.get(
        f"/api/v1/budgets/{original_id}?year=2026", headers=batch_api.headers
    ).json()
    assert current["amount"] == "120.00"
    assert current["currency"] == "EUR"


def test_should_report_conflicts_when_a_movement_was_edited_before_undo(batch_api, client):
    payload = make_batch(batch_api)
    result = batch_api.post(payload)
    assert result.status_code == 200, result.text
    movement = result.json()["summary"]["bank_lines"][0]["transaction_id"]
    edit = client.patch(
        f"/api/v1/transactions/{movement}",
        headers=batch_api.session,
        json={"notes": "Synthetic edit"},
    )
    assert edit.status_code == 200, edit.text
    conflict = batch_api.undo(payload["id"])
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["detail"]["items"] == [{"kind": "transaction", "id": movement}]
    assert database_counts() == (1, 1, 0, 1)
    assert batch_api.undo(payload["id"], force=True).status_code == 200
    assert database_counts() == (0, 0, 0, 1)


def test_should_accept_a_manual_movement_when_the_batch_has_no_statement(batch_api):
    payload = make_batch(batch_api)
    payload["account_id"] = payload.pop("statement")["account_id"]
    payload.pop("bank_lines")
    payload["transactions"][0]["line_refs"] = []
    result = batch_api.post(payload)
    assert result.status_code == 200, result.text
    assert database_counts() == (1, 0, 0, 1)


def test_should_allow_replacement_write_tokens_when_undoing_the_owners_batch(
    batch_api, agent_headers
):
    payload = make_batch(batch_api)
    read = agent_headers(scope="read")
    other_writer = agent_headers()
    assert batch_api.post(payload, headers=batch_api.session).status_code == 401
    assert batch_api.post(payload, headers=read).status_code == 403
    assert batch_api.post(payload).status_code == 200
    assert batch_api.get(payload["id"], headers=read).status_code == 200
    assert batch_api.undo(payload["id"], headers=read).status_code == 403
    assert batch_api.post(payload, headers=other_writer).status_code == 409
    with TestingSessionLocal() as db:
        original = db.scalars(
            select(AgentToken).where(
                AgentToken.token_hash
                == hash_agent_token(batch_api.headers["Authorization"].split()[1])
            )
        ).one()
        original.revoked_at = datetime.now(UTC)
        db.commit()
    assert batch_api.undo(payload["id"]).status_code == 401
    assert batch_api.undo(payload["id"], headers=other_writer).status_code == 200
    with TestingSessionLocal() as db:
        stored = db.scalars(select(AgentBatch)).one()
        replacement = db.get(AgentToken, UUID(stored.changes["undo_token_id"]))
        assert replacement is not None
        assert replacement.token_hash == hash_agent_token(other_writer["Authorization"].split()[1])


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("amount", "1.500"),
        ("amount", "02.00"),
        ("amount", "1.0"),
        ("amount", 1.5),
        ("amount", "12345678901.00"),
        ("amount", "1,50"),
        ("date", "2096-02-30"),
        ("date", "1899-12-31"),
        ("date", "2101-01-01"),
        ("description", "\x00"),
        ("description", "private-description" * 50),
        ("bank_id", "private-id\x00"),
    ],
)
def test_should_scrub_validation_errors_when_a_bank_line_is_invalid(
    batch_api, caplog, field, value
):
    payload = make_batch(batch_api)
    payload["bank_lines"][0][field] = value
    response = batch_api.post(payload)
    assert response.status_code == 422, response.text
    assert response.json()["detail"][0]["loc"] == ["body", "bank_lines", 0, field]
    assert "input" not in response.json()["detail"][0]
    assert "private-" not in response.text + caplog.text
    assert database_counts() == (0, 0, 0, 0)


def test_should_accept_a_refund_when_a_manual_movement_has_an_explicit_baseline(batch_api):
    account_id = batch_api.account()
    movement = batch_api.transaction(account_id, "-15.00")
    payload = make_batch(batch_api, account_id)
    payload["statement"]["closing_balance"] = "1005.00"
    payload["bank_lines"][0]["amount"] = "5.00"
    payload["transactions"] = [
        {
            "action": "attach",
            "transaction_id": movement,
            "amount": "-10.00",
            "line_refs": ["a"],
        }
    ]
    assert batch_api.post(payload).status_code == 422
    payload["transactions"][0]["adjustment"] = {
        "amount": "-15.00",
        "reason": "Synthetic manual baseline",
    }
    result = batch_api.post(payload)
    assert result.status_code == 200, result.text
    assert result.json()["summary"]["adjustment_effect"] == "0.00"
    assert batch_api.undo(payload["id"]).status_code == 200
    with TestingSessionLocal() as db:
        assert db.scalars(select(Transaction)).one().amount == Decimal("-15.00")


@pytest.mark.parametrize("change", ["bank_id", "description", "missing_occurrence"])
def test_should_reject_an_incomplete_statement_when_a_stored_line_is_missing(batch_api, change):
    original = make_batch(batch_api)
    if change == "missing_occurrence":
        original["bank_lines"].append({**original["bank_lines"][0], "ref": "b"})
        original["transactions"].append({**original["transactions"][0], "line_refs": ["b"]})
        original["statement"]["closing_balance"] = "980.00"
    assert batch_api.post(original).status_code == 200
    updated = deepcopy(original)
    updated["id"] = str(uuid4())
    if change == "missing_occurrence":
        updated["bank_lines"].pop()
        updated["transactions"].pop()
        updated["statement"]["closing_balance"] = "990.00"
    else:
        updated["bank_lines"][0][change] = "Bank supplied correction"
    response = batch_api.post(updated)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "statement_missing_known_lines"


def test_should_warn_when_the_opening_balance_cannot_be_explained(batch_api):
    result = batch_api.post(make_batch(batch_api))
    assert result.status_code == 200, result.text
    assert any("Opening balance gap" in note for note in result.json()["summary"]["warnings"])


def test_should_warn_when_the_closing_gap_is_not_explained_by_the_opening_gap(batch_api):
    payload = make_batch(batch_api)
    batch_api.transaction(payload["statement"]["account_id"], "77.00")
    result = batch_api.post(payload)
    assert result.status_code == 200, result.text
    assert any("Closing balance gap" in note for note in result.json()["summary"]["warnings"])


def test_should_detect_and_pair_a_destination_leg_when_it_already_has_bank_lines(batch_api):
    transfer = make_batch(batch_api)
    destination = make_batch(batch_api)
    destination["statement"]["closing_balance"] = "1010.00"
    destination["bank_lines"][0]["amount"] = "10.00"
    destination["transactions"][0]["amount"] = "10.00"
    recorded = batch_api.post(destination)
    assert recorded.status_code == 200
    candidate = recorded.json()["summary"]["bank_lines"][0]["transaction_id"]
    move = transfer["transactions"][0]
    move["transfer_account_id"] = destination["statement"]["account_id"]

    duplicate = batch_api.post(transfer)
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["detail"]["transaction_ids"] == [candidate]
    move["transfer_transaction_id"] = candidate
    applied = batch_api.post(transfer)
    assert applied.status_code == 200, applied.text
    assert database_counts() == (2, 2, 0, 2)
    with TestingSessionLocal() as db:
        groups = list(db.scalars(select(Transaction.transfer_group_id)))
        assert groups[0] is not None and groups[0] == groups[1]
    assert batch_api.undo(transfer["id"]).status_code == 200
    with TestingSessionLocal() as db:
        assert db.scalars(select(Transaction)).one().transfer_group_id is None


def test_should_require_a_statement_when_a_batch_contains_bank_lines(batch_api):
    payload = make_batch(batch_api)
    payload["account_id"] = payload.pop("statement")["account_id"]
    response = batch_api.post(payload)
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("resolution", ["create", "ignore"])
def test_should_recover_a_bank_line_when_its_movement_was_deleted(batch_api, client, resolution):
    payload = make_batch(batch_api)
    original_batch = payload["id"]
    result = batch_api.post(payload)
    movement = result.json()["summary"]["bank_lines"][0]["transaction_id"]
    assert (
        client.delete(f"/api/v1/transactions/{movement}", headers=batch_api.session).status_code
        == 204
    )
    payload["id"] = str(uuid4())
    if resolution == "ignore":
        payload["transactions"] = []
        payload["ignored_lines"] = [{"ref": "a", "reason": "Synthetic correction"}]
    result = batch_api.post(payload)
    assert result.status_code == 200, result.text
    assert result.json()["summary"]["bank_lines"][0]["status"] == (
        "created" if resolution == "create" else "ignored"
    )
    assert any("deleted movement" in note for note in result.json()["summary"]["warnings"])
    assert database_counts() == (int(resolution == "create"), 1, 0, 2)
    assert (
        batch_api.undo(original_batch, force=True).json()["detail"]["code"] == "dependent_batches"
    )
    for dry_run in (True, False):
        undo = batch_api.undo(payload["id"], dry_run=dry_run)
        assert undo.status_code == 200, undo.text
        assert undo.json()["removed_bank_lines"] == 0
    with TestingSessionLocal() as db:
        line = db.scalars(select(AgentBankLine)).one()
        assert str(line.batch_id) == original_batch
        assert line.transaction_id is None and line.ignored_reason is None


def test_should_find_an_unlinked_transfer_when_the_second_leg_posts_later(batch_api):
    outgoing = make_batch(batch_api)
    incoming = make_batch(batch_api)
    outgoing["transactions"][0]["transfer_account_id"] = incoming["statement"]["account_id"]
    assert batch_api.post(outgoing).status_code == 200
    incoming["statement"]["closing_balance"] = "1010.00"
    incoming["bank_lines"][0].update(date="2026-11-12", amount="10.00")
    incoming["transactions"][0].update(date="2026-11-12", amount="10.00")
    response = batch_api.post(incoming)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "possible_duplicate"


def test_should_undo_a_budget_when_only_its_display_order_changed(batch_api):
    payload = {
        "id": str(uuid4()),
        "dry_run": False,
        "budgets": [
            {
                "year": 2026,
                "category_id": batch_api.category(),
                "currency": "EUR",
                "amount": "43.00",
            }
        ],
    }
    assert batch_api.post(payload).status_code == 200
    with TestingSessionLocal() as db:
        db.scalars(select(Budget)).one().position = 8
        batch = db.scalars(select(AgentBatch)).one()
        changes = deepcopy(batch.changes)
        change = changes["rows"][0]
        if change["kind"] == "budget":
            # Simulate a batch stored before budgets had a year.
            change["after"].pop("year")
        created_at = datetime.fromisoformat(change["after"]["created_at"])
        change["after"]["created_at"] = created_at.astimezone(
            timezone(timedelta(hours=4))
        ).isoformat()
        batch.changes = changes
        db.commit()
    assert batch_api.undo(payload["id"]).status_code == 200


def test_should_reject_a_changed_amount_when_attaching_an_already_known_line(batch_api):
    original = make_batch(batch_api)
    posted = batch_api.post(original)
    transaction = posted.json()["summary"]["bank_lines"][0]["transaction_id"]
    payload = {
        **original,
        "id": str(uuid4()),
        "transactions": [
            {
                "action": "attach",
                "transaction_id": transaction,
                "amount": "-8.00",
                "line_refs": ["a"],
                "adjustment": {"amount": "2.00", "reason": "New request for a known line"},
            }
        ],
    }
    response = batch_api.post(payload)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "known_attachment_amount_changed"


def test_should_lower_expenses_when_a_refund_is_attached_to_an_expense(batch_api):
    original = make_batch(batch_api)
    original["statement"]["to"] = "2026-11-10"
    original["transactions"][0]["category_id"] = batch_api.category()
    posted = batch_api.post(original)
    transaction = posted.json()["summary"]["bank_lines"][0]["transaction_id"]
    refund = make_batch(batch_api, original["statement"]["account_id"])
    refund["statement"].update(
        {"from": "2026-11-11", "opening_balance": "990.00", "closing_balance": "993.00"}
    )
    refund["bank_lines"][0].update(date="2026-11-12", amount="3.00")
    refund["transactions"] = [
        {
            "action": "attach",
            "transaction_id": transaction,
            "amount": "-7.00",
            "line_refs": ["a"],
        }
    ]
    response = batch_api.post(refund)
    assert response.status_code == 200, response.text
    summary = response.json()["summary"]
    assert Decimal(summary["expenses"]) == Decimal("-3.00")
    assert Decimal(summary["income"]) == 0


def test_should_hide_foreign_resources_when_another_user_submits_their_ids(batch_api, client):
    target = make_batch(batch_api)
    account_id = target["statement"]["account_id"]
    category_id = batch_api.category()
    target["transactions"][0]["category_id"] = category_id
    target["budgets"] = [
        {"year": 2026, "category_id": category_id, "currency": "EUR", "amount": "40.00"}
    ]
    own = batch_api.post(target)
    assert own.status_code == 200
    movement_id = own.json()["summary"]["bank_lines"][0]["transaction_id"]
    with TestingSessionLocal() as db:
        email = "other@example.com"
        user = User(name="Synthetic owner", email=email, auth_provider_user_id=str(uuid4()))
        db.add(user)
        db.flush()
        user_id = user.id
        token = generate_agent_token()
        db.add(
            AgentToken(
                user_id=user_id,
                name="Synthetic writer",
                token_hash=hash_agent_token(token),
                scope="write",
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
        db.commit()

    other = {"Authorization": f"Bearer {token}"}
    assert batch_api.get(target["id"], other).status_code == 404
    assert batch_api.undo(target["id"], headers=other).status_code == 404
    forged_account = make_batch(batch_api, account_id)
    assert batch_api.post(forged_account, other).status_code == 422
    response = client.post(
        "/api/v1/accounts",
        headers={"X-User-Id": str(user_id)},
        json={"name": "Other account", "type": "checking", "currency": "EUR"},
    )
    assert response.status_code == 201
    own_account = response.json()["id"]
    forged_category = make_batch(batch_api, own_account)
    forged_category["transactions"][0]["category_id"] = category_id
    assert batch_api.post(forged_category, other).status_code == 422
    assert (
        batch_api.post({"id": str(uuid4()), "budgets": target["budgets"]}, other).status_code == 422
    )
    forged_movement = make_batch(batch_api, own_account)
    forged_movement["transactions"] = [
        {
            "action": "link",
            "transaction_id": movement_id,
            "amount": "-10.00",
            "line_refs": ["a"],
        }
    ]
    assert batch_api.post(forged_movement, other).status_code == 422
    assert database_counts() == (1, 1, 1, 1)


def test_should_keep_line_identity_when_the_bank_id_is_stable_and_the_amount_changes(batch_api):
    payload = make_batch(batch_api)
    payload["bank_lines"][0]["bank_id"] = "bank-a"
    assert batch_api.post(payload).status_code == 200
    payload["id"] = str(uuid4())
    payload["bank_lines"][0]["amount"] = "-11.00"
    payload["statement"]["closing_balance"] = "989.00"
    response = batch_api.post(payload)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "bank_line_changed"


def test_should_reject_a_group_when_it_mixes_known_and_unbooked_lines(batch_api):
    payload = make_batch(batch_api)
    assert batch_api.post(payload).status_code == 200
    payload["id"] = str(uuid4())
    payload["statement"]["closing_balance"] = "983.00"
    payload["bank_lines"].append(
        {
            "ref": "b",
            "date": "2026-11-03",
            "amount": "-7.00",
            "description": "Synthetic second line",
        }
    )
    payload["transactions"][0].update(amount="-17.00", line_refs=["a", "b"])
    response = batch_api.post(payload)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "resolve_known_lines"


def test_should_reject_a_line_when_its_date_is_outside_the_statement(batch_api):
    payload = make_batch(batch_api)
    payload["bank_lines"][0]["date"] = "2026-12-01"
    response = batch_api.post(payload)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "bank_line_outside_statement"


def test_should_reject_a_transfer_when_its_accounts_use_different_currencies(batch_api):
    payload = make_batch(batch_api)
    payload["transactions"][0]["transfer_account_id"] = batch_api.account(currency="USD")
    assert batch_api.post(payload).status_code == 422
    assert database_counts() == (0, 0, 0, 0)


def test_should_ignore_an_unlinked_nontransfer_when_it_is_outside_the_duplicate_window(batch_api):
    payload = make_batch(batch_api)
    batch_api.transaction(payload["statement"]["account_id"], "-10.00")
    payload["bank_lines"][0]["date"] = "2026-11-06"
    payload["transactions"][0]["date"] = "2026-11-06"
    result = batch_api.post(payload)
    assert result.status_code == 200, result.text
    assert database_counts() == (2, 1, 0, 1)


def test_should_restore_the_previous_timestamp_when_undoing_an_attachment(batch_api):
    payload = make_batch(batch_api)
    account_id = payload["statement"]["account_id"]
    movement_id = batch_api.transaction(account_id, "-15.00")
    old_timestamp = datetime(2025, 1, 1)
    with TestingSessionLocal() as db:
        db.scalars(select(Transaction)).one().updated_at = old_timestamp
        db.commit()
    payload["transactions"] = [
        {
            "action": "attach",
            "transaction_id": movement_id,
            "amount": "-25.00",
            "line_refs": ["a"],
            "adjustment": {"amount": "-15.00", "reason": "Baseline for synthetic movement"},
        }
    ]
    assert batch_api.post(payload).status_code == 200
    with TestingSessionLocal() as db:
        assert db.scalars(select(Transaction)).one().updated_at != old_timestamp
    assert batch_api.undo(payload["id"]).status_code == 200
    with TestingSessionLocal() as db:
        assert db.scalars(select(Transaction)).one().updated_at == old_timestamp


def test_should_allow_linking_and_undo_when_a_payflow_amount_stays_the_same(batch_api):
    payload = make_batch(batch_api)
    account_id = payload["statement"]["account_id"]
    movement = batch_api.transaction(account_id, "-10.00")
    with TestingSessionLocal() as db:
        row = db.scalars(select(Transaction)).one()
        row.payflow_role = "expense"
        row.payflow_gross_amount = Decimal("22.00")
        row.payflow_full_net_amount = Decimal("17.00")
        db.commit()
    payload["transactions"] = [
        {
            "action": "link",
            "transaction_id": movement,
            "amount": "-10.00",
            "line_refs": ["a"],
        }
    ]
    assert batch_api.post(payload).status_code == 200
    assert batch_api.undo(payload["id"]).status_code == 200
    with TestingSessionLocal() as db:
        saved = db.scalars(select(Transaction)).one()
        assert (saved.amount, saved.payflow_gross_amount, saved.payflow_full_net_amount) == (
            Decimal("-10.00"),
            Decimal("22.00"),
            Decimal("17.00"),
        )


@pytest.mark.parametrize("role,amount", [("expense", "-10.00"), ("settlement", "10.00")])
def test_should_refuse_invalid_payflow_attachment_and_forced_undo_of_a_retagged_row(
    batch_api, role, amount
):
    payload = make_batch(batch_api)
    payload["transactions"][0]["amount"] = amount
    payload["bank_lines"][0]["amount"] = amount
    payload["statement"]["to"] = "2026-11-03"
    payload["statement"]["closing_balance"] = str(Decimal("1000.00") + Decimal(amount))
    first = batch_api.post(payload)
    assert first.status_code == 200
    target = first.json()["summary"]["bank_lines"][0]["transaction_id"]
    with TestingSessionLocal() as db:
        row = db.scalars(select(Transaction)).one()
        row.payflow_role = role
        if role == "expense":
            row.payflow_gross_amount = Decimal("22.00")
            row.payflow_full_net_amount = Decimal("17.00")
        db.commit()
    attach = make_batch(batch_api, payload["statement"]["account_id"])
    attach["statement"]["from"] = "2026-11-04"
    attach["bank_lines"][0]["date"] = "2026-11-14"
    attach["transactions"] = [
        {
            "action": "attach",
            "transaction_id": target,
            "amount": "-20.00",
            "line_refs": ["a"],
        }
    ]
    response = batch_api.post(attach)
    expected = (422, "invalid_payflow_amounts") if role == "expense" else (409, "payflow_read_only")
    assert (response.status_code, response.json()["detail"]["code"]) == expected
    undo = batch_api.undo(payload["id"], force=True)
    assert undo.status_code == 409
    assert undo.json()["detail"]["code"] == "payflow_read_only"
    assert database_counts() == (1, 1, 0, 1)


def test_should_book_payflow_expense_and_settlement_then_reconcile_a_late_share(batch_api, client):
    original = make_batch(batch_api)
    original.pop("dry_run")
    original["statement"].update(to="2026-11-10", opening_balance="0.00", closing_balance="-6.00")
    account_id = original["statement"]["account_id"]
    original["bank_lines"].append(
        {"ref": "s", "date": "2026-11-04", "amount": "4.00", "description": "Synthetic settlement"}
    )
    original["transactions"][0].update(
        payflow_role="expense",
        payflow_gross_amount="19.00",
        payflow_full_net_amount="10.00",
        category_id=batch_api.category(),
        notes="Synthetic note",
    )
    original["transactions"].append(
        {
            "action": "check",
            "date": "2026-11-04",
            "amount": "4.00",
            "description": "Synthetic settlement",
            "line_refs": ["s"],
            "payflow_role": "settlement",
        }
    )
    preview = batch_api.post(original)
    assert preview.status_code == 200, preview.text
    assert preview.json()["state"] == "dry_run"
    expense, settlement = preview.json()["summary"]["payflow_movements"]
    assert expense["payflow_gross_amount"] == "19.00"
    assert expense["payflow_full_net_amount"] == "10.00"
    assert expense["payflow_savings_amount"] == "9.00"
    assert settlement["payflow_role"] == "settlement"
    assert settlement["payflow_full_net_amount"] is None
    assert database_counts() == (0, 0, 0, 0)

    original["dry_run"] = False
    posted = batch_api.post(original)
    assert posted.status_code == 200, posted.text
    assert batch_api.post(original).json() == posted.json()
    expense = posted.json()["summary"]["payflow_movements"][0]
    transaction_id = expense["id"]
    overlap = deepcopy(original)
    overlap["id"] = str(uuid4())
    overlap["transactions"][0]["payflow_gross_amount"] = "20.00"
    conflict = batch_api.post(overlap)
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "known_payflow_movement_changed"
    assert database_counts() == (2, 2, 0, 1)

    late = make_batch(batch_api, account_id)
    late["statement"].update(
        {"from": "2026-11-11", "opening_balance": "-6.00", "closing_balance": "-3.00"}
    )
    late["bank_lines"][0].update(date="2026-11-14", amount="3.00", description="Synthetic share")
    late["transactions"] = [
        {
            "action": "attach",
            "transaction_id": transaction_id,
            "amount": "-7.00",
            "line_refs": ["a"],
        }
    ]
    preview = batch_api.post({**late, "dry_run": True})
    assert preview.status_code == 200, preview.text
    assert preview.json()["state"] == "dry_run"
    reconciliation = preview.json()["summary"]["reconciliation"]
    assert reconciliation["opening_gap_before"] == "0.00"
    assert reconciliation["opening_gap_after"] == "3.00"
    assert reconciliation["closing_gap_after"] == "0.00"
    assert "Opening balance gap remains after this batch" in preview.json()["summary"]["warnings"]
    assert database_counts() == (2, 2, 0, 1)

    correction = batch_api.post(late)
    assert correction.status_code == 200, correction.text
    assert batch_api.post(late).json() == correction.json()
    summary = correction.json()["summary"]
    assert summary["bank_lines"][0]["status"] == "attached"
    assert summary["reconciliation"]["app_close_after"] == "-3.00"
    assert summary["reconciliation"]["closing_gap_after"] == "0.00"
    assert summary["reconciliation"]["bank_line_total"] == "3.00"
    assert summary["expenses"] == "-3.00"
    corrected = summary["payflow_movements"][0]
    assert corrected["amount"] == "-7.00"
    assert corrected["payflow_reimbursement_amount"] == "3.00"
    for field in (
        "id",
        "date",
        "description",
        "notes",
        "category_id",
        "created_at",
        "payflow_gross_amount",
        "payflow_full_net_amount",
    ):
        assert corrected[field] == expense[field]
    read = client.get(f"/api/v1/transactions/{transaction_id}", headers=batch_api.headers)
    assert read.json()["payflow_reimbursement_amount"] == "3.00"

    assert (
        batch_api.undo(original["id"], force=True).json()["detail"]["code"] == "dependent_batches"
    )
    assert batch_api.undo(late["id"], dry_run=True).json()["state"] == "dry_run"
    assert database_counts() == (2, 3, 0, 2)
    undone = batch_api.undo(late["id"])
    assert undone.json()["restored_movements"] == 1
    assert batch_api.undo(late["id"]).json() == undone.json()
    restored = client.get(f"/api/v1/transactions/{transaction_id}", headers=batch_api.headers)
    assert restored.json()["amount"] == "-10.00"
    assert restored.json()["updated_at"] == expense["updated_at"]
    assert batch_api.post(late).status_code == 409
    assert batch_api.undo(original["id"]).json()["removed_movements"] == 2
    assert database_counts() == (0, 0, 0, 2)


@pytest.mark.parametrize("difference", [None, "changed_draft", "unaudited_amount"])
def test_should_recognize_the_audited_payflow_amount_on_an_overlapping_statement(
    batch_api, difference
):
    original = make_batch(batch_api)
    original["statement"]["to"] = "2026-11-10"
    original["bank_lines"][0]["bank_id"] = "synthetic-charge"
    original["transactions"][0].update(
        payflow_role="expense", payflow_gross_amount="19.00", payflow_full_net_amount="10.00"
    )
    first = batch_api.post(original)
    assert first.status_code == 200, first.text
    transaction_id = first.json()["summary"]["payflow_movements"][0]["id"]
    late = make_batch(batch_api, original["statement"]["account_id"])
    late["statement"].update(
        {"from": "2026-11-11", "opening_balance": "990.00", "closing_balance": "993.00"}
    )
    late["bank_lines"][0].update(date="2026-11-14", amount="3.00", description="Synthetic share")
    late["transactions"] = [
        {
            "action": "attach",
            "transaction_id": transaction_id,
            "amount": "-7.00",
            "line_refs": ["a"],
        }
    ]
    corrected = batch_api.post(late)
    assert corrected.status_code == 200, corrected.text

    overlap = {**original, "id": str(uuid4())}
    if difference == "changed_draft":
        overlap["transactions"][0].update(
            amount="-9.00", adjustment={"amount": "1.00", "reason": "Changed synthetic amount"}
        )
    elif difference == "unaudited_amount":
        with TestingSessionLocal() as db:
            row = db.scalars(select(Transaction)).one()
            row.amount = Decimal("-8.00")
            db.commit()
    result = batch_api.post(overlap)
    if difference is None:
        assert result.status_code == 200, result.text
        summary = result.json()["summary"]
        assert summary["bank_lines"][0]["status"] == "known"
        assert summary["bank_lines"][0]["transaction_id"] == transaction_id
        assert summary["created_movements"] == 0
        with TestingSessionLocal() as db:
            assert db.scalars(select(Transaction)).one().amount == Decimal("-7.00")
    else:
        assert result.status_code == 409, result.text
        assert result.json()["detail"]["code"] == "known_payflow_movement_changed"
        assert database_counts() == (1, 2, 0, 2)


@pytest.mark.parametrize("assignment", ["explicit", "rule"])
def test_should_reject_payflow_consumption_with_a_transfer_category(batch_api, client, assignment):
    payload = make_batch(batch_api)
    draft = payload["transactions"][0]
    draft.update(
        payflow_role="expense", payflow_gross_amount="19.00", payflow_full_net_amount="10.00"
    )
    category_id = batch_api.category("transfer")
    if assignment == "explicit":
        draft["category_id"] = category_id
    else:
        rule = client.post(
            "/api/v1/categorization-rules",
            headers=batch_api.session,
            json={
                "category_id": category_id,
                "match_type": "equals",
                "pattern": draft["description"],
            },
        )
        assert rule.status_code == 201, rule.text
    response = batch_api.post(payload)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "payflow_transfer_category"
    assert database_counts() == (0, 0, 0, 0)


def test_should_check_the_previous_amount_when_correcting_an_unlinked_payflow_expense(
    batch_api, client
):
    account_id = batch_api.account()
    transaction_id = batch_api.transaction(account_id, "-12.00")
    with TestingSessionLocal() as db:
        row = db.scalars(select(Transaction)).one()
        row.payflow_role = "expense"
        row.payflow_gross_amount = Decimal("25.00")
        row.payflow_full_net_amount = Decimal("17.00")
        db.commit()

    batch = {
        "id": str(uuid4()),
        "account_id": account_id,
        "dry_run": False,
        "transactions": [
            {
                "action": "attach",
                "transaction_id": transaction_id,
                "amount": "-9.00",
                "previous_amount": "-12.00",
            }
        ],
    }
    without_previous = deepcopy(batch)
    without_previous["transactions"][0].pop("previous_amount")
    assert batch_api.post(without_previous).status_code == 422
    posted = batch_api.post(batch)
    assert posted.status_code == 200, posted.text
    assert posted.json()["summary"]["adjustments"] == []
    assert (
        posted.json()["summary"]["payflow_movements"][0]["payflow_reimbursement_amount"] == "8.00"
    )
    stale = batch_api.post({**batch, "id": str(uuid4())})
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "payflow_previous_amount_changed"

    with TestingSessionLocal() as db:
        row = db.scalars(select(Transaction)).one()
        row.notes = "Synthetic edit outside the batch"
        db.commit()
    assert batch_api.undo(batch["id"], force=True).json()["detail"]["code"] == "undo_conflict"
    with TestingSessionLocal() as db:
        row = db.scalars(select(Transaction)).one()
        audit = db.get(AgentBatch, UUID(batch["id"]))
        assert audit is not None
        row.notes = None
        row.updated_at = datetime.fromisoformat(audit.changes["rows"][0]["after"]["updated_at"])
        db.commit()
    assert batch_api.undo(batch["id"]).json()["restored_movements"] == 1
    restored = client.get(
        f"/api/v1/transactions/{transaction_id}", headers=batch_api.headers
    ).json()
    assert restored["amount"] == "-12.00"
    assert restored["payflow_full_net_amount"] == "17.00"


@pytest.mark.parametrize(
    "values",
    [
        {"payflow_role": "expense"},
        {
            "payflow_role": "expense",
            "payflow_gross_amount": "9.00",
            "payflow_full_net_amount": "11.00",
        },
        {
            "payflow_role": "expense",
            "payflow_gross_amount": "15.00",
            "payflow_full_net_amount": "9.00",
        },
        {
            "payflow_role": "expense",
            "payflow_gross_amount": "15.00",
            "payflow_full_net_amount": "11.00",
            "amount": "0.00",
        },
        {"payflow_role": "settlement"},
        {"payflow_role": "settlement", "amount": "5.00", "payflow_gross_amount": "5.00"},
        {"payflow_gross_amount": "15.00", "payflow_full_net_amount": "11.00"},
    ],
)
def test_should_reject_payflow_values_that_violate_the_transaction_model(batch_api, values):
    draft = {
        "action": "check",
        "date": "2026-11-02",
        "amount": "-10.00",
        "description": "Synthetic charge",
        **values,
    }
    payload = {"id": str(uuid4()), "account_id": batch_api.account(), "transactions": [draft]}
    response = batch_api.post(payload)
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == {"code": "invalid_payflow_amounts", "movement_number": 1}
    assert database_counts() == (0, 0, 0, 0)


def test_should_check_for_an_unlinked_payflow_duplicate_by_full_net_cost(batch_api):
    draft = {
        "action": "check",
        "date": "2026-11-02",
        "amount": "-10.00",
        "description": "Synthetic charge",
        "payflow_role": "expense",
        "payflow_gross_amount": "19.00",
        "payflow_full_net_amount": "11.00",
    }
    payload = {
        "id": str(uuid4()),
        "account_id": batch_api.account(),
        "transactions": [draft],
        "dry_run": False,
    }
    assert batch_api.post(payload).status_code == 200
    draft["amount"] = "-8.00"
    payload["id"] = str(uuid4())
    duplicate = batch_api.post(payload)
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"]["code"] == "possible_duplicate"
    assert database_counts() == (1, 0, 0, 1)


def test_should_log_only_database_error_metadata_when_a_batch_is_unavailable(
    batch_api, monkeypatch, caplog
):
    from sqlalchemy.exc import OperationalError

    from app.api.routes import agent_batches

    class TestConnectionFailure(Exception):
        sqlstate = "08006"

    def unavailable(*_args):
        raise OperationalError(
            "TEST_PRIVATE_SQL", {"input": "TEST_PRIVATE_PARAMETER"}, TestConnectionFailure()
        )

    monkeypatch.setattr(agent_batches, "apply_batch", unavailable)
    response = batch_api.post(make_batch(batch_api))
    assert response.status_code == 503
    assert "class=TestConnectionFailure sqlstate=08006" in caplog.text
    for private_marker in ("TEST_PRIVATE_SQL", "TEST_PRIVATE_PARAMETER"):
        assert private_marker not in caplog.text
        assert private_marker not in response.text


def test_should_reject_an_incomplete_statement_when_an_orphaned_line_is_omitted(batch_api, client):
    payload = make_batch(batch_api)
    result = batch_api.post(payload)
    movement = result.json()["summary"]["bank_lines"][0]["transaction_id"]
    assert (
        client.delete(f"/api/v1/transactions/{movement}", headers=batch_api.session).status_code
        == 204
    )

    payload["id"] = str(uuid4())
    payload["statement"]["closing_balance"] = "1007.00"
    payload["bank_lines"] = [
        {
            "ref": "b",
            "date": "2026-11-03",
            "amount": "7.00",
            "description": "Synthetic credit",
        }
    ]
    payload["transactions"][0].update(amount="7.00", date="2026-11-03", line_refs=["b"])
    response = batch_api.post(payload)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "statement_missing_known_lines"
    assert database_counts() == (0, 1, 0, 1)


def test_should_reject_transfer_pairing_when_the_source_bank_line_is_known(batch_api):
    payload = make_batch(batch_api)
    assert batch_api.post(payload).status_code == 200
    destination = batch_api.account("Synthetic destination")
    opposite = batch_api.transaction(destination, "10.00")
    payload["id"] = str(uuid4())
    payload["transactions"][0].update(
        transfer_account_id=destination,
        transfer_transaction_id=opposite,
    )
    response = batch_api.post(payload)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "transfer_source_already_booked"
    assert database_counts() == (2, 1, 0, 1)


def test_should_warn_about_a_closing_gap_when_a_bank_line_is_ignored(batch_api):
    payload = make_batch(batch_api)
    payload["statement"].update(opening_balance="0.00", closing_balance="-10.00")
    payload["transactions"] = []
    payload["ignored_lines"] = [{"ref": "a", "reason": "Synthetic ignored debit"}]
    result = batch_api.post(payload)
    assert result.status_code == 200, result.text
    summary = result.json()["summary"]
    assert summary["reconciliation"]["closing_gap_after"] == "10.00"
    assert any("Closing balance gap" in note for note in summary["warnings"])


@pytest.mark.parametrize("kind", ["wrong_amount", "payflow"])
def test_should_reject_transfer_pairing_when_the_opposite_leg_is_ineligible(batch_api, kind):
    payload = make_batch(batch_api)
    destination = batch_api.account("Synthetic destination")
    opposite = batch_api.transaction(destination, "11.00" if kind == "wrong_amount" else "10.00")
    if kind == "payflow":
        with TestingSessionLocal() as db:
            row = db.scalars(select(Transaction)).one()
            row.payflow_role = "settlement"
            db.commit()
    payload["transactions"][0].update(
        transfer_account_id=destination,
        transfer_transaction_id=opposite,
    )

    response = batch_api.post(payload)
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    if kind == "payflow":
        assert detail["code"] == "payflow_read_only"
    else:
        assert "opposite amount" in detail["message"]
    assert database_counts() == (1, 0, 0, 0)


def test_legacy_budget_batch_defaults_only_an_omitted_year_to_2026(batch_api):
    draft = {"category_id": batch_api.category(), "currency": "EUR", "amount": "5.00"}
    for year in (None, "2026", True, 1999, 2101):
        invalid = {"id": str(uuid4()), "budgets": [{**draft, "year": year}]}
        assert batch_api.post(invalid).status_code == 422
    payload = {"id": str(uuid4()), "budgets": [draft]}
    for dry_run in (True, False):
        response = batch_api.post({**payload, "dry_run": dry_run})
        assert response.status_code == 200, response.text
        assert response.json()["summary"]["budgets"][0]["year"] == 2026
        with TestingSessionLocal() as db:
            assert list(db.scalars(select(Budget.year))) == ([] if dry_run else [2026])


def test_preserve_legacy_budget_digest_and_distinguish_explicit_years(batch_api):
    # Recorded by the preceding server using this exact synthetic request.
    draft = {"category_id": str(UUID(int=2)), "currency": "EUR", "amount": "5.00"}
    payload = {"id": str(UUID(int=4)), "dry_run": False, "budgets": [draft]}
    assert _payload_hash(AgentBatchRequest.model_validate(payload)) == (
        "55f599a832227774e9cc27aa6c3d86d8e2ad692693ee3f8d74b55f4da06add9d"
    )

    draft["category_id"] = batch_api.category()
    first = batch_api.post(payload)
    assert first.status_code == 200
    assert batch_api.post(payload).json() == first.json()
    for change in ({"year": 2026}, {"year": 2027}, {"amount": "6.00"}):
        assert batch_api.post({**payload, "budgets": [{**draft, **change}]}).status_code == 409
    assert database_counts() == (0, 0, 1, 1)


def test_batch_simulation_and_undo_distinguish_budget_years(batch_api):
    draft = {"category_id": batch_api.category(), "currency": "EUR", "amount": "10.00"}
    payload = {"id": str(uuid4()), "budgets": [{**draft, "year": year} for year in (2026, 2027)]}
    preview = batch_api.post(payload).json()["summary"]["budgets"]
    assert [row["year"] for row in preview] == [2026, 2027]
    assert database_counts() == (0, 0, 0, 0)
    assert batch_api.post({**payload, "dry_run": False}).status_code == 200
    edit = {
        "id": str(uuid4()),
        "dry_run": False,
        "budgets": [{**draft, "year": 2027, "amount": "15.00"}],
    }
    assert batch_api.post(edit).status_code == 200
    with TestingSessionLocal() as db:
        assert {b.year: b.amount for b in db.scalars(select(Budget))} == {2026: 10, 2027: 15}
    assert batch_api.undo(edit["id"]).json()["restored_budgets"] == 1
    with TestingSessionLocal() as db:
        assert {b.year: b.amount for b in db.scalars(select(Budget))} == {2026: 10, 2027: 10}


@pytest.mark.parametrize("edited", [False, True])
def test_legacy_undo_only_restores_an_unchanged_2026_budget(batch_api, client, edited):
    category = batch_api.category()
    url = "/api/v1/budgets"
    draft = {"category_id": category, "year": 2026, "currency": "EUR", "amount": "100.00"}
    original = client.post(url, headers=batch_api.session, json=draft).json()
    payload = {"id": str(uuid4()), "dry_run": False, "budgets": [{**draft, "amount": "200.00"}]}
    assert batch_api.post(payload).status_code == 200
    # Recreate the persisted pre-migration audit format and a migrated historical copy.
    with TestingSessionLocal() as db:
        batch = db.scalars(select(AgentBatch)).one()
        summary = deepcopy(batch.summary)
        summary["budgets"][0].pop("year")
        batch.summary = summary
        changes = deepcopy(batch.changes)
        for snapshot in ("before", "after"):
            changes["rows"][0][snapshot].pop("year")
        batch.changes = changes
        db.commit()
    assert (
        client.post(
            url, headers=batch_api.session, json={**draft, "year": 2025, "amount": "200.00"}
        ).status_code
        == 201
    )
    summary = batch_api.get(payload["id"]).json()["summary"]
    assert summary["budgets"][0]["year"] == 2026
    assert "2026" in summary["warnings"][0] and "2000 a 2025" in summary["warnings"][0]
    if edited:
        assert (
            client.patch(
                f"{url}/{original['id']}",
                headers=batch_api.session,
                json={"year": 2026, "amount": "300.00"},
            ).status_code
            == 200
        )
    for dry_run in (True, False):
        response = batch_api.undo(payload["id"], dry_run=dry_run)
        if edited:
            assert response.status_code == 409
            assert response.json()["detail"]["code"] == "undo_conflict"
        else:
            assert response.json()["restored_budgets"] == 1
        expected = 300 if edited else (200 if dry_run else 100)
        with TestingSessionLocal() as db:
            assert {b.year: b.amount for b in db.scalars(select(Budget))} == {
                2025: 200,
                2026: expected,
            }
