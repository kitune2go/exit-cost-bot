import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["STORY_FAKE"] = "1"
import daily_story as ds  # noqa: E402


class ParseJSON(unittest.TestCase):
    def test_fence_and_preface(self):
        self.assertEqual(ds.parse_json('はい。\n```json\n{"a": 1}\n```'), {"a": 1})

    def test_raw_newline_in_string(self):
        self.assertEqual(ds.parse_json('{"pageText": "一段落\n二段落"}')["pageText"], "一段落\n二段落")

    def test_truncated(self):
        r = ds.parse_json('{"macroArc": [{"page": 1, "beat": "序景"}, {"page": 2, "beat": "触')
        self.assertEqual(r["macroArc"][0]["beat"], "序景")

    def test_daily_quota_detection(self):
        self.assertTrue(ds._is_daily_quota('{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}'))
        self.assertFalse(ds._is_daily_quota('{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel"}'))


class Topics(unittest.TestCase):
    def test_override_wins(self):
        self.assertEqual(ds.pick_topic({"usedTopics": []}, "指定"), ("指定", "manual"))

    def test_list_then_auto(self):
        topics = ds.read_topics()
        self.assertTrue(topics, "themes.txt に題材がありません")
        self.assertEqual(ds.pick_topic({"usedTopics": []}, None), (topics[0], "list"))
        self.assertEqual(ds.pick_topic({"usedTopics": topics}, None), (None, "auto"))


class FakeRun(unittest.TestCase):
    def setUp(self):
        ds.CALLS["n"] = 0
        os.environ.pop("STORY_FAKE_QUOTA_AT", None)

    def test_story_shape_and_call_count(self):
        d = ds.advance(ds.new_draft("2000-01-01", "試運転", "manual", 6))
        self.assertEqual(ds.CALLS["n"], 9)  # 聖典1・ビート1・頁6・点検1
        self.assertEqual(len(d["pages"]), 6)
        self.assertEqual(d["summary"], "6頁までの要約")
        self.assertEqual(len(d["styles"]), 2)  # 3頁目で見本が1つ増える（6頁目は最終なので増えない）
        self.assertEqual(d["flags"][0]["paidPage"], 5)
        md = ds.to_markdown(ds.to_record(d))
        self.assertIn("## 6", md)

    def test_resume_after_quota(self):
        saved = {}
        os.environ["STORY_FAKE_QUOTA_AT"] = "5"  # 5回目（3頁目）で枠切れ
        d = ds.new_draft("2000-01-01", "試運転", "manual", 6)
        with self.assertRaises(ds.QuotaExhausted):
            ds.advance(d, save=lambda x: saved.update(x))
        self.assertEqual(len(saved["pages"]), 2)
        os.environ.pop("STORY_FAKE_QUOTA_AT")
        ds.CALLS["n"] = 0
        d = ds.advance(saved)
        self.assertEqual(len(d["pages"]), 6)
        self.assertEqual(ds.CALLS["n"], 5)  # 残り4頁＋点検だけ呼ぶ


class SerialRun(unittest.TestCase):
    def setUp(self):
        ds.CALLS["n"] = 0
        os.environ.pop("STORY_FAKE_QUOTA_AT", None)

    def test_three_episode_continuity(self):
        d = ds.advance(ds.start_serial("2000-01-01", "題材", "list", 6))
        first = ds.to_record(d)
        self.assertEqual(ds.CALLS["n"], 9)
        self.assertEqual(first["series"]["total"], 3)
        self.assertEqual(first["series"]["episode"], 1)
        self.assertEqual(len(first["series"]["recaps"]), 1)
        second = ds.continue_serial("2000-01-02", first)
        self.assertEqual(second["bible"]["title"], first["title"])
        self.assertEqual(second["discoveries"], first["discoveries"])
        self.assertEqual(second["flags"], first["flags"])
        self.assertIn(first["pages"][-1]["text"], second["previousTail"])
        self.assertIn("全体の問いは閉じず", ds.serial_context(second))
        ds.CALLS["n"] = 0
        second = ds.to_record(ds.advance(second))
        self.assertEqual(ds.CALLS["n"], 8)
        self.assertEqual(second["series"]["offset"], 6)
        self.assertEqual(len(second["series"]["recaps"]), 2)
        self.assertEqual(len({f["id"] for f in second["flags"]}), len(second["flags"]))
        self.assertEqual(second["flags"][-1]["plantedPage"], 7)
        third = ds.continue_serial("2000-01-03", second)
        self.assertIn("今回が最終回", ds.serial_context(third))
        third = ds.to_record(ds.advance(third))
        self.assertEqual(third["series"]["episode"], 3)
        self.assertEqual(len(third["series"]["recaps"]), 3)
        with self.assertRaises(ValueError):
            ds.continue_serial("2000-01-04", third)

    def test_serial_resume(self):
        os.environ["STORY_FAKE_QUOTA_AT"] = "5"
        d = ds.start_serial("2000-01-01", "題材", "list", 6)
        try:
            with self.assertRaises(ds.QuotaExhausted):
                ds.advance(d)
        finally:
            os.environ.pop("STORY_FAKE_QUOTA_AT", None)
        self.assertEqual(len(d["pages"]), 2)
        self.assertEqual(d["series"]["episode"], 1)
        ds.CALLS["n"] = 0
        ds.advance(d)
        self.assertEqual(ds.CALLS["n"], 5)
        self.assertEqual(ds.to_record(d)["series"]["episode"], 1)

    def test_published_serial_lookup_and_legacy(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with patch.multiple(ds, DATA=root / "data", INDEX=root / "index.json",
                                ARCHIVE=root / "archive", STATE=root / "state.json",
                                DRAFT=root / "draft.json"):
                ds.publish(ds.advance(ds.new_draft("2000-01-01", "旧作", "list", 3)))
                self.assertIsNone(ds.latest_serial())
                first = ds.publish(ds.advance(ds.start_serial("2000-01-02", "新作", "list", 3)))
                self.assertEqual(ds.latest_serial()["date"], first["date"])
                second = ds.publish(ds.advance(ds.continue_serial("2000-01-03", first)))
                ds.publish(ds.advance(ds.continue_serial("2000-01-04", second)))
                self.assertIsNone(ds.latest_serial())
                self.assertEqual(len(ds.load_json(ds.INDEX, [])), 4)
                self.assertEqual(ds.load_json(ds.STATE, {})["usedTopics"], ["旧作", "新作"])


if __name__ == "__main__":
    unittest.main()
