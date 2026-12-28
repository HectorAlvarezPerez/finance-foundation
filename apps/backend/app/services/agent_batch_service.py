import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.agent_auth import AgentActor
from app.core.agent_tokens import as_utc
from app.models.account import Account
from app.models.agent import AgentBankLine, AgentBatch, AgentToken
from app.models.budget import Budget
from app.models.category import Category
from app.models.enums import BudgetPeriodType, CategoryType
from app.models.settings import Settings
from app.models.transaction import Transaction
from app.repositories.budget_repository import BudgetRepository
from app.repositories.categorization_rule_repository import CategorizationRuleRepository
from app.repositories.transaction_repository import TransactionRepository
from app.repositories.user_repository import UserRepository
from app.schemas.agent_batches import (
    Adjustment,
    AdjustmentResult,
    AgentBatchRequest,
    AgentBatchResponse,
    AttachMovement,
    BatchSource,
    BatchSummary,
    BudgetResult,
    LinkMovement,
    NewMovement,
    Reconciliation,
    Statement,
)
from app.schemas.transactions import TransactionRead
from app.services.agent_batch_lines import BatchLines
from app.services.categorization_rule_service import match_rule_category

ZERO = Decimal("0.00")
TRANSFER_MATCH_DAYS = 14
PAYFLOW_FIELDS = {"payflow_role", "payflow_gross_amount", "payflow_full_net_amount"}
# Revision 893e654a2e8b preserves either name from the installed Payflow schema.
PAYFLOW_CHECK_NAMES = {
    "ck_transactions_payflow_state",
    "ck_transactions_ck_transactions_payflow_state",
}
Change = dict[str, Any]


def _payload_hash(payload: AgentBatchRequest) -> str:
    data = payload.model_dump(mode="json", exclude={"dry_run"})
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def snapshot(row: Transaction | Budget) -> dict[str, Any]:
    values = {
        "id": str(row.id),
        "category_id": str(row.category_id) if row.category_id else None,
        "amount": str(row.amount),
        "currency": row.currency,
        "created_at": as_utc(row.created_at).isoformat(),
        "updated_at": as_utc(row.updated_at).isoformat(),
    }
    if isinstance(row, Budget):
        return {**values, "period_type": row.period_type.value}
    return {
        **values,
        "account_id": str(row.account_id),
        "date": row.date.isoformat(),
        "description": row.description,
        "notes": row.notes,
        "transfer_group_id": str(row.transfer_group_id) if row.transfer_group_id else None,
        "payflow_role": row.payflow_role,
        "payflow_gross_amount": (
            str(row.payflow_gross_amount) if row.payflow_gross_amount is not None else None
        ),
        "payflow_full_net_amount": (
            str(row.payflow_full_net_amount) if row.payflow_full_net_amount is not None else None
        ),
    }


def require_mutable_movement(row: Transaction) -> None:
    if row.payflow_role is not None:
        raise HTTPException(
            409, {"code": "payflow_read_only", "message": "Payflow history is read-only"}
        )


def _batch_response(batch: AgentBatch) -> AgentBatchResponse:
    summary = BatchSummary.model_validate(batch.summary)
    if batch.undone_at is None and any(
        "year" not in budget for budget in batch.summary.get("budgets", [])
    ):
        summary.warnings.append(
            "Lote anterior a la migración. Al deshacerlo, solo se revierten los presupuestos "
            "originales de 2026. Las copias independientes de 2000 a 2025 se conservan."
        )
    return AgentBatchResponse(
        id=batch.id,
        state="undone" if batch.undone_at is not None else "committed",
        source=BatchSource.model_validate(batch.source) if batch.source is not None else None,
        created_at=as_utc(batch.created_at),
        undone_at=as_utc(batch.undone_at) if batch.undone_at is not None else None,
        summary=summary,
    )


def find_batch(db: Session, user_id: UUID, batch_id: UUID) -> AgentBatch:
    batch = db.scalar(
        select(AgentBatch)
        .join(AgentToken, AgentBatch.token_id == AgentToken.id)
        .where(AgentBatch.id == batch_id, AgentToken.user_id == user_id)
    )
    if batch is None:
        raise HTTPException(404, "Batch not found")
    return batch


