"""Versioned SQL migration discovery, tracking, and transactional execution."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg import sql

from postgres_setup.config import SchemaConfig
from postgres_setup.verifier import (
    fetch_key_constraints,
    fetch_table_columns,
    table_exists,
)

MIGRATION_FILENAME_PATTERN = re.compile(r"^([0-9]{3,})_([A-Za-z0-9_]+)\.sql$")

EXPECTED_MIGRATIONS_COLUMNS: dict[str, tuple[set[str], str]] = {
    "version": ({"character varying", "text"}, "NO"),
    "filename": ({"character varying", "text"}, "NO"),
    "checksum": ({"character varying", "text"}, "NO"),
    "applied_at": ({"timestamp with time zone"}, "NO"),
}


class MigrationError(RuntimeError):
    """Raised when migration discovery, checksums, or SQL execution fail."""


@dataclass(frozen=True)
class MigrationFile:
    """Represents a single versioned SQL migration file on disk."""

    version: str
    numeric_version: int
    name: str
    path: Path
    sql_text: str
    checksum: str


def compute_checksum(sql_text: str) -> str:
    """Compute a normalized SHA-256 checksum independent of CRLF/LF line endings."""
    normalized = sql_text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def discover_migrations(sql_dir: Path) -> list[MigrationFile]:
    """Find and sort versioned ``NNN_name.sql`` files in ``sql_dir``."""
    directory = Path(sql_dir)
    if not directory.is_dir():
        raise MigrationError(f"SQL migrations directory not found: {directory}")

    discovered: list[tuple[int, MigrationFile]] = []
    seen_versions: dict[int, Path] = {}

    for entry in sorted(directory.iterdir()):
        if not entry.is_file() or entry.suffix.lower() != ".sql":
            continue

        match = MIGRATION_FILENAME_PATTERN.match(entry.name)
        if not match:
            raise MigrationError(
                f"Invalid migration filename '{entry.name}'. Expected zero-padded "
                "3+ digit version pattern 'NNN_description.sql' "
                "(for example, '001_initial_schema.sql')."
            )

        version_str, name = match.groups()
        numeric_version = int(version_str)
        if numeric_version <= 0:
            raise MigrationError(
                f"Invalid migration version '{version_str}' in '{entry.name}'. "
                "Versions must be positive numbers starting at 001."
            )
        if numeric_version in seen_versions:
            raise MigrationError(
                f"Duplicate migration version {numeric_version}: "
                f"'{seen_versions[numeric_version].name}' and '{entry.name}'."
            )
        seen_versions[numeric_version] = entry

        sql_text = entry.read_text(encoding="utf-8")
        if not sql_text.strip():
            raise MigrationError(f"Migration file '{entry.name}' is empty.")

        canonical_version = f"{numeric_version:03d}"
        discovered.append(
            (
                numeric_version,
                MigrationFile(
                    version=canonical_version,
                    numeric_version=numeric_version,
                    name=name,
                    path=entry,
                    sql_text=sql_text,
                    checksum=compute_checksum(sql_text),
                ),
            )
        )

    if not discovered:
        raise MigrationError(f"No .sql migration files found in '{directory}'.")

    discovered.sort(key=lambda item: item[0])
    return [item[1] for item in discovered]


def _schema_exists(conn: psycopg.Connection, schema_name: str) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM information_schema.schemata WHERE schema_name = %s;",
            (schema_name,),
        )
        return cur.fetchone() is not None


def _ensure_target_schema(
    conn: psycopg.Connection,
    schema_name: str,
    logger: logging.Logger,
) -> None:
    if _schema_exists(conn, schema_name):
        return
    logger.info("Creating schema '%s'...", schema_name)
    with conn.cursor() as cur:
        cur.execute(
            sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(
                sql.Identifier(schema_name)
            )
        )


def validate_migrations_table(
    conn: psycopg.Connection,
    schema_name: str,
    table_name: str,
) -> None:
    """Validate that an existing migration tracking table has the expected shape."""
    columns = fetch_table_columns(conn, schema_name, table_name)
    indexes = fetch_key_constraints(conn, schema_name, table_name)
    issues: list[str] = []

    for col_name, (allowed_types, expected_nullable) in EXPECTED_MIGRATIONS_COLUMNS.items():
        actual = columns.get(col_name)
        if actual is None:
            issues.append(f"missing column '{col_name}'")
            continue
        if actual["data_type"] not in allowed_types:
            expected_str = "/".join(sorted(allowed_types))
            issues.append(
                f"column '{col_name}' has type '{actual['data_type']}' "
                f"(expected {expected_str})"
            )
        if actual["is_nullable"] != expected_nullable:
            issues.append(
                f"column '{col_name}' has is_nullable='{actual['is_nullable']}' "
                f"(expected '{expected_nullable}')"
            )

    has_version_pk = any(
        idx.is_primary
        and not idx.is_partial
        and not idx.is_expression
        and idx.key_columns == ("version",)
        for idx in indexes
    )
    if not has_version_pk:
        issues.append("missing PRIMARY KEY on (version)")

    if issues:
        issue_summary = "; ".join(issues)
        raise MigrationError(
            f"Existing migration tracking table '{schema_name}.{table_name}' "
            f"is incompatible ({issue_summary}). Resolve or rename the existing "
            "table manually; this utility will not drop or overwrite it."
        )


def _ensure_migrations_table(
    conn: psycopg.Connection,
    schema_name: str,
    table_name: str,
) -> None:
    if table_exists(conn, schema_name, table_name):
        validate_migrations_table(conn, schema_name, table_name)
        return

    with conn.cursor() as cur:
        cur.execute(
            sql.SQL(
                """
                CREATE TABLE IF NOT EXISTS {}.{} (
                    version VARCHAR(64) PRIMARY KEY,
                    filename VARCHAR(255) NOT NULL,
                    checksum VARCHAR(64) NOT NULL,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                """
            ).format(sql.Identifier(schema_name), sql.Identifier(table_name))
        )


def _get_applied_migrations(
    conn: psycopg.Connection,
    schema_name: str,
    table_name: str,
) -> dict[int, tuple[str, str, str]]:
    with conn.cursor() as cur:
        cur.execute(
            sql.SQL("SELECT version, filename, checksum FROM {}.{};").format(
                sql.Identifier(schema_name),
                sql.Identifier(table_name),
            )
        )
        rows = cur.fetchall()

    applied: dict[int, tuple[str, str, str]] = {}
    for raw_version, filename, checksum in rows:
        version_text = "" if raw_version is None else str(raw_version).strip()
        if (
            not version_text
            or not version_text.isascii()
            or not version_text.isdigit()
            or int(version_text) <= 0
        ):
            raise MigrationError(
                f"Invalid recorded migration version {raw_version!r} in "
                f"'{schema_name}.{table_name}'."
            )
        numeric_version = int(version_text)
        if numeric_version in applied:
            prev_version, prev_filename, _ = applied[numeric_version]
            raise MigrationError(
                f"Duplicate numeric migration version {numeric_version} in "
                f"'{schema_name}.{table_name}': '{prev_version}' ({prev_filename}) "
                f"and '{version_text}' ({filename})."
            )
        applied[numeric_version] = (version_text, filename, checksum)
    return applied


def _record_migration(
    conn: psycopg.Connection,
    schema_name: str,
    table_name: str,
    migration: MigrationFile,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            sql.SQL(
                "INSERT INTO {}.{} (version, filename, checksum) VALUES (%s, %s, %s);"
            ).format(sql.Identifier(schema_name), sql.Identifier(table_name)),
            (migration.version, migration.path.name, migration.checksum),
        )


def apply_migrations(
    conn: psycopg.Connection,
    schema_cfg: SchemaConfig,
    sql_dir: Path,
    logger: logging.Logger,
    post_initial_verify: Callable[[psycopg.Connection, str, logging.Logger], None]
    | None = None,
) -> list[str]:
    """Apply pending SQL migrations in a transaction and record checksums."""
    migrations = discover_migrations(sql_dir)
    applied_now: list[str] = []

    try:
        with conn.transaction():
            _ensure_target_schema(conn, schema_cfg.target_schema, logger)
            _ensure_migrations_table(
                conn,
                schema_cfg.target_schema,
                schema_cfg.migrations_table,
            )
            already_applied = _get_applied_migrations(
                conn,
                schema_cfg.target_schema,
                schema_cfg.migrations_table,
            )

            for migration in migrations:
                if migration.numeric_version in already_applied:
                    recorded_version, recorded_name, recorded_checksum = (
                        already_applied[migration.numeric_version]
                    )
                    if recorded_checksum != migration.checksum:
                        raise MigrationError(
                            f"Checksum mismatch for already-applied migration "
                            f"'{migration.path.name}' (recorded as version "
                            f"'{recorded_version}', '{recorded_name}'). "
                            "Do not edit previously applied migration files; add a "
                            "new numbered migration instead."
                        )
                    if recorded_name != migration.path.name:
                        logger.info(
                            "Migration '%s' matches already-applied version '%s' "
                            "('%s'); skipping.",
                            migration.path.name,
                            recorded_version,
                            recorded_name,
                        )
                    else:
                        logger.info(
                            "Migration '%s' already applied; skipping.",
                            migration.path.name,
                        )
                    continue

                if (
                    migration.numeric_version == 1
                    and not schema_cfg.create_users_table
                ):
                    logger.info(
                        "Skipping '%s' because schema.create_users_table is false.",
                        migration.path.name,
                    )
                    continue

                logger.info("Applying migration '%s'...", migration.path.name)
                with conn.cursor() as cur:
                    cur.execute(
                        sql.SQL("SET LOCAL search_path TO {}").format(
                            sql.Identifier(schema_cfg.target_schema)
                        )
                    )
                    cur.execute(migration.sql_text)

                if (
                    migration.numeric_version == 1
                    and post_initial_verify is not None
                ):
                    post_initial_verify(conn, schema_cfg.target_schema, logger)

                _record_migration(
                    conn,
                    schema_cfg.target_schema,
                    schema_cfg.migrations_table,
                    migration,
                )
                applied_now.append(migration.path.name)
                logger.info("Recorded migration '%s'.", migration.path.name)
    except psycopg.Error as exc:
        raise MigrationError(f"SQL migration failed: {exc}") from exc

    return applied_now
