from copy import deepcopy
from decimal import Decimal
from uuid import uuid4

import pytest
from conftest import TestingSessionLocal
from sqlalchemy import func, select

from app.models.agent import AgentBankLine, AgentBatch
from app.models.budget import Budget
from app.models.transaction import Transaction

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

        def category(self):
            response = client.post(
                "/api/v1/categories",
                headers=self.session,
                json={"name": "Synthetic expense", "type": "expense"},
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
        "budgets": [{"category_id": category, "currency": "GBP", "amount": "180.00"}],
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
    current = client.get(f"/api/v1/budgets/{original_id}", headers=batch_api.headers).json()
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


def test_should_enforce_token_ownership_when_reading_and_undoing_batches(batch_api, agent_headers):
    payload = make_batch(batch_api)
    read = agent_headers(scope="read")
    other_writer = agent_headers()
    assert batch_api.post(payload, headers=batch_api.session).status_code == 401
    assert batch_api.post(payload, headers=read).status_code == 403
    assert batch_api.post(payload).status_code == 200
    assert batch_api.get(payload["id"], headers=read).status_code == 200
    assert batch_api.undo(payload["id"], headers=read).status_code == 403
    assert batch_api.undo(payload["id"], headers=other_writer).status_code == 403
    assert batch_api.post(payload, headers=other_writer).status_code == 409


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
