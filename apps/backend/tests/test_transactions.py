from io import BytesIO

import pytest
from openpyxl import Workbook


def test_create_and_list_transactions(client, user_id) -> None:
    account_response = client.post(
        "/api/v1/accounts",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Main Account",
            "type": "checking",
            "currency": "EUR",
        },
    )
    assert account_response.status_code == 201
    account_id = account_response.json()["id"]

    category_response = client.post(
        "/api/v1/categories",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Groceries",
            "type": "expense",
            "color": "#22c55e",
            "icon": "shopping-cart",
        },
    )
    assert category_response.status_code == 201
    category_id = category_response.json()["id"]

    transaction_response = client.post(
        "/api/v1/transactions",
        headers={"X-User-Id": str(user_id)},
        json={
            "account_id": account_id,
            "category_id": category_id,
            "date": "2026-03-01",
            "amount": "48.90",
            "currency": "EUR",
            "description": "Weekly groceries",
            "notes": "Local market",
        },
    )

    assert transaction_response.status_code == 201
    created = transaction_response.json()
    assert created["description"] == "Weekly groceries"
    assert created["amount"] == "48.90"

    list_response = client.get(
        "/api/v1/transactions?category_id=" + category_id,
        headers={"X-User-Id": str(user_id)},
    )

    assert list_response.status_code == 200
    payload = list_response.json()
    assert payload["total"] == 1
    assert payload["items"][0]["description"] == "Weekly groceries"


def test_rejects_transaction_when_currency_does_not_match_account(client, user_id) -> None:
    account_response = client.post(
        "/api/v1/accounts",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Savings",
            "type": "savings",
            "currency": "EUR",
        },
    )
    assert account_response.status_code == 201
    account_id = account_response.json()["id"]

    transaction_response = client.post(
        "/api/v1/transactions",
        headers={"X-User-Id": str(user_id)},
        json={
            "account_id": account_id,
            "category_id": None,
            "date": "2026-03-05",
            "amount": "100.00",
            "currency": "USD",
            "description": "Invalid currency test",
            "notes": None,
        },
    )

    assert transaction_response.status_code == 400
    assert (
        transaction_response.json()["detail"]
        == "Transaction currency must match the selected account currency"
    )


def test_filters_transactions_by_search_and_date_range(client, user_id) -> None:
    account_response = client.post(
        "/api/v1/accounts",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Daily Use",
            "type": "checking",
            "currency": "EUR",
        },
    )
    assert account_response.status_code == 201
    account_id = account_response.json()["id"]

    first = client.post(
        "/api/v1/transactions",
        headers={"X-User-Id": str(user_id)},
        json={
            "account_id": account_id,
            "category_id": None,
            "date": "2026-03-10",
            "amount": "12.50",
            "currency": "EUR",
            "description": "Coffee beans",
            "notes": "special roast",
        },
    )
    assert first.status_code == 201

    second = client.post(
        "/api/v1/transactions",
        headers={"X-User-Id": str(user_id)},
        json={
            "account_id": account_id,
            "category_id": None,
            "date": "2026-03-20",
            "amount": "60.00",
            "currency": "EUR",
            "description": "Electric bill",
            "notes": "home services",
        },
    )
    assert second.status_code == 201

    filtered = client.get(
        "/api/v1/transactions?search=coffee&date_from=2026-03-01&date_to=2026-03-15",
        headers={"X-User-Id": str(user_id)},
    )

    assert filtered.status_code == 200
    payload = filtered.json()
    assert payload["total"] == 1
    assert payload["items"][0]["description"] == "Coffee beans"


