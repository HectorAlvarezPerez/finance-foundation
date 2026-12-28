from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from conftest import TestingSessionLocal

from app.models.transaction import Transaction


def _create_account(client, user_id, name: str) -> str:
    response = client.post(
        "/api/v1/accounts",
        headers={"X-User-Id": str(user_id)},
        json={"name": name, "type": "checking", "currency": "EUR"},
    )
    assert response.status_code == 201
    return response.json()["id"]


def _create_category(client, user_id, name: str, category_type: str) -> str:
    response = client.post(
        "/api/v1/categories",
        headers={"X-User-Id": str(user_id)},
        json={"name": name, "type": category_type, "color": "#2563eb", "icon": "wallet"},
    )
    assert response.status_code == 201
    return response.json()["id"]


def _insert_tagged_transaction(
    *,
    user_id: uuid.UUID,
    account_id: str,
    category_id: str,
    amount: str,
    role: str,
    gross: str | None = None,
    full_net: str | None = None,
    transaction_date: date = date(2025, 4, 8),
    description: str = "Payflow test",
) -> uuid.UUID:
    transaction_id = uuid.uuid4()
    transaction = Transaction(
        id=transaction_id,
        user_id=user_id,
        account_id=uuid.UUID(account_id),
        category_id=uuid.UUID(category_id),
        date=transaction_date,
        amount=Decimal(amount),
        currency="EUR",
        description=description,
        notes=None,
    )
    transaction.payflow_role = role
    transaction.payflow_gross_amount = Decimal(gross) if gross is not None else None
    transaction.payflow_full_net_amount = Decimal(full_net) if full_net is not None else None
    with TestingSessionLocal() as session:
        session.add(transaction)
        session.commit()
    return transaction_id


