"""PostgreSQL connectivity and database creation helpers using Psycopg 3."""

from __future__ import annotations

import logging

import psycopg
from psycopg import errors, sql

from postgres_setup.config import Credentials, DatabaseConfig


class DatabaseError(RuntimeError):
    """Raised when connecting to PostgreSQL or creating the database fails."""


def connect_to_database(
    db_cfg: DatabaseConfig,
    creds: Credentials,
    dbname: str,
    *,
    autocommit: bool = False,
) -> psycopg.Connection:
    """Open a PostgreSQL connection with explicit SSL and timeout settings."""
    try:
        return psycopg.connect(
            host=db_cfg.host,
            port=db_cfg.port,
            dbname=dbname,
            user=creds.user,
            password=creds.password,
            sslmode=db_cfg.sslmode,
            connect_timeout=db_cfg.connect_timeout,
            autocommit=autocommit,
        )
    except psycopg.OperationalError as exc:
        raise DatabaseError(
            f"Failed to connect to PostgreSQL database '{dbname}' at "
            f"{db_cfg.host}:{db_cfg.port} as role '{creds.user}': {exc}"
        ) from exc
    except psycopg.Error as exc:
        raise DatabaseError(
            f"Unexpected PostgreSQL connection error for '{dbname}': {exc}"
        ) from exc


def database_exists(conn: psycopg.Connection, db_name: str) -> bool:
    """Return True if a database with the given name exists in pg_database."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s;",
            (db_name,),
        )
        return cur.fetchone() is not None


def ensure_database_exists(
    db_cfg: DatabaseConfig,
    creds: Credentials,
    logger: logging.Logger,
) -> bool:
    """Create the configured application database if it does not already exist.

    Connects to ``db_cfg.maintenance_database`` with ``autocommit=True`` because
    PostgreSQL prohibits ``CREATE DATABASE`` inside a transaction block.

    Returns True if the database was newly created, False if it already existed.
    """
    logger.info(
        "Connecting to maintenance database '%s' at %s:%d as '%s'...",
        db_cfg.maintenance_database,
        db_cfg.host,
        db_cfg.port,
        creds.user,
    )

    with connect_to_database(
        db_cfg,
        creds,
        db_cfg.maintenance_database,
        autocommit=True,
    ) as conn:
        if database_exists(conn, db_cfg.name):
            logger.info(
                "Database '%s' already exists; skipping creation.",
                db_cfg.name,
            )
            return False

        logger.info("Database '%s' not found; creating...", db_cfg.name)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    sql.SQL("CREATE DATABASE {}").format(
                        sql.Identifier(db_cfg.name)
                    )
                )
        except errors.DuplicateDatabase:
            logger.info(
                "Database '%s' was created concurrently; continuing.",
                db_cfg.name,
            )
            return False
        except errors.InsufficientPrivilege as exc:
            raise DatabaseError(
                f"Database '{db_cfg.name}' does not exist and role "
                f"'{creds.user}' lacks privilege to create it (CREATEDB). "
                "Either grant CREATEDB to this role, run setup with a "
                "privileged role, or ask a DBA to create the empty database "
                "and re-run with --skip-db-create."
            ) from exc
        except psycopg.Error as exc:
            raise DatabaseError(
                f"Failed to create database '{db_cfg.name}': {exc}"
            ) from exc

        logger.info("Database '%s' created successfully.", db_cfg.name)
        return True
