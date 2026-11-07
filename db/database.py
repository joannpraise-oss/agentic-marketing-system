from sqlmodel import SQLModel, create_engine, Session
from dotenv import load_dotenv
import os

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")

# SQL echo logs every statement and its parameters, so it is opt-in (set SQL_ECHO=true locally).
SQL_ECHO = os.getenv("SQL_ECHO", "").lower() in ("1", "true", "yes")

engine = create_engine(DATABASE_URL, echo=SQL_ECHO, pool_pre_ping=True)

# Created in Supabase by docs/sql/auth.sql (with their triggers and RLS), never by create_all.
SUPABASE_MANAGED_TABLES = {"profiles"}


def create_tables():
    tables = [t for t in SQLModel.metadata.sorted_tables if t.name not in SUPABASE_MANAGED_TABLES]
    SQLModel.metadata.create_all(engine, tables=tables)

def get_session():
    with Session(engine) as session:
        yield session
