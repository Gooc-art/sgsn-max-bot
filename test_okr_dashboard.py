import base64
import hmac
import json
import tempfile
import time
import unittest
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import okr_data
import okr_storage
import okr_web


def signed_init_data(user_id, stamp, signing_key):
    fields = {
        "auth_date": str(stamp),
        "query_id": "test",
        "user": json.dumps({"id": user_id, "first_name": "Сотрудник"}, ensure_ascii=False),
    }
    message = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    return urllib.parse.urlencode({**fields, "hash": hmac.digest(signing_key, message.encode(), "sha256").hex()})


class OkrDashboardTest(unittest.TestCase):
    def test_schedule_uses_two_ynao_slots(self):
        timezone = okr_data.TIMEZONE
        for hour, expected_slot, next_hour, next_day in [(7, 14, 8, 17), (8, 8, 14, 17), (14, 14, 8, 18)]:
            now = datetime(2026, 12, 17, hour, tzinfo=timezone)
            slot, upcoming = okr_data.sync_window(now)
            self.assertEqual(slot.hour, expected_slot)
            self.assertEqual((upcoming.day, upcoming.hour), (next_day, next_hour))

    def test_sync_reuses_snapshot_for_the_same_slot(self):
        slot = datetime(2026, 12, 17, 8, tzinfo=okr_data.TIMEZONE)
        saved = {"slot": slot.isoformat(timespec="seconds")}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "snapshot.json"
            okr_data.write_snapshot(path, saved)
            with mock.patch.object(okr_data, "SNAPSHOT", path), mock.patch.object(okr_data.ditable, "Ditable") as client:
                self.assertEqual(okr_data.synchronize(slot), saved)
                client.assert_not_called()
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_max_signature_checks_user_expiry_duplicate_fields_and_tampering(self):
        key = hmac.digest(b"WebAppData", b"test-bot-token", "sha256")
        stamp = int(time.time())
        raw = signed_init_data(42, stamp, key)
        self.assertEqual(okr_web.max_user_id(raw, key, stamp), "42")
        self.assertIsNone(okr_web.max_user_id(raw, key, stamp + 3601))
        self.assertIsNone(okr_web.max_user_id(raw + "&user=%7B%22id%22%3A99%7D", key, stamp))
        self.assertIsNone(okr_web.max_user_id(raw.replace("query_id=test", "query_id=edited"), key, stamp))
        self.assertIsNone(okr_web.max_user_id(raw, b"wrong key", stamp))

    def test_rates_and_durations_respect_rows_and_outcomes(self):
        orders = okr_data.order_report([
            {"Дата приказа": "10.10.2026", "ЗОС/Отказ": "ЗОС", "Кол-во дней с завершения проверки до выдачи ЗОС": 5},
            {"Дата приказа": "14.10.2026", "ЗОС/Отказ": "Отказ в выдаче ЗОС", "Кол-во дней с завершения проверки до выдачи ЗОС": 7},
            {"Дата приказа": "14.10.2025", "ЗОС/Отказ": "ЗОС", "Кол-во дней с завершения проверки до выдачи ЗОС": 2},
        ])
        self.assertEqual((orders["issued"], orders["refusals"], orders["average_days"]), (1, 1, 5))
        self.assertEqual(orders["quarters"], [0, 0, 0, 1])
        self.assertEqual([row["tone"] for row in orders["records"]], ["risk", "good"])

        def builder(name, score, checked):
            return {
                "Наименование застройщика": name, "Период проведения": "01.11.2026 – 03.11.2026",
                "Количество баллов по результатам рейтинга": score, "уник_застр": checked,
            }
        ratings = okr_data.builder_report([
            builder("Пример", 100, True), builder("Пример", 30, None),
            builder("Ямал", 52, True), builder("Ямал", 100, True),
        ])
        self.assertEqual((ratings["rated"], ratings["perfect"], ratings["conflicts"]), (1, 1, 1))

    def test_storage_link_is_short_lived_and_fits_the_max_start_payload(self):
        storage = okr_storage.Storage("a" * 63, "test-access-key", "test-secret-key")
        stamp = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)
        payload = okr_storage.launch_payload(storage, stamp)
        self.assertRegex(payload, r"^[A-Za-z0-9_-]{1,512}$")
        decoded = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode()
        bucket, query = decoded.split("?")
        self.assertEqual(bucket, storage.bucket)
        fields = urllib.parse.parse_qs(query)
        self.assertEqual(fields["X-Amz-Date"], ["20261217T080000Z"])
        self.assertEqual(fields["X-Amz-Expires"], ["180"])
        self.assertRegex(fields["X-Amz-Signature"][0], r"^[a-f0-9]{64}$")
        self.assertNotIn(storage.secret_key, decoded)

    def test_publish_refuses_the_public_frontend_bucket(self):
        storage = okr_storage.Storage("okr-public", "test-access-key", "test-secret-key")
        with (
            mock.patch.object(okr_storage, "configured_storage", return_value=storage),
            mock.patch.object(okr_storage, "put_snapshot") as upload,
        ):
            for url in (
                "https://okr-public.storage.yandexcloud.net/okr.html",
                "https://storage.yandexcloud.net/okr-public/okr.html",
            ):
                with mock.patch.object(okr_data, "web_url", return_value=url), self.assertRaises(ValueError):
                    okr_data.publish({})
            upload.assert_not_called()


if __name__ == "__main__":
    unittest.main()
