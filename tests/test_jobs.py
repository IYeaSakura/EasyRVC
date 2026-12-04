"""Task runner tests: which runner owns a job, and how a fetch reports progress."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.jobs import ConvertTask, FetchTask, SeparateTask, TaskContext, default_runners
from app.songfetch import FetchCancelled, FetchResult


class RunnerSelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.runners = [SeparateTask(), FetchTask(), ConvertTask()]

    def pick(self, params: dict) -> object:
        for runner in self.runners:
            if runner.matches(params):
                return runner
        return None

    def test_a_get_song_job_goes_to_the_io_lane(self) -> None:
        runner = self.pick({"task": "song_fetch"})
        self.assertIsInstance(runner, FetchTask)
        self.assertEqual(runner.lane, "io")

    def test_separation_and_conversion_share_the_default_lane(self) -> None:
        self.assertIsInstance(self.pick({"task": "separate"}), SeparateTask)
        self.assertIsInstance(self.pick({}), ConvertTask)
        self.assertIsInstance(self.pick({"task": ""}), ConvertTask)
        for runner in (SeparateTask(), ConvertTask()):
            self.assertEqual(runner.lane, "default")

    def test_a_conversion_never_matches_a_fetch_marker(self) -> None:
        self.assertFalse(ConvertTask().matches({"task": "song_fetch"}))
        self.assertFalse(FetchTask().matches({"task": "separate"}))

    def test_default_runners_cover_every_kind(self) -> None:
        kinds = {runner.task for runner in default_runners()}
        self.assertEqual(kinds, {"", "separate", "song_fetch"})


class FetchTaskTests(unittest.TestCase):
    """The runner is thin: it maps params, reports progress and writes results.

    ``songfetch.fetch`` is replaced so the test never touches the network.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.directory = Path(self.tmp.name)
        self.updates: list[dict] = []
        self.logs: list[tuple[str, str]] = []
        self.progress: list[tuple[str, float, str]] = []
        self.completed: dict = {}
        self.cancelled = False

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def context(self, params: dict) -> TaskContext:
        manager = mock.Mock()
        job = {
            "id": "job-1",
            "input_path": str(self.directory / "input.wav"),
            "f0_device": "cpu",
            "model_id": "feiyu",
            "device": "gpu",
            "params": params,
        }
        return TaskContext(
            manager=manager,
            job=job,
            directory=self.directory,
            started=0.0,
        )

    def patch_context(self, context: TaskContext) -> None:
        context.update = lambda **fields: self.updates.append(fields)  # type: ignore[method-assign]
        context.log = lambda message, **extra: self.logs.append((extra.get("stage", ""), message))  # type: ignore[method-assign]
        context.progress = lambda stage, fraction, detail: self.progress.append((stage, fraction, detail))  # type: ignore[method-assign]
        context.cancelled = lambda: self.cancelled  # type: ignore[method-assign]
        context.complete = lambda stage, **fields: self.completed.update({"stage": stage, **fields})  # type: ignore[method-assign]
        context.elapsed = lambda: 1.0  # type: ignore[method-assign]

    def result(self) -> FetchResult:
        return FetchResult(
            audio_path=str(self.directory / "output.wav"),
            mp3_path=str(self.directory / "output.mp3"),
            title="起风了",
            artist="周深",
            platform="netease",
            source_url="https://music.163.com/song?id=1",
            duration=30.0,
            clip_seconds=30.0,
            attempts=[
                {"platform": "netease", "title": "起风了", "ok": True, "error": ""},
                {"platform": "qq", "title": "起风了", "ok": False, "error": "无版权"},
            ],
        )

    def test_params_reach_the_fetch_request(self) -> None:
        context = self.context(
            {
                "task": "song_fetch",
                "url": "https://music.163.com/song?id=1",
                "platform": "netease",
                "song_id": "1",
                "title": "起风了",
                "query": "起风了",
                "start": 30,
                "duration": 60,
                "fallback": False,
                "sources": ["netease", "qq"],
            }
        )
        self.patch_context(context)
        captured: dict = {}

        def fake_fetch(request, workdir, *, progress=None, cancel=None):
            captured["request"] = request
            captured["workdir"] = workdir
            captured["cancel"] = cancel
            if progress:
                progress("download", 0.5, "下载中")
            return self.result()

        with mock.patch("app.jobs.tasks.songfetch.fetch", side_effect=fake_fetch):
            FetchTask().run(context)

        request = captured["request"]
        self.assertEqual(request.url, "https://music.163.com/song?id=1")
        self.assertEqual(request.start, 30.0)
        self.assertEqual(request.duration, 60.0)
        self.assertFalse(request.fallback)
        self.assertEqual(request.sources, ("netease", "qq"))
        self.assertEqual(captured["workdir"], self.directory)
        self.assertTrue(callable(captured["cancel"]))

    def test_progress_is_rescaled_inside_the_job_envelope(self) -> None:
        context = self.context({"url": "u"})
        self.patch_context(context)

        def fake_fetch(request, workdir, *, progress=None, cancel=None):
            progress("download", 1.0, "下载完成")
            return self.result()

        with mock.patch("app.jobs.tasks.songfetch.fetch", side_effect=fake_fetch):
            FetchTask().run(context)
        stage, fraction, _ = self.progress[-1]
        self.assertEqual(stage, "download")
        self.assertGreaterEqual(fraction, 0.02)
        self.assertLessEqual(fraction, 0.98)

    def test_completion_carries_the_audio_and_mp3(self) -> None:
        context = self.context({"url": "u"})
        self.patch_context(context)
        with mock.patch("app.jobs.tasks.songfetch.fetch", return_value=self.result()):
            FetchTask().run(context)
        self.assertEqual(self.completed["stage"], "取歌完成")
        self.assertTrue(self.completed["output_path"].endswith("output.wav"))
        self.assertTrue(self.completed["mp3_path"].endswith("output.mp3"))
        metrics = self.completed["metrics"]
        self.assertEqual(metrics["mode"], "song_fetch")
        self.assertEqual(metrics["song"]["artist"], "周深")

    def test_failed_attempts_are_logged_as_warnings(self) -> None:
        context = self.context({"url": "u"})
        self.patch_context(context)
        with mock.patch("app.jobs.tasks.songfetch.fetch", return_value=self.result()):
            FetchTask().run(context)
        sources = [message for stage, message in self.logs if stage == "source"]
        self.assertTrue(any("音源命中" in message for message in sources))
        self.assertTrue(any("音源失败" in message for message in sources))

    def test_cancellation_during_a_report_aborts_the_fetch(self) -> None:
        context = self.context({"url": "u"})
        self.patch_context(context)
        self.cancelled = True
        with self.assertRaises(FetchCancelled):
            FetchTask()._report(context, "download", 0.5, "下载中")

    def test_a_fetch_error_propagates_to_the_manager(self) -> None:
        context = self.context({"url": "u"})
        self.patch_context(context)
        with mock.patch(
            "app.jobs.tasks.songfetch.fetch", side_effect=RuntimeError("所有音源都失败")
        ):
            with self.assertRaises(RuntimeError):
                FetchTask().run(context)
        self.assertFalse(self.completed)


if __name__ == "__main__":
    unittest.main()
