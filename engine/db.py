"""Database engine, sessions and table creation."""

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from engine.config import get_settings

engine = create_engine(get_settings().database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def create_tables() -> None:
    from engine import models  # noqa: F401  (registers the tables on Base)

    Base.metadata.create_all(engine)
