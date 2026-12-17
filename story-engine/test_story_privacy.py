import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import daily_story as ds


class PrivacyTests(unittest.TestCase):
    def test_private_continuation_and_public_projection(self):
        marker = "UNPUBLISHED_ENDING_7e6d"
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            with patch.multiple(ds, FAKE=True, DRAFT=p/"draft.json", DATA=p/"public/data",
                                INDEX=p/"public/index.json", ARCHIVE=p/"public/archive",
                                STATE=p/"public/state.json"):
                date, later = "2001-01-01", "2001-01-02"
                draft = ds.advance(ds.start_serial(date, "fixture", "test", 3))
                draft["series"]["plan"][-1] = marker
                draft["bible"]["serialPlan"][-1] = marker
                draft["bible"]["world"] = {"rules": marker}
                draft["flags"] = [{"text": marker}]
                draft["consistency"]["overallAssessment"] = marker
                draft["pages"][0]["beat"]["nextChapter"] = marker
                ds.writer_put("draft.json", draft)
                rec = ds.publish(draft)
                nextd = ds.continue_serial(later, ds.latest_serial())
                self.assertEqual(nextd["series"]["episode"], 2)
                self.assertEqual(nextd["series"]["plan"][-1], marker)
                self.assertIn(marker, (p/".private/draft.json").read_text())
                self.assertIn(marker, (p/".private/records/2001-01-01.json").read_text())
                self.assertIn(marker, (p/".private/series/2001-01-01.json").read_text())
                for file in (p/"public").rglob("*"):
                    if file.is_file():
                        self.assertNotIn(marker, file.read_text())
                out = json.loads((ds.DATA / f"{date}.json").read_text())
                self.assertEqual([p["text"] for p in out["pages"]], [p["text"] for p in rec["pages"]])
                self.assertEqual(out["series"]["episode"], 1)
                self.assertTrue(out["readerEdition"])
                self.assertFalse(ds.DRAFT.exists())
                (p/".private/records/2001-01-01.json").unlink()
                with self.assertRaises(RuntimeError):
                    ds.latest_serial()

    def test_without_token_writer_state_stays_in_repository(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"STORY_PRIVATE_STATE_TOKEN": ""}), \
             patch.object(ds, "WRITER_DIR", Path(tmp) / "writer"):
            store = ds.open_writer_store()
            self.assertIsInstance(store, ds.LocalStore)
            store.put("records/2001-01-01.json", {"a": "あ"})
            self.assertEqual(store.get("records/2001-01-01.json"), {"a": "あ"})
            self.assertIsNone(store.get("draft.json"))
            with self.assertRaises(RuntimeError):
                store.put("../escape.json", {})

if __name__ == "__main__":
    unittest.main()