def read_batch(db: Session, actor: AgentActor, batch_id: UUID) -> AgentBatchResponse:
    return _batch_response(find_batch(db, actor.user_id, batch_id))


def apply_batch(db: Session, actor: AgentActor, payload: AgentBatchRequest) -> AgentBatchResponse:
    UserRepository(db).lock_for_write(user_id=actor.user_id)
    digest = _payload_hash(payload)
    previous = db.get(AgentBatch, payload.id)
    if previous is not None:
        if previous.token_id != actor.token_id or previous.payload_hash != digest:
            raise HTTPException(409, "Batch ID already exists with different content or owner")
        if previous.undone_at is not None:
            raise HTTPException(409, "Batch was undone; use a new ID")
        result = _batch_response(previous)
        db.rollback()
        return result

    BatchLines.validate_assignments(payload)
    batch = AgentBatch(
        id=payload.id,
        token_id=actor.token_id,
        payload_hash=digest,
        source=payload.source.model_dump(mode="json") if payload.source is not None else None,
        summary={},
        changes={},
        created_at=datetime.now(UTC),
    )
    db.add(batch)
    db.flush()
    applied = BatchApplication(db, actor.user_id, payload)
    applied.run()
    batch.summary = applied.summary.model_dump(mode="json")
    # Distinguish new 2026 writes from summaries predating the migration.
    for budget in batch.summary["budgets"]:
        budget["year"] = 2026
    batch.changes = {
        "rows": applied.changes,
        "bank_line_count": sum(line.status != "known" for line in applied.summary.bank_lines),
        "reassigned_lines": applied.reassigned_lines,
    }

    if payload.dry_run:
        db.rollback()
        return AgentBatchResponse(
            id=payload.id, state="dry_run", source=payload.source, summary=applied.summary
        )
    result = _batch_response(batch)
    db.commit()
    return result


