import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import manual_queue as q


class ManualQueueTests(unittest.TestCase):
    def test_daily_idempotency(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(q, "ROOT", Path(tmp)):
            q.generate("ledger", "2026-12-13", lambda entries: {"kind": "aphorism", "posts": ["原稿"]})
            def forbidden(entries):
                self.fail("Must not regenerate existing daily draft")
            q.generate("ledger", "2026-12-13", forbidden)
            self.assertEqual(q.read_queue("ledger")["entries"][0]["posts"], ["原稿"])

    def test_aphorism_cursor(self):
        with patch.object(q.bot, "load_state", return_value={"posted_links": [], "next_index": 1}), \
             patch.object(q.bot, "fetch_news", return_value=None), \
             patch.object(q.bot, "load_posts", return_value=["一", "二", "三"]):
            self.assertEqual(q.ledger([{"kind": "aphorism"}])["posts"], ["三"])

    def test_weight_and_thread(self):
        q.validate({"posts": ["あ" * 128 + "\nhttps://example.com", "返信"]})
        with self.assertRaises(ValueError):
            q.validate({"posts": ["あ" * 141]})

    def test_empty_day_can_retry(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(q, "ROOT", Path(tmp)):
            q.generate("kyo", "2026-12-13", lambda entries: {"posts": [], "note": "候補なし"})
            q.generate("kyo", "2026-12-13", lambda entries: {"posts": ["親", "返信"]})
            self.assertEqual(len(q.read_queue("kyo")["entries"]), 1)
            self.assertEqual(q.read_queue("kyo")["entries"][0]["posts"], ["親", "返信"])
