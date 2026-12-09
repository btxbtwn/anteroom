from __future__ import annotations

import asyncio
import unittest

from fastapi.testclient import TestClient

from anteroom.services.preview_hub import PreviewHub


class PreviewHubTest(unittest.IsolatedAsyncioTestCase):
    async def test_subscriber_receives_latest_frame_only(self):
        hub = PreviewHub()
        queue = await hub.subscribe("job-1")
        await hub.publish("job-1", {"data": "first"})
        await hub.publish("job-1", {"data": "second"})
        frame = await asyncio.wait_for(queue.get(), timeout=1)
        self.assertEqual(frame["data"], "second")
        self.assertTrue(queue.empty())
        await hub.unsubscribe("job-1", queue)

    async def test_late_subscriber_gets_current_frame(self):
        hub = PreviewHub()
        await hub.publish("job-1", {"data": "live"})
        queue = await hub.subscribe("job-1")
        frame = await asyncio.wait_for(queue.get(), timeout=1)
        self.assertEqual(frame["data"], "live")
        await hub.unsubscribe("job-1", queue)


class PreviewRouteTest(unittest.TestCase):
    def test_preview_route_returns_job_not_found(self):
        from anteroom.database import init_db
        from anteroom.main import app

        init_db()
        client = TestClient(app)
        with client:
            response = client.get("/api/jobs/missing/preview")
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json()["detail"], "Job not found")


if __name__ == "__main__":
    unittest.main()
