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


if __name__ == "__main__":
    unittest.main()
