"""Run cloud API tests on disposable data with an in-process identity verifier."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/api"))
sys.path.insert(0, str(ROOT / "scripts"))

from test_api import isolated_data

if __name__ == "__main__":
    with isolated_data():
        tests = unittest.defaultTestLoader.discover(str(ROOT / "apps/api/tests_cloud"))
        result = unittest.TextTestRunner(verbosity=2).run(tests)
    sys.exit(int(not result.wasSuccessful() or not result.testsRun))
