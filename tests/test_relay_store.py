"""Relay queue state-machine tests (claim / heartbeat / requeue)."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from relay.config import AGENT_STALE_SECONDS
from relay.store import RelayStore


class RelayStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = RelayStore(Path(self.tmp.name) / "relay.db")

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def create(self, **extra) -> dict:
        job = {
            "kind": "convert",
            "input_name": "song.wav",
            "input_path": "/tmp/song.wav",
            "params": {"pitch": 0},
        }
        job.update(extra)
        return self.store.create(job)

    def test_claim_sets_owner_and_heartbeat(self) -> None:
        job = self.create()
        claimed = self.store.claim("agent-a")
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["id"], job["id"])
        self.assertEqual(claimed["status"], "claimed")
        self.assertEqual(claimed["agent_id"], "agent-a")
        self.assertGreater(claimed["claimed_at"], 0)
        self.assertGreater(claimed["heartbeat_at"], 0)

    def test_queue_is_fifo_and_empty_after_last_job(self) -> None:
        first = self.create()
        second = self.create()
        self.assertEqual(self.store.claim("agent-a")["id"], first["id"])
        self.assertEqual(self.store.claim("agent-a")["id"], second["id"])
        self.assertIsNone(self.store.claim("agent-a"))

    def test_running_job_with_stale_heartbeat_is_requeued(self) -> None:
        job = self.create()
        self.store.claim("agent-a")
        self.store.update(job["id"], status="running", progress=0.4)
        self.store.update(job["id"], heartbeat_at=time.time() - AGENT_STALE_SECONDS - 5)

        claimed = self.store.claim("agent-b")
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["id"], job["id"])
        self.assertEqual(claimed["status"], "claimed")
        self.assertEqual(claimed["agent_id"], "agent-b")

    def test_running_job_with_fresh_heartbeat_is_not_requeued(self) -> None:
        busy = self.create()
        self.store.claim("agent-a")
        self.store.update(busy["id"], status="running", heartbeat_at=time.time())
        waiting = self.create()

        claimed = self.store.claim("agent-b")
        self.assertEqual(claimed["id"], waiting["id"])
        self.assertEqual(self.store.get(busy["id"])["agent_id"], "agent-a")
        self.assertEqual(self.store.get(busy["id"])["status"], "running")

    def test_claim_refreshes_heartbeat(self) -> None:
        job = self.create()
        self.store.claim("agent-a")
        self.store.update(job["id"], heartbeat_at=1.0)
        self.store.update(job["id"], status="queued")
        self.store.claim("agent-b")
        self.assertGreater(self.store.get(job["id"])["heartbeat_at"], time.time() - 30)

    def test_requeue_stale_returns_abandoned_jobs_to_queue(self) -> None:
        job = self.create()
        self.store.claim("agent-a")
        self.store.update(job["id"], status="running", heartbeat_at=time.time() - 10_000)

        self.assertEqual(self.store.requeue_stale(), 1)
        row = self.store.get(job["id"])
        self.assertEqual(row["status"], "queued")
        self.assertEqual(row["heartbeat_at"], 0)
        self.assertEqual(row["claimed_at"], 0)

    def test_requeue_stale_keeps_live_jobs(self) -> None:
        job = self.create()
        self.store.claim("agent-a")
        self.store.update(job["id"], status="running", heartbeat_at=time.time())
        self.assertEqual(self.store.requeue_stale(), 0)
        self.assertEqual(self.store.get(job["id"])["status"], "running")

    def test_cancel_only_for_active_jobs(self) -> None:
        job = self.create()
        self.assertTrue(self.store.cancel(job["id"]))
        self.assertFalse(self.store.cancel(job["id"]))

        done = self.create()
        self.store.update(done["id"], status="done")
        self.assertFalse(self.store.cancel(done["id"]))

    def test_stats_counts_each_status(self) -> None:
        done = self.create()
        self.store.update(done["id"], status="done")
        running = self.create()
        self.store.update(running["id"], status="running")
        self.create()

        stats = self.store.stats()
        self.assertEqual(stats["total"], 3)
        self.assertEqual(stats["done"], 1)
        self.assertEqual(stats["running"], 1)
        self.assertEqual(stats["queued"], 1)


if __name__ == "__main__":
    unittest.main()
