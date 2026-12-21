import json
import os
import tempfile
import unittest

import search


def write_transcript(base, session_rel, task, denoise, transmissions):
    stem = os.path.splitext(session_rel)[0]
    path = os.path.join(base, f"{stem}.{'translation' if task == 'translate' else 'transcript'}.{denoise}.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"task": task, "denoise": denoise, "transmissions": transmissions}, f, ensure_ascii=False)


def tx(index, stamp, text, language="en", offset=0.0):
    return {"index": index, "original_timestamp": stamp, "offset_seconds": offset,
            "duration_seconds": 4.0, "language": language, "text": text}


SESSION_A = "145.500/2026/12/20/sessions/145.500_Net_20261220_071500_session_3.mp3"
SESSION_B = "145.500/2026/12/21/sessions/145.500_Net_20261221_071500_session_2.mp3"


class SearchTranscripts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = self.tmp.name
        write_transcript(self.base, SESSION_A, "transcribe", "off", [
            tx(1, "20261220_071500", "This is VU2ABC net control"),
            tx(2, "20261220_071510", "VU22PR checking in, five by nine", offset=5.2),
            tx(3, "20261220_071520", "નમસ્તે VU2XYZ", language="gu", offset=10.4),
        ])
        write_transcript(self.base, SESSION_B, "transcribe", "off", [
            tx(1, "20261221_071500", "Victor Uniform two two Papa Romeo here"),
            tx(2, "20261221_071505", "vu22pr good morning", offset=4.4),
        ])

    def test_finds_text_case_insensitively_newest_first(self):
        hits = search.search_transcripts(self.base, "VU22PR")
        self.assertEqual([h["original_timestamp"] for h in hits], ["20261221_071505", "20261220_071510"])
        first = hits[0]
        self.assertEqual(first["session"], SESSION_B)
        self.assertEqual(first["offset_seconds"], 4.4)
        self.assertEqual(first["task"], "transcribe")

    def test_callsign_matches_with_or_without_spaces(self):
        self.assertEqual(len(search.search_transcripts(self.base, "VU2 2PR")), 2)
        write_transcript(self.base, SESSION_A.replace("_3.mp3", "_9.mp3"), "transcribe", "off",
                         [tx(1, "20261220_090000", "this is VU 22 PR")])
        self.assertEqual(len(search.search_transcripts(self.base, "vu22pr")), 3)

    def test_gujarati_text_matches(self):
        hits = search.search_transcripts(self.base, "નમસ્તે")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["language"], "gu")

    def test_one_hit_per_transmission_preferring_no_denoise(self):
        write_transcript(self.base, SESSION_B, "transcribe", "strong", [
            tx(1, "20261221_071500", "Victor Uniform"),
            tx(2, "20261221_071505", "VU22PR good morning", offset=4.4),
        ])
        hits = search.search_transcripts(self.base, "vu22pr")
        session_b = [h for h in hits if h["session"] == SESSION_B]
        self.assertEqual(len(session_b), 1)
        self.assertEqual(session_b[0]["denoise"], "off")

    def test_translation_is_searched_separately(self):
        write_transcript(self.base, SESSION_A, "translate", "off", [tx(3, "20261220_071520", "Hello VU2XYZ")])
        hits = search.search_transcripts(self.base, "hello")
        self.assertEqual([(h["task"], h["index"]) for h in hits], [("translate", 3)])

    def test_date_range_filters_by_transmission_date(self):
        hits = search.search_transcripts(self.base, "vu22pr", date_from="2026-12-21")
        self.assertEqual([h["session"] for h in hits], [SESSION_B])
        hits = search.search_transcripts(self.base, "vu22pr", date_to="2026-12-20")
        self.assertEqual([h["session"] for h in hits], [SESSION_A])

    def test_limit_and_blank_query(self):
        self.assertEqual(search.search_transcripts(self.base, "   "), [])
        self.assertEqual(len(search.search_transcripts(self.base, "vu", limit=2)), 2)

    def test_corrupt_transcript_is_skipped_not_fatal(self):
        bad = os.path.join(self.base, "145.500/2026/12/19/sessions/x.transcript.off.json")
        os.makedirs(os.path.dirname(bad))
        with open(bad, "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertEqual(len(search.search_transcripts(self.base, "VU22PR")), 2)

    def test_missing_recordings_dir_gives_no_hits(self):
        self.assertEqual(search.search_transcripts(os.path.join(self.base, "nope"), "x"), [])


if __name__ == "__main__":
    unittest.main()
