"""Unit tests for PostgreSQL connection and database creation logic."""

from __future__ import annotations

import logging
import unittest
from unittest.mock import MagicMock, patch

import psycopg
from psycopg import errors

from postgres_setup.config import Credentials, DatabaseConfig
from postgres_setup.db import (
    DatabaseError,
    connect_to_database,
    database_exists,
    ensure_database_exists,
)


def _make_conn_mock() -> tuple[MagicMock, MagicMock]:
    conn = MagicMock()
    cursor = MagicMock()
    conn.__enter__.return_value = conn
    conn.__exit__.return_value = False
    conn.cursor.return_value.__enter__.return_value = cursor
    conn.cursor.return_value.__exit__.return_value = False
    return conn, cursor


class DatabaseHelpersTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db_cfg = DatabaseConfig(
            host="localhost",
            port=5432,
            name="auth_app",
            maintenance_database="postgres",
            sslmode="prefer",
            connect_timeout=10,
        )
        self.creds = Credentials(user="setup_admin", password="secret-password")
        self.logger = logging.getLogger("postgres_setup.test.db")

    def test_database_exists_uses_parameterized_query(self) -> None:
        conn, cursor = _make_conn_mock()
        cursor.fetchone.return_value = (1,)

        self.assertTrue(database_exists(conn, "auth_app"))
        cursor.execute.assert_called_once_with(
            "SELECT 1 FROM pg_database WHERE datname = %s;",
            ("auth_app",),
        )

    @patch("postgres_setup.db.connect_to_database")
    def test_ensure_database_exists_skips_when_present(
        self, mock_connect: MagicMock
    ) -> None:
        conn, cursor = _make_conn_mock()
        cursor.fetchone.return_value = (1,)
        mock_connect.return_value = conn

        created = ensure_database_exists(self.db_cfg, self.creds, self.logger)

        self.assertFalse(created)
        mock_connect.assert_called_once_with(
            self.db_cfg,
            self.creds,
            "postgres",
            autocommit=True,
        )
        self.assertEqual(cursor.execute.call_count, 1)

    @patch("postgres_setup.db.connect_to_database")
    def test_ensure_database_exists_creates_when_missing(
        self, mock_connect: MagicMock
    ) -> None:
        conn, cursor = _make_conn_mock()
        cursor.fetchone.return_value = None
        mock_connect.return_value = conn

        created = ensure_database_exists(self.db_cfg, self.creds, self.logger)

        self.assertTrue(created)
        self.assertEqual(cursor.execute.call_count, 2)
        create_query = cursor.execute.call_args_list[1].args[0]
        self.assertIn("CREATE DATABASE", create_query.as_string(None))
        self.assertIn('"auth_app"', create_query.as_string(None))

    @patch("postgres_setup.db.connect_to_database")
    def test_ensure_database_exists_handles_insufficient_privilege(
        self, mock_connect: MagicMock
    ) -> None:
        conn, cursor = _make_conn_mock()
        cursor.fetchone.return_value = None
        cursor.execute.side_effect = [
            None,
            errors.InsufficientPrivilege("permission denied to create database"),
        ]
        mock_connect.return_value = conn

        with self.assertRaises(DatabaseError) as ctx:
            ensure_database_exists(self.db_cfg, self.creds, self.logger)

        self.assertIn("CREATEDB", str(ctx.exception))

    @patch("postgres_setup.db.connect_to_database")
    def test_ensure_database_exists_handles_duplicate_race(
        self, mock_connect: MagicMock
    ) -> None:
        conn, cursor = _make_conn_mock()
        cursor.fetchone.return_value = None
        cursor.execute.side_effect = [
            None,
            errors.DuplicateDatabase("already exists"),
        ]
        mock_connect.return_value = conn

        created = ensure_database_exists(self.db_cfg, self.creds, self.logger)
        self.assertFalse(created)

    @patch("postgres_setup.db.psycopg.connect")
    def test_connect_to_database_wraps_operational_error_without_password(
        self, mock_pg_connect: MagicMock
    ) -> None:
        mock_pg_connect.side_effect = psycopg.OperationalError("connection refused")

        with self.assertRaises(DatabaseError) as ctx:
            connect_to_database(self.db_cfg, self.creds, "auth_app")

        self.assertIn("auth_app", str(ctx.exception))
        self.assertNotIn("secret-password", str(ctx.exception))

    @patch("postgres_setup.db.psycopg.connect")
    def test_connect_to_database_wraps_general_psycopg_error_without_password(
        self, mock_pg_connect: MagicMock
    ) -> None:
        mock_pg_connect.side_effect = psycopg.ProgrammingError(
            "invalid connection parameter"
        )

        with self.assertRaises(DatabaseError) as ctx:
            connect_to_database(self.db_cfg, self.creds, "auth_app")

        self.assertIn("Unexpected PostgreSQL connection error", str(ctx.exception))
        self.assertNotIn("secret-password", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
