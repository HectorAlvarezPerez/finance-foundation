from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from zipfile import BadZipFile

from fastapi import HTTPException, UploadFile, status
from openpyxl import load_workbook
from sqlalchemy.orm import Session

from app.models.account import Account
from app.models.category import Category
from app.repositories.account_repository import AccountRepository
from app.repositories.categorization_rule_repository import CategorizationRuleRepository
from app.repositories.category_repository import CategoryRepository
from app.repositories.transaction_repository import TransactionRepository
from app.schemas.transactions import (
    TransactionCreate,
    TransactionImportAnalysisResponse,
    TransactionImportColumnMapping,
    TransactionImportCommitItem,
    TransactionImportCommitRequest,
    TransactionImportCommitResponse,
    TransactionImportDraft,
    TransactionImportPreviewResponse,
    TransactionImportSource,
)
from app.services.categorization_rule_service import match_rule_category

SUPPORTED_IMPORT_TYPES = {"csv", "xlsx", "xlsm", "xltx", "xltm"}
REQUIRED_IMPORT_FIELDS = ("date", "amount", "description")

FIELD_ALIASES = {
    "date": {
        "date",
        "fecha",
        "fechainicio",
        "fechadeinicio",
        "startdate",
        "transactiondate",
        "bookingdate",
        "posteddate",
        "valuedate",
    },
    "amount": {"amount", "importe", "total", "value", "sum", "quantity"},
    "description": {
        "description",
        "descripcion",
        "concept",
        "concepto",
        "merchant",
        "payee",
        "beneficiary",
        "details",
    },
    "category": {"category", "categoria"},
    "notes": {"notes", "note", "nota", "comment", "comments", "memo", "reference"},
}

DESCRIPTION_STOPWORDS = {
    "card",
    "compra",
    "debito",
    "debit",
    "pago",
    "payment",
    "pos",
    "purchase",
    "ref",
    "reference",
    "sepa",
    "tarjeta",
    "transfer",
    "transferencia",
    "trx",
    "visa",
}


@dataclass
class ParsedImportFile:
    source_type: TransactionImportSource
    columns: list[str]
    rows: list[dict[str, str]]


@dataclass
class CategorySuggestion:
    category_id: uuid.UUID
    label: str
    source: str
    confidence: float | None


@dataclass
class CategoryHistoryIndex:
    exact_matches: dict[str, Counter[uuid.UUID]]
    merchant_patterns: dict[str, Counter[uuid.UUID]]


@dataclass(frozen=True)
class TransactionImportFingerprint:
    account_id: uuid.UUID
    date: date
    amount: Decimal
    currency: str
    description: str
    notes: str


