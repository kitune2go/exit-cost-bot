import json
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from contextlib import ExitStack, redirect_stdout
from unittest.mock import patch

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


class TemporaryOutage(unittest.TestCase):
    def setUp(self):
        ds.CALLS["n"] = 0

    def test_transient_codes_exhaust_both_models(self):
        for code in (0, 429, 500, 503):
            with self.subTest(code=code), patch.object(ds, "FAKE", False), \
                 patch.dict(os.environ, {"GEMINI_API_KEY": "mock", "GEMINI_MODEL": "gemini-flash-latest"}), \
                 patch.object(ds.time, "sleep"), patch.object(ds, "_post", return_value=(code, "")) as post:
                with self.assertRaises(ds.TemporaryAIError):
                    ds.ask("test")
                self.assertEqual(post.call_count, 6)
                self.assertEqual([call.args[2]["model"] for call in post.call_args_list],
                                 ["gemini-flash-latest"] * 3 + ["gemini-flash-lite-latest"] * 3)

    def test_quota_and_permanent_errors_remain_distinct(self):
        with patch.object(ds, "FAKE", False), patch.dict(os.environ, {"GEMINI_API_KEY": "mock"}), \
             patch.object(ds.time, "sleep"), patch.object(ds, "_post") as post:
            post.return_value = (429, "requests_per_day")
            with self.assertRaises(ds.QuotaExhausted):
                ds.ask("test")
            self.assertEqual(post.call_count, 2)
            post.reset_mock()
            post.return_value = (401, "")
            with self.assertRaises(RuntimeError):
                ds.ask("test")
            self.assertEqual(post.call_count, 2)

    def test_recovery_on_fallback(self):
        success = json.dumps({"choices": [{"message": {"content": '{"ok": true}'}}]})
        with patch.object(ds, "FAKE", False), patch.dict(os.environ, {"GEMINI_API_KEY": "mock"}), \
             patch.object(ds.time, "sleep"), patch.object(ds, "_post",
                side_effect=[(503, "")] * 3 + [(200, success)]) as post:
            self.assertEqual(ds.ask("test"), {"ok": True})
            self.assertEqual(post.call_count, 4)

    def test_checkpoint_resume_and_no_duplicate(self):
        # The real public-repository fallback store, with AI responses mocked.
        # Exercise failures before page one, during writing, and during review.
        original_ask = ds.ask
        for fail_at, expected_pages in ((1, 0), (4, 1), (6, 3)):
            with self.subTest(fail_at=fail_at), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                store = ds.LocalStore(root / "writer")
                output = root / "output"
                summary = root / "summary"
                date = "2000-01-01"
                ds.CALLS["n"] = 0
                def flaky(prompt, temperature=0.85, fake=None, **kwargs):
                    with patch.object(ds, "FAKE", True):
                        if ds.CALLS["n"] + 1 == fail_at:
                            ds.CALLS["n"] += 1
                            raise ds.TemporaryAIError("gemini-flash-lite-latest: 503")
                        return original_ask(prompt, temperature, fake, **kwargs)
                def recovered(prompt, temperature=0.85, fake=None, **kwargs):
                    with patch.object(ds, "FAKE", True):
                        return original_ask(prompt, temperature, fake, **kwargs)
                with patch.multiple(ds, FAKE=False, DATA=root/"data", INDEX=root/"index.json",
                                    ARCHIVE=root/"archive", STATE=root/"state.json"), \
                     patch.object(ds, "open_writer_store", return_value=store), \
                     patch.dict(os.environ, {"STORY_DATE": date, "STORY_PAGES": "3", "STORY_TOPIC": "fixture",
                             "STORY_FORCE": "", "STORY_CHECK": "1", "STORY_FAKE_QUOTA_AT": "",
                             "GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(summary)}):
                    with patch.object(ds, "ask", side_effect=flaky):
                        ds.main()
                    draft = store.get("draft.json")
                    self.assertEqual(len(draft["pages"]), expected_pages)
                    self.assertFalse(ds.INDEX.exists())
                    self.assertFalse((ds.DATA / f"{date}.json").exists())
                    self.assertIn("temporary_failure=true", output.read_text())
                    self.assertIn("未刊行", summary.read_text())
                    with patch.object(ds, "ask", side_effect=recovered) as ask:
                        ds.main()
                        self.assertEqual(ask.call_count, 7 - fail_at)
                        record = ds.load_json(ds.DATA / f"{date}.json", None)
                        self.assertEqual(len(record["pages"]), 3)
                        self.assertEqual(record["series"]["episode"], 1)
                        self.assertEqual([p["text"] for p in record["pages"][:expected_pages]],
                                         [p["text"] for p in draft["pages"]])
                        before = ask.call_count
                        ds.main()
                        self.assertEqual(ask.call_count, before)
                        self.assertEqual(len(ds.load_json(ds.INDEX, [])), 1)


def ai_response(value, finish_reason="stop"):
    return (200, json.dumps({"choices": [{"message": {"content": json.dumps(value, ensure_ascii=False)},
                                         "finish_reason": finish_reason}],
                             "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30}}))


class InvalidResponses(unittest.TestCase):
    def setUp(self):
        ds.CALLS["n"] = 0
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(ds, "FAKE", False))
        self.stack.enter_context(patch.dict(os.environ, {"GEMINI_API_KEY": "mock-key",
                                                        "GEMINI_MODEL": "gemini-flash-latest"}))
        self.stack.enter_context(patch.object(ds.time, "sleep"))
        self.post = self.stack.enter_context(patch.object(ds, "_post"))

    def test_today_failure_then_valid_fallback(self):
        # Reproduce #38: Flash transport/503 failures followed by a parseable
        # HTTP 200 with no macroArc; the next Lite attempt must recover.
        valid = ds._fake_beats(6)
        self.post.side_effect = [(0, ""), (503, ""), (503, ""), ai_response({}), ai_response(valid)]
        result = ds.ask("test", stage="beats", validate=lambda r: ds.validate_beats(r, 6))
        self.assertEqual(result, valid)
        self.assertEqual(self.post.call_count, 5)
        self.assertEqual([c.args[2]["model"] for c in self.post.call_args_list],
                         ["gemini-flash-latest"] * 3 + ["gemini-flash-lite-latest"] * 2)

    def test_malformed_response_exhaustion(self):
        invalid = [(200, "{broken"), (200, "{}"), ai_response({}),
                   ai_response({"macroArc": []}), ai_response({"macroArc": "not-array"}),
                   ai_response({"macroArc": [{}] * 6}),
                   ai_response(ds._fake_beats(5)), ai_response(ds._fake_beats(7)),
                   ai_response(ds._fake_beats(6), "length"),
                   ai_response(ds._fake_beats(6), "content_filter")]
        for response in invalid:
            with self.subTest(response=response):
                self.post.reset_mock()
                self.post.return_value = response
                with self.assertRaises(ds.TemporaryAIError):
                    ds.ask("test", stage="beats", validate=lambda r: ds.validate_beats(r, 6))
                self.assertEqual(self.post.call_count, 6)

    def test_validators_retry_invalid_data_at_every_stage(self):
        cases = [
            ("bible", {**ds.FAKE_BIBLE, "serialPlan": []},
             {**ds.FAKE_BIBLE, "serialPlan": ["導入", "展開", "結末"]},
             lambda r: ds.validate_bible(r, serial=True)),
            ("page_2", {**ds._fake_page(2)(), "pageText": " "}, ds._fake_page(2)(), ds.validate_page),
            ("page_2", {**ds._fake_page(2)(), "foreshadowPaidOff": 1}, ds._fake_page(2)(), ds.validate_page),
            ("page_2", {**ds._fake_page(2)(), "summary": None}, ds._fake_page(2)(), ds.validate_page),
            ("review", {"issues": []}, {"issues": [], "overallAssessment": "OK"}, ds.validate_review),
        ]
        for stage, bad, good, validator in cases:
            with self.subTest(stage=stage, bad=bad):
                self.post.reset_mock()
                self.post.side_effect = [ai_response(bad), ai_response(good)]
                self.assertEqual(ds.ask("test", stage=stage, validate=validator), good)
                self.assertEqual(self.post.call_count, 2)

    def test_metadata_does_not_log_prompt_or_response(self):
        marker = "SENSITIVE_UNPUBLISHED_MANUSCRIPT"
        self.post.side_effect = [ai_response({marker: marker}), ai_response(ds._fake_beats(3))]
        output = io.StringIO()
        with redirect_stdout(output):
            ds.ask(marker, stage="beats", validate=lambda r: ds.validate_beats(r, 3))
        log = output.getvalue()
        self.assertNotIn(marker, log)
        self.assertNotIn("mock-key", log)
        self.assertIn("invalid_response stage=beats macroArc: required_array", log)
        self.assertIn("finish_reason=stop", log)
        self.assertIn("completion_tokens=20", log)
        self.assertIn("200 stage=beats attempt=2/3 valid", log)

    def test_invalid_data_checkpoint_resume_all_stages(self):
        bible = {**ds.FAKE_BIBLE, "serialPlan": ["導入", "展開", "結末"]}
        responses = [bible, ds._fake_beats(3), *[ds._fake_page(i)() for i in (1, 2, 3)],
                     {"issues": [], "overallAssessment": "OK"}]
        for fail_at, pages in ((0, 0), (1, 0), (3, 1), (5, 3)):
            with self.subTest(stage=fail_at), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                store = ds.LocalStore(root / "writer")
                date = "2000-01-01"
                output = root / "output"
                self.post.reset_mock()
                self.post.side_effect = [ai_response(r) for r in responses[:fail_at]] + [ai_response({})] * 6
                with patch.multiple(ds, DATA=root/"data", INDEX=root/"index.json",
                                    ARCHIVE=root/"archive", STATE=root/"state.json"), \
                     patch.object(ds, "open_writer_store", return_value=store), \
                     patch.dict(os.environ, {"STORY_DATE": date, "STORY_PAGES": "3", "STORY_TOPIC": "fixture",
                             "STORY_FORCE": "", "STORY_CHECK": "1", "GITHUB_OUTPUT": str(output),
                             "GITHUB_STEP_SUMMARY": str(root/"summary")}):
                    ds.main()
                    draft = store.get("draft.json")
                    self.assertEqual(self.post.call_count, fail_at + 6)
                    self.assertEqual(draft["date"], date)
                    self.assertEqual(len(draft["pages"]), pages)
                    if fail_at <= 1:
                        self.assertIsNone(draft["arc"])
                    if fail_at == 0:
                        self.assertIsNone(draft["bible"])
                    self.assertIsNone(draft["consistency"])
                    self.assertFalse(ds.INDEX.exists())
                    self.assertFalse((ds.DATA / f"{date}.json").exists())
                    self.assertIn("temporary_failure=true", output.read_text())
                    self.post.reset_mock()
                    self.post.side_effect = [ai_response(r) for r in responses[fail_at:]]
                    ds.main()
                    self.assertEqual(self.post.call_count, len(responses) - fail_at)
                    record = ds.load_json(ds.DATA / f"{date}.json", {})
                    self.assertEqual(record["series"]["episode"], 1)
                    self.assertEqual(len(record["pages"]), 3)
                    self.assertEqual([p["text"] for p in record["pages"][:pages]],
                                     [p["text"] for p in draft["pages"]])
                    ds.main()
                    self.assertEqual(self.post.call_count, len(responses) - fail_at)
                    self.assertEqual(len(ds.load_json(ds.INDEX, [])), 1)

    def test_existing_serial_survives_invalid_beats(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            store = ds.LocalStore(root / "writer")
            first_date, second_date = "2000-01-01", "2000-01-02"
            with patch.multiple(ds, DATA=root/"data", INDEX=root/"index.json", ARCHIVE=root/"archive",
                                STATE=root/"state.json", DRAFT=root/"draft.json"), \
                 patch.object(ds, "open_writer_store", return_value=store), \
                 patch.dict(os.environ, {"STORY_DATE": second_date, "STORY_PAGES": "3",
                         "STORY_TOPIC": "", "STORY_FORCE": "", "STORY_CHECK": "1",
                         "GITHUB_OUTPUT": str(root/"output"), "GITHUB_STEP_SUMMARY": str(root/"summary")}):
                with patch.object(ds, "FAKE", True):
                    first = ds.advance(ds.start_serial(first_date, "fixture", "list", 3))
                ds.PRIVATE = store
                ds.publish(first)
                original = (ds.DATA / f"{first_date}.json").read_bytes()
                self.post.side_effect = [(0, ""), (503, ""), (503, "")] + [ai_response({})] * 3
                ds.main()
                saved = store.get("draft.json")
                self.assertEqual(saved["date"], second_date)
                self.assertEqual(saved["series"]["episode"], 2)
                self.assertEqual(saved["series"]["plan"], first["series"]["plan"])
                self.assertIsNone(saved["arc"])
                self.assertEqual(saved["pages"], [])
                self.assertFalse((ds.DATA / f"{second_date}.json").exists())
                self.assertEqual(len(ds.load_json(ds.INDEX, [])), 1)
                self.post.reset_mock()
                self.post.side_effect = [ai_response(r) for r in [
                    ds._fake_beats(3), *[ds._fake_page(i)() for i in (1, 2, 3)],
                    {"issues": [], "overallAssessment": "OK"}]]
                ds.main()
                second = ds.load_json(ds.DATA / f"{second_date}.json", {})
                self.assertEqual(second["series"]["episode"], 2)
                self.assertEqual(second["series"]["offset"], 3)
                self.assertEqual(self.post.call_count, 5)
                self.assertEqual((ds.DATA / f"{first_date}.json").read_bytes(), original)
                self.assertEqual(len(ds.load_json(ds.INDEX, [])), 2)


class Topics(unittest.TestCase):
    def test_override_wins(self):
        self.assertEqual(ds.pick_topic({"usedTopics": []}, "指定"), ("指定", "manual"))

    def test_list_then_auto(self):
        topics = ds.read_topics()
        self.assertTrue(topics, "themes.txt に題材がありません")
        self.assertEqual(ds.pick_topic({"usedTopics": []}, None), (topics[0], "list"))
        self.assertEqual(ds.pick_topic({"usedTopics": topics}, None), (None, "auto"))


    def test_editorial_rotation_counts_works_not_episodes(self):
        h = {"title": "同じ連載", "source": "auto", "seriesId": "s1", "genre": "冒険"}
        a = ds.editorial_brief({"history": []})
        b = ds.editorial_brief({"history": [h, h, h]})
        c = ds.editorial_brief({"history": [h, {**h, "seriesId": "s2", "title": "別作品"}]})
        self.assertIn(ds.EDITORIAL_ROTATION[0], a)
        self.assertIn(ds.EDITORIAL_ROTATION[1], b)
        self.assertIn(ds.EDITORIAL_ROTATION[2], c)
        self.assertIn("同じ連載", b)
        self.assertIn("冒険", b)

    def test_pending_queue_varies_and_preserves_old_topics(self):
        topics = ds.read_topics()
        self.assertIn("団地の給水塔に、毎晩だれかが登っている", topics)
        self.assertIn("五ドルで命を買われたbot", topics)
        self.assertEqual(len(topics), len(set(topics)))
        self.assertIn("海洋冒険", topics[2])
        self.assertIn("歴史喜劇", topics[3])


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

