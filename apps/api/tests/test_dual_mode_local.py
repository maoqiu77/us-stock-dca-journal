from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core import auth, database, settings
from app.main import app


class LocalModeTest(TestCase):
    def test_local_mode_keeps_fixed_identity_and_health(self):
        with patch.dict("os.environ", {"APP_MODE": "local"}):
            client = TestClient(app)
            self.assertFalse(database.use_cloud_db())
            self.assertEqual(settings.get_app_mode(), "local")
            self.assertEqual(auth.get_active_user_id(), "local-default")
            self.assertEqual(client.get("/health").json(), {"status": "ok"})
            self.assertEqual(client.get("/api/health").json()["mode"], "local")
            self.assertFalse(client.get("/api/meta").json()["authRequired"])
            self.assertEqual(client.get("/api/me").json()["id"], "local-default")
