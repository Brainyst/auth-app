"""Schema compatibility verification against a live PostgreSQL database."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

import psycopg


class SchemaVerificationError(RuntimeError):
    """Raised when an existing schema or table is missing or incompatible."""

    def __init__(self, message: str, issues: list[str]) -> None:
        super().__init__(message)
        self.issues = issues


@dataclass(frozen=True)
class ColumnExpectation:
    """Expected metadata for a single column in the users table."""

    data_type: str
    is_nullable: str
    require_identity_always: bool = False
    require_default: bool = False


EXPECTED_USERS_COLUMNS: dict[str, ColumnExpectation] = {
    "id": ColumnExpectation(
        data_type="integer",
        is_nullable="NO",
        require_identity_always=True,
    ),
    "name": ColumnExpectation(
        data_type="character varying",
        is_nullable="NO",
    ),
    "email": ColumnExpectation(
        data_type="character varying",
        is_nullable="NO",
    ),
    "password_hash": ColumnExpectation(
        data_type="text",
        is_nullable="NO",
    ),
    "created_at": ColumnExpectation(
        data_type="timestamp with time zone",
        is_nullable="NO",
        require_default=True,
    ),
}


@dataclass(frozen=True)
class IndexMetadata:
    """Metadata for a live, valid index or constraint on a PostgreSQL table."""

    is_primary: bool
    is_unique: bool
    is_partial: bool
    is_expression: bool
    key_columns: tuple[str | None, ...]


_CURRENT_TIMESTAMP_DEFAULT_RE = re.compile(
    r"^(?:"
    r"current_timestamp(?:\s*\(\s*\d+\s*\))?"
    r"|(?:now|transaction_timestamp|statement_timestamp|clock_timestamp)\s*\(\s*\)"
    r"|\(\s*'now'::text\s*\)::(?:timestamp\s+with\s+time\s+zone|timestamptz)"
    r")$",
    re.IGNORECASE,
)


def _strip_outer_parens(text: str) -> str:
    """Strip balanced outermost parentheses from a SQL expression string."""
    value = text.strip()
    while value.startswith("(") and value.endswith(")"):
        depth = 0
        encloses_all = True
        for idx, ch in enumerate(value):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(value) - 1:
                    encloses_all = False
                    break
        if not encloses_all or depth != 0:
            break
        value = value[1:-1].strip()
    return value


def is_current_timestamp_default(default_expr: object) -> bool:
    """Return True if column_default represents a current-timestamp expression."""
    if not isinstance(default_expr, str):
        return False
    normalized = _strip_outer_parens(default_expr)
    if not normalized:
        return False
    return bool(_CURRENT_TIMESTAMP_DEFAULT_RE.match(normalized))


def table_exists(
    conn: psycopg.Connection,
    schema_name: str,
    table_name: str,
) -> bool:
    """Return True if a base table exists in the given schema."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT 1
            FROM information_schema.tables
            WHERE table_schema = %s
              AND table_name = %s
              AND table_type = 'BASE TABLE';
            """,
            (schema_name, table_name),
        )
        return cur.fetchone() is not None


def fetch_table_columns(
    conn: psycopg.Connection,
    schema_name: str,
    table_name: str,
) -> dict[str, dict[str, object]]:
    """Fetch column metadata from information_schema.columns."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                column_name,
                data_type,
                is_nullable,
                column_default,
                is_identity,
                identity_generation
            FROM information_schema.columns
            WHERE table_schema = %s
              AND table_name = %s;
            """,
            (schema_name, table_name),
        )
        rows = cur.fetchall()

    return {
        row[0]: {
            "data_type": row[1],
            "is_nullable": row[2],
            "column_default": row[3],
            "is_identity": row[4],
            "identity_generation": row[5],
        }
        for row in rows
    }


def fetch_key_constraints(
    conn: psycopg.Connection,
    schema_name: str,
    table_name: str,
) -> list[IndexMetadata]:
    """Fetch primary key and unique index metadata from pg_index."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                i.indisprimary,
                i.indisunique,
                (i.indpred IS NOT NULL) AS is_partial,
                (i.indexprs IS NOT NULL) AS is_expression,
                ARRAY(
                    SELECT a.attname::text
                    FROM unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)
                    LEFT JOIN pg_attribute a
                      ON a.attrelid = c.oid
                     AND a.attnum = k.attnum
                     AND a.attnum > 0
                     AND NOT a.attisdropped
                    WHERE k.ord <= i.indnkeyatts
                    ORDER BY k.ord
                ) AS key_column_names
            FROM pg_index i
            JOIN pg_class c ON c.oid = i.indrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s
              AND c.relname = %s
              AND i.indisready = true
              AND i.indisvalid = true
              AND (i.indisprimary OR i.indisunique);
            """,
            (schema_name, table_name),
        )
        rows = cur.fetchall()

    return [
        IndexMetadata(
            is_primary=bool(row[0]),
            is_unique=bool(row[1]),
            is_partial=bool(row[2]),
            is_expression=bool(row[3]),
            key_columns=tuple(row[4] or ()),
        )
        for row in rows
    ]


def check_users_table_compatibility(
    conn: psycopg.Connection,
    schema_name: str,
    table_name: str = "users",
) -> list[str]:
    """Inspect the live users table and return a list of compatibility issues."""
    if not table_exists(conn, schema_name, table_name):
        return [f"Table '{schema_name}.{table_name}' does not exist."]

    columns = fetch_table_columns(conn, schema_name, table_name)
    indexes = fetch_key_constraints(conn, schema_name, table_name)

    issues: list[str] = []

    for col_name, expected in EXPECTED_USERS_COLUMNS.items():
        actual = columns.get(col_name)
        if actual is None:
            issues.append(
                f"Missing required column '{schema_name}.{table_name}.{col_name}'."
            )
            continue

        if actual["data_type"] != expected.data_type:
            issues.append(
                f"Column '{col_name}' has type '{actual['data_type']}', "
                f"expected '{expected.data_type}'."
            )

        if actual["is_nullable"] != expected.is_nullable:
            issues.append(
                f"Column '{col_name}' has is_nullable='{actual['is_nullable']}', "
                f"expected '{expected.is_nullable}'."
            )

        if expected.require_identity_always:
            if actual["is_identity"] != "YES":
                issues.append(
                    f"Column '{col_name}' must be an IDENTITY column."
                )
            elif actual["identity_generation"] != "ALWAYS":
                issues.append(
                    f"Column '{col_name}' has identity_generation="
                    f"'{actual['identity_generation']}', expected 'ALWAYS'."
                )

        if expected.require_default and not is_current_timestamp_default(
            actual["column_default"]
        ):
            issues.append(
                f"Column '{col_name}' has incompatible default "
                f"{actual['column_default']!r}; expected CURRENT_TIMESTAMP "
                "(or equivalent current-timestamp expression)."
            )

    has_valid_pk = any(
        idx.is_primary
        and not idx.is_partial
        and not idx.is_expression
        and idx.key_columns == ("id",)
        for idx in indexes
    )
    if not has_valid_pk:
        issues.append(
            f"Table '{schema_name}.{table_name}' must have a PRIMARY KEY on (id)."
        )

    has_full_email_unique = any(
        idx.is_unique
        and not idx.is_partial
        and not idx.is_expression
        and idx.key_columns == ("email",)
        for idx in indexes
    )
    if not has_full_email_unique:
        issues.append(
            f"Table '{schema_name}.{table_name}' must have a non-partial, "
            "non-expression UNIQUE constraint or unique index on (email)."
        )

    return issues


def verify_users_table(
    conn: psycopg.Connection,
    schema_name: str,
    logger: logging.Logger,
    table_name: str = "users",
) -> None:
    """Verify the users table matches the expected schema or raise an error."""
    logger.info(
        "Verifying schema compatibility for '%s.%s'...", schema_name, table_name
    )
    issues = check_users_table_compatibility(conn, schema_name, table_name)

    if issues:
        for issue in issues:
            logger.error("Schema check failed: %s", issue)
        raise SchemaVerificationError(
            f"Table '{schema_name}.{table_name}' is incompatible with the "
            f"expected application schema ({len(issues)} issue(s) found).",
            issues=issues,
        )

    logger.info("Schema verification passed for '%s.%s'.", schema_name, table_name)
