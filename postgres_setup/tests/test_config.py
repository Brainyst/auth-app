"""Tests for YAML configuration loading and environment credential validation."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from postgres_setup.config import (
    ConfigurationError,
    Credentials,
    load_config,
    load_credentials,
    validate_config_dict,
)

REPO_EXAMPLE_CONFIG = (
    Path(__file__).resolve().parent.parent / "config.example.yaml"
)


class ConfigValidationTests(unittest.TestCase):
    def test_example_config_is_valid(self) -> None:
        cfg = load_config(REPO_EXAMPLE_CONFIG)
        self.assertEqual(cfg.database.host, "localhost")
        self.assertEqual(cfg.database.port, 5432)
        self.assertEqual(cfg.database.name, "auth_app")
        self.assertEqual(cfg.database.maintenance_database, "postgres")
        self.assertEqual(cfg.database.sslmode, "prefer")
        self.assertEqual(cfg.database.connect_timeout, 10)
        self.assertEqual(cfg.schema.target_schema, "public")
        self.assertTrue(cfg.schema.create_users_table)
        self.assertEqual(cfg.schema.migrations_table, "schema_migrations")

    def test_minimal_valid_config_uses_defaults(self) -> None:
        cfg = validate_config_dict(
            {
                "database": {
                    "host": "db.internal",
                    "port": 5433,
                    "name": "auth_app",
                }
            }
        )
        self.assertEqual(cfg.database.host, "db.internal")
        self.assertEqual(cfg.database.port, 5433)
        self.assertEqual(cfg.database.maintenance_database, "postgres")
        self.assertEqual(cfg.schema.target_schema, "public")
        self.assertTrue(cfg.schema.create_users_table)

    def test_missing_file_raises_configuration_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does_not_exist.yaml"
            with self.assertRaises(ConfigurationError):
                load_config(missing)

    def test_invalid_yaml_syntax_raises_configuration_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_yaml = Path(tmp) / "bad.yaml"
            bad_yaml.write_text("database:\n  host: [unclosed\n", encoding="utf-8")
            with self.assertRaises(ConfigurationError):
                load_config(bad_yaml)

    def test_rejects_credentials_in_yaml(self) -> None:
        for secret_key in ("password", "user", "username", "secret"):
            with self.subTest(secret_key=secret_key):
                with self.assertRaises(ConfigurationError):
                    validate_config_dict(
                        {
                            "database": {
                                "host": "localhost",
                                "port": 5432,
                                "name": "auth_app",
                                secret_key: "never_put_here",
                            }
                        }
                    )

    def test_rejects_boolean_as_port(self) -> None:
        with self.assertRaises(ConfigurationError):
            validate_config_dict(
                {
                    "database": {
                        "host": "localhost",
                        "port": True,
                        "name": "auth_app",
                    }
                }
            )

    def test_rejects_out_of_range_port(self) -> None:
        for invalid_port in (0, -1, 65536):
            with self.subTest(port=invalid_port):
                with self.assertRaises(ConfigurationError):
                    validate_config_dict(
                        {
                            "database": {
                                "host": "localhost",
                                "port": invalid_port,
                                "name": "auth_app",
                            }
                        }
                    )

    def test_rejects_unsafe_identifiers(self) -> None:
        for bad_name in ("auth_app; DROP TABLE users;", "123db", "a" * 64, "bad-name"):
            with self.subTest(bad_name=bad_name):
                with self.assertRaises(ConfigurationError):
                    validate_config_dict(
                        {
                            "database": {
                                "host": "localhost",
                                "port": 5432,
                                "name": bad_name,
                            }
                        }
                    )

    def test_rejects_invalid_sslmode(self) -> None:
        with self.assertRaises(ConfigurationError):
            validate_config_dict(
                {
                    "database": {
                        "host": "localhost",
                        "port": 5432,
                        "name": "auth_app",
                        "sslmode": "magic",
                    }
                }
            )

    def test_rejects_unknown_keys(self) -> None:
        with self.assertRaises(ConfigurationError):
            validate_config_dict(
                {
                    "database": {
                        "host": "localhost",
                        "port": 5432,
                        "name": "auth_app",
                        "extra_key": 123,
                    }
                }
            )

    def test_rejects_same_target_and_maintenance_database(self) -> None:
        for db_name, maint_name in (("postgres", None), ("auth_app", "auth_app")):
            with self.subTest(db_name=db_name, maint_name=maint_name):
                db_dict = {
                    "host": "localhost",
                    "port": 5432,
                    "name": db_name,
                }
                if maint_name is not None:
                    db_dict["maintenance_database"] = maint_name
                with self.assertRaises(ConfigurationError):
                    validate_config_dict({"database": db_dict})

    def test_load_credentials_success_and_masked_repr(self) -> None:
        creds = load_credentials(
            {"DB_USER": "app_admin", "DB_PASSWORD": "super-secret-value"}
        )
        self.assertEqual(creds, Credentials(user="app_admin", password="super-secret-value"))
        self.assertNotIn("super-secret-value", repr(creds))
        self.assertIn("***", repr(creds))

    def test_load_credentials_requires_both_env_vars(self) -> None:
        with self.assertRaises(ConfigurationError):
            load_credentials({})
        with self.assertRaises(ConfigurationError):
            load_credentials({"DB_USER": "app_admin"})
        with self.assertRaises(ConfigurationError):
            load_credentials({"DB_PASSWORD": "secret"})
        with self.assertRaises(ConfigurationError):
            load_credentials({"DB_USER": "   ", "DB_PASSWORD": "secret"})


if __name__ == "__main__":
    unittest.main()
