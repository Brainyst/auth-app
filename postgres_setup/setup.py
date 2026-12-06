"""CLI entrypoint for the auth-app PostgreSQL setup and verification utility."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

# Support both `python postgres_setup/setup.py` and `python -m postgres_setup.setup`.
if __package__ in (None, ""):
    _PARENT_DIR = str(Path(__file__).resolve().parent.parent)
    if _PARENT_DIR not in sys.path:
        sys.path.insert(0, _PARENT_DIR)

from postgres_setup.config import ConfigurationError, load_config, load_credentials
from postgres_setup.db import (
    DatabaseError,
    connect_to_database,
    ensure_database_exists,
)
from postgres_setup.logging_utils import configure_logging
from postgres_setup.migrations import MigrationError, apply_migrations
from postgres_setup.verifier import SchemaVerificationError, verify_users_table

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = PACKAGE_DIR / "config.yaml"
DEFAULT_SQL_DIR = PACKAGE_DIR / "sql"


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="postgres_setup",
        description=(
            "Prepare and verify the PostgreSQL database and schema for auth-app."
        ),
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help=(
            "Path to the YAML configuration file "
            f"(default: {DEFAULT_CONFIG_PATH})."
        ),
    )
    parser.add_argument(
        "--skip-db-create",
        action="store_true",
        help=(
            "Skip connecting to the maintenance database and creating the "
            "target database. Use this if the database already exists and your "
            "role cannot connect to the maintenance database."
        ),
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help=(
            "Only connect to the target database and verify schema compatibility "
            "without creating databases or running migrations."
        ),
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser


def run_setup(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    sql_dir: Path = DEFAULT_SQL_DIR,
) -> int:
    """Execute the setup workflow and return an OS exit code (0 on success)."""
    parser = build_parser()
    args = parser.parse_args(argv)

    logger = configure_logging(verbose=args.verbose)

    try:
        creds = load_credentials(environ=environ)
        logger = configure_logging(
            verbose=args.verbose,
            secrets=(creds.password,),
        )

        logger.info("Loading configuration from '%s'...", args.config)
        config = load_config(args.config)

        if not args.verify_only and not args.skip_db_create:
            ensure_database_exists(config.database, creds, logger)
        elif args.verify_only:
            logger.info("Verify-only mode enabled; skipping database creation.")
        else:
            logger.info("Skipping database creation (--skip-db-create).")

        logger.info(
            "Connecting to target database '%s' at %s:%d as '%s'...",
            config.database.name,
            config.database.host,
            config.database.port,
            creds.user,
        )
        with connect_to_database(
            config.database,
            creds,
            config.database.name,
            autocommit=False,
        ) as conn:
            if args.verify_only:
                verify_users_table(conn, config.schema.target_schema, logger)
            else:
                if not config.schema.create_users_table:
                    logger.info(
                        "schema.create_users_table is false: skipping users "
                        "table creation; existing users table must already be "
                        "compatible."
                    )
                applied = apply_migrations(
                    conn,
                    config.schema,
                    sql_dir,
                    logger,
                    post_initial_verify=verify_users_table,
                )
                verify_users_table(conn, config.schema.target_schema, logger)
                logger.info(
                    "Setup completed (%d new migration(s) applied).",
                    len(applied),
                )

        return 0
    except (
        ConfigurationError,
        DatabaseError,
        MigrationError,
        SchemaVerificationError,
    ) as exc:
        logger.error("%s", exc)
        if args.verbose:
            logger.debug("Detailed traceback:", exc_info=True)
        return 1
    except Exception as exc:  # pragma: no cover - defensive fallback
        logger.error("Unexpected error: %s", exc)
        if args.verbose:
            logger.debug("Detailed traceback:", exc_info=True)
        return 1


def main() -> int:
    return run_setup()


if __name__ == "__main__":
    raise SystemExit(main())
