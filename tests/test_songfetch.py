"""Get-song tests: title ranking, source registry and service orchestration.

Everything here is offline: the platforms are replaced by fakes, so the tests
exercise the ranking and fallback rules rather than someone's music catalogue.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.songfetch.base import (
    Candidate,
    DownloadTarget,
    DownloadedMedia,
    FetchResult,
    SongError,
    Source,
    SourceError,
    fits_duration,
    is_ai_cover_title,
    is_banned_title,
    is_variant_title,
    parse_duration,
    strip_tags,
    title_match_score,
    title_rank_key,
)
from app.songfetch.registry import SourceRegistry
from app.songfetch.service import FetchRequest, SongService, active_sources, _dedupe, _score


class FakeSource(Source):
    id = "fake"
    label = "Fake"

    def __init__(self, source_id: str, hits=None, fail_search=False, fail_download=False):
        self.id = source_id
        self.label = source_id.upper()
        self.hits = hits or []
        self.fail_search = fail_search
        self.fail_download = fail_download
        self.downloads: list[DownloadTarget] = []

    def search(self, query: str, limit: int) -> list[Candidate]:
        if self.fail_search:
            raise SourceError(f"{self.id} 搜索失败")
        return self.hits[:limit]

    def download(self, target, workdir, *, on_progress=None, cancel=None):
        self.downloads.append(target)
        if self.fail_download:
            raise SourceError(f"{self.id} 取流失败")
        path = Path(workdir) / "raw.m4a"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"raw")
        if on_progress:
            on_progress(len(b"raw"), len(b"raw"))
        return DownloadedMedia(path=str(path), title=target.title, platform=self.id)


class TitleHelperTests(unittest.TestCase):
    def test_strip_tags_unescapes_bilibili_highlight(self) -> None:
        self.assertEqual(strip_tags('<em class="keyword">起风了</em> &amp; 伴奏'), "起风了 & 伴奏")

    def test_parse_duration_accepts_clock_and_numbers(self) -> None:
        self.assertEqual(parse_duration("3:25"), 205)
        self.assertEqual(parse_duration("1:02:03"), 3723)
        self.assertEqual(parse_duration(180), 180)
        self.assertEqual(parse_duration(""), 0)
        self.assertEqual(parse_duration("abc"), 0)

    def test_banned_variants_are_recognised(self) -> None:
        for title in ("起风了 钢琴版", "起风了 鼓谱演示", "起风了 AI修复 4K", "起风了 演唱会现场"):
            with self.subTest(title=title):
                self.assertTrue(is_banned_title(title))
        self.assertFalse(is_banned_title("起风了"))

    def test_ai_cover_detection(self) -> None:
        self.assertTrue(is_ai_cover_title("起风了 AI Cover 大肥鱼"))
        self.assertTrue(is_ai_cover_title("【RVC】起风了"))
        self.assertFalse(is_ai_cover_title("起风了"))

    def test_variant_detection(self) -> None:
        self.assertTrue(is_variant_title("起风了 女声深情版"))
        self.assertFalse(is_variant_title("起风了"))

    def test_exact_title_scores_one(self) -> None:
        self.assertEqual(title_match_score("起风了", "起风了"), 1.0)

    def test_punctuation_and_case_are_ignored(self) -> None:
        self.assertEqual(title_match_score("Hello", "hello！"), 1.0)
        self.assertEqual(title_match_score("起风了", "《起风了》"), 1.0)

    def test_variant_titles_are_penalised(self) -> None:
        exact = title_match_score("起风了", "起风了")
        live = title_match_score("起风了", "起风了 live")
        covered = title_match_score("起风了", "起风了 翻唱版")
        self.assertGreater(exact, live)
        self.assertEqual(live, covered)
        self.assertGreaterEqual(covered, 0.1)

    def test_unrelated_title_scores_low(self) -> None:
        self.assertLess(title_match_score("起风了", "完全不同的歌"), 0.3)

    def test_rank_key_prefers_the_exact_capitalisation(self) -> None:
        self.assertGreater(title_rank_key("Wind", "Wind"), title_rank_key("Wind", "wind"))

    def test_duration_filter_allows_unknown_length(self) -> None:
        self.assertTrue(fits_duration(0, 600))
        self.assertTrue(fits_duration(300, 600))
        self.assertFalse(fits_duration(900, 600))


class RegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = SourceRegistry(
            [FakeSource("netease"), FakeSource("qq"), FakeSource("direct")]
        )

    def test_music_ids_exclude_the_link_source(self) -> None:
        self.assertEqual(self.registry.music_ids(), ("netease", "qq"))
        self.assertIn("direct", self.registry.ids())

    def test_detect_id_maps_known_hosts(self) -> None:
        cases = {
            "https://www.bilibili.com/video/BV1xx": "bilibili",
            "https://b23.tv/abc": "bilibili",
            "https://music.163.com/song?id=1": "netease",
            "https://y.qq.com/n/ryqq/songDetail/abc": "qq",
            "https://www.kugou.com/song/#hash=x": "kugou",
            "https://example.com/song.mp3": "direct",
        }
        full = SourceRegistry(
            [
                FakeSource("bilibili"),
                FakeSource("netease"),
                FakeSource("qq"),
                FakeSource("kugou"),
                FakeSource("direct"),
            ]
        )
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(full.detect_id(url), expected)

    def test_resolve_prefers_the_given_platform(self) -> None:
        source = self.registry.resolve("qq", "https://music.163.com/song?id=1")
        self.assertEqual(source.id, "qq")

    def test_resolve_falls_back_to_url_detection(self) -> None:
        self.assertEqual(
            self.registry.resolve("", "https://music.163.com/song?id=1").id, "netease"
        )

    def test_unknown_platform_raises(self) -> None:
        with self.assertRaises(SourceError):
            self.registry.require("spotify")

    def test_enabled_only_returns_music_sources(self) -> None:
        names = [source.id for source in self.registry.enabled()]
        self.assertEqual(names, ["netease", "qq"])
        self.assertEqual([s.id for s in self.registry.enabled(["qq"])], ["qq"])


class ActiveSourceTests(unittest.TestCase):
    def test_string_and_list_forms_agree(self) -> None:
        self.assertEqual(active_sources("netease,qq"), active_sources(["netease", "qq"]))

    def test_unknown_names_fall_back_to_the_configured_set(self) -> None:
        self.assertIn("netease", active_sources(["spotify"]))
        self.assertIn("netease", active_sources(None))


class ServiceSearchTests(unittest.TestCase):
    def service(self, *sources: Source) -> SongService:
        return SongService(SourceRegistry(list(sources)))

    def test_best_title_ranks_first_regardless_of_platform_order(self) -> None:
        weak = FakeSource(
            "netease",
            hits=[Candidate(platform="netease", title="起风了 钢琴曲", url="a")],
        )
        exact = FakeSource(
            "qq", hits=[Candidate(platform="qq", title="起风了", artist="买辣椒也用券", url="b")]
        )
        result = self.service(weak, exact).search("起风了", None, 5)
        self.assertEqual(result["results"][0]["title"], "起风了")
        self.assertEqual(result["results"][0]["platform"], "qq")

    def test_artist_in_query_boosts_a_hit(self) -> None:
        plain = Candidate(platform="qq", title="起风了", artist="", url="a")
        by_artist = Candidate(platform="qq", title="起风了", artist="周深", url="b")
        self.assertGreater(_score("周深 起风了", by_artist), _score("周深 起风了", plain))

    def test_duplicate_title_and_artist_collapse(self) -> None:
        hits = [
            Candidate(platform="qq", title="起风了", artist="周深", url="a"),
            Candidate(platform="qq", title="起风了", artist="周深", url="b"),
            Candidate(platform="qq", title="起风了", artist="周深", url="c"),
        ]
        self.assertEqual(len(_dedupe(hits, 10)), 1)

    def test_limit_is_honoured(self) -> None:
        hits = [Candidate(platform="qq", title=f"起风了 {i}", url=str(i)) for i in range(9)]
        result = self.service(FakeSource("qq", hits=hits)).search("起风了", None, 2)
        self.assertLessEqual(len(result["results"]), 2)

    def test_each_source_only_gets_a_share_of_the_limit(self) -> None:
        hits = [Candidate(platform="netease", title=f"起风了 {i}", url=str(i)) for i in range(9)]
        result = self.service(FakeSource("netease", hits=hits)).search("起风了", None, 12)
        # Four configured platforms share the quota, so one source never floods it.
        self.assertLessEqual(len(result["results"]), 3)

    def test_a_broken_source_does_not_break_the_search(self) -> None:
        broken = FakeSource("netease", fail_search=True)
        good = FakeSource("qq", hits=[Candidate(platform="qq", title="起风了", url="b")])
        result = self.service(broken, good).search("起风了", None, 5)
        self.assertEqual(len(result["results"]), 1)
        self.assertIn("netease", result["errors"])

    def test_all_sources_failing_reports_every_error(self) -> None:
        result = self.service(
            FakeSource("netease", fail_search=True), FakeSource("qq", fail_search=True)
        ).search("起风了", None, 5)
        self.assertEqual(sorted(result["errors"]), ["netease", "qq"])

    def test_empty_query_is_rejected(self) -> None:
        with self.assertRaises(SongError):
            self.service(FakeSource("qq")).search("   ", None, 5)


class ServiceFallbackTests(unittest.TestCase):
    """Which extra downloads a fetch is willing to try after a failure."""

    def service(self, *sources: Source) -> SongService:
        return SongService(SourceRegistry(list(sources)))

    def test_primary_target_only_without_a_query(self) -> None:
        primary = FakeSource("netease")
        request = FetchRequest(url="https://music.163.com/song?id=1", platform="netease")
        targets = self.service(primary, FakeSource("qq"))._targets(request)
        self.assertEqual(len(targets), 1)
        self.assertEqual(targets[0][0].id, "netease")

    def test_fallback_adds_a_matching_hit_from_another_source(self) -> None:
        primary = FakeSource("netease", fail_download=True)
        backup = FakeSource(
            "qq", hits=[Candidate(platform="qq", title="起风了", url="https://y.qq.com/x")]
        )
        request = FetchRequest(
            url="https://music.163.com/song?id=1",
            platform="netease",
            query="起风了",
        )
        targets = self.service(primary, backup)._targets(request)
        self.assertEqual([source.id for source, _ in targets], ["netease", "qq"])
        self.assertEqual(targets[1][1].url, "https://y.qq.com/x")

    def test_unrelated_hits_are_not_used_as_fallback(self) -> None:
        backup = FakeSource(
            "qq", hits=[Candidate(platform="qq", title="完全不同的歌", url="https://y.qq.com/x")]
        )
        request = FetchRequest(
            url="https://music.163.com/song?id=1", platform="netease", query="起风了"
        )
        targets = self.service(FakeSource("netease"), backup)._targets(request)
        self.assertEqual([source.id for source, _ in targets], ["netease"])

    def test_fallback_can_be_disabled(self) -> None:
        backup = FakeSource(
            "qq", hits=[Candidate(platform="qq", title="起风了", url="https://y.qq.com/x")]
        )
        request = FetchRequest(
            url="https://music.163.com/song?id=1",
            platform="netease",
            query="起风了",
            fallback=False,
        )
        targets = self.service(FakeSource("netease"), backup)._targets(request)
        self.assertEqual(len(targets), 1)


class FetchResultTests(unittest.TestCase):
    def test_metrics_and_song_payloads_carry_the_clip(self) -> None:
        result = FetchResult(
            audio_path="a.wav",
            mp3_path="a.mp3",
            title="起风了",
            artist="周深",
            platform="qq",
            source_url="https://y.qq.com/x",
            duration=30.0,
            clip_start=12.0,
            clip_seconds=30.0,
            bytes=1024,
        )
        song = result.as_song()
        self.assertEqual(song["platform_label"], "QQ 音乐")
        self.assertEqual(song["clip_start"], 12.0)
        metrics = result.as_metrics()
        self.assertEqual(metrics["mode"], "song_fetch")
        self.assertEqual(metrics["song"]["title"], "起风了")
        self.assertEqual(metrics["output_sr"], 44100)


class UploadPathTests(unittest.TestCase):
    """The fetch pipeline creates its scratch directory before downloading."""

    def test_download_all_creates_the_source_directory(self) -> None:
        source = FakeSource("qq", hits=[Candidate(platform="qq", title="起风了", url="u")])
        service = SongService(SourceRegistry([source]))
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp) / "job"
            request = FetchRequest(url="u", platform="qq", title="起风了")
            media, attempts, _ = service._download_all(
                request, workdir, _silent(), None
            )
            self.assertTrue(Path(media.path).is_file())
            self.assertEqual(attempts[0]["ok"], True)

    def test_all_targets_failing_raises_the_last_error(self) -> None:
        source = FakeSource("qq", fail_download=True)
        service = SongService(SourceRegistry([source]))
        with tempfile.TemporaryDirectory() as tmp:
            request = FetchRequest(url="u", platform="qq", title="起风了")
            with self.assertRaises(SongError) as caught:
                service._download_all(request, Path(tmp) / "job", _silent(), None)
            self.assertIn("取流失败", str(caught.exception))


class _silent:
    def __call__(self, stage, fraction, detail) -> None:
        return None


if __name__ == "__main__":
    unittest.main()