def test_filters_transactions_by_category_type(client, user_id) -> None:
    account_response = client.post(
        "/api/v1/accounts",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Daily Use",
            "type": "checking",
            "currency": "EUR",
        },
    )
    assert account_response.status_code == 201
    account_id = account_response.json()["id"]

    expense_category_response = client.post(
        "/api/v1/categories",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Groceries",
            "type": "expense",
            "color": "#22c55e",
            "icon": "shopping-cart",
        },
    )
    assert expense_category_response.status_code == 201
    expense_category_id = expense_category_response.json()["id"]

    income_category_response = client.post(
        "/api/v1/categories",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Salary",
            "type": "income",
            "color": "#16a34a",
            "icon": "wallet",
        },
    )
    assert income_category_response.status_code == 201
    income_category_id = income_category_response.json()["id"]

    expense_transaction = client.post(
        "/api/v1/transactions",
        headers={"X-User-Id": str(user_id)},
        json={
            "account_id": account_id,
            "category_id": expense_category_id,
            "date": "2026-03-10",
            "amount": "-24.50",
            "currency": "EUR",
            "description": "Groceries",
            "notes": "Weekly shop",
        },
    )
    assert expense_transaction.status_code == 201

    income_transaction = client.post(
        "/api/v1/transactions",
        headers={"X-User-Id": str(user_id)},
        json={
            "account_id": account_id,
            "category_id": income_category_id,
            "date": "2026-03-15",
            "amount": "2500.00",
            "currency": "EUR",
            "description": "Salary",
            "notes": "Monthly income",
        },
    )
    assert income_transaction.status_code == 201

    expense_filtered = client.get(
        "/api/v1/transactions?category_type=expense",
        headers={"X-User-Id": str(user_id)},
    )

    assert expense_filtered.status_code == 200
    expense_payload = expense_filtered.json()
    assert expense_payload["total"] == 1
    assert expense_payload["items"][0]["description"] == "Groceries"

    income_filtered = client.get(
        "/api/v1/transactions?category_type=income",
        headers={"X-User-Id": str(user_id)},
    )

    assert income_filtered.status_code == 200
    income_payload = income_filtered.json()
    assert income_payload["total"] == 1
    assert income_payload["items"][0]["description"] == "Salary"


def test_analyze_and_commit_transaction_import_from_csv(client, user_id) -> None:
    account_response = client.post(
        "/api/v1/accounts",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Import Account",
            "type": "checking",
            "currency": "EUR",
        },
    )
    assert account_response.status_code == 201
    account_id = account_response.json()["id"]

    category_response = client.post(
        "/api/v1/categories",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Groceries",
            "type": "expense",
            "color": "#22c55e",
            "icon": "shopping-cart",
        },
    )
    assert category_response.status_code == 201
    category_id = category_response.json()["id"]

    csv_content = (
        "Fecha,Importe,Merchant,Categoria,Notas\n"
        "01/03/2026,48.90,Weekly groceries,Groceries,Imported from CSV\n"
        "02/03/2026,12.40,Coffee,,Morning stop\n"
    )

    analyze_response = client.post(
        "/api/v1/transactions/import/analyze",
        files={"file": ("transactions.csv", csv_content, "text/csv")},
        headers={"X-User-Id": str(user_id)},
    )

    assert analyze_response.status_code == 200
    analyze_payload = analyze_response.json()
    assert analyze_payload["source_type"] == "csv"
    assert analyze_payload["total_rows"] == 2
    assert analyze_payload["suggested_mapping"]["date"] == "Fecha"
    assert analyze_payload["suggested_mapping"]["amount"] == "Importe"
    assert analyze_payload["suggested_mapping"]["description"] == "Merchant"

    preview_response = client.post(
        "/api/v1/transactions/import/preview",
        headers={"X-User-Id": str(user_id)},
        files={"file": ("transactions.csv", csv_content, "text/csv")},
        data={
            "account_id": account_id,
            "mapping": (
                '{"date":"Fecha","amount":"Importe","description":"Merchant",'
                '"category":"Categoria","notes":"Notas"}'
            ),
        },
    )

    assert preview_response.status_code == 200
    preview_payload = preview_response.json()
    assert preview_payload["account_id"] == account_id
    assert preview_payload["rows"][0]["category_id"] == category_id
    assert preview_payload["rows"][0]["description"] == "Weekly groceries"
    assert preview_payload["rows"][0]["validation_errors"] == []

    commit_response = client.post(
        "/api/v1/transactions/import/commit",
        headers={"X-User-Id": str(user_id)},
        json={
            "items": [
                {
                    "account_id": account_id,
                    "category_id": category_id,
                    "date": "2026-03-01",
                    "amount": "48.90",
                    "currency": "EUR",
                    "description": "Weekly groceries",
                    "notes": "Imported from CSV",
                    "source_row_number": 1,
                },
                {
                    "account_id": account_id,
                    "category_id": None,
                    "date": "2026-03-02",
                    "amount": "12.40",
                    "currency": "EUR",
                    "description": "Coffee",
                    "notes": "Morning stop",
                    "source_row_number": 2,
                },
            ]
        },
    )

    assert commit_response.status_code == 200
    assert commit_response.json()["imported_count"] == 2
    assert commit_response.json()["skipped_duplicates"] == 0

    list_response = client.get(
        "/api/v1/transactions",
        headers={"X-User-Id": str(user_id)},
    )
    assert list_response.status_code == 200
    assert list_response.json()["total"] == 2


