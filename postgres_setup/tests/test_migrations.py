"""Unit tests for versioned SQL migration discovery, validation, and tracking."""

from __future__ import annotations

import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

import psycopg

from postgres_setup.config import SchemaConfig
from postgres_setup.migrations import (
    MigrationError,
    apply_migrations,
    compute_checksum,
    discover_migrations,
)
from postgres_setup.verifier import SchemaVerificationError

REPO_SQL_DIR = Path(__file__).resolve().parent.parent / "sql"


def _make_tx_conn_mock() -> tuple[MagicMock, MagicMock]:
    conn = MagicMock()
    cursor = MagicMock()
    conn.transaction.return_value.__enter__.return_value = None
    conn.transaction.return_value.__exit__.return_value = False
    conn.cursor.return_value.__enter__.return_value = cursor
    conn.cursor.return_value.__exit__.return_value = False
    return conn, cursor


def _valid_migrations_columns() -> list[tuple[object, ...]]:
    return [
        ("version", "character varying", "NO", None, "NO", None),
        ("filename", "character varying", "NO", None, "NO", None),
        ("checksum", "character varying", "NO", None, "NO", None),
        ("applied_at", "timestamp with time zone", "NO", "CURRENT_TIMESTAMP", "NO", None),
    ]


def _valid_migrations_indexes() -> list[tuple[object, ...]]:
    return [(True, True, False, False, ["version"])]


class MigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.logger = logging.getLogger("postgres_setup.test.migrations")

    def test_discovers_repo_initial_migration(self) -> None:
        migrations = discover_migrations(REPO_SQL_DIR)
        self.assertEqual(len(migrations), 1)
        self.assertEqual(migrations[0].version, "001")
        self.assertEqual(migrations[0].path.name, "001_initial_schema.sql")
        self.assertIn("GENERATED ALWAYS AS IDENTITY", migrations[0].sql_text)

    def test_checksum_normalizes_line_endings(self) -> None:
        lf_hash = compute_checksum("SELECT 1;\nSELECT 2;\n")
        crlf_hash = compute_checksum("SELECT 1;\r\nSELECT 2;\r\n")
        self.assertEqual(lf_hash, crlf_hash)

    def test_sorts_migrations_numerically(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sql_dir = Path(tmp)
            (sql_dir / "010_later.sql").write_text("SELECT 10;", encoding="utf-8")
            (sql_dir / "002_earlier.sql").write_text("SELECT 2;", encoding="utf-8")
            migrations = discover_migrations(sql_dir)
            self.assertEqual([m.version for m in migrations], ["002", "010"])

    def test_rejects_duplicate_migration_versions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sql_dir = Path(tmp)
            (sql_dir / "001_first.sql").write_text("SELECT 1;", encoding="utf-8")
            (sql_dir / "0001_duplicate.sql").write_text("SELECT 2;", encoding="utf-8")
            with self.assertRaises(MigrationError):
                discover_migrations(sql_dir)

    def test_rejects_invalid_or_unpadded_migration_filenames(self) -> None:
        for bad_name in (
            "init.sql",
            "1_init.sql",
            "01_init.sql",
            "000_zero.sql",
            "\u0660\u0660\u0661_unicode_digits.sql",
        ):
            with self.subTest(bad_name=bad_name):
                with tempfile.TemporaryDirectory() as tmp:
                    sql_dir = Path(tmp)
                    (sql_dir / bad_name).write_text("SELECT 1;", encoding="utf-8")
                    with self.assertRaises(MigrationError):
                        discover_migrations(sql_dir)

    def test_apply_migrations_fresh_database_records_migration(self) -> None:
        conn, cursor = _make_tx_conn_mock()
        # 1) _schema_exists -> (1,), 2) table_exists(schema_migrations) -> None
        cursor.fetchone.side_effect = [(1,), None]
        cursor.fetchall.return_value = []
        verify_mock = MagicMock()

        applied = apply_migrations(
            conn,
            SchemaConfig(),
            REPO_SQL_DIR,
            self.logger,
            post_initial_verify=verify_mock,
        )

        self.assertEqual(applied, ["001_initial_schema.sql"])
        verify_mock.assert_called_once_with(conn, "public", self.logger)

    def test_apply_migrations_skips_already_applied_matching_checksum(self) -> None:
        migrations = discover_migrations(REPO_SQL_DIR)
        expected_checksum = migrations[0].checksum

        conn, cursor = _make_tx_conn_mock()
        # 1) _schema_exists -> (1,), 2) table_exists(schema_migrations) -> (1,)
        cursor.fetchone.side_effect = [(1,), (1,)]
        cursor.fetchall.side_effect = [
            _valid_migrations_columns(),
            _valid_migrations_indexes(),
            [("001", "001_initial_schema.sql", expected_checksum)],
        ]

        applied = apply_migrations(
            conn,
            SchemaConfig(),
            REPO_SQL_DIR,
            self.logger,
        )

        self.assertEqual(applied, [])

    def test_apply_migrations_rejects_checksum_mismatch(self) -> None:
        conn, cursor = _make_tx_conn_mock()
        cursor.fetchone.side_effect = [(1,), (1,)]
        cursor.fetchall.side_effect = [
            _valid_migrations_columns(),
            _valid_migrations_indexes(),
            [("001", "001_initial_schema.sql", "outdated_or_tampered_checksum")],
        ]

        with self.assertRaises(MigrationError):
            apply_migrations(conn, SchemaConfig(), REPO_SQL_DIR, self.logger)

    def test_apply_migrations_rejects_incompatible_migrations_table(self) -> None:
        conn, cursor = _make_tx_conn_mock()
        cursor.fetchone.side_effect = [(1,), (1,)]
        # Missing `checksum` column and wrong type for `applied_at`
        bad_columns = [
            ("version", "character varying", "NO", None, "NO", None),
            ("filename", "character varying", "NO", None, "NO", None),
            ("applied_at", "text", "YES", None, "NO", None),
        ]
        cursor.fetchall.side_effect = [
            bad_columns,
            [],
        ]

        with self.assertRaises(MigrationError) as ctx:
            apply_migrations(conn, SchemaConfig(), REPO_SQL_DIR, self.logger)

        msg = str(ctx.exception)
        self.assertIn("incompatible", msg)
        self.assertIn("checksum", msg)
        self.assertIn("PRIMARY KEY", msg)
        self.assertIn("will not drop or overwrite", msg)

    def test_apply_migrations_skips_001_when_create_users_table_false(self) -> None:
        conn, cursor = _make_tx_conn_mock()
        cursor.fetchone.side_effect = [(1,), None]
        cursor.fetchall.return_value = []

        applied = apply_migrations(
            conn,
            SchemaConfig(create_users_table=False),
            REPO_SQL_DIR,
            self.logger,
        )

        self.assertEqual(applied, [])
        executed_sql = [
            str(call.args[0]) for call in cursor.execute.call_args_list
        ]
        self.assertFalse(
            any("INSERT INTO" in stmt for stmt in executed_sql),
            "Skipped 001 migration must not be recorded in schema_migrations",
        )

    def test_recognizes_initial_migration_regardless_of_zero_padding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sql_dir = Path(tmp)
            (sql_dir / "0001_initial_schema.sql").write_text(
                "CREATE TABLE IF NOT EXISTS users (id INT);",
                encoding="utf-8",
            )

            # 1) post_initial_verify runs for 0001 when create_users_table=True
            conn1, cursor1 = _make_tx_conn_mock()
            cursor1.fetchone.side_effect = [(1,), None]
            cursor1.fetchall.return_value = []
            verify_mock = MagicMock()

            applied1 = apply_migrations(
                conn1,
                SchemaConfig(create_users_table=True),
                sql_dir,
                self.logger,
                post_initial_verify=verify_mock,
            )
            self.assertEqual(applied1, ["0001_initial_schema.sql"])
            verify_mock.assert_called_once_with(conn1, "public", self.logger)

            # 2) 0001 is skipped when create_users_table=False
            conn2, cursor2 = _make_tx_conn_mock()
            cursor2.fetchone.side_effect = [(1,), None]
            cursor2.fetchall.return_value = []

            applied2 = apply_migrations(
                conn2,
                SchemaConfig(create_users_table=False),
                sql_dir,
                self.logger,
            )
            self.assertEqual(applied2, [])

            # Recorded version is normalized to '001'
            insert_calls = [
                call for call in cursor1.execute.call_args_list if len(call.args) > 1
            ]
            self.assertTrue(
                any(call.args[1][0] == "001" for call in insert_calls),
                f"Expected canonical version '001' in insert params, got {insert_calls}",
            )

    def test_previously_recorded_version_matches_different_zero_padding(self) -> None:
        sql_text = "CREATE TABLE IF NOT EXISTS users (id INT);"
        expected_checksum = compute_checksum(sql_text)

        with tempfile.TemporaryDirectory() as tmp:
            sql_dir = Path(tmp)
            (sql_dir / "0001_initial_schema.sql").write_text(
                sql_text,
                encoding="utf-8",
            )

            for recorded_ver, recorded_file in (
                ("001", "001_initial_schema.sql"),
                ("1", "1_initial_schema.sql"),
            ):
                with self.subTest(recorded_ver=recorded_ver):
                    conn, cursor = _make_tx_conn_mock()
                    cursor.fetchone.side_effect = [(1,), (1,)]
                    cursor.fetchall.side_effect = [
                        _valid_migrations_columns(),
                        _valid_migrations_indexes(),
                        [(recorded_ver, recorded_file, expected_checksum)],
                    ]

                    applied = apply_migrations(
                        conn,
                        SchemaConfig(),
                        sql_dir,
                        self.logger,
                    )
                    self.assertEqual(applied, [])

    def test_rejects_duplicate_numeric_versions_in_tracking_table(self) -> None:
        conn, cursor = _make_tx_conn_mock()
        cursor.fetchone.side_effect = [(1,), (1,)]
        cursor.fetchall.side_effect = [
            _valid_migrations_columns(),
            _valid_migrations_indexes(),
            [
                ("001", "001_initial_schema.sql", "abc"),
                ("0001", "0001_initial_schema.sql", "abc"),
            ],
        ]

        with self.assertRaises(MigrationError) as ctx:
            apply_migrations(conn, SchemaConfig(), REPO_SQL_DIR, self.logger)
        self.assertIn("Duplicate numeric migration version", str(ctx.exception))

    def test_sql_execution_failure_rolls_back_and_does_not_record(self) -> None:
        conn, cursor = _make_tx_conn_mock()
        cursor.fetchone.side_effect = [(1,), None]
        cursor.fetchall.return_value = []

        def execute_side_effect(query: object, params: object = None) -> None:
            if isinstance(query, str) and "CREATE TABLE IF NOT EXISTS users" in query:
                raise psycopg.errors.SyntaxError("simulated SQL failure")

        cursor.execute.side_effect = execute_side_effect

        with self.assertRaises(MigrationError):
            apply_migrations(conn, SchemaConfig(), REPO_SQL_DIR, self.logger)

        # Transaction context manager must receive the exception to roll back.
        exit_call = conn.transaction.return_value.__exit__.call_args
        self.assertIsNotNone(exit_call.args[0])
        executed_sql = [str(call.args[0]) for call in cursor.execute.call_args_list]
        self.assertFalse(any("INSERT INTO" in stmt for stmt in executed_sql))

    def test_failed_post_initial_verify_rolls_back_without_recording(self) -> None:
        conn, cursor = _make_tx_conn_mock()
        cursor.fetchone.side_effect = [(1,), None]
        cursor.fetchall.return_value = []

        def failing_verify(
            _conn: object, _schema: str, _logger: logging.Logger
        ) -> None:
            raise SchemaVerificationError("incompatible existing users", ["bad col"])

        with self.assertRaises(SchemaVerificationError):
            apply_migrations(
                conn,
                SchemaConfig(),
                REPO_SQL_DIR,
                self.logger,
                post_initial_verify=failing_verify,
            )

        exit_call = conn.transaction.return_value.__exit__.call_args
        self.assertIs(exit_call.args[0], SchemaVerificationError)
        executed_sql = [str(call.args[0]) for call in cursor.execute.call_args_list]
        self.assertFalse(any("INSERT INTO" in stmt for stmt in executed_sql))


if __name__ == "__main__":
    unittest.main()
