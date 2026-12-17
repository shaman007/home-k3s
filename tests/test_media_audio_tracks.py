"""Exercise remuxing and data-preservation boundaries using real synthetic media."""

import hashlib
import importlib.util
import io
import json
import shutil
import subprocess  # nosec B404
import tempfile
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "audio_tracks", ROOT / "tools/media/audio_tracks.py"
)
audio_tracks = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audio_tracks)


def run(command):
    """Run a bounded fixture command without a shell."""
    return subprocess.run(  # nosec B603
        command, capture_output=True, text=True, check=True, timeout=30
    )


def digest(path):
    """Compare complete small fixture files before/after refusal or backup."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


@contextmanager
def media_directory():
    """Keep generated files together until the test finishes."""
    with tempfile.TemporaryDirectory() as directory:
        yield Path(directory)


@unittest.skipUnless(
    shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required"
)
class AudioTracksTests(unittest.TestCase):
    """Real files verify packet preservation, stream choice, and safe publication."""

    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.folder = self.enterContext(media_directory())

    def fixture(self, suffix=".mkv", languages=("rus", "eng", "eng")):
        """Create video plus distinct audio, and MKV subtitles/chapters/attachment."""
        path = self.folder / ("movie with пробелы" + suffix)
        command = [
            shutil.which("ffmpeg"),
            "-hide_banner",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=64x64:rate=5:duration=2",
        ]
        for frequency in (220, 440, 660):
            command += ["-f", "lavfi", "-i", f"sine=frequency={frequency}:duration=2"]
        if suffix == ".mkv":
            subtitles = self.folder / "subtitles.srt"
            subtitles.write_text(
                "1\n00:00:00,000 --> 00:00:01,500\nHello\n", encoding="utf-8"
            )
            chapters = self.folder / "chapters.txt"
            chapters.write_text(
                ";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\n"
                "START=0\nEND=2000\ntitle=Intro\n",
                encoding="utf-8",
            )
            command += ["-i", str(subtitles), "-i", str(chapters)]
        command += [
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-map",
            "2:a",
            "-map",
            "3:a",
            "-c:v",
            "mpeg4",
            "-c:a",
            "aac",
        ]
        if suffix == ".mkv":
            attachment = self.folder / "attachment.txt"
            attachment.write_text("Keep this attachment", encoding="utf-8")
            command += [
                "-map",
                "4:s",
                "-c:s",
                "srt",
                "-map_chapters",
                "5",
                "-attach",
                str(attachment),
                "-metadata:s:t:0",
                "mimetype=text/plain",
            ]
        for index, lang in enumerate(languages):
            command += [f"-metadata:s:a:{index}", f"language={lang}"]
        command += ["-metadata:s:a:2", "title=Commentary", "-t", "2", str(path)]
        run(command)
        return path

    def packets(self, path, selector):
        """Hash encoded packets independently, without decoding/transcoding."""
        result = run(
            [
                shutil.which("ffprobe"),
                "-v",
                "error",
                "-select_streams",
                selector,
                "-show_packets",
                "-show_data_hash",
                "sha256",
                "-show_entries",
                "packet=data_hash",
                "-of",
                "json",
                str(path),
            ]
        )
        return [p["data_hash"] for p in json.loads(result.stdout)["packets"]]

    def test_mkv_preserves_video_english_subtitles_chapters_and_attachment(self):
        """Preserve MKV video, English audio, subtitles, chapters and attachments."""
        source = self.fixture()
        original = digest(source)
        self.assertEqual(audio_tracks.main([str(source)]), 0)
        self.assertFalse(source.with_name(source.stem + ".english.mkv").exists())
        self.assertEqual(audio_tracks.main([str(source), "--keep-english"]), 0)
        output = source.with_name(source.stem + ".english.mkv")
        self.assertEqual(digest(source), original)
        info = audio_tracks.probe(output)
        self.assertEqual(
            [s["codec_type"] for s in info["streams"]],
            ["video", "audio", "audio", "subtitle", "attachment"],
        )
        self.assertEqual(
            [
                audio_tracks.language(s)
                for s in info["streams"]
                if s["codec_type"] == "audio"
            ],
            ["eng", "eng"],
        )
        self.assertEqual(info["chapters"][0]["tags"]["title"], "Intro")
        self.assertEqual(self.packets(source, "v:0"), self.packets(output, "v:0"))
        self.assertEqual(self.packets(source, "a:1"), self.packets(output, "a:0"))
        self.assertEqual(self.packets(source, "a:2"), self.packets(output, "a:1"))
        self.assertEqual(self.packets(source, "s:0"), self.packets(output, "s:0"))

    def test_mp4_replace_keeps_original_backup_and_refuses_existing_backup(self):
        """Preserve the original MP4 and refuse to overwrite a backup."""
        source = self.fixture(".mp4")
        original = digest(source)
        self.assertEqual(
            audio_tracks.main([str(source), "--keep-english", "--replace"]), 0
        )
        self.assertEqual(digest(Path(str(source) + ".bak")), original)
        self.assertEqual(
            len(
                [
                    s
                    for s in audio_tracks.probe(source)["streams"]
                    if s["codec_type"] == "audio"
                ]
            ),
            2,
        )
        # Manual selection requires another write, which must not overwrite the backup.
        current = digest(source)
        self.assertEqual(
            audio_tracks.main(
                [str(source), "--keep-english", "--replace", "--english-track", "1"]
            ),
            1,
        )
        self.assertEqual(digest(source), current)
        self.assertEqual(digest(Path(str(source) + ".bak")), original)

    def test_unknown_language_refuses_automatic_write_but_accepts_explicit_id(self):
        """Require explicit selection when language metadata is ambiguous."""
        source = self.fixture(languages=("rus", "und", "eng"))
        original = digest(source)
        self.assertEqual(audio_tracks.main([str(source), "--keep-english"]), 1)
        self.assertEqual(digest(source), original)
        self.assertEqual(
            audio_tracks.main([str(source), "--keep-english", "--english-track", "2"]),
            0,
        )
        output = source.with_name(source.stem + ".english.mkv")
        self.assertEqual(self.packets(source, "a:1"), self.packets(output, "a:0"))
        self.assertEqual(
            len(
                [
                    s
                    for s in audio_tracks.probe(output)["streams"]
                    if s["codec_type"] == "audio"
                ]
            ),
            1,
        )

    def test_missing_english_and_existing_output_leave_files_untouched(self):
        """Refuse missing English tracks and existing destinations without writes."""
        source = self.fixture(languages=("rus", "fra", "deu"))
        original = digest(source)
        self.assertEqual(audio_tracks.main([str(source), "--keep-english"]), 1)
        output = source.with_name(source.stem + ".english.mkv")
        output.write_bytes(b"existing output")
        self.assertEqual(
            audio_tracks.main([str(source), "--keep-english", "--english-track", "2"]),
            1,
        )
        self.assertEqual(output.read_bytes(), b"existing output")
        self.assertEqual(digest(source), original)

    def test_failed_validation_never_replaces_original_or_leaves_temp_file(self):
        """Clean up temporary files and retain the original on validation failure."""
        source = self.fixture()
        original = digest(source)
        with patch.object(
            audio_tracks, "verify", side_effect=ValueError("Rejected result")
        ):
            self.assertEqual(
                audio_tracks.main([str(source), "--keep-english", "--replace"]), 1
            )
        self.assertEqual(digest(source), original)
        self.assertFalse(Path(str(source) + ".bak").exists())
        self.assertFalse(list(self.folder.glob(".audio-tracks-*")))

    def test_broken_file_and_non_audio_id_are_rejected(self):
        """Reject unreadable media and selections outside the audio streams."""
        broken = self.folder / "broken.mkv"
        broken.write_bytes(bytes(1024))
        self.assertEqual(
            audio_tracks.main([str(broken), "--keep-english", "--replace"]), 1
        )
        self.assertEqual(broken.read_bytes(), bytes(1024))
        source = self.fixture()
        self.assertEqual(
            audio_tracks.main([str(source), "--keep-english", "--english-track", "0"]),
            1,
        )


if __name__ == "__main__":
    unittest.main()