def test_does_not_map_type_column_as_category_suggestion(client, user_id) -> None:
    csv_content = (
        "Tipo,Importe,Merchant,Fecha\nPago con tarjeta,48.90,Weekly groceries,01/03/2026\n"
    )

    analyze_response = client.post(
        "/api/v1/transactions/import/analyze",
        files={"file": ("transactions.csv", csv_content, "text/csv")},
        headers={"X-User-Id": str(user_id)},
    )

    assert analyze_response.status_code == 200
    analyze_payload = analyze_response.json()
    assert analyze_payload["suggested_mapping"]["category"] is None


def test_maps_start_date_and_description_columns_from_bank_like_import(client, user_id) -> None:
    csv_content = (
        "Tipo,Producto,Fecha de inicio,Fecha de finalización,"
        "Descripción,Importe,Comisión,Divisa,State,Saldo\n"
        "Pago con tarjeta,Actual,01/04/2026 13:07:49,02/04/2026 11:45:19,"
        "Botiga Olot,-12.40,0,EUR,booked,1200.00\n"
    )

    analyze_response = client.post(
        "/api/v1/transactions/import/analyze",
        files={"file": ("transactions.csv", csv_content, "text/csv")},
        headers={"X-User-Id": str(user_id)},
    )

    assert analyze_response.status_code == 200
    analyze_payload = analyze_response.json()
    assert analyze_payload["suggested_mapping"]["date"] == "Fecha de inicio"
    assert analyze_payload["suggested_mapping"]["amount"] == "Importe"
    assert analyze_payload["suggested_mapping"]["description"] == "Descripción"
    assert analyze_payload["suggested_mapping"]["category"] is None


def test_preview_parses_bank_like_datetime_date_column(client, user_id) -> None:
    account_response = client.post(
        "/api/v1/accounts",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Import Account",
            "type": "checking",
            "currency": "EUR",
        },
    )
    assert account_response.status_code == 201
    account_id = account_response.json()["id"]

    csv_content = (
        "Tipo,Producto,Fecha de inicio,Fecha de finalización,"
        "Descripción,Importe,Comisión,Divisa,State,Saldo\n"
        "Pago con tarjeta,Actual,01/04/2026 13:07:49,02/04/2026 11:45:19,"
        "Botiga Olot,-12.40,0,EUR,booked,1200.00\n"
    )

    preview_response = client.post(
        "/api/v1/transactions/import/preview",
        headers={"X-User-Id": str(user_id)},
        files={"file": ("transactions.csv", csv_content, "text/csv")},
        data={
            "account_id": account_id,
            "mapping": (
                '{"date":"Fecha de inicio","amount":"Importe",'
                '"description":"Descripción","category":"","notes":""}'
            ),
        },
    )

    assert preview_response.status_code == 200
    preview_payload = preview_response.json()
    assert preview_payload["rows"][0]["date"] == "2026-04-01"
    assert preview_payload["rows"][0]["description"] == "Botiga Olot"
    assert preview_payload["rows"][0]["amount"] == "-12.40"
    assert "Review the date" not in preview_payload["rows"][0]["validation_errors"]


