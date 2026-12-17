import base64
import hmac
import json
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

import okr_function as f

NOW = 1771409719
KEY = bytes(range(32))
SNAP = {"year": 2026, "updated_at": "2026-12-17T17:00:00+05:00",
        **{key: {"records": []} for key in ("quality","orders","builders")}}


def signed(uid=123, stamp=NOW):
    pairs = [("auth_date", str(stamp)), ("user", json.dumps({"id": uid}))]
    msg = "\n".join(f"{k}={v}" for k,v in pairs).encode()
    return urlencode([*pairs, ("hash", hmac.digest(KEY, msg, "sha256").hex())])


class HandlerTests(unittest.TestCase):
    def setUp(self):
        for p in (patch.dict(f.os.environ, {"SGSN_OKR_MAX_SIGNING_KEY": KEY.hex()}),
                  patch.object(f.time, "time", return_value=NOW)):
            p.start()
            self.addCleanup(p.stop)
        self.policy = {"updated_at": NOW, "max_user_ids": ["123"]}
        self.mock = patch.object(f, "read_private_object", side_effect=self.read)
        self.storage = self.mock.start()
        self.addCleanup(self.mock.stop)

    def read(self, _context, name, _limit):
        return json.dumps(self.policy if name == "okr-viewers.json" else SNAP).encode()

    def call(self, body="", method="POST", origin=f.ORIGIN, encoded=False):
        return f.handler({"httpMethod": method, "headers": {"Origin": origin},
                          "body": body, "isBase64Encoded": encoded}, None)

    def test_allowed(self):
        self.assertEqual(self.call(signed())["statusCode"], 200)
        self.assertEqual(self.storage.call_count, 2)

    def test_denied(self):
        self.assertEqual(self.call(signed(456))["statusCode"], 403)
        self.assertEqual([x.args[1] for x in self.storage.call_args_list], [f.VIEWERS_OBJECT])

    def test_no_signature(self):
        self.assertEqual(self.call("user=123")["statusCode"], 401)
        self.storage.assert_not_called()

    def test_tampered(self):
        self.assertEqual(self.call(signed() + "&extra=1")["statusCode"], 401)
        self.storage.assert_not_called()

    def test_old(self):
        self.assertEqual(self.call(signed(stamp=NOW-3601))["statusCode"], 401)

    def test_wrong_origin(self):
        r=self.call(signed(), origin="https://invalid.example")
        self.assertEqual(r["statusCode"], 403)
        self.assertNotIn("Access-Control-Allow-Origin", r["headers"])
        self.storage.assert_not_called()

    def test_preflight(self):
        r=self.call(method="OPTIONS")
        self.assertEqual(r["statusCode"], 204)
        self.assertEqual(r["headers"]["Access-Control-Allow-Origin"], f.ORIGIN)
        self.storage.assert_not_called()

    def test_expired_policy(self):
        self.policy["updated_at"] -= 301
        self.assertEqual(self.call(signed())["statusCode"], 503)
        self.assertEqual(self.storage.call_count, 1)

    def test_base64_event(self):
        self.assertEqual(self.call(base64.b64encode(signed().encode()).decode(), encoded=True)["statusCode"], 200)

    def test_response_not_cached(self):
        self.assertIn("no-store", self.call(signed())["headers"]["Cache-Control"])


if __name__ == "__main__":
    unittest.main()