class BatchApplication:
    def __init__(self, db: Session, user_id: UUID, payload: AgentBatchRequest) -> None:
        self.db = db
        self.user_id = user_id
        self.payload = payload
        self.movements = TransactionRepository(db)
        self.budgets = BudgetRepository(db)
        self.summary = BatchSummary()
        self.changes: list[Change] = []
        self.reassigned_lines: dict[str, str] = {}
        self._changed_targets: set[UUID] = set()

    def run(self) -> None:
        statement = self.payload.statement
        account_id = self.payload.account_id
        if self.payload.bank_lines and statement is None:
            raise HTTPException(422, "Bank lines require a statement")
        if statement is not None:
            if account_id is not None and account_id != statement.account_id:
                raise HTTPException(422, "Statement account differs from batch account")
            account_id = statement.account_id
        if account_id is not None:
            self._apply_movements(account_id, statement)
        elif self.payload.transactions or self.payload.bank_lines:
            raise HTTPException(422, "Movements and bank lines require an account")
        self._apply_budgets()

    def _apply_movements(self, account_id: UUID, statement: Statement | None) -> None:
        account_ids = {account_id} | {
            movement.transfer_account_id
            for movement in self.payload.transactions
            if isinstance(movement, NewMovement) and movement.transfer_account_id is not None
        }
        accounts = {
            row.id: row
            for row in self.db.scalars(
                select(Account)
                .where(Account.user_id == self.user_id, Account.id.in_(account_ids))
                .order_by(Account.id)
                .with_for_update()
            )
        }
        if accounts.keys() != account_ids:
            raise HTTPException(422, "An account does not exist for the current user")

        account = accounts[account_id]
        self.summary.account_id = account_id
        self.summary.currency = account.currency
        reconciliation = self._reconcile(account, statement) if statement is not None else None
        lines = BatchLines(self.db, self.payload, account)
        if lines.pending:
            self.summary.warnings.append("Review bank lines recovered from a deleted movement")
        for index, movement in enumerate(self.payload.transactions):
            target = None if isinstance(movement, NewMovement) else movement.transaction_id
            raw_total = sum((lines.lines[ref].amount for ref in movement.line_refs), ZERO)
            try:
                if isinstance(movement, (NewMovement, LinkMovement)):
                    adjustment = movement.adjustment if isinstance(movement, NewMovement) else None
                    self._validate_amount(
                        movement.amount, raw_total, adjustment, bool(movement.line_refs)
                    )
                elif movement.line_refs and movement.previous_amount is not None:
                    raise HTTPException(422, "Previous amount is only used for manual corrections")
                known = lines.already_booked(movement.line_refs, target)
                if known:
                    if isinstance(movement, NewMovement):
                        self._validate_known_creation(movement, lines)
                    elif isinstance(movement, AttachMovement):
                        self._validate_known_attachment(movement)
                    continue
                if isinstance(movement, NewMovement):
                    row = self._create_movement(movement, account, accounts, lines)
                    disposition = "created"
                else:
                    row = self._link_or_attach(movement, account, raw_total)
                    disposition = "linked" if isinstance(movement, LinkMovement) else "attached"
            except HTTPException as exc:
                detail = exc.detail if isinstance(exc.detail, dict) else {"message": exc.detail}
                raise HTTPException(
                    exc.status_code, {**detail, "movement_number": index + 1}
                ) from None
            except IntegrityError as exc:
                constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
                if constraint is None:
                    constraint = str(exc.orig).removeprefix("CHECK constraint failed: ")
                if constraint not in PAYFLOW_CHECK_NAMES:
                    raise
                raise HTTPException(
                    422, {"code": "invalid_payflow_amounts", "movement_number": index + 1}
                ) from None
            for ref in movement.line_refs:
                lines.save(ref, disposition, transaction_id=row.id)

        for ignored in self.payload.ignored_lines:
            lines.save(ignored.ref, "ignored", reason=ignored.reason)
        self.db.flush()
        self.reassigned_lines = lines.reassigned

        self.summary.bank_lines = [lines.results[line.ref] for line in self.payload.bank_lines]
        if statement is not None and reconciliation is not None:
            app_open = self._balance(account.id, statement.date_from - timedelta(days=1))
            app_close = self._balance(account.id, statement.date_to)
            opening_gap = app_open - statement.opening_balance
            closing_gap = app_close - statement.closing_balance
            if opening_gap != ZERO:
                self.summary.warnings.append("Opening balance gap remains after this batch")
            if closing_gap - opening_gap != self.summary.adjustment_effect:
                self.summary.warnings.append(
                    "Closing balance gap differs from the opening gap and explained adjustments"
                )
            self.summary.reconciliation = reconciliation.model_copy(
                update={
                    "app_open_after": app_open,
                    "app_close_after": app_close,
                    "opening_gap_after": opening_gap,
                    "closing_gap_after": closing_gap,
                }
            )

    def _reconcile(self, account: Account, statement: Statement) -> Reconciliation:
        if statement.date_from > statement.date_to:
            raise HTTPException(422, "Statement start date is after its end date")
        for index, line in enumerate(self.payload.bank_lines):
            if not statement.date_from <= line.date <= statement.date_to:
                raise HTTPException(
                    422, {"code": "bank_line_outside_statement", "line_number": index + 1}
                )
        for movement in self.payload.transactions:
            if isinstance(movement, NewMovement) and (
                not movement.line_refs
                or not statement.date_from <= movement.date <= statement.date_to
            ):
                raise HTTPException(422, "Statement movements need bank lines and a date in range")
            if isinstance(movement, AttachMovement) and not movement.line_refs:
                raise HTTPException(422, "Statement attachments require bank lines")
        total = sum((line.amount for line in self.payload.bank_lines), ZERO)
        expected = statement.opening_balance + total
        if expected != statement.closing_balance:
            raise HTTPException(
                422,
                {
                    "code": "statement_does_not_balance",
                },
            )

        opening_date = statement.date_from - timedelta(days=1)
        app_open = self._balance(account.id, opening_date)
        app_close = self._balance(account.id, statement.date_to)
        if statement.create_opening_balance:
            if (
                self.db.scalar(
                    select(Transaction.id).where(Transaction.account_id == account.id).limit(1)
                )
                is not None
            ):
                raise HTTPException(409, "Opening balance requires an empty account")
            if statement.opening_balance != ZERO:
                row = self.movements.create(
                    user_id=self.user_id,
                    payload={
                        "account_id": account.id,
                        "date": opening_date,
                        "amount": statement.opening_balance,
                        "currency": account.currency,
                        "description": "Saldo inicial",
                        "batch_id": self.payload.id,
                    },
                )
                self.changes.append({"kind": "transaction", "before": None, "after": snapshot(row)})
                self.summary.created_movements += 1
        return Reconciliation(
            opening_balance=statement.opening_balance,
            closing_balance=statement.closing_balance,
            bank_line_total=total,
            app_open_before=app_open,
            app_open_after=app_open,
            app_close_before=app_close,
            app_close_after=app_close,
            opening_gap_before=app_open - statement.opening_balance,
            opening_gap_after=app_open - statement.opening_balance,
            closing_gap_before=app_close - statement.closing_balance,
            closing_gap_after=app_close - statement.closing_balance,
        )

    def _balance(self, account_id: UUID, through: date) -> Decimal:
        return (
            self.db.scalar(
                select(func.sum(Transaction.amount)).where(
                    Transaction.account_id == account_id, Transaction.date <= through
                )
            )
            or ZERO
        )

    def _create_movement(
        self,
        draft: NewMovement,
        account: Account,
        accounts: dict[UUID, Account],
        lines: BatchLines,
    ) -> Transaction:
        transfer = accounts.get(draft.transfer_account_id) if draft.transfer_account_id else None
        payflow = draft.model_dump(include=PAYFLOW_FIELDS)
        opposite = None
        if transfer is not None and (
            transfer.id == account.id
            or transfer.currency != account.currency
            or draft.category_id is not None
            or draft.adjustment is not None
            or draft.amount == ZERO
            or len(draft.line_refs) > 1
        ):
            raise HTTPException(
                422,
                "Transfers require distinct accounts in one currency, a "
                "nonzero amount, at most one bank line and no category or adjustment",
            )
        if draft.transfer_transaction_id is not None:
            if transfer is None:
                raise HTTPException(422, "An existing transfer leg requires a destination account")
            opposite = self.db.scalar(
                select(Transaction)
                .where(
                    Transaction.id == draft.transfer_transaction_id,
                    Transaction.user_id == self.user_id,
                    Transaction.account_id == transfer.id,
                    Transaction.currency == transfer.currency,
                    Transaction.amount == -draft.amount,
                    Transaction.category_id.is_(None),
                    Transaction.transfer_group_id.is_(None),
                )
                .with_for_update()
            )
            if opposite is None or opposite.id in self._changed_targets:
                raise HTTPException(
                    409,
                    "Destination leg must be unpaired, uncategorized and of the opposite amount",
                )
            require_mutable_movement(opposite)
            self._changed_targets.add(opposite.id)
        if draft.action == "check":
            self._check_legacy_duplicates(
                draft,
                account.id,
                lines,
                transfer.id if transfer is not None and opposite is None else None,
            )

        category_id = draft.category_id
        if transfer is None and category_id is None:
            rules = CategorizationRuleRepository(self.db).list_for_user(user_id=self.user_id)
            category_id = match_rule_category(rules, draft.description)
        category = self._require_category(category_id) if category_id is not None else None
        if (
            draft.payflow_role == "expense"
            and category is not None
            and category.type == CategoryType.TRANSFER
        ):
            raise HTTPException(
                422,
                {
                    "code": "payflow_transfer_category",
                    "message": "A Payflow expense cannot use a transfer category",
                },
            )
        common = {
            "category_id": category_id,
            "date": draft.date,
            "currency": account.currency,
            "description": draft.description,
            "notes": draft.notes,
            "batch_id": self.payload.id,
            "transfer_group_id": uuid4() if transfer is not None else None,
        }
        row = self.movements.create(
            user_id=self.user_id,
            payload={
                **common,
                **payflow,
                "account_id": account.id,
                "amount": draft.amount,
            },
        )
        self.changes.append({"kind": "transaction", "before": None, "after": snapshot(row)})
        if transfer is not None:
            self.summary.created_transfer_legs += 1
            if opposite is None:
                opposite = self.movements.create(
                    user_id=self.user_id,
                    payload={**common, "account_id": transfer.id, "amount": -draft.amount},
                )
                self.changes.append(
                    {"kind": "transaction", "before": None, "after": snapshot(opposite)}
                )
                self.summary.created_transfer_legs += 1
            else:
                before = snapshot(opposite)
                self.movements.update(
                    opposite, payload={"transfer_group_id": row.transfer_group_id}
                )
                self.changes.append(
                    {
                        "kind": "transaction",
                        "before": before,
                        "after": snapshot(opposite),
                        "action": "pair_transfer",
                    }
                )
                self.summary.linked_movements += 1
        else:
            self.summary.created_movements += 1
            self._summarize_movement(row, category, draft.amount)
            self._report_adjustment(row.id, draft.adjustment, previous=ZERO)
            if row.payflow_role is not None:
                self.summary.payflow_movements.append(TransactionRead.model_validate(row))
        return row

    def _check_legacy_duplicates(
        self,
        draft: NewMovement,
        account_id: UUID,
        lines: BatchLines,
        transfer_account_id: UUID | None,
    ) -> None:
        draft_value = (draft.date, draft.amount)
        values = {draft_value}
        values.update((lines.lines[ref].date, lines.lines[ref].amount) for ref in draft.line_refs)
        candidates: set[UUID] = set()
        for day, amount in values:
            nearby = Transaction.date.between(day - timedelta(days=3), day + timedelta(days=3))
            transfer_window = Transaction.date.between(
                day - timedelta(days=TRANSFER_MATCH_DAYS), day + timedelta(days=TRANSFER_MATCH_DAYS)
            )
            same_amount = Transaction.amount == amount
            if (day, amount) == draft_value and draft.payflow_full_net_amount is not None:
                same_amount = or_(
                    same_amount,
                    Transaction.payflow_full_net_amount == draft.payflow_full_net_amount,
                )
            source_match = (
                (Transaction.account_id == account_id)
                & same_amount
                & or_(nearby, (Transaction.transfer_group_id.is_not(None) & transfer_window))
                & ~select(AgentBankLine.id)
                .where(AgentBankLine.transaction_id == Transaction.id)
                .exists()
            )
            match = source_match
            if transfer_account_id is not None:
                match = or_(
                    source_match,
                    (
                        (Transaction.account_id == transfer_account_id)
                        & (Transaction.amount == -amount)
                        & transfer_window
                    ),
                )
            candidates.update(
                self.db.scalars(
                    select(Transaction.id).where(
                        Transaction.user_id == self.user_id,
                        match,
                        or_(
                            Transaction.batch_id.is_(None), Transaction.batch_id != self.payload.id
                        ),
                    )
                )
            )
        if candidates:
            raise HTTPException(
                409,
                {
                    "code": "possible_duplicate",
                    "transaction_ids": sorted(str(candidate) for candidate in candidates),
                },
            )

    def _validate_known_creation(self, draft: NewMovement, lines: BatchLines) -> None:
        if draft.transfer_transaction_id:
            raise HTTPException(
                409,
                {
                    "code": "transfer_source_already_booked",
                    "message": "An already booked line cannot be paired to another leg",
                },
            )
        if draft.model_dump(include=PAYFLOW_FIELDS):
            transaction_id = lines.known[draft.line_refs[0]].transaction_id
            assert transaction_id is not None  # BatchLines.already_booked verifies the link.
            row = self.db.get(Transaction, transaction_id)
            if (
                row is None
                or any(getattr(row, field) != getattr(draft, field) for field in PAYFLOW_FIELDS)
                or (
                    row.amount != draft.amount
                    and not self._matches_payflow_overlap(row, draft, lines)
                )
            ):
                raise HTTPException(409, {"code": "known_payflow_movement_changed"})

    def _matches_payflow_overlap(
        self, row: Transaction, draft: NewMovement, lines: BatchLines
    ) -> bool:
        # A replay can use the amount audited when the most recent of its lines was booked.
        batch_ids = {lines.known[ref].batch_id for ref in draft.line_refs}
        original = self._latest_bank_movement_change(row.id, batch_ids)
        if original is None or Decimal(original["after"]["amount"]) != draft.amount:
            return False
        latest = self._latest_bank_movement_change(row.id)
        return (
            latest is not None
            and latest.get("action") == "attach"
            and latest["after"] == snapshot(row)
        )

    def _latest_bank_movement_change(
        self, transaction_id: UUID, batch_ids: set[UUID] | None = None
    ) -> Change | None:
        query = (
            select(AgentBatch.changes)
            .join(AgentBankLine, AgentBankLine.batch_id == AgentBatch.id)
            .where(AgentBankLine.transaction_id == transaction_id, AgentBatch.undone_at.is_(None))
        )
        if batch_ids is not None:
            query = query.where(AgentBatch.id.in_(batch_ids))
        changes = self.db.scalar(
            query.order_by(AgentBatch.created_at.desc(), AgentBatch.id.desc()).limit(1)
        )
        if changes is None:
            return None
        return next(
            (
                change
                for change in changes["rows"]
                if change["kind"] == "transaction" and change["after"]["id"] == str(transaction_id)
            ),
            None,
        )

    def _validate_known_attachment(self, draft: AttachMovement) -> None:
        movement = self.db.get(Transaction, draft.transaction_id)
        if movement is None or movement.amount != draft.amount:
            raise HTTPException(
                409,
                {
                    "code": "known_attachment_amount_changed",
                    "message": "A known bank line cannot change the existing movement amount",
                },
            )
        raw = (
            self.db.scalar(
                select(func.sum(AgentBankLine.amount)).where(
                    AgentBankLine.transaction_id == draft.transaction_id
                )
            )
            or ZERO
        )
        self._validate_amount(draft.amount, raw, draft.adjustment, True)

    def _link_or_attach(
        self, draft: LinkMovement | AttachMovement, account: Account, raw_total: Decimal
    ) -> Transaction:
        row = self.db.scalar(
            select(Transaction)
            .where(
                Transaction.id == draft.transaction_id,
                Transaction.account_id == account.id,
                Transaction.user_id == self.user_id,
                Transaction.currency == account.currency,
            )
            .with_for_update()
        )
        if row is None:
            raise HTTPException(422, "Target movement does not exist in this account and currency")
        if row.id in self._changed_targets:
            raise HTTPException(422, "A movement can only be linked or attached once per batch")
        self._changed_targets.add(row.id)

        earlier_lines = list(
            self.db.scalars(select(AgentBankLine).where(AgentBankLine.transaction_id == row.id))
        )
        before = snapshot(row)
        if isinstance(draft, LinkMovement):
            if earlier_lines or draft.amount != row.amount:
                raise HTTPException(409, "Link requires an unpaired movement with the same amount")
            if row.transfer_group_id is not None and len(draft.line_refs) != 1:
                raise HTTPException(422, "A transfer leg links to exactly one bank line")
            self.summary.linked_movements += 1
            if row.category_id is None and row.transfer_group_id is None:
                self.summary.uncategorized_movements += 1
        else:
            if row.payflow_role != "expense":
                require_mutable_movement(row)
            if row.transfer_group_id is not None:
                raise HTTPException(422, "A transfer leg cannot receive attachments")
            previous_adjustment = self._validate_attachment(draft, row, earlier_lines, raw_total)
            delta = draft.amount - row.amount
            row = self.movements.update(row, payload={"amount": draft.amount})
            self.summary.attached_movements += 1
            category = self._require_category(row.category_id) if row.category_id else None
            self._summarize_movement(row, category, delta)
            if draft.line_refs:
                self._report_adjustment(row.id, draft.adjustment, previous=previous_adjustment)
            if row.payflow_role is not None:
                self.summary.payflow_movements.append(TransactionRead.model_validate(row))

        self.changes.append(
            {
                "kind": "transaction",
                "before": before,
                "after": snapshot(row),
                "action": draft.action,
            }
        )
        return row

    def _validate_attachment(
        self,
        draft: AttachMovement,
        row: Transaction,
        earlier_lines: list[AgentBankLine],
        raw_total: Decimal,
    ) -> Decimal:
        if not draft.line_refs:
            if row.payflow_role != "expense" or earlier_lines or draft.adjustment is not None:
                raise HTTPException(422, "This attachment requires bank lines")
            if draft.previous_amount is None:
                raise HTTPException(422, "Manual Payflow corrections require the previous amount")
            if draft.previous_amount != row.amount:
                raise HTTPException(409, {"code": "payflow_previous_amount_changed"})
            return ZERO
        if not earlier_lines and draft.adjustment is None:
            raise HTTPException(422, "Attaching to a manual movement requires an adjustment")
        old_raw = sum((line.amount for line in earlier_lines), ZERO)
        self._validate_amount(draft.amount, old_raw + raw_total, draft.adjustment, True)
        return row.amount - old_raw

    @staticmethod
    def _validate_amount(
        amount: Decimal, raw_total: Decimal, adjustment: Adjustment | None, has_lines: bool
    ) -> None:
        if not has_lines:
            if adjustment is not None:
                raise HTTPException(422, "An adjustment requires bank lines")
            return
        expected = raw_total + (adjustment.amount if adjustment is not None else ZERO)
        if amount != expected:
            raise HTTPException(
                422,
                {
                    "code": "movement_amount_mismatch",
                },
            )

    def _report_adjustment(
        self, transaction_id: UUID, adjustment: Adjustment | None, previous: Decimal
    ) -> None:
        if adjustment is not None or previous != ZERO:
            amount = adjustment.amount if adjustment is not None else ZERO
            effect = amount - previous
            self.summary.adjustment_effect += effect
            self.summary.adjustments.append(
                AdjustmentResult(
                    transaction_id=transaction_id,
                    amount=amount,
                    effect=effect,
                    reason=adjustment.reason if adjustment is not None else None,
                )
            )

    def _summarize_movement(
        self, row: Transaction, category: Category | None, delta: Decimal
    ) -> None:
        if category is not None and category.type == CategoryType.EXPENSE:
            self.summary.expenses -= delta
        elif category is not None and category.type == CategoryType.INCOME:
            self.summary.income += delta
        else:
            previous = row.amount - delta
            self.summary.income += max(row.amount, ZERO) - max(previous, ZERO)
            self.summary.expenses += max(-row.amount, ZERO) - max(-previous, ZERO)
        if category is None:
            self.summary.uncategorized_movements += 1
        elif (category.type == CategoryType.EXPENSE and row.amount > ZERO) or (
            category.type == CategoryType.INCOME and row.amount < ZERO
        ):
            self.summary.warnings.append(f"Unusual amount sign for category on movement {row.id}")

    def _require_category(self, category_id: UUID) -> Category:
        category = self.db.scalar(
            select(Category).where(Category.user_id == self.user_id, Category.id == category_id)
        )
        if category is None:
            raise HTTPException(422, "Category does not exist for the current user")
        return category

    def _apply_budgets(self) -> None:
        if not self.payload.budgets:
            return

        default_currency = (
            self.db.scalar(
                select(Settings.default_currency).where(Settings.user_id == self.user_id)
            )
            or "EUR"
        )
        keys = set()
        for draft in self.payload.budgets:
            key = (draft.category_id, draft.period_type)
            if key in keys:
                raise HTTPException(422, "A category and period may only appear once per batch")
            keys.add(key)
            self._require_category(draft.category_id)
            period = BudgetPeriodType(draft.period_type)
            existing = self.db.scalar(
                select(Budget)
                .where(
                    Budget.user_id == self.user_id,
                    Budget.year == 2026,
                    Budget.category_id == draft.category_id,
                    Budget.period_type == period,
                )
                .with_for_update()
            )
            before = snapshot(existing) if existing is not None else None
            changes: dict[str, object] = {"amount": draft.amount, "currency": draft.currency}
            if existing is None:
                row = self.budgets.create(
                    user_id=self.user_id,
                    payload={
                        **changes,
                        "category_id": draft.category_id,
                        "period_type": period,
                    },
                )
            else:
                row = self.budgets.update(existing, payload=changes)
            after = snapshot(row)
            if before != after:
                self.changes.append({"kind": "budget", "before": before, "after": after})
            self.summary.budgets.append(
                BudgetResult(
                    id=row.id,
                    category_id=draft.category_id,
                    period_type=draft.period_type,
                    previous_amount=Decimal(before["amount"]) if before is not None else None,
                    previous_currency=before["currency"] if before is not None else None,
                    amount=row.amount,
                    currency=row.currency,
                )
            )
            if draft.currency != default_currency:
                self.summary.warnings.append(f"Budget {row.id} uses a non-default currency")
