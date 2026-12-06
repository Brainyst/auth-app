"""Configuration loading and validation for postgres_setup."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

VALID_SSL_MODES = frozenset(
    {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}
)
IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
MAX_PG_IDENTIFIER_BYTES = 63

FORBIDDEN_SECRET_KEYS = frozenset(
    {"user", "username", "password", "passwd", "secret", "db_user", "db_password"}
)
ALLOWED_TOP_LEVEL_KEYS = frozenset({"database", "schema"})
ALLOWED_DATABASE_KEYS = frozenset(
    {"host", "port", "name", "maintenance_database", "sslmode", "connect_timeout"}
)
ALLOWED_SCHEMA_KEYS = frozenset(
    {"target_schema", "create_users_table", "migrations_table"}
)


class ConfigurationError(ValueError):
    """Raised when the YAML configuration or environment variables are invalid."""


@dataclass(frozen=True)
class DatabaseConfig:
    """Validated PostgreSQL connection and database target settings."""

    host: str
    port: int
    name: str
    maintenance_database: str = "postgres"
    sslmode: str = "prefer"
    connect_timeout: int = 10


@dataclass(frozen=True)
class SchemaConfig:
    """Validated schema and migration settings."""

    target_schema: str = "public"
    create_users_table: bool = True
    migrations_table: str = "schema_migrations"


@dataclass(frozen=True)
class Credentials:
    """Database login credentials sourced from environment variables."""

    user: str
    password: str

    def __repr__(self) -> str:
        return f"Credentials(user={self.user!r}, password='***')"


@dataclass(frozen=True)
class SetupConfig:
    """Top-level validated setup configuration."""

    database: DatabaseConfig
    schema: SchemaConfig


def _validate_non_empty_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError(f"'{field_name}' must be a non-empty string.")
    return value.strip()


def _validate_pg_identifier(value: Any, field_name: str) -> str:
    text = _validate_non_empty_str(value, field_name)
    if "\x00" in text:
        raise ConfigurationError(f"'{field_name}' must not contain null bytes.")
    if len(text.encode("utf-8")) > MAX_PG_IDENTIFIER_BYTES:
        raise ConfigurationError(
            f"'{field_name}' exceeds PostgreSQL's {MAX_PG_IDENTIFIER_BYTES}-byte "
            "identifier limit."
        )
    if not IDENTIFIER_PATTERN.match(text):
        raise ConfigurationError(
            f"'{field_name}' must start with a letter or underscore and contain "
            "only letters, digits, underscores, or '$'."
        )
    return text


def _validate_int_range(
    value: Any,
    field_name: str,
    minimum: int,
    maximum: int,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigurationError(f"'{field_name}' must be an integer.")
    if value < minimum or value > maximum:
        raise ConfigurationError(
            f"'{field_name}' must be between {minimum} and {maximum}."
        )
    return value


def _validate_bool(value: Any, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigurationError(f"'{field_name}' must be a boolean (true/false).")
    return value


def _check_unexpected_keys(
    section: Mapping[str, Any],
    allowed: frozenset[str],
    section_name: str,
) -> None:
    for key in section:
        lower_key = str(key).lower()
        if lower_key in FORBIDDEN_SECRET_KEYS:
            raise ConfigurationError(
                f"Credentials such as '{key}' must not be placed in YAML. "
                "Set DB_USER and DB_PASSWORD as environment variables instead."
            )
        if key not in allowed:
            raise ConfigurationError(
                f"Unknown configuration key '{section_name}.{key}'."
            )


def validate_config_dict(raw_data: Any) -> SetupConfig:
    """Validate a parsed YAML dictionary and return a typed SetupConfig."""
    if not isinstance(raw_data, Mapping):
        raise ConfigurationError(
            "Configuration file must contain a YAML mapping at the top level."
        )

    _check_unexpected_keys(raw_data, ALLOWED_TOP_LEVEL_KEYS, "root")

    raw_db = raw_data.get("database")
    if not isinstance(raw_db, Mapping):
        raise ConfigurationError("Missing or invalid 'database' mapping in config.")
    _check_unexpected_keys(raw_db, ALLOWED_DATABASE_KEYS, "database")

    for required_key in ("host", "port", "name"):
        if required_key not in raw_db:
            raise ConfigurationError(
                f"Missing required key 'database.{required_key}'."
            )

    host = _validate_non_empty_str(raw_db["host"], "database.host")
    port = _validate_int_range(raw_db["port"], "database.port", 1, 65535)
    name = _validate_pg_identifier(raw_db["name"], "database.name")
    maintenance_database = _validate_pg_identifier(
        raw_db.get("maintenance_database", "postgres"),
        "database.maintenance_database",
    )
    if name == maintenance_database:
        raise ConfigurationError(
            "'database.name' and 'database.maintenance_database' must be "
            f"different (both are '{name}')."
        )

    sslmode_raw = raw_db.get("sslmode", "prefer")
    sslmode = _validate_non_empty_str(sslmode_raw, "database.sslmode")
    if sslmode not in VALID_SSL_MODES:
        allowed_modes = ", ".join(sorted(VALID_SSL_MODES))
        raise ConfigurationError(
            f"'database.sslmode' must be one of: {allowed_modes}."
        )

    connect_timeout = _validate_int_range(
        raw_db.get("connect_timeout", 10),
        "database.connect_timeout",
        1,
        300,
    )

    raw_schema = raw_data.get("schema", {})
    if raw_schema is None:
        raw_schema = {}
    if not isinstance(raw_schema, Mapping):
        raise ConfigurationError("'schema' must be a YAML mapping when provided.")
    _check_unexpected_keys(raw_schema, ALLOWED_SCHEMA_KEYS, "schema")

    target_schema = _validate_pg_identifier(
        raw_schema.get("target_schema", "public"),
        "schema.target_schema",
    )
    create_users_table = _validate_bool(
        raw_schema.get("create_users_table", True),
        "schema.create_users_table",
    )
    migrations_table = _validate_pg_identifier(
        raw_schema.get("migrations_table", "schema_migrations"),
        "schema.migrations_table",
    )

    return SetupConfig(
        database=DatabaseConfig(
            host=host,
            port=port,
            name=name,
            maintenance_database=maintenance_database,
            sslmode=sslmode,
            connect_timeout=connect_timeout,
        ),
        schema=SchemaConfig(
            target_schema=target_schema,
            create_users_table=create_users_table,
            migrations_table=migrations_table,
        ),
    )


def load_config(config_path: Path) -> SetupConfig:
    """Load and validate a YAML configuration file from disk."""
    path = Path(config_path)
    if not path.exists():
        raise ConfigurationError(
            f"Configuration file not found: {path}. "
            "Copy config.example.yaml to config.yaml and adjust as needed."
        )
    if not path.is_file():
        raise ConfigurationError(f"Configuration path is not a file: {path}")

    try:
        content = path.read_text(encoding="utf-8")
        parsed = yaml.safe_load(content)
    except OSError as exc:
        raise ConfigurationError(
            f"Unable to read configuration file '{path}': {exc}"
        ) from exc
    except yaml.YAMLError as exc:
        raise ConfigurationError(
            f"Invalid YAML syntax in '{path}': {exc}"
        ) from exc

    return validate_config_dict(parsed)


def load_credentials(environ: Mapping[str, str] | None = None) -> Credentials:
    """Read DB_USER and DB_PASSWORD from environment variables."""
    env = os.environ if environ is None else environ
    user = env.get("DB_USER", "").strip()
    password = env.get("DB_PASSWORD", "")

    missing: list[str] = []
    if not user:
        missing.append("DB_USER")
    if not password:
        missing.append("DB_PASSWORD")

    if missing:
        missing_str = ", ".join(missing)
        raise ConfigurationError(
            f"Missing required environment variable(s): {missing_str}. "
            "Set DB_USER and DB_PASSWORD before running this utility."
        )

    return Credentials(user=user, password=password)
