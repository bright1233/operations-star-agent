import argparse
import asyncio

from sqlalchemy import select

from app.core.security import hash_password
from app.db import SessionLocal, init_db
from app.models import Role, User, UserRole


async def create_admin(email: str, password: str, display_name: str) -> None:
    await init_db()
    async with SessionLocal() as session:
        normalized_email = email.strip().lower()
        existing = await session.scalar(select(User).where(User.email == normalized_email))
        if existing:
            raise SystemExit(f"User already exists: {normalized_email}")
        role = await session.scalar(select(Role).where(Role.name == "admin"))
        if role is None:
            role = Role(name="admin", description="System administrator")
            session.add(role)
            await session.flush()
        user = User(
            email=normalized_email,
            password_hash=hash_password(password),
            display_name=display_name,
        )
        session.add(user)
        await session.flush()
        session.add(UserRole(user_id=user.id, role_id=role.id))
        await session.commit()
        print(f"Created admin user: {normalized_email}")


def main() -> None:
    parser = argparse.ArgumentParser(description="X Agent Ops backend CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)
    admin = subparsers.add_parser("create-admin")
    admin.add_argument("--email", required=True)
    admin.add_argument("--password", required=True)
    admin.add_argument("--display-name", default="Administrator")
    args = parser.parse_args()
    if args.command == "create-admin":
        asyncio.run(create_admin(args.email, args.password, args.display_name))


if __name__ == "__main__":
    main()
