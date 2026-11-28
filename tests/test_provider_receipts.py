from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from trustrsi.evidence.provider_receipts import settled


class ProviderReceiptTests(unittest.TestCase):
    def test_replay_skips_only_the_witnessed_invalid_response(self):
        endpoint = "https://api.deepseek.com/chat/completions"
        message = json.dumps({"model": "deepseek-flash"})
        checksum = sha256((endpoint + "\0" + message).encode()).hexdigest()
        with TemporaryDirectory() as work:
            run = Path(work)
            directory = run / "provider-chat"
            directory.mkdir()
            with sqlite3.connect(directory / "deepseek-debug.sqlite3") as db:
                db.execute("CREATE TABLE settings (value TEXT)")
                db.execute(
                    "INSERT INTO settings VALUES (?)",
                    (json.dumps({"endpoint": endpoint}),),
                )
                db.execute(
                    "CREATE TABLE calls (call_id TEXT PRIMARY KEY, status TEXT, request_hash TEXT,"
                    " request TEXT, response TEXT, input_reported INTEGER, output_reported INTEGER)"
                )
                db.executemany(
                    "INSERT INTO calls VALUES (?, ?, ?, ?, ?, 1, 1)",
                    [
                        ("one", "success", checksum, message, message),
                        ("two", "invalid_response", checksum, message, message),
                    ],
                )
                db.commit()
                kept = list(settled(run, "chat", endpoint, witnessed_rejection="two"))
                self.assertEqual([row[0] for row in kept], ["one"])
                for unrelated in (None, "one"):
                    with (
                        self.subTest(unrelated=unrelated),
                        self.assertRaises(ValueError),
                    ):
                        list(
                            settled(
                                run, "chat", endpoint, witnessed_rejection=unrelated
                            )
                        )

                db.execute("UPDATE calls SET status='pending' WHERE call_id='two'")
                db.commit()
                with self.assertRaises(ValueError):
                    list(settled(run, "chat", endpoint, witnessed_rejection="two"))
