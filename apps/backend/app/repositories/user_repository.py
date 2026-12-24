import uuid

from sqlalchemy import delete, select, text, update
from sqlalchemy.orm import Session

from app.models.transaction import Transaction
from app.models.user import User
from app.models.user_credential import UserCredential


class UserRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get(self, *, user_id: uuid.UUID) -> User | None:
        statement = select(User).where(User.id == user_id)
        return self.db.scalar(statement)

    def lock_for_write(self, *, user_id: uuid.UUID) -> None:
        """Serialize agent batches and web transaction edits before taking row locks."""
        if self.db.get_bind().dialect.name == "sqlite":
            self.db.execute(text("BEGIN IMMEDIATE"))
        else:
            statement = select(User.id).where(User.id == user_id).with_for_update()
            self.db.execute(statement).scalar_one_or_none()

    def get_by_email(self, *, email: str) -> User | None:
        statement = select(User).where(User.email == email)
        return self.db.scalar(statement)

    def get_login_identity(self, *, email: str) -> tuple[User | None, str | None]:
        statement = (
            select(User, UserCredential.password_hash)
            .outerjoin(UserCredential)
            .where(User.email == email)
        )
        row = self.db.execute(statement).one_or_none()
        return (None, None) if row is None else (row[0], row[1])

    def create(
        self,
        *,
        email: str,
        name: str,
        auth_provider_user_id: str | None = None,
    ) -> User:
        user = User(
            auth_provider_user_id=auth_provider_user_id or f"local:{uuid.uuid4()}",
            email=email,
            name=name,
        )
        self.db.add(user)
        self.db.flush()
        self.db.refresh(user)
        return user

    def revoke_sessions(self, *, user_id: uuid.UUID, current_version: int | None = None) -> None:
        statement = update(User).where(User.id == user_id)
        if current_version is not None:
            statement = statement.where(User.session_version == current_version)
        self.db.execute(statement.values(session_version=User.session_version + 1))

    def delete(self, *, user: User) -> None:
        self.lock_for_write(user_id=user.id)
        # SQLite enforces the account RESTRICT before cascading the user deletion.
        self.db.execute(delete(Transaction).where(Transaction.user_id == user.id))
        self.db.delete(user)
