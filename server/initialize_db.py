import argparse
from getpass import getpass
from pathlib import Path

from dotenv import load_dotenv


ROOT_DIR = Path(__file__).resolve().parents[1]
SUPER_ADMIN_EMAIL = "admin@einterview.com"
SYSTEM_ORGANIZATION = "System Administration"


def prompt_password() -> str:
    while True:
        password = getpass("Super admin password (at least 12 characters): ")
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
    from sqlalchemy import func, select

    from auth import hash_password
    from database import SessionLocal
    from models import Admin, Organization

    parser = argparse.ArgumentParser(
        description="Apply database migrations and create the super admin account."
    )
    parser.parse_args()

    alembic_config = Config(str(ROOT_DIR / "alembic.ini"))
    alembic_config.set_main_option(
        "script_location",
        str(ROOT_DIR / "server" / "alembic"),
    )
    print("Checking the database and applying migrations...", flush=True)
    command.upgrade(alembic_config, "head")

    with SessionLocal() as db:
        existing_admin = db.scalar(
            select(Admin).where(func.lower(Admin.email) == SUPER_ADMIN_EMAIL)
        )
        if existing_admin is not None:
            if not existing_admin.is_super_admin:
                existing_admin.is_super_admin = True
            organization = db.get(Organization, existing_admin.org_id)
            if organization is not None:
                organization.name = SYSTEM_ORGANIZATION
                organization.llm_model = None
                organization.llm_api_key_encrypted = None
            db.commit()
            print(
                f"Super admin account {SUPER_ADMIN_EMAIL} already exists; "
                "no password changes made."
            )
            return

    password = prompt_password()

    with SessionLocal.begin() as db:
        organization = Organization(name=SYSTEM_ORGANIZATION)
        db.add(organization)
        db.flush()
        db.add(
            Admin(
                org_id=organization.id,
                email=SUPER_ADMIN_EMAIL,
                password_hash=hash_password(password),
                is_super_admin=True,
            )
        )

    print(
        f"Database is up to date. Super admin account created for {SUPER_ADMIN_EMAIL}."
    )


if __name__ == "__main__":
    initialize_database()
