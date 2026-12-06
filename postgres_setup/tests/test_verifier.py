"""Unit tests for PostgreSQL schema compatibility verification."""

from __future__ import annotations

import logging
import unittest
from unittest.mock import MagicMock

from postgres_setup.verifier import (
    SchemaVerificationError,
    check_users_table_compatibility,
    verify_users_table,
)


def _valid_columns_rows() -> list[tuple[object, ...]]:
    return [
        ("id", "integer", "NO", None, "YES", "ALWAYS"),
        ("name", "character varying", "NO", None, "NO", None),
        ("email", "character varying", "NO", None, "NO", None),
        ("password_hash", "text", "NO", None, "NO", None),
        ("created_at", "timestamp with time zone", "NO", "CURRENT_TIMESTAMP", "NO", None),
    ]


def _valid_index_rows() -> list[tuple[object, ...]]:
    return [
        (True, True, False, False, ["id"]),
        (False, True, False, False, ["email"]),
    ]


def _make_verifier_conn(
    *,
    table_exists: bool = True,
    column_rows: list[tuple[object, ...]] | None = None,
    index_rows: list[tuple[object, ...]] | None = None,
) -> MagicMock:
    conn = MagicMock()
    cursor = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cursor
    conn.cursor.return_value.__exit__.return_value = False

    cursor.fetchone.return_value = (1,) if table_exists else None
    cursor.fetchall.side_effect = [
        _valid_columns_rows() if column_rows is None else column_rows,
        _valid_index_rows() if index_rows is None else index_rows,
    ]
    return conn


class VerifierTests(unittest.TestCase):
    def setUp(self) -> None:
        self.logger = logging.getLogger("postgres_setup.test.verifier")

    def test_compatible_users_table_passes(self) -> None:
        conn = _make_verifier_conn()
        issues = check_users_table_compatibility(conn, "public")
        self.assertEqual(issues, [])

        conn2 = _make_verifier_conn()
        verify_users_table(conn2, "public", self.logger)

    def test_missing_table_fails(self) -> None:
        conn = _make_verifier_conn(table_exists=False)
        with self.assertRaises(SchemaVerificationError) as ctx:
            verify_users_table(conn, "public", self.logger)
        self.assertIn("does not exist", ctx.exception.issues[0])

    def test_missing_column_fails(self) -> None:
        rows = [r for r in _valid_columns_rows() if r[0] != "password_hash"]
        conn = _make_verifier_conn(column_rows=rows)
        issues = check_users_table_compatibility(conn, "public")
        self.assertTrue(any("password_hash" in issue for issue in issues))

    def test_wrong_identity_generation_fails(self) -> None:
        rows = [
            ("id", "integer", "NO", None, "YES", "BY DEFAULT"),
            *_valid_columns_rows()[1:],
        ]
        conn = _make_verifier_conn(column_rows=rows)
        issues = check_users_table_compatibility(conn, "public")
        self.assertTrue(any("ALWAYS" in issue for issue in issues))

    def test_wrong_timestamp_type_and_missing_default_fails(self) -> None:
        rows = [
            *_valid_columns_rows()[:-1],
            ("created_at", "timestamp without time zone", "YES", None, "NO", None),
        ]
        conn = _make_verifier_conn(column_rows=rows)
        issues = check_users_table_compatibility(conn, "public")
        self.assertTrue(any("timestamp with time zone" in i for i in issues))
        self.assertTrue(any("is_nullable" in i for i in issues))
        self.assertTrue(any("incompatible default" in i for i in issues))

    def test_accepts_valid_current_timestamp_default_variants(self) -> None:
        for default_expr in (
            "CURRENT_TIMESTAMP",
            "current_timestamp",
            "CURRENT_TIMESTAMP(6)",
            "(CURRENT_TIMESTAMP)",
            "now()",
            "transaction_timestamp()",
        ):
            with self.subTest(default_expr=default_expr):
                rows = [
                    *_valid_columns_rows()[:-1],
                    (
                        "created_at",
                        "timestamp with time zone",
                        "NO",
                        default_expr,
                        "NO",
                        None,
                    ),
                ]
                conn = _make_verifier_conn(column_rows=rows)
                self.assertEqual(check_users_table_compatibility(conn, "public"), [])

    def test_rejects_fixed_or_non_current_timestamp_defaults(self) -> None:
        for bad_default in (
            "'2025-01-01 00:00:00+00'::timestamp with time zone",
            "'2024-01-01'::timestamptz",
            "CURRENT_DATE",
            "0",
            "",
        ):
            with self.subTest(bad_default=bad_default):
                rows = [
                    *_valid_columns_rows()[:-1],
                    (
                        "created_at",
                        "timestamp with time zone",
                        "NO",
                        bad_default,
                        "NO",
                        None,
                    ),
                ]
                conn = _make_verifier_conn(column_rows=rows)
                issues = check_users_table_compatibility(conn, "public")
                self.assertTrue(
                    any("incompatible default" in i for i in issues),
                    f"Expected incompatible default issue for {bad_default!r}, got {issues}",
                )

    def test_missing_email_unique_constraint_fails(self) -> None:
        conn = _make_verifier_conn(
            index_rows=[(True, True, False, False, ["id"])]
        )
        issues = check_users_table_compatibility(conn, "public")
        self.assertTrue(any("UNIQUE" in issue and "email" in issue for issue in issues))

    def test_rejects_partial_unique_index_on_email(self) -> None:
        conn = _make_verifier_conn(
            index_rows=[
                (True, True, False, False, ["id"]),
                (False, True, True, False, ["email"]),
            ]
        )
        issues = check_users_table_compatibility(conn, "public")
        self.assertTrue(any("non-partial" in issue and "email" in issue for issue in issues))

    def test_rejects_expression_unique_index_on_email(self) -> None:
        for key_cols in ([None], ["email"]):
            with self.subTest(key_cols=key_cols):
                conn = _make_verifier_conn(
                    index_rows=[
                        (True, True, False, False, ["id"]),
                        (False, True, False, True, key_cols),
                    ]
                )
                issues = check_users_table_compatibility(conn, "public")
                self.assertTrue(
                    any("non-expression" in issue and "email" in issue for issue in issues)
                )

    def test_rejects_composite_unique_index_including_email(self) -> None:
        conn = _make_verifier_conn(
            index_rows=[
                (True, True, False, False, ["id"]),
                (False, True, False, False, ["email", "name"]),
            ]
        )
        issues = check_users_table_compatibility(conn, "public")
        self.assertTrue(any("UNIQUE" in issue and "email" in issue for issue in issues))

    def test_missing_primary_key_fails(self) -> None:
        conn = _make_verifier_conn(
            index_rows=[(False, True, False, False, ["email"])]
        )
        issues = check_users_table_compatibility(conn, "public")
        self.assertTrue(any("PRIMARY KEY" in issue for issue in issues))


if __name__ == "__main__":
    unittest.main()
