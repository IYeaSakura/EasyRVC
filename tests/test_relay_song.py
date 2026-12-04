"""Relay get-song tests: forwarding, filtering and the JSON result channel."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from relay.api import register
from relay.api import deps, song_routes
from relay.store import FETCH_KIND, SEARCH_KIND, RelayStore

CLIENT_KEY = "test-key"
AGENT_TOKEN = "test-agent-token"


class RelaySongTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = RelayStore(self.root / "relay.db")
        app = FastAPI()
        register(app)
        self.client = TestClient(app)
        self.patches = [
            mock.patch.object(deps, "API_KEYS", {CLIENT_KEY}),
            mock.patch.object(deps, "AGENT_TOKEN", AGENT_TOKEN),
            mock.patch.object(song_routes, "SEARCH_WAIT_SECONDS", 0.05),
        ]
        for patch in self.patches:
            patch.start()
        deps.bind(self.store)
        self.headers = {"Authorization": f"Bearer {CLIENT_KEY}"}
        self.agent_headers = {"X-Agent-Token": AGENT_TOKEN, "X-Agent-Id": "node-1"}

    def tearDown(self) -> None:
        deps.unbind()
        for patch in reversed(self.patches):
            patch.stop()
        self.store.close()
        self.tmp.cleanup()

    # ------------------------------------------------------------- helpers
    def search(self, query: str = "起风了") -> dict:
        response = self.client.post(
            "/api/songs/search", json={"query": query}, headers=self.headers
        )
        self.assertEqual(response.status_code, 200)
        return response.json()["search"]

    def claim(self) -> dict:
        response = self.client.get(
            "/agent/poll", params={"wait": 0}, headers=self.agent_headers
        )
        self.assertEqual(response.status_code, 200)
        return response.json()["job"] or {}

    # --------------------------------------------------------------- search
    def test_search_is_queued_for_an_agent_when_nobody_answers(self) -> None:
        search = self.search()
        self.assertEqual(search["status"], "queued")
        self.assertEqual(search["query"], "起风了")

        task = self.claim()
        self.assertEqual(task["kind"], SEARCH_KIND)
        self.assertEqual(task["params"]["query"], "起风了")
        self.assertEqual(task["params"]["task"], SEARCH_KIND)

    def test_search_result_arrives_through_the_agent_channel(self) -> None:
        search = self.search()
        task = self.claim()
        hits = {
            "query": "起风了",
            "sources": ["netease"],
            "results": [{"platform": "netease", "title": "起风了", "url": "u"}],
            "errors": {},
        }
        response = self.client.post(
            f"/agent/jobs/{task['id']}/result",
            json={"result": hits},
            headers=self.agent_headers,
        )
        self.assertEqual(response.status_code, 200)

        fetched = self.client.get(f"/api/songs/search/{search['id']}", headers=self.headers)
        self.assertEqual(fetched.status_code, 200)
        payload = fetched.json()["search"]
        self.assertEqual(payload["status"], "done")
        self.assertEqual(payload["results"][0]["title"], "起风了")
        self.assertEqual(payload["sources"], ["netease"])

    def test_agent_can_only_push_json_to_a_search_job(self) -> None:
        job = self.store.create({"kind": "convert", "params": {}})
        response = self.client.post(
            f"/agent/jobs/{job['id']}/result",
            json={"result": {"results": []}},
            headers=self.agent_headers,
        )
        self.assertEqual(response.status_code, 409)

    def test_search_rejects_an_empty_query(self) -> None:
        response = self.client.post(
            "/api/songs/search", json={"query": "  "}, headers=self.headers
        )
        self.assertEqual(response.status_code, 422)

    # ---------------------------------------------------------------- fetch
    def test_fetch_job_carries_the_clip_and_the_platform(self) -> None:
        response = self.client.post(
            "/api/songs/fetch",
            json={
                "url": "https://music.163.com/song?id=1",
                "platform": "netease",
                "song_id": "1",
                "title": "起风了",
                "start": 30,
                "duration": 60,
                "sources": ["netease", "bilibili"],
            },
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200)
        job = response.json()["job"]
        self.assertEqual(job["kind"], FETCH_KIND)
        self.assertEqual(job["params"]["start"], 30.0)
        self.assertEqual(job["params"]["duration"], 60.0)
        self.assertEqual(job["params"]["sources"], ["netease", "bilibili"])

        task = self.claim()
        self.assertEqual(task["kind"], FETCH_KIND)
        self.assertEqual(task["input_url"], "")

    def test_fetch_rejects_bad_links_and_clips(self) -> None:
        cases = (
            {"url": "ftp://example.com/a.mp3"},
            {"url": "https://a.com/x", "start": -1},
            {"url": "https://a.com/x", "duration": 0.5},
            {"url": "https://a.com/x", "duration": 999_999},
            {"url": "https://a.com/x", "start": "abc"},
        )
        for payload in cases:
            with self.subTest(payload=payload):
                response = self.client.post(
                    "/api/songs/fetch", json=payload, headers=self.headers
                )
                self.assertEqual(response.status_code, 422)

    # -------------------------------------------------------------- history
    def test_song_jobs_stay_out_of_the_conversion_history(self) -> None:
        self.search()
        self.client.post(
            "/api/songs/fetch",
            json={"url": "https://a.com/x", "title": "t"},
            headers=self.headers,
        )
        convert = self.store.create({"kind": "convert", "params": {}})

        history = self.client.get("/api/history", headers=self.headers).json()
        self.assertEqual([job["id"] for job in history["jobs"]], [convert["id"]])
        self.assertEqual(history["stats"]["total"], 1)

        songs = self.client.get("/api/songs/history", headers=self.headers).json()
        self.assertEqual([job["kind"] for job in songs["jobs"]], [FETCH_KIND])

    # --------------------------------------------------------------- purge
    def test_old_search_results_are_purged_but_downloads_are_kept(self) -> None:
        old = self.store.create({"kind": SEARCH_KIND, "params": {"query": "a"}})
        self.store.update(old["id"], status="done")
        keep = self.store.create({"kind": FETCH_KIND, "params": {"url": "u"}})
        self.store.update(keep["id"], status="done")
        with self.store._lock:
            self.store._conn.execute(
                "UPDATE jobs SET created_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", old["id"]),
            )
            self.store._conn.commit()

        removed = self.store.purge((SEARCH_KIND,), 60)
        self.assertEqual(removed, 1)
        self.assertIsNone(self.store.get(old["id"]))
        self.assertIsNotNone(self.store.get(keep["id"]))

    # --------------------------------------------------------------- sources
    def test_sources_merge_what_agents_report(self) -> None:
        self.client.post(
            "/agent/register",
            json={
                "name": "node-1",
                "models": [],
                "songs": {
                    "enabled": True,
                    "sources": [
                        {"id": "netease", "label": "网易云", "note": ""},
                        {"id": "bilibili", "label": "B 站", "note": ""},
                    ],
                },
            },
            headers=self.agent_headers,
        )
        payload = self.client.get("/api/songs/sources", headers=self.headers).json()
        self.assertTrue(payload["enabled"])
        self.assertEqual(
            sorted(item["id"] for item in payload["sources"]), ["bilibili", "netease"]
        )
        self.assertEqual(payload["agents"], ["node-1"])

    # --------------------------------------------------------- convert a song
    def test_convert_from_job_reuses_the_finished_audio(self) -> None:
        source = self.store.create({"kind": FETCH_KIND, "params": {"url": "u"}})
        audio = self.root / "output.wav"
        audio.write_bytes(b"0" * 2048)
        self.store.update(
            source["id"],
            status="done",
            output_path=str(audio),
            metrics={"song": {"title": "起风了"}},
        )
        response = self.client.post(
            f"/api/jobs/{source['id']}/convert", data={"pitch": 3}, headers=self.headers
        )
        self.assertEqual(response.status_code, 200)
        job = response.json()["job"]
        self.assertEqual(job["kind"], "convert")
        self.assertEqual(job["params"]["pitch"], 3)
        self.assertEqual(job["input_name"], "起风了.wav")
        self.assertTrue(Path(job["input_url"]).name)

    def test_convert_from_unfinished_job_is_rejected(self) -> None:
        source = self.store.create({"kind": FETCH_KIND, "params": {}})
        response = self.client.post(
            f"/api/jobs/{source['id']}/convert", data={}, headers=self.headers
        )
        self.assertEqual(response.status_code, 409)
        missing = self.client.post(
            "/api/jobs/nope/convert", data={}, headers=self.headers
        )
        self.assertEqual(missing.status_code, 404)

    # ------------------------------------------------------------------ auth
    def test_client_endpoints_need_a_key(self) -> None:
        for path in ("/api/songs/sources", "/api/songs/history", "/api/history"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(
            self.client.post("/api/songs/search", json={"query": "x"}).status_code, 401
        )


class RelayAgentChannelTests(unittest.TestCase):
    """Progress/heartbeat/completion of a fetch job through the agent API."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = RelayStore(self.root / "relay.db")
        app = FastAPI()
        register(app)
        self.client = TestClient(app)
        self.patches = [
            mock.patch.object(deps, "API_KEYS", {CLIENT_KEY}),
            mock.patch.object(deps, "AGENT_TOKEN", AGENT_TOKEN),
            mock.patch.object(deps, "MAX_RESULT_BYTES", 4096),
        ]
        for patch in self.patches:
            patch.start()
        deps.bind(self.store)
        self.headers = {"Authorization": f"Bearer {CLIENT_KEY}"}
        self.agent_headers = {"X-Agent-Token": AGENT_TOKEN, "X-Agent-Id": "node-1"}

    def tearDown(self) -> None:
        deps.unbind()
        for patch in reversed(self.patches):
            patch.stop()
        self.store.close()
        self.tmp.cleanup()

    def fetch_task(self) -> dict:
        self.client.post(
            "/api/songs/fetch",
            json={"url": "https://a.com/x", "title": "t"},
            headers=self.headers,
        )
        return self.client.get(
            "/agent/poll", params={"wait": 0}, headers=self.agent_headers
        ).json()["job"]

    def test_progress_and_heartbeat_keep_the_job_alive(self) -> None:
        task = self.fetch_task()
        progress = self.client.post(
            f"/agent/jobs/{task['id']}/progress",
            json={"status": "running", "stage": "下载中", "progress": 0.5},
            headers=self.agent_headers,
        )
        self.assertEqual(progress.status_code, 200)
        self.assertEqual(progress.json()["job"]["progress"], 0.5)

        beat = self.client.post(
            f"/agent/jobs/{task['id']}/heartbeat", headers=self.agent_headers
        )
        self.assertEqual(beat.status_code, 200)
        self.assertGreater(self.store.get(task["id"])["heartbeat_at"], time.time() - 5)

    def test_complete_attaches_wav_and_mp3(self) -> None:
        task = self.fetch_task()
        response = self.client.post(
            f"/agent/jobs/{task['id']}/complete",
            files={
                "file": ("output.wav", b"w" * 1024, "audio/wav"),
                "mp3": ("output.mp3", b"m" * 512, "audio/mpeg"),
            },
            data={"metrics": "{}", "elapsed": "12.5", "input_duration": "60"},
            headers=self.agent_headers,
        )
        self.assertEqual(response.status_code, 200)
        job = response.json()["job"]
        self.assertEqual(job["status"], "done")
        self.assertTrue(job["output_url"])
        self.assertTrue(job["mp3_url"])
        self.assertEqual(job["elapsed"], 12.5)

    def test_complete_rejects_a_result_over_the_budget(self) -> None:
        task = self.fetch_task()
        response = self.client.post(
            f"/agent/jobs/{task['id']}/complete",
            files={"file": ("output.wav", b"w" * 8192, "audio/wav")},
            headers=self.agent_headers,
        )
        self.assertEqual(response.status_code, 413)

    def test_another_agent_cannot_report_on_a_claimed_job(self) -> None:
        task = self.fetch_task()
        other = {"X-Agent-Token": AGENT_TOKEN, "X-Agent-Id": "node-2"}
        response = self.client.post(
            f"/agent/jobs/{task['id']}/progress",
            json={"status": "running", "stage": "x", "progress": 0.1},
            headers=other,
        )
        self.assertEqual(response.status_code, 409)


if __name__ == "__main__":
    unittest.main()
