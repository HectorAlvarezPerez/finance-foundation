import argparse
import getpass
import warnings

from pydantic import ValidationError
from sqlalchemy import select

from app.core.security import hash_password
from app.db.session import SessionLocal
from app.models.user import User
from app.repositories.user_credential_repository import UserCredentialRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import AuthRegisterRequest


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Create the owner or set an existing user's password."
    )
    parser.add_argument("email", help="The email stored on the owner account")
    parser.add_argument("--name", default="Owner", help="Display name for a new owner")
    args = parser.parse_args()

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("New password: ")
            confirmation = getpass.getpass("Confirm password: ")
    except (getpass.GetPassWarning, EOFError, KeyboardInterrupt):
        raise SystemExit("A terminal with hidden input is required.") from None

    if password != confirmation:
        raise SystemExit("Passwords do not match.")

    try:
        owner = AuthRegisterRequest(email=args.email, name=args.name, password=password)
    except ValidationError:
        raise SystemExit(
            "Enter a valid email, name, and a password of 8 to 128 characters."
        ) from None

    password_digest = hash_password(owner.password)
    with SessionLocal.begin() as db:
        users = UserRepository(db)
        credentials = UserCredentialRepository(db)
        user = users.get_by_email(email=owner.email)
        if user is None:
            if db.scalar(select(User.id).limit(1)) is not None:
                raise SystemExit(
                    "This database already has users. Enter the owner's existing email."
                )
            user = users.create(
                email=owner.email, name=owner.name, auth_provider_user_id="local:owner"
            )

        else:
            users.revoke_sessions(user_id=user.id)

        credential = credentials.get_for_user(user_id=user.id)
        if credential is None:
            credentials.create(user_id=user.id, password_hash=password_digest)
        else:
            credential.password_hash = password_digest

    print("Owner password set.")


if __name__ == "__main__":
    main()
