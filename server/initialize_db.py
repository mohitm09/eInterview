import argparse
from getpass import getpass
from pathlib import Path

from dotenv import load_dotenv
from pydantic import EmailStr, TypeAdapter, ValidationError


ROOT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_ORGANIZATION = "AI Interview Portal"


def prompt_email() -> str:
    email_adapter = TypeAdapter(EmailStr)
    while True:
        email = input("Admin email: ").strip()
        try:
            return str(email_adapter.validate_python(email))
        except ValidationError:
            print("Enter a valid email address.")


def prompt_password() -> str:
    while True:
        password = getpass("Admin password (at least 12 characters): ")
        if len(password) < 12:
            print("Password must be at least 12 characters.")
            continue
        confirmation = getpass("Confirm admin password: ")
        if password != confirmation:
            print("Passwords do not match.")
            continue
        return password


def initialize_database() -> None:
    load_dotenv(ROOT_DIR / ".env")

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import select

    from auth import hash_password
    from database import SessionLocal
    from models import Admin, Organization

    parser = argparse.ArgumentParser(
        description="Apply database migrations and create the first admin account."
    )
    parser.parse_args()

    alembic_config = Config(str(ROOT_DIR / "alembic.ini"))
    alembic_config.set_main_option(
        "script_location",
        str(ROOT_DIR / "server" / "alembic"),
    )
    print("Checking the database and applying migrations...", flush=True)
    command.upgrade(alembic_config, "head")

    email = prompt_email()

    with SessionLocal() as db:
        existing_admin = db.scalar(select(Admin).where(Admin.email == email))
        if existing_admin is not None:
            print(f"Admin account {email} already exists; no changes made.")
            return

    organization_name = (
        input(f"Organization name [{DEFAULT_ORGANIZATION}]: ").strip()
        or DEFAULT_ORGANIZATION
    )
    password = prompt_password()

    with SessionLocal.begin() as db:
        organization = Organization(name=organization_name)
        db.add(organization)
        db.flush()
        db.add(
            Admin(
                org_id=organization.id,
                email=email,
                password_hash=hash_password(password),
            )
        )

    print(f"Database is up to date. Admin account created for {email}.")


if __name__ == "__main__":
    initialize_database()