def test_preview_transaction_import_from_excel(client, user_id) -> None:
    account_response = client.post(
        "/api/v1/accounts",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Excel Account",
            "type": "checking",
            "currency": "EUR",
        },
    )
    assert account_response.status_code == 201
    account_id = account_response.json()["id"]

    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(["Date", "Amount", "Description", "Notes"])
    sheet.append(["2026-03-07", "14.75", "Lunch", "Imported from Excel"])
    buffer = BytesIO()
    workbook.save(buffer)
    excel_content = buffer.getvalue()

    preview_response = client.post(
        "/api/v1/transactions/import/preview",
        headers={"X-User-Id": str(user_id)},
        files={
            "file": (
                "transactions.xlsx",
                excel_content,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={
            "account_id": account_id,
            "mapping": (
                '{"date":"Date","amount":"Amount","description":"Description","notes":"Notes"}'
            ),
        },
    )

    assert preview_response.status_code == 200
    preview_payload = preview_response.json()
    assert preview_payload["source_type"] == "excel"
    assert preview_payload["rows"][0]["description"] == "Lunch"
    assert preview_payload["rows"][0]["validation_errors"] == []


def test_analyze_transaction_import_from_semicolon_csv(client, user_id) -> None:
    csv_content = "Fecha;Importe;Merchant\n01/03/2026;-48,90;Cafetería Central\n"

    analyze_response = client.post(
        "/api/v1/transactions/import/analyze",
        files={"file": ("transactions.csv", csv_content, "text/csv")},
        headers={"X-User-Id": str(user_id)},
    )

    assert analyze_response.status_code == 200
    analyze_payload = analyze_response.json()
    assert analyze_payload["source_type"] == "csv"
    assert analyze_payload["columns"] == ["Fecha", "Importe", "Merchant"]
    assert analyze_payload["sample_rows"][0]["Merchant"] == "Cafetería Central"


def test_preview_transaction_import_from_latin1_csv(client, user_id) -> None:
    account_response = client.post(
        "/api/v1/accounts",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Latin1 Account",
            "type": "checking",
            "currency": "EUR",
        },
    )
    assert account_response.status_code == 201
    account_id = account_response.json()["id"]

    csv_content = "Fecha,Importe,Merchant\n01/03/2026,-48.90,Cafetería Núñez\n".encode("latin-1")

    preview_response = client.post(
        "/api/v1/transactions/import/preview",
        headers={"X-User-Id": str(user_id)},
        files={"file": ("transactions.csv", csv_content, "text/csv")},
        data={
            "account_id": account_id,
            "mapping": '{"date":"Fecha","amount":"Importe","description":"Merchant"}',
        },
    )

    assert preview_response.status_code == 200
    preview_payload = preview_response.json()
    assert preview_payload["rows"][0]["description"] == "Cafetería Núñez"
    assert preview_payload["rows"][0]["amount"] == "-48.90"
    assert preview_payload["rows"][0]["validation_errors"] == []


def test_analyze_rejects_corrupted_excel_workbook(client, user_id) -> None:
    analyze_response = client.post(
        "/api/v1/transactions/import/analyze",
        files={
            "file": (
                "transactions.xlsx",
                b"this-is-not-a-real-xlsx",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers={"X-User-Id": str(user_id)},
    )

    assert analyze_response.status_code == 400
    assert (
        analyze_response.json()["detail"]
        == "The uploaded spreadsheet is not a valid Excel workbook"
    )


def test_should_reject_upload_when_format_is_unsupported(client, user_id) -> None:
    response = client.post(
        "/api/v1/transactions/import/analyze",
        headers={"X-User-Id": str(user_id)},
        files={"file": ("statement.pdf", b"%PDF-1.4", "application/pdf")},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Supported import formats are CSV and Excel"


def test_preview_marks_ambiguous_generic_date_for_manual_review(client, user_id) -> None:
    account_response = client.post(
        "/api/v1/accounts",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Ambiguous Date Account",
            "type": "checking",
            "currency": "EUR",
        },
    )
    assert account_response.status_code == 201
    account_id = account_response.json()["id"]

    csv_content = "Date,Amount,Description\n01/02/2025,-48.90,Coffee Shop\n"

    preview_response = client.post(
        "/api/v1/transactions/import/preview",
        headers={"X-User-Id": str(user_id)},
        files={"file": ("transactions.csv", csv_content, "text/csv")},
        data={
            "account_id": account_id,
            "mapping": '{"date":"Date","amount":"Amount","description":"Description"}',
        },
    )

    assert preview_response.status_code == 200
    row = preview_response.json()["rows"][0]
    assert row["date"] is None
    assert "Review the date" in row["validation_errors"]


def test_commit_import_skips_duplicates_within_batch_and_existing_transactions(
    client,
    user_id,
) -> None:
    account_response = client.post(
        "/api/v1/accounts",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Duplicate Guard Account",
            "type": "checking",
            "currency": "EUR",
        },
    )
    assert account_response.status_code == 201
    account_id = account_response.json()["id"]

    existing_transaction = client.post(
        "/api/v1/transactions",
        headers={"X-User-Id": str(user_id)},
        json={
            "account_id": account_id,
            "category_id": None,
            "date": "2026-03-01",
            "amount": "48.90",
            "currency": "EUR",
            "description": "Weekly groceries",
            "notes": "Imported from CSV",
        },
    )
    assert existing_transaction.status_code == 201

    commit_response = client.post(
        "/api/v1/transactions/import/commit",
        headers={"X-User-Id": str(user_id)},
        json={
            "items": [
                {
                    "account_id": account_id,
                    "category_id": None,
                    "date": "2026-03-01",
                    "amount": "48.90",
                    "currency": "EUR",
                    "description": "Weekly groceries",
                    "notes": "Imported from CSV",
                    "source_row_number": 1,
                },
                {
                    "account_id": account_id,
                    "category_id": None,
                    "date": "2026-03-02",
                    "amount": "12.40",
                    "currency": "EUR",
                    "description": "Coffee",
                    "notes": "Morning stop",
                    "source_row_number": 2,
                },
                {
                    "account_id": account_id,
                    "category_id": None,
                    "date": "2026-03-02",
                    "amount": "12.40",
                    "currency": "EUR",
                    "description": "Coffee",
                    "notes": "Morning stop",
                    "source_row_number": 3,
                },
            ]
        },
    )

    assert commit_response.status_code == 200
    assert commit_response.json()["imported_count"] == 1
    assert commit_response.json()["skipped_duplicates"] == 2

    list_response = client.get(
        "/api/v1/transactions",
        headers={"X-User-Id": str(user_id)},
    )
    assert list_response.status_code == 200
    assert list_response.json()["total"] == 2


@pytest.mark.parametrize(
    ("description", "source"),
    [("Mercadona", "history"), ("Mercadona Valencia", "pattern")],
)
def test_should_suggest_category_when_a_merchant_matches_history(
    client,
    user_id,
    description,
    source,
) -> None:
    account_response = client.post(
        "/api/v1/accounts",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "History Account",
            "type": "checking",
            "currency": "EUR",
        },
    )
    assert account_response.status_code == 201
    account_id = account_response.json()["id"]

    groceries_response = client.post(
        "/api/v1/categories",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Groceries",
            "type": "expense",
            "color": "#22c55e",
            "icon": "shopping-cart",
        },
    )
    assert groceries_response.status_code == 201
    groceries_id = groceries_response.json()["id"]

    transaction_response = client.post(
        "/api/v1/transactions",
        headers={"X-User-Id": str(user_id)},
        json={
            "account_id": account_id,
            "category_id": groceries_id,
            "date": "2026-03-10",
            "amount": "-45.20",
            "currency": "EUR",
            "description": "Mercadona",
            "notes": "Compra semanal",
        },
    )
    assert transaction_response.status_code == 201

    csv_content = f"Fecha,Importe,Merchant\n11/03/2026,-12.40,{description}\n"

    preview_response = client.post(
        "/api/v1/transactions/import/preview",
        headers={"X-User-Id": str(user_id)},
        files={"file": ("transactions.csv", csv_content, "text/csv")},
        data={
            "account_id": account_id,
            "mapping": '{"date":"Fecha","amount":"Importe","description":"Merchant"}',
        },
    )

    assert preview_response.status_code == 200
    preview_payload = preview_response.json()
    row = preview_payload["rows"][0]
    assert row["category_id"] == groceries_id
    assert row["category_suggestion_label"] == "Groceries"
    assert row["category_suggestion_source"] == source
    assert row["category_is_suggested"] is True
    assert row["validation_errors"] == []


