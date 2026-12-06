"""Unit tests for the CLI entrypoint and secret redaction."""

from __future__ import annotations

import io
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from postgres_setup import setup
from postgres_setup.logging_utils import SecretRedactingFilter, configure_logging
from postgres_setup.verifier import SchemaVerificationError

REPO_EXAMPLE_CONFIG = (
    Path(__file__).resolve().parent.parent / "config.example.yaml"
)


class CliAndLoggingTests(unittest.TestCase):
    def test_secret_redacting_filter_masks_password(self) -> None:
        filt = SecretRedactingFilter(["my-secret-pw"])
        record = logging.LogRecord(
            name="test",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="Connection failed with %s",
            args=("password=my-secret-pw",),
            exc_info=None,
        )
        filt.filter(record)
        self.assertNotIn("my-secret-pw", record.getMessage())
        self.assertIn("***", record.getMessage())

    def test_verbose_traceback_redacts_secret_in_exception(self) -> None:
        buffer = io.StringIO()
        logger = configure_logging(verbose=True, secrets=("top-secret-pw",))
        logger.handlers[0].setStream(buffer)

        try:
            raise RuntimeError("failed using top-secret-pw")
        except RuntimeError:
            logger.debug("Detailed traceback:", exc_info=True)

        output = buffer.getvalue()
        self.assertIn("RuntimeError", output)
        self.assertNotIn("top-secret-pw", output)
        self.assertIn("***", output)

    def test_missing_credentials_returns_exit_code_1(self) -> None:
        exit_code = setup.run_setup(
            ["--config", str(REPO_EXAMPLE_CONFIG)],
            environ={},
        )
        self.assertEqual(exit_code, 1)

    @patch("postgres_setup.setup.verify_users_table")
    @patch("postgres_setup.setup.apply_migrations", return_value=["001_initial_schema.sql"])
    @patch("postgres_setup.setup.connect_to_database")
    @patch("postgres_setup.setup.ensure_database_exists", return_value=True)
    def test_full_run_returns_0(
        self,
        mock_ensure_db: MagicMock,
        mock_connect: MagicMock,
        mock_apply: MagicMock,
        mock_verify: MagicMock,
    ) -> None:
        conn = MagicMock()
        mock_connect.return_value.__enter__.return_value = conn

        exit_code = setup.run_setup(
            ["--config", str(REPO_EXAMPLE_CONFIG)],
            environ={"DB_USER": "app_admin", "DB_PASSWORD": "secret"},
        )

        self.assertEqual(exit_code, 0)
        mock_ensure_db.assert_called_once()
        mock_apply.assert_called_once()
        mock_verify.assert_called_once()

    @patch("postgres_setup.setup.verify_users_table")
    @patch("postgres_setup.setup.apply_migrations")
    @patch("postgres_setup.setup.connect_to_database")
    @patch("postgres_setup.setup.ensure_database_exists")
    def test_verify_only_skips_db_creation_and_migrations(
        self,
        mock_ensure_db: MagicMock,
        mock_connect: MagicMock,
        mock_apply: MagicMock,
        mock_verify: MagicMock,
    ) -> None:
        conn = MagicMock()
        mock_connect.return_value.__enter__.return_value = conn

        exit_code = setup.run_setup(
            ["--config", str(REPO_EXAMPLE_CONFIG), "--verify-only"],
            environ={"DB_USER": "app_user", "DB_PASSWORD": "secret"},
        )

        self.assertEqual(exit_code, 0)
        mock_ensure_db.assert_not_called()
        mock_apply.assert_not_called()
        mock_verify.assert_called_once()

    @patch(
        "postgres_setup.setup.verify_users_table",
        side_effect=SchemaVerificationError("bad schema", ["missing column"]),
    )
    @patch("postgres_setup.setup.connect_to_database")
    def test_verification_failure_returns_exit_code_1(
        self,
        mock_connect: MagicMock,
        mock_verify: MagicMock,
    ) -> None:
        conn = MagicMock()
        mock_connect.return_value.__enter__.return_value = conn

        exit_code = setup.run_setup(
            ["--config", str(REPO_EXAMPLE_CONFIG), "--verify-only"],
            environ={"DB_USER": "app_user", "DB_PASSWORD": "secret"},
        )
        self.assertEqual(exit_code, 1)

    @patch("postgres_setup.setup.verify_users_table")
    @patch("postgres_setup.setup.apply_migrations", return_value=[])
    @patch("postgres_setup.setup.connect_to_database")
    @patch("postgres_setup.setup.ensure_database_exists", return_value=False)
    def test_create_users_table_false_still_requires_compatible_users_table(
        self,
        _mock_ensure_db: MagicMock,
        mock_connect: MagicMock,
        mock_apply: MagicMock,
        mock_verify: MagicMock,
    ) -> None:
        conn = MagicMock()
        mock_connect.return_value.__enter__.return_value = conn

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text(
                "database:\n"
                "  host: localhost\n"
                "  port: 5432\n"
                "  name: auth_app\n"
                "schema:\n"
                "  create_users_table: false\n",
                encoding="utf-8",
            )

            # Compatible existing table -> succeeds (0)
            self.assertEqual(
                setup.run_setup(
                    ["--config", str(cfg_path)],
                    environ={"DB_USER": "app_user", "DB_PASSWORD": "secret"},
                ),
                0,
            )
            mock_apply.assert_called_once()
            mock_verify.assert_called_once()

            # Missing or incompatible existing table -> fails (1)
            mock_verify.side_effect = SchemaVerificationError(
                "missing users", ["Table 'public.users' does not exist."]
            )
            self.assertEqual(
                setup.run_setup(
                    ["--config", str(cfg_path)],
                    environ={"DB_USER": "app_user", "DB_PASSWORD": "secret"},
                ),
                1,
            )


if __name__ == "__main__":
    unittest.main()