class TransactionImportService:
    def __init__(
        self,
        repository: TransactionRepository,
        account_repository: AccountRepository,
        category_repository: CategoryRepository,
        db: Session,
    ) -> None:
        self.repository = repository
        self.account_repository = account_repository
        self.category_repository = category_repository
        self.db = db

    async def analyze_file(self, *, file: UploadFile) -> TransactionImportAnalysisResponse:
        parsed = await self._parse_upload(file)
        return TransactionImportAnalysisResponse(
            source_type=parsed.source_type,
            columns=parsed.columns,
            sample_rows=parsed.rows[:5],
            suggested_mapping=self._suggest_mapping(parsed.columns),
            total_rows=len(parsed.rows),
        )

    async def build_preview(
        self,
        *,
        user_id: uuid.UUID,
        account_id: uuid.UUID,
        file: UploadFile,
        mapping_json: str,
    ) -> TransactionImportPreviewResponse:
        account = self._require_account(user_id=user_id, account_id=account_id)
        parsed = await self._parse_upload(file)

        mapping = self._parse_mapping(mapping_json)
        self._validate_mapping(mapping)

        categories = self.category_repository.list_all_for_user(
            user_id=user_id,
            sort_by="name",
            sort_order="asc",
        )
        category_by_name = {
            self._normalize_column_name(category.name): category for category in categories
        }

        rows = [
            self._build_draft(
                raw_row=raw_row,
                row_number=index + 1,
                account=account,
                mapping=mapping,
                category_by_name=category_by_name,
            )
            for index, raw_row in enumerate(parsed.rows)
        ]
        rows = self._classify_drafts(user_id=user_id, rows=rows, categories=categories)

        return TransactionImportPreviewResponse(
            source_type=parsed.source_type,
            account_id=account.id,
            account_currency=account.currency,
            imported_count=len(rows),
            rows=rows,
        )

    def commit_import(
        self,
        *,
        user_id: uuid.UUID,
        payload: TransactionImportCommitRequest,
    ) -> TransactionImportCommitResponse:
        existing_fingerprints = self._existing_import_fingerprints(
            user_id=user_id,
            items=payload.items,
        )
        seen_fingerprints = set(existing_fingerprints)
        imported_count = 0
        skipped_duplicates = 0
        rules = CategorizationRuleRepository(self.db).list_for_user(user_id=user_id)

        for item in payload.items:
            account = self._require_account(user_id=user_id, account_id=item.account_id)
            resolved_category_id = item.category_id
            if resolved_category_id is None:
                resolved_category_id = match_rule_category(rules, item.description)
            category = self._require_category_if_present(
                user_id=user_id,
                category_id=resolved_category_id,
            )
            if item.currency != account.currency:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Transaction currency must match the selected account currency",
                )
            if category is not None:
                # Category compatibility is intentionally permissive in this v1.
                pass

            fingerprint = self._transaction_fingerprint(
                account_id=item.account_id,
                date_value=item.date,
                amount=item.amount,
                currency=item.currency,
                description=item.description,
                notes=item.notes,
            )
            if fingerprint in seen_fingerprints:
                skipped_duplicates += 1
                continue

            create_payload = TransactionCreate(
                account_id=item.account_id,
                category_id=resolved_category_id,
                date=item.date,
                amount=item.amount,
                currency=item.currency,
                description=item.description,
                notes=item.notes,
            )
            self.repository.create(user_id=user_id, payload=create_payload.model_dump())
            seen_fingerprints.add(fingerprint)
            imported_count += 1

        self.db.commit()
        return TransactionImportCommitResponse(
            imported_count=imported_count,
            skipped_duplicates=skipped_duplicates,
        )

    async def _parse_upload(self, file: UploadFile) -> ParsedImportFile:
        extension = Path(file.filename or "").suffix.lower().lstrip(".")
        if extension not in SUPPORTED_IMPORT_TYPES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Supported import formats are CSV and Excel",
            )

        content = await file.read()
        if not content:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The uploaded file is empty",
            )

        if extension == "csv":
            return self._parse_csv(content)
        return self._parse_excel(content)

    def _parse_csv(self, content: bytes) -> ParsedImportFile:
        text = self._decode_csv_content(content)
        sample = text[:4096]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel

        reader = csv.DictReader(io.StringIO(text), dialect=dialect)
        columns = [
            column.strip() for column in (reader.fieldnames or []) if column and column.strip()
        ]
        rows = []
        for row in reader:
            normalized = {
                key.strip(): (value.strip() if isinstance(value, str) else "")
                for key, value in row.items()
                if key and key.strip()
            }
            if any(value for value in normalized.values()):
                rows.append(normalized)

        return ParsedImportFile(source_type="csv", columns=columns, rows=rows)

    def _parse_excel(self, content: bytes) -> ParsedImportFile:
        try:
            workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        except (BadZipFile, OSError, ValueError) as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The uploaded spreadsheet is not a valid Excel workbook",
            ) from exc
        sheet = workbook.active
        if sheet is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The uploaded spreadsheet does not contain a readable sheet",
            )
        rows_iter = sheet.iter_rows(values_only=True)

        try:
            header_row = next(rows_iter)
        except StopIteration as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The uploaded spreadsheet is empty",
            ) from exc

        columns = [
            str(value).strip() for value in header_row if value is not None and str(value).strip()
        ]
        parsed_rows: list[dict[str, str]] = []
        for raw_row in rows_iter:
            row_map: dict[str, str] = {}
            for index, column in enumerate(columns):
                value = raw_row[index] if index < len(raw_row) else None
                row_map[column] = self._to_cell_string(value)
            if any(value for value in row_map.values()):
                parsed_rows.append(row_map)

        return ParsedImportFile(source_type="excel", columns=columns, rows=parsed_rows)

    def _suggest_mapping(self, columns: list[str]) -> TransactionImportColumnMapping:
        suggestions: dict[str, str | None] = {field: None for field in FIELD_ALIASES}

        for column in columns:
            normalized_column = self._normalize_column_name(column)
            for field, aliases in FIELD_ALIASES.items():
                if suggestions[field] is None and normalized_column in aliases:
                    suggestions[field] = column

        return TransactionImportColumnMapping(**suggestions)

    def _parse_mapping(self, raw_mapping: str) -> TransactionImportColumnMapping:
        try:
            payload = json.loads(raw_mapping)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Import mapping is not valid JSON",
            ) from exc

        try:
            return TransactionImportColumnMapping.model_validate(payload)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Import mapping is invalid",
            ) from exc

    def _validate_mapping(self, mapping: TransactionImportColumnMapping) -> None:
        missing_fields = [field for field in REQUIRED_IMPORT_FIELDS if not getattr(mapping, field)]
        if missing_fields:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Missing required import fields: {', '.join(missing_fields)}",
            )

    def _build_draft(
        self,
        *,
        raw_row: dict[str, str],
        row_number: int,
        account: Account,
        mapping: TransactionImportColumnMapping,
        category_by_name: dict[str, Category],
    ) -> TransactionImportDraft:
        description_raw = self._mapped_value(raw_row, mapping.description)
        notes_raw = self._mapped_value(raw_row, mapping.notes)
        category_raw = self._mapped_value(raw_row, mapping.category)
        raw_date = self._mapped_value(raw_row, mapping.date)

        parsed_date = (
            None
            if self._date_requires_manual_review(raw_date=raw_date, column_name=mapping.date)
            else self._parse_date(raw_date)
        )
        parsed_amount = self._parse_amount(self._mapped_value(raw_row, mapping.amount))

        validation_errors: list[str] = []
        if parsed_date is None:
            validation_errors.append("Review the date")
        if parsed_amount is None:
            validation_errors.append("Review the amount")
        if not description_raw:
            validation_errors.append("Review the description")

        matched_category = (
            category_by_name.get(self._normalize_column_name(category_raw))
            if category_raw
            else None
        )

        return TransactionImportDraft(
            source_row_number=row_number,
            account_id=account.id,
            category_id=matched_category.id if matched_category else None,
            category_label=category_raw or None,
            date=parsed_date,
            amount=parsed_amount,
            currency=account.currency,
            description=description_raw or None,
            notes=notes_raw or None,
            validation_errors=validation_errors,
        )

    def _classify_drafts(
        self,
        *,
        user_id: uuid.UUID,
        rows: list[TransactionImportDraft],
        categories: list[Category],
    ) -> list[TransactionImportDraft]:
        if not rows:
            return rows

        category_map = {category.id: category for category in categories}
        history = self._build_category_history_index(
            user_id=user_id,
            category_map=category_map,
        )

        classified_rows: list[TransactionImportDraft] = []
        for row in rows:
            if row.category_id is not None:
                classified_rows.append(row)
                continue

            suggestion = self._suggest_category_from_history(
                row=row,
                history=history,
                category_map=category_map,
            )
            classified_rows.append(
                self._apply_category_suggestion(row=row, suggestion=suggestion)
                if suggestion is not None
                else row
            )

        return classified_rows

    def _build_category_history_index(
        self,
        *,
        user_id: uuid.UUID,
        category_map: dict[uuid.UUID, Category],
    ) -> CategoryHistoryIndex:
        exact_matches: dict[str, Counter[uuid.UUID]] = defaultdict(Counter)
        merchant_patterns: dict[str, Counter[uuid.UUID]] = defaultdict(Counter)

        transactions = self.repository.list_all_for_user(
            user_id=user_id,
            sort_by="date",
            sort_order="desc",
        )
        for transaction in transactions:
            category_id = transaction.category_id
            if category_id is None or category_id not in category_map:
                continue

            description_key = self._normalize_description_key(transaction.description)
            if description_key:
                exact_matches[description_key][category_id] += 1

            merchant_key = self._merchant_pattern_key(transaction.description)
            if merchant_key:
                merchant_patterns[merchant_key][category_id] += 1

        return CategoryHistoryIndex(
            exact_matches=dict(exact_matches),
            merchant_patterns=dict(merchant_patterns),
        )

    def _suggest_category_from_history(
        self,
        *,
        row: TransactionImportDraft,
        history: CategoryHistoryIndex,
        category_map: dict[uuid.UUID, Category],
    ) -> CategorySuggestion | None:
        description = row.description or ""
        exact_key = self._normalize_description_key(description)
        merchant_key = self._merchant_pattern_key(description)
        allowed_category_ids = self._compatible_category_ids(
            amount=row.amount,
            category_map=category_map,
        )

        suggestion = self._pick_category_from_counter(
            counter=history.exact_matches.get(exact_key),
            category_map=category_map,
            allowed_category_ids=allowed_category_ids,
            min_ratio=0.75,
            source="history",
        )
        if suggestion is not None:
            return suggestion

        return self._pick_category_from_counter(
            counter=history.merchant_patterns.get(merchant_key),
            category_map=category_map,
            allowed_category_ids=allowed_category_ids,
            min_ratio=0.75,
            source="pattern",
        )

    def _pick_category_from_counter(
        self,
        *,
        counter: Counter[uuid.UUID] | None,
        category_map: dict[uuid.UUID, Category],
        allowed_category_ids: set[uuid.UUID],
        min_ratio: float,
        source: str,
    ) -> CategorySuggestion | None:
        if counter is None:
            return None

        compatible_counts = {
            category_id: count
            for category_id, count in counter.items()
            if category_id in allowed_category_ids
        }
        if not compatible_counts:
            return None

        ranked = sorted(
            compatible_counts.items(),
            key=lambda item: (-item[1], str(item[0])),
        )
        top_category_id, top_count = ranked[0]
        if len(ranked) > 1 and ranked[1][1] == top_count:
            return None

        total = sum(compatible_counts.values())
        ratio = top_count / total if total else 0
        if ratio < min_ratio:
            return None

        category = category_map.get(top_category_id)
        if category is None:
            return None

        confidence = round(min(0.99, 0.72 + (ratio * 0.18) + min(total, 4) * 0.03), 2)
        return CategorySuggestion(
            category_id=top_category_id,
            label=category.name,
            source=source,
            confidence=confidence,
        )

    def _compatible_category_ids(
        self,
        *,
        amount: Decimal | None,
        category_map: dict[uuid.UUID, Category],
    ) -> set[uuid.UUID]:
        if amount is None:
            return set(category_map.keys())

        if amount > 0:
            preferred_type = "income"
        elif amount < 0:
            preferred_type = "expense"
        else:
            preferred_type = None

        if preferred_type is None:
            return set(category_map.keys())

        return {
            category_id
            for category_id, category in category_map.items()
            if category.type.value in {preferred_type, "transfer"}
        }

    def _apply_category_suggestion(
        self,
        *,
        row: TransactionImportDraft,
        suggestion: CategorySuggestion,
    ) -> TransactionImportDraft:
        return row.model_copy(
            update={
                "category_id": suggestion.category_id,
                "category_suggestion_label": suggestion.label,
                "category_suggestion_source": suggestion.source,
                "category_suggestion_confidence": suggestion.confidence,
                "category_is_suggested": True,
            }
        )

    def _mapped_value(self, row: dict[str, str], column_name: str | None) -> str:
        if not column_name:
            return ""
        return (row.get(column_name) or "").strip()

    def _parse_date(self, value: str) -> date | None:
        if not value:
            return None

        cleaned = self._normalize_human_date(value.strip())
        for parser in (
            lambda current: date.fromisoformat(current),
            lambda current: datetime.fromisoformat(current.replace("Z", "+00:00")).date(),
            lambda current: datetime.strptime(current, "%d %m %Y").date(),
            lambda current: datetime.strptime(current, "%d/%m/%Y").date(),
            lambda current: datetime.strptime(current, "%d/%m/%Y %H:%M:%S").date(),
            lambda current: datetime.strptime(current, "%d/%m/%Y %H:%M").date(),
            lambda current: datetime.strptime(current, "%m/%d/%Y").date(),
            lambda current: datetime.strptime(current, "%m/%d/%Y %H:%M:%S").date(),
            lambda current: datetime.strptime(current, "%m/%d/%Y %H:%M").date(),
            lambda current: datetime.strptime(current, "%d-%m-%Y").date(),
            lambda current: datetime.strptime(current, "%d-%m-%Y %H:%M:%S").date(),
            lambda current: datetime.strptime(current, "%d-%m-%Y %H:%M").date(),
        ):
            try:
                return parser(cleaned)
            except ValueError:
                continue

        try:
            excel_serial = float(cleaned)
            excel_base = datetime(1899, 12, 30, tzinfo=UTC)
            return (excel_base + timedelta(days=excel_serial)).date()
        except (ValueError, OverflowError):
            return None

    def _date_requires_manual_review(self, *, raw_date: str, column_name: str | None) -> bool:
        if not self._is_ambiguous_slash_date(raw_date):
            return False

        normalized_column = self._normalize_column_name(column_name or "")
        if "fecha" in normalized_column:
            return False

        return normalized_column in {
            "date",
            "startdate",
            "transactiondate",
            "bookingdate",
            "posteddate",
            "valuedate",
        }

    def _is_ambiguous_slash_date(self, value: str) -> bool:
        match = re.fullmatch(
            r"\s*(\d{1,2})/(\d{1,2})/(\d{4})(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?\s*",
            value,
        )
        if match is None:
            return False

        first, second = (int(part) for part in match.groups()[:2])
        return first <= 12 and second <= 12 and first != second

    def _normalize_human_date(self, value: str) -> str:
        normalized = unicodedata.normalize("NFKD", value.strip().lower())
        normalized = "".join(char for char in normalized if not unicodedata.combining(char))
        month_aliases = {
            "ene": "01",
            "enero": "01",
            "feb": "02",
            "febrero": "02",
            "mar": "03",
            "marzo": "03",
            "abr": "04",
            "abril": "04",
            "may": "05",
            "mayo": "05",
            "jun": "06",
            "junio": "06",
            "jul": "07",
            "julio": "07",
            "ago": "08",
            "agosto": "08",
            "sep": "09",
            "sept": "09",
            "septiembre": "09",
            "oct": "10",
            "octubre": "10",
            "nov": "11",
            "noviembre": "11",
            "dic": "12",
            "diciembre": "12",
        }
        match = re.fullmatch(r"(\d{1,2})\s+([a-z]+)\s+(\d{4})", normalized)
        if match:
            day, month_label, year = match.groups()
            month_number = month_aliases.get(month_label)
            if month_number:
                return f"{int(day):02d} {month_number} {year}"
        return value.strip()

    def _parse_amount(self, value: str) -> Decimal | None:
        if not value:
            return None

        cleaned = value.strip().replace(" ", "")
        if "," in cleaned and "." in cleaned:
            if cleaned.rfind(",") > cleaned.rfind("."):
                cleaned = cleaned.replace(".", "").replace(",", ".")
            else:
                cleaned = cleaned.replace(",", "")
        elif "," in cleaned:
            cleaned = cleaned.replace(".", "").replace(",", ".")

        cleaned = cleaned.replace("€", "").replace("$", "").replace("£", "")

        try:
            return Decimal(cleaned)
        except InvalidOperation:
            return None

    def _normalize_column_name(self, value: str) -> str:
        normalized = unicodedata.normalize("NFKD", value.strip().lower())
        return "".join(
            char for char in normalized if char.isalnum() and not unicodedata.combining(char)
        )

    def _decode_csv_content(self, content: bytes) -> str:
        decode_attempts = ("utf-8-sig", "utf-8", "latin-1")
        last_error: UnicodeDecodeError | None = None
        for encoding in decode_attempts:
            try:
                return content.decode(encoding)
            except UnicodeDecodeError as exc:
                last_error = exc

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The uploaded CSV could not be decoded with a supported text encoding",
        ) from last_error

    def _normalize_description_key(self, value: str) -> str:
        normalized = unicodedata.normalize("NFKD", value.strip().lower())
        normalized = "".join(char for char in normalized if not unicodedata.combining(char))
        normalized = re.sub(r"\b\d+(?:[.,/-]\d+)*\b", " ", normalized)
        normalized = re.sub(r"[^a-z0-9]+", " ", normalized)
        tokens = [token for token in normalized.split() if token]
        return " ".join(tokens)

    def _merchant_pattern_key(self, value: str) -> str:
        tokens = [
            token
            for token in self._normalize_description_key(value).split()
            if len(token) > 2 and token not in DESCRIPTION_STOPWORDS
        ]
        if not tokens:
            return ""
        return tokens[0]

    def _to_cell_string(self, value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, datetime):
            return value.date().isoformat()
        if isinstance(value, date):
            return value.isoformat()
        return str(value).strip()

    def _require_account(self, *, user_id: uuid.UUID, account_id: uuid.UUID) -> Account:
        account = self.account_repository.get_for_user(user_id=user_id, account_id=account_id)
        if account is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The selected account does not exist for the current user",
            )
        return account

    def _require_category_if_present(
        self,
        *,
        user_id: uuid.UUID,
        category_id: uuid.UUID | None,
    ) -> Category | None:
        if category_id is None:
            return None

        category = self.category_repository.get_for_user(user_id=user_id, category_id=category_id)
        if category is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The selected category does not exist for the current user",
            )
        return category

    def _existing_import_fingerprints(
        self,
        *,
        user_id: uuid.UUID,
        items: list[TransactionImportCommitItem],
    ) -> set[TransactionImportFingerprint]:
        if not items:
            return set()

        date_from = min(item.date for item in items)
        date_to = max(item.date for item in items)
        account_ids = {item.account_id for item in items}

        fingerprints: set[TransactionImportFingerprint] = set()
        for account_id in account_ids:
            transactions = self.repository.list_all_for_user(
                user_id=user_id,
                account_id=account_id,
                date_from=date_from,
                date_to=date_to,
            )
            for transaction in transactions:
                fingerprints.add(
                    self._transaction_fingerprint(
                        account_id=transaction.account_id,
                        date_value=transaction.date,
                        amount=transaction.amount,
                        currency=transaction.currency,
                        description=transaction.description,
                        notes=transaction.notes,
                    )
                )
        return fingerprints

    def _transaction_fingerprint(
        self,
        *,
        account_id: uuid.UUID,
        date_value: date,
        amount: Decimal,
        currency: str,
        description: str,
        notes: str | None,
    ) -> TransactionImportFingerprint:
        return TransactionImportFingerprint(
            account_id=account_id,
            date=date_value,
            amount=amount,
            currency=currency.strip().upper(),
            description=" ".join(description.split()).casefold(),
            notes=" ".join((notes or "").split()).casefold(),
        )