def test_preview_leaves_category_empty_for_ambiguous_merchant(client, user_id) -> None:
    account_response = client.post(
        "/api/v1/accounts",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Ambiguous Account",
            "type": "checking",
            "currency": "EUR",
        },
    )
    assert account_response.status_code == 201
    account_id = account_response.json()["id"]

    groceries_response = client.post(
        "/api/v1/categories",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Groceries",
            "type": "expense",
            "color": "#22c55e",
            "icon": "shopping-cart",
        },
    )
    assert groceries_response.status_code == 201
    groceries_id = groceries_response.json()["id"]

    leisure_response = client.post(
        "/api/v1/categories",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Leisure",
            "type": "expense",
            "color": "#a855f7",
            "icon": "ticket",
        },
    )
    assert leisure_response.status_code == 201
    leisure_id = leisure_response.json()["id"]

    first_tx = client.post(
        "/api/v1/transactions",
        headers={"X-User-Id": str(user_id)},
        json={
            "account_id": account_id,
            "category_id": groceries_id,
            "date": "2026-03-10",
            "amount": "-20.00",
            "currency": "EUR",
            "description": "Amazon Marketplace",
            "notes": "Casa",
        },
    )
    assert first_tx.status_code == 201

    second_tx = client.post(
        "/api/v1/transactions",
        headers={"X-User-Id": str(user_id)},
        json={
            "account_id": account_id,
            "category_id": leisure_id,
            "date": "2026-03-12",
            "amount": "-30.00",
            "currency": "EUR",
            "description": "Amazon Marketplace",
            "notes": "Ocio",
        },
    )
    assert second_tx.status_code == 201

    csv_content = "Fecha,Importe,Merchant\n13/03/2026,-12.40,Amazon Marketplace\n"

    preview_response = client.post(
        "/api/v1/transactions/import/preview",
        headers={"X-User-Id": str(user_id)},
        files={"file": ("transactions.csv", csv_content, "text/csv")},
        data={
            "account_id": account_id,
            "mapping": '{"date":"Fecha","amount":"Importe","description":"Merchant"}',
        },
    )

    assert preview_response.status_code == 200
    preview_payload = preview_response.json()
    row = preview_payload["rows"][0]
    assert row["category_id"] is None
    assert row["category_suggestion_source"] is None
    assert row["category_suggestion_confidence"] is None
    assert row["category_is_suggested"] is False


