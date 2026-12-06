import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import video_understanding
from media_text import media_requests
from video_understanding import (
    VideoUnderstandingError, find_video_file, probe_duration, process_posts,
    understand_video,
)


class VideoUnderstandingTest(unittest.TestCase):
    def setUp(self):
        self.settings = {"transcribe_model": "small", "keyframe_count": 2, "language": "zh"}
        self.post = {
            "id": "v1", "title": "牛津树不会读", "content": "怎么办",
            "media_type": "video",
            "local_media_paths": ["state/media/v1/video.mp4"],
        }

    def build_video(self, tmp):
        video = tmp / "v1" / "video.mp4"
        video.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b"fake")
        return video

    def test_find_video_file_prefers_existing_local_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            self.build_video(tmp_path)
            post = dict(self.post, local_media_paths=[str(tmp_path / "v1" / "video.mp4")])
            found = find_video_file(post, tmp_path)
            self.assertEqual(found.name, "video.mp4")
        self.assertIsNone(find_video_file(self.post, Path("/nonexistent")))
        self.assertIsNone(find_video_file(dict(self.post, media_type="image"), Path("/nonexistent")))

    def test_probe_duration_parses_stderr(self):
        def fake_run(cmd, capture_output, text, timeout):
            return mock.Mock(returncode=0, stdout="", stderr="  Duration: 00:00:30.50, start: 0")

        with mock.patch.object(video_understanding.subprocess, "run", side_effect=fake_run):
            self.assertAlmostEqual(probe_duration("fake.mp4"), 30.5)

    def test_understand_video_merges_transcript_and_keyframes(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            video = self.build_video(Path(tmp) / "v1")
            with mock.patch.object(video_understanding, "transcribe_audio", return_value="娃三岁就是不跟读怎么办"):
                with mock.patch.object(video_understanding, "sample_keyframes", return_value=["f0.jpg", "f1.jpg"]):
                    with mock.patch.object(video_understanding, "extract_audio"):
                        item = understand_video(video, Path(tmp) / "out", self.settings)
        self.assertEqual(item["transcript"], "娃三岁就是不跟读怎么办")
        self.assertEqual(item["transcript_model"], "small")
        self.assertEqual(item["keyframes"], ["f0.jpg", "f1.jpg"])
        self.assertEqual(item["limitations"], [])

    def test_silent_video_records_limitation_without_fabrication(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            video = self.build_video(Path(tmp) / "v1")
            with mock.patch.object(video_understanding, "transcribe_audio", return_value=""):
                with mock.patch.object(video_understanding, "sample_keyframes", return_value=[]):
                    with mock.patch.object(video_understanding, "extract_audio"):
                        item = understand_video(video, Path(tmp) / "out", self.settings)
        self.assertIn("speech_transcription_empty", item["limitations"])
        self.assertIn("keyframes_unavailable", item["limitations"])
        self.assertEqual(item["transcript"], "")

    def test_process_posts_caches_and_force_reprocesses(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            self.build_video(tmp_path)
            post = dict(self.post, local_media_paths=[str(tmp_path / "v1" / "video.mp4")])
            item = {"transcript": "t", "keyframes": [], "limitations": []}
            with mock.patch.object(video_understanding, "understand_video", return_value=item):
                results, summary = process_posts([post], tmp_path, self.settings)
                self.assertEqual(results["v1"]["transcript"], "t")
                self.assertEqual(summary["processed"], 1)
                results2, summary2 = process_posts([post], tmp_path, self.settings)
                self.assertEqual(summary2["cached"], 1)
                self.assertEqual(summary2["processed"], 0)
                _, summary3 = process_posts([post], tmp_path, self.settings, force=True)
                self.assertEqual(summary3["processed"], 1)

    def test_non_video_posts_are_ignored(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            results, summary = process_posts(
                [dict(self.post, media_type="image"), {"id": "x", "title": "t"}],
                Path(tmp), self.settings,
            )
        self.assertEqual(results, {})
        self.assertEqual(summary["processed"], 0)

    def test_missing_dependency_error_is_actionable(self):
        with mock.patch.dict(sys.modules, {"faster_whisper": None}):
            with self.assertRaisesRegex(VideoUnderstandingError, "faster_whisper 未安装"):
                video_understanding.transcribe_audio("fake.wav")

    def test_media_request_includes_local_transcript_and_keyframes(self):
        transcripts = {
            "v1": {"transcript": "娃三岁不跟读怎么办", "keyframes": ["state/media/v1/understanding/keyframes/frame_00.jpg"]},
        }
        requests = media_requests([self.post], transcripts)
        self.assertEqual(len(requests), 1)
        request = requests[0]
        self.assertEqual(request["media_type"], "video")
        self.assertEqual(request["local_understanding"]["transcript"], "娃三岁不跟读怎么办")
        self.assertIn("speech_transcript", request["prompt"])
        self.assertIn("Whisper", request["prompt"])

    def test_media_request_without_transcript_has_no_placeholder(self):
        request = media_requests([self.post], {})[0]
        self.assertIsNone(request["local_understanding"])
        self.assertNotIn("speech_transcript", request["prompt"])


if __name__ == "__main__":
    unittest.main()
