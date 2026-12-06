import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect

from app.core import settings
from app.core.database import init_db
from app.core.db.engine import dispose_engines, get_engine, verify_cloud_schema


class CloudMigrationGuardTests(unittest.TestCase):
    def test_runtime_refuses_missing_or_old_schema_without_creating_tables(self):
        config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        with TemporaryDirectory() as directory:
            self.addCleanup(dispose_engines)
            with patch.dict(os.environ, {
                "APP_MODE": "cloud",
                "DATABASE_URL": f"sqlite:///{directory}/migration.db",
                "CLOUD_AUTO_CREATE_SCHEMA": "0",
            }):
                with self.assertRaisesRegex(RuntimeError, "Alembic head"):
                    init_db()
                self.assertEqual(inspect(get_engine()).get_table_names(), [])
                command.upgrade(config, "0001_initial_cloud_schema")
                with self.assertRaisesRegex(RuntimeError, "Alembic head"):
                    verify_cloud_schema()
                command.upgrade(config, "head")
                init_db()
                command.upgrade(config, "head")
                dispose_engines()
                verify_cloud_schema()
                dispose_engines()

    def test_default_bootstrap_is_only_for_sqlite(self):
        for url, expected in [("postgresql+psycopg://postgres/journal", False), ("sqlite:///fixture.db", True)]:
            with self.subTest(url=url), patch.dict(os.environ, {
                "APP_MODE": "cloud", "DATABASE_URL": url, "CLOUD_AUTO_CREATE_SCHEMA": "",
            }):
                self.assertIs(settings.should_auto_create_cloud_schema(), expected)