def test_preview_leaves_category_empty_when_no_signal_exists(client, user_id) -> None:
    account_response = client.post(
        "/api/v1/accounts",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "No Signal Account",
            "type": "checking",
            "currency": "EUR",
        },
    )
    assert account_response.status_code == 201
    account_id = account_response.json()["id"]

    csv_content = "Fecha,Importe,Merchant\n15/03/2026,-9.90,Unknown Corner Shop\n"

    preview_response = client.post(
        "/api/v1/transactions/import/preview",
        headers={"X-User-Id": str(user_id)},
        files={"file": ("transactions.csv", csv_content, "text/csv")},
        data={
            "account_id": account_id,
            "mapping": '{"date":"Fecha","amount":"Importe","description":"Merchant"}',
        },
    )

    assert preview_response.status_code == 200
    preview_payload = preview_response.json()
    row = preview_payload["rows"][0]
    assert row["category_id"] is None
    assert row["category_suggestion_label"] is None
    assert row["category_suggestion_source"] is None
    assert row["category_suggestion_confidence"] is None
    assert row["category_is_suggested"] is False


def test_should_keep_imported_category_when_history_suggests_another(client, user_id) -> None:
    account_response = client.post(
        "/api/v1/accounts",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Explicit Category Account",
            "type": "checking",
            "currency": "EUR",
        },
    )
    assert account_response.status_code == 201
    account_id = account_response.json()["id"]

    groceries_response = client.post(
        "/api/v1/categories",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Groceries",
            "type": "expense",
            "color": "#22c55e",
            "icon": "shopping-cart",
        },
    )
    assert groceries_response.status_code == 201
    groceries_id = groceries_response.json()["id"]

    travel_response = client.post(
        "/api/v1/categories",
        headers={"X-User-Id": str(user_id)},
        json={
            "name": "Travel",
            "type": "expense",
            "color": "#0ea5e9",
            "icon": "plane",
        },
    )
    assert travel_response.status_code == 201
    travel_id = travel_response.json()["id"]

    transaction_response = client.post(
        "/api/v1/transactions",
        headers={"X-User-Id": str(user_id)},
        json={
            "account_id": account_id,
            "category_id": travel_id,
            "date": "2026-03-10",
            "amount": "-45.20",
            "currency": "EUR",
            "description": "Mercadona",
            "notes": "Viaje previo",
        },
    )
    assert transaction_response.status_code == 201

    csv_content = "Fecha,Importe,Merchant,Categoria\n11/03/2026,-12.40,Mercadona,Groceries\n"

    preview_response = client.post(
        "/api/v1/transactions/import/preview",
        headers={"X-User-Id": str(user_id)},
        files={"file": ("transactions.csv", csv_content, "text/csv")},
        data={
            "account_id": account_id,
            "mapping": (
                '{"date":"Fecha","amount":"Importe","description":"Merchant","category":"Categoria"}'
            ),
        },
    )

    assert preview_response.status_code == 200
    preview_payload = preview_response.json()
    row = preview_payload["rows"][0]
    assert row["category_id"] == groceries_id
    assert row["category_label"] == "Groceries"
    assert row["category_suggestion_source"] is None
    assert row["category_is_suggested"] is False


