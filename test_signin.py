import base64
import unittest
from unittest.mock import patch

from werkzeug.security import generate_password_hash

import app as app_module


def basic(user, password):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


class SignInTests(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()

    def env(self, **values):
        return patch.dict("os.environ", {"SECRET_KEY": "k", "SSK_API_ENABLED": "true", **values}, clear=True)

    def test_plain_password_signs_in(self):
        with self.env(WORKSPACE_USER="user1", WORKSPACE_PASSWORD="example-pass-1"):
            self.assertEqual(self.client.get("/", headers=basic("user1", "example-pass-1"), base_url="https://x").status_code, 200)
            self.assertEqual(self.client.get("/", headers=basic("user1", "wrong"), base_url="https://x").status_code, 401)

    def test_hash_still_works_and_spaces_in_username_are_ignored(self):
        with self.env(WORKSPACE_USER=" user1 \n", WORKSPACE_PASSWORD_HASH=generate_password_hash("pw")):
            self.assertEqual(self.client.get("/", headers=basic("user1", "pw"), base_url="https://x").status_code, 200)

    def test_refusal_logs_which_part_failed_without_values(self):
        with self.env(WORKSPACE_USER="user1", WORKSPACE_PASSWORD="secret-pw"), \
                self.assertLogs(app_module.app.logger, "WARNING") as logs:
            self.client.get("/", headers=basic("other", "secret-pw"), base_url="https://x")
        text = " ".join(logs.output)
        self.assertIn("does not match WORKSPACE_USER", text)
        self.assertNotIn("secret-pw", text)
        self.assertNotIn("other", text.replace("does not match", ""))

    def test_signin_check_reports_yes_no_only(self):
        with self.env(WORKSPACE_USER="user1 ", WORKSPACE_PASSWORD_HASH=' "bad hash"'):
            data = self.client.get("/signin-check").get_json()
        self.assertEqual(data["username_had_spaces"], True)
        self.assertEqual(data["password_hash_valid"], False)
        self.assertTrue(all(isinstance(v, bool) for v in data.values()))

    def test_no_password_setting_means_not_configured(self):
        with self.env(WORKSPACE_USER="user1"):
            self.assertEqual(self.client.get("/", base_url="https://x").status_code, 503)


if __name__ == "__main__":
    unittest.main()