def test_should_expose_analytics_when_reading_a_payflow_expense(client, user_id) -> None:
    account_id = _create_account(client, user_id, "Payflow")
    category_id = _create_category(client, user_id, "Restaurantes", "expense")
    transaction_id = _insert_tagged_transaction(
        user_id=user_id,
        account_id=account_id,
        category_id=category_id,
        amount="-11.00",
        role="expense",
        gross="30.00",
        full_net="18.00",
        description="Synthetic cafe purchase",
    )

    response = client.get(
        f"/api/v1/transactions/{transaction_id}",
        headers={"X-User-Id": str(user_id)},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["amount"] == "-11.00"
    assert payload["payflow_role"] == "expense"
    assert payload["payflow_gross_amount"] == "30.00"
    assert payload["payflow_full_net_amount"] == "18.00"
    assert payload["payflow_savings_amount"] == "12.00"
    assert payload["payflow_reimbursement_amount"] == "7.00"


def test_should_allow_edits_when_the_transaction_has_no_payflow_role(client, user_id) -> None:
    account_id = _create_account(client, user_id, "Ordinary")
    created = client.post(
        "/api/v1/transactions",
        headers={"X-User-Id": str(user_id)},
        json={
            "account_id": account_id,
            "category_id": None,
            "date": "2025-04-11",
            "amount": "-9.50",
            "currency": "EUR",
            "description": "Ordinary expense",
        },
    )
    assert created.status_code == 201
    transaction_id = created.json()["id"]
    assert {
        key: created.json()[key]
        for key in (
            "payflow_role",
            "payflow_gross_amount",
            "payflow_full_net_amount",
            "payflow_savings_amount",
            "payflow_reimbursement_amount",
        )
    } == {
        "payflow_role": None,
        "payflow_gross_amount": None,
        "payflow_full_net_amount": None,
        "payflow_savings_amount": None,
        "payflow_reimbursement_amount": None,
    }

    updated = client.patch(
        f"/api/v1/transactions/{transaction_id}",
        headers={"X-User-Id": str(user_id)},
        json={"description": "Updated ordinary expense"},
    )
    assert updated.status_code == 200
    assert updated.json()["description"] == "Updated ordinary expense"
    deleted = client.delete(
        f"/api/v1/transactions/{transaction_id}",
        headers={"X-User-Id": str(user_id)},
    )
    assert deleted.status_code == 204


def test_should_omit_expense_metrics_when_reading_a_payflow_settlement(client, user_id) -> None:
    account_id = _create_account(client, user_id, "Payflow")
    category_id = _create_category(client, user_id, "Nómina", "income")
    transaction_id = _insert_tagged_transaction(
        user_id=user_id,
        account_id=account_id,
        category_id=category_id,
        amount="24.00",
        role="settlement",
        description="Synthetic settlement",
    )

    payload = client.get(
        f"/api/v1/transactions/{transaction_id}",
        headers={"X-User-Id": str(user_id)},
    ).json()

    assert payload["payflow_role"] == "settlement"
    assert payload["payflow_gross_amount"] is None
    assert payload["payflow_full_net_amount"] is None
    assert payload["payflow_savings_amount"] is None
    assert payload["payflow_reimbursement_amount"] is None


def test_should_reject_edits_and_deletes_when_a_transaction_is_tagged(client, user_id) -> None:
    account_id = _create_account(client, user_id, "Payflow")
    expense_category_id = _create_category(client, user_id, "Restaurantes", "expense")
    income_category_id = _create_category(client, user_id, "Nómina", "income")
    ids = [
        _insert_tagged_transaction(
            user_id=user_id,
            account_id=account_id,
            category_id=expense_category_id,
            amount="-11.00",
            role="expense",
            gross="30.00",
            full_net="18.00",
        ),
        _insert_tagged_transaction(
            user_id=user_id,
            account_id=account_id,
            category_id=income_category_id,
            amount="24.00",
            role="settlement",
        ),
    ]

    for transaction_id in ids:
        patched = client.patch(
            f"/api/v1/transactions/{transaction_id}",
            headers={"X-User-Id": str(user_id)},
            json={"notes": "must not change"},
        )
        deleted = client.delete(
            f"/api/v1/transactions/{transaction_id}",
            headers={"X-User-Id": str(user_id)},
        )
        assert patched.status_code == 409
        assert deleted.status_code == 409
        assert patched.json()["detail"] == "Payflow history is read-only"
        assert deleted.json()["detail"] == "Payflow history is read-only"


def test_should_preserve_history_when_deleting_a_payflow_account_or_category(
    client, user_id
) -> None:
    headers = {"X-User-Id": str(user_id)}
    account_id = _create_account(client, user_id, "Payflow")
    category_id = _create_category(client, user_id, "Restaurantes", "expense")
    transaction_id = _insert_tagged_transaction(
        user_id=user_id,
        account_id=account_id,
        category_id=category_id,
        amount="-11.00",
        role="expense",
        gross="30.00",
        full_net="18.00",
    )
    summary_before = client.get(
        "/api/v1/insights/summary?month_key=2025-04",
        headers=headers,
    ).json()
    transaction_before = client.get(
        f"/api/v1/transactions/{transaction_id}",
        headers=headers,
    ).json()

    account_delete = client.delete(f"/api/v1/accounts/{account_id}", headers=headers)
    category_delete = client.delete(f"/api/v1/categories/{category_id}", headers=headers)

    assert account_delete.status_code == 409
    assert account_delete.json()["detail"] == "Payflow history is read-only"
    assert category_delete.status_code == 409
    assert category_delete.json()["detail"] == "Payflow history is read-only"
    assert client.get(f"/api/v1/transactions/{transaction_id}", headers=headers).json() == (
        transaction_before
    )
    assert (
        client.get(
            "/api/v1/insights/summary?month_key=2025-04",
            headers=headers,
        ).json()
        == summary_before
    )


def test_should_use_personal_amounts_for_totals_when_payflow_metrics_are_present(
    client, user_id
) -> None:
    headers = {"X-User-Id": str(user_id)}
    payflow_account_id = _create_account(client, user_id, "Payflow")
    unrelated_account_id = _create_account(client, user_id, "Unrelated")
    expense_category_id = _create_category(client, user_id, "Restaurantes", "expense")
    income_category_id = _create_category(client, user_id, "Nómina", "income")

    monthly_rows = {
        "2025-02": ("10.00", [("9.00", "15.00", "10.00")]),
        "2025-03": ("6.00", [("6.00", "10.00", "6.00")]),
        "2025-04": ("60.00", [("11.00", "30.00", "18.00"), ("42.00", "50.00", "42.00")]),
    }
    for month_key, (settlement, expenses) in monthly_rows.items():
        year, month = (int(part) for part in month_key.split("-"))
        _insert_tagged_transaction(
            user_id=user_id,
            account_id=payflow_account_id,
            category_id=income_category_id,
            amount=settlement,
            role="settlement",
            transaction_date=date(year, month, 1),
            description=f"Payflow settlement {month_key}",
        )
        for index, (personal, gross, full_net) in enumerate(expenses, start=2):
            _insert_tagged_transaction(
                user_id=user_id,
                account_id=payflow_account_id,
                category_id=expense_category_id,
                amount=f"-{personal}",
                role="expense",
                gross=gross,
                full_net=full_net,
                transaction_date=date(year, month, index),
                description=f"Payflow expense {month_key} {index}",
            )

    ordinary = client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "account_id": unrelated_account_id,
            "category_id": income_category_id,
            "date": "2025-04-20",
            "amount": "100.00",
            "currency": "EUR",
            "description": "Unrelated income",
        },
    )
    assert ordinary.status_code == 201

    budget = client.post(
        "/api/v1/budgets",
        headers=headers,
        json={
            "year": 2025,
            "category_id": expense_category_id,
            "period_type": "annual",
            "currency": "EUR",
            "amount": "500.00",
        },
    )
    assert budget.status_code == 201

    summary = client.get("/api/v1/insights/summary", headers=headers).json()
    assert summary["income"] == "176.00"
    assert summary["expenses"] == "68.00"
    assert summary["balance"] == "108.00"
    account_totals = {item["name"]: item["total"] for item in summary["account_balances"]}
    assert account_totals == {"Unrelated": "100.00", "Payflow": "8.00"}
    monthly = {item["month_key"]: item for item in summary["monthly_comparison"]}
    assert {key: monthly["2025-02"][key] for key in ("income", "expenses", "net")} == {
        "income": "10.00",
        "expenses": "9.00",
        "net": "1.00",
    }
    assert {key: monthly["2025-03"][key] for key in ("income", "expenses", "net")} == {
        "income": "6.00",
        "expenses": "6.00",
        "net": "0.00",
    }
    assert monthly["2025-04"]["income"] == "160.00"
    assert monthly["2025-04"]["expenses"] == "53.00"
    assert monthly["2025-04"]["net"] == "107.00"

    july = client.get(
        "/api/v1/insights/summary?month_key=2025-04",
        headers=headers,
    ).json()
    assert july["expenses"] == "53.00"
    assert july["expense_categories"][0]["total"] == "53.00"
    assert july["daily_pacing"][-1]["current_month_cumulative"] == "53.00"
    assert july["payflow"] == {
        "gross_consumption": "80.00",
        "full_net_cost": "60.00",
        "savings": "20.00",
        "savings_rate": "25.00",
        "reimbursement": "7.00",
    }
    assert (
        client.get("/api/v1/insights/summary?month_key=2025-05", headers=headers).json()["payflow"]
        is None
    )

    spend = client.get("/api/v1/budgets/spend?year=2025", headers=headers).json()
    assert sum(Decimal(item["spent"]) for item in spend["items"]) == Decimal("68.00")

    net_worth = client.get("/api/v1/insights/net-worth", headers=headers).json()
    assert net_worth["accounts_value"] == "108.00"
    assert net_worth["net_worth"] == "108.00"

    subscriptions = client.get("/api/v1/insights/subscriptions", headers=headers).json()
    assert subscriptions["items"] == []
    assert subscriptions["total_monthly_estimate"] == "0.00"


def test_should_omit_payflow_rate_when_gross_is_zero() -> None:
    from app.services.insights_service import build_payflow_monthly_insight

    insight = build_payflow_monthly_insight(
        gross=Decimal("0.00"),
        full_net=Decimal("0.00"),
        personal=Decimal("0.00"),
    )

    assert insight.gross_consumption == Decimal("0.00")
    assert insight.savings_rate is None