def _make_account(client, user_id, name: str, currency: str = "EUR") -> str:
    response = client.post(
        "/api/v1/accounts",
        headers={"X-User-Id": str(user_id)},
        json={"name": name, "bank_name": "Bank", "type": "checking", "currency": currency},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_create_transfer_links_two_legs(client, user_id) -> None:
    headers = {"X-User-Id": str(user_id)}
    src = _make_account(client, user_id, "Origen")
    dst = _make_account(client, user_id, "Destino")

    response = client.post(
        "/api/v1/transactions/transfer",
        headers=headers,
        json={
            "from_account_id": src,
            "to_account_id": dst,
            "date": "2026-03-10",
            "amount": "200.00",
            "description": "Traspaso a ahorro",
        },
    )
    assert response.status_code == 201, response.text
    legs = response.json()["transactions"]
    assert len(legs) == 2
    group_ids = {leg["transfer_group_id"] for leg in legs}
    assert len(group_ids) == 1 and None not in group_ids
    amounts = sorted(leg["amount"] for leg in legs)
    assert amounts == ["-200.00", "200.00"]

    listed = client.get("/api/v1/transactions", headers=headers).json()
    assert listed["total"] == 2

    # Transfers must not count as income or expenses.
    summary = client.get("/api/v1/insights/summary", headers=headers).json()
    assert summary["income"] == "0.00"
    assert summary["expenses"] == "0.00"


def test_deleting_one_transfer_leg_removes_both(client, user_id) -> None:
    headers = {"X-User-Id": str(user_id)}
    src = _make_account(client, user_id, "A")
    dst = _make_account(client, user_id, "B")
    legs = client.post(
        "/api/v1/transactions/transfer",
        headers=headers,
        json={
            "from_account_id": src,
            "to_account_id": dst,
            "date": "2026-03-10",
            "amount": "50.00",
            "description": "mov",
        },
    ).json()["transactions"]

    deleted = client.delete(f"/api/v1/transactions/{legs[0]['id']}", headers=headers)
    assert deleted.status_code == 204
    assert client.get("/api/v1/transactions", headers=headers).json()["total"] == 0


def test_transfer_rejects_same_account_and_cross_currency(client, user_id) -> None:
    headers = {"X-User-Id": str(user_id)}
    eur = _make_account(client, user_id, "EUR acct", "EUR")
    usd = _make_account(client, user_id, "USD acct", "USD")

    same = client.post(
        "/api/v1/transactions/transfer",
        headers=headers,
        json={
            "from_account_id": eur,
            "to_account_id": eur,
            "date": "2026-03-10",
            "amount": "10.00",
            "description": "x",
        },
    )
    assert same.status_code == 400

    cross = client.post(
        "/api/v1/transactions/transfer",
        headers=headers,
        json={
            "from_account_id": eur,
            "to_account_id": usd,
            "date": "2026-03-10",
            "amount": "10.00",
            "description": "x",
        },
    )
    assert cross.status_code == 400


@pytest.fixture
def editable_transfer(client, user_id):
    headers = {"X-User-Id": str(user_id)}
    source = _make_account(client, user_id, "Synthetic origin")
    target = _make_account(client, user_id, "Synthetic destination")
    response = client.post(
        "/api/v1/transactions/transfer",
        headers=headers,
        json={
            "from_account_id": source,
            "to_account_id": target,
            "date": "2025-03-10",
            "amount": "10.00",
            "description": "Synthetic transfer",
        },
    )
    assert response.status_code == 201
    outgoing, incoming = response.json()["transactions"]
    return headers, outgoing, incoming


@pytest.mark.parametrize(
    "field, value",
    [
        ("amount", "50.00"),
        ("amount", "-10.00"),
        ("date", "2025-03-11"),
        ("currency", "USD"),
        ("account_id", None),
    ],
)
def test_should_preserve_transfer_legs_when_one_leg_changes_financial_fields(
    client, editable_transfer, field, value
):
    headers, outgoing, incoming = editable_transfer
    response = client.patch(
        f"/api/v1/transactions/{incoming['id']}",
        headers=headers,
        json={field: outgoing["account_id"] if field == "account_id" else value},
    )
    assert response.status_code == 409, response.text
    for leg in (outgoing, incoming):
        assert client.get(f"/api/v1/transactions/{leg['id']}", headers=headers).json() == leg


def test_should_allow_metadata_edits_when_the_transfer_values_stay_intact(
    client, editable_transfer
):
    headers, outgoing, incoming = editable_transfer
    response = client.patch(
        f"/api/v1/transactions/{incoming['id']}",
        headers=headers,
        json={
            **{field: incoming[field] for field in ("account_id", "amount", "currency", "date")},
            "notes": "Synthetic note",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["notes"] == "Synthetic note"
    assert client.get(f"/api/v1/transactions/{outgoing['id']}", headers=headers).json() == outgoing


@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
def test_should_protect_a_transfer_when_the_opposite_leg_is_payflow(
    client, editable_transfer, method
):
    from uuid import UUID

    from conftest import TestingSessionLocal

    from app.models.transaction import Transaction

    headers, outgoing, incoming = editable_transfer
    with TestingSessionLocal() as db:
        row = db.get(Transaction, UUID(incoming["id"]))
        assert row is not None
        row.payflow_role = "settlement"
        db.commit()

    kwargs = {"json": {"notes": "Synthetic note"}} if method == "PATCH" else {}
    response = client.request(
        method, f"/api/v1/transactions/{outgoing['id']}", headers=headers, **kwargs
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == "Payflow history is read-only"
    assert client.get("/api/v1/transactions", headers=headers).json()["total"] == 2
