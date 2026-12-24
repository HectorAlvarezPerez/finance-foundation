import hashlib
import json
from collections import Counter
from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models.account import Account
from app.models.agent import AgentBankLine
from app.models.transaction import Transaction
from app.schemas.agent_batches import AgentBatchRequest, BankLine, LineResult, LineStatus


def normalize_description(value: str) -> str:
    return " ".join(value.split()).casefold()


def bank_line_keys(lines: list[BankLine], currency: str) -> dict[str, str]:
    occurrences: Counter[str] = Counter()
    keys = {}
    for line in lines:
        if line.bank_id is not None:
            keys[line.ref] = f"id:{line.bank_id}"
            continue
        identity = (
            line.date.isoformat(),
            format(line.amount + Decimal("0.00"), ".2f"),
            currency,
            normalize_description(line.description),
        )
        digest = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        occurrences[digest] += 1
        keys[line.ref] = f"hash:{digest}:{occurrences[digest]}"
    if len(set(keys.values())) != len(keys):
        raise HTTPException(422, "A bank ID appears more than once in the batch")
    return keys


class BatchLines:
    def __init__(self, db: Session, payload: AgentBatchRequest, account: Account) -> None:
        self.db = db
        self.payload = payload
        self.account = account
        self.lines = {line.ref: line for line in payload.bank_lines}
        self.numbers = {line.ref: i for i, line in enumerate(payload.bank_lines, 1)}
        self.keys = bank_line_keys(payload.bank_lines, account.currency)
        existing = {
            line.external_id: line
            for line in db.scalars(
                select(AgentBankLine).where(
                    AgentBankLine.account_id == account.id,
                    AgentBankLine.external_id.in_(self.keys.values()),
                )
            )
        }
        self.known = {ref: existing[key] for ref, key in self.keys.items() if key in existing}
        self.pending: dict[str, AgentBankLine] = {}
        self.reassigned: dict[str, str] = {}
        self.results: dict[str, LineResult] = {}
        for ref, stored in list(self.known.items()):
            line = self.lines[ref]
            if (
                line.date != stored.date
                or line.amount != stored.amount
                or account.currency != stored.currency
                or normalize_description(line.description)
                != normalize_description(stored.description)
            ):
                raise HTTPException(
                    409, {"code": "bank_line_changed", "line_number": self.numbers[ref]}
                )
            if stored.ignored_reason is None:
                if stored.transaction_id is None:
                    self.pending[ref] = self.known.pop(ref)
                    continue
                movement = (
                    db.get(Transaction, stored.transaction_id) if stored.transaction_id else None
                )
                if (
                    movement is None
                    or movement.account_id != account.id
                    or movement.user_id != account.user_id
                    or movement.currency != account.currency
                ):
                    raise HTTPException(
                        409, {"code": "bank_line_link_changed", "line_number": self.numbers[ref]}
                    )
            self.results[ref] = LineResult(
                ref=ref,
                status="known",
                transaction_id=stored.transaction_id,
                reason=stored.ignored_reason,
            )

        statement = payload.statement
        if statement is not None:
            missing = db.scalars(
                select(AgentBankLine.id).where(
                    AgentBankLine.account_id == account.id,
                    AgentBankLine.date.between(statement.date_from, statement.date_to),
                    AgentBankLine.external_id.not_in(self.keys.values()),
                    or_(
                        AgentBankLine.transaction_id.is_not(None),
                        AgentBankLine.ignored_reason.is_not(None),
                    ),
                )
            ).all()
            if missing:
                raise HTTPException(
                    409,
                    {
                        "code": "statement_missing_known_lines",
                        "count": len(missing),
                        "message": "Include previously recorded bank lines in the statement period "
                        "using their original identifiers",
                    },
                )

    @staticmethod
    def validate_assignments(payload: AgentBatchRequest) -> None:
        provided = Counter(line.ref for line in payload.bank_lines)
        assigned = Counter(ref for movement in payload.transactions for ref in movement.line_refs)
        assigned.update(line.ref for line in payload.ignored_lines)
        detail = {
            "duplicate_refs": [
                i for i, line in enumerate(payload.bank_lines, 1) if provided[line.ref] > 1
            ],
            "assigned_twice": [
                i for i, line in enumerate(payload.bank_lines, 1) if assigned[line.ref] > 1
            ],
            "unassigned": [
                i for i, line in enumerate(payload.bank_lines, 1) if assigned[line.ref] == 0
            ],
            "unknown_ref_count": len(assigned.keys() - provided.keys()),
        }
        if any(detail.values()):
            raise HTTPException(422, {"code": "invalid_line_assignments", **detail})

    def already_booked(self, refs: list[str], transaction_id: UUID | None) -> bool:
        known = [self.known[ref] for ref in refs if ref in self.known]
        if not known:
            return False
        linked = {line.transaction_id for line in known}
        if (
            len(known) != len(refs)
            or len(linked) != 1
            or None in linked
            or (transaction_id is not None and transaction_id not in linked)
        ):
            raise HTTPException(
                409,
                {
                    "code": "resolve_known_lines",
                    "line_numbers": [self.numbers[ref] for ref in refs],
                },
            )
        return True

    def save(
        self,
        ref: str,
        status: LineStatus,
        transaction_id: UUID | None = None,
        reason: str | None = None,
    ) -> None:
        if ref in self.known:
            return
        line = self.lines[ref]
        pending = self.pending.get(ref)
        if pending is None:
            self.db.add(
                AgentBankLine(
                    batch_id=self.payload.id,
                    account_id=self.account.id,
                    external_id=self.keys[ref],
                    transaction_id=transaction_id,
                    bank_id=line.bank_id,
                    date=line.date,
                    currency=self.account.currency,
                    amount=line.amount,
                    description=line.description,
                    ignored_reason=reason,
                )
            )
        else:
            self.reassigned[str(pending.id)] = str(pending.batch_id)
            pending.batch_id = self.payload.id
            pending.transaction_id = transaction_id
            pending.ignored_reason = reason
        self.results[ref] = LineResult(
            ref=ref,
            transaction_id=transaction_id,
            status=status,
            reason=reason,
        )
