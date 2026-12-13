import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("STORY_FAKE", "1")
import daily_story as ds  # noqa: E402


class ParseJSON(unittest.TestCase):
    def test_fence_and_preface(self):
        self.assertEqual(ds.parse_json('はい。\n```json\n{"a": 1}\n```'), {"a": 1})

    def test_raw_newline_in_string(self):
        self.assertEqual(ds.parse_json('{"pageText": "一段落\n二段落"}')["pageText"], "一段落\n二段落")

    def test_truncated(self):
        r = ds.parse_json('{"macroArc": [{"page": 1, "beat": "序景"}, {"page": 2, "beat": "触')
        self.assertEqual(r["macroArc"][0]["beat"], "序景")


class Topics(unittest.TestCase):
    def test_override_wins(self):
        self.assertEqual(ds.pick_topic({"usedTopics": []}, "指定"), ("指定", "manual"))

    def test_list_then_auto(self):
        topics = ds.read_topics()
        self.assertTrue(topics, "themes.txt に題材がありません")
        self.assertEqual(ds.pick_topic({"usedTopics": []}, None), (topics[0], "list"))
        self.assertEqual(ds.pick_topic({"usedTopics": topics}, None), (None, "auto"))


class FakeRun(unittest.TestCase):
    def test_story_shape(self):
        rec = ds.write_story("試運転", 6)
        self.assertEqual(len(rec["pages"]), 6)
        self.assertEqual([a["page"] for a in rec["macroArc"]], [1, 2, 3, 4, 5, 6])
        self.assertTrue(rec["flags"])
        self.assertGreaterEqual(len(rec["bible"]["styleSamples"]), 2)  # 3頁目で見本が増える
        rec["date"] = "2000-01-01"
        md = ds.to_markdown(rec)
        self.assertIn("## 6", md)
        json.dumps(rec, ensure_ascii=False)


if __name__ == "__main__":
    unittest.main()
