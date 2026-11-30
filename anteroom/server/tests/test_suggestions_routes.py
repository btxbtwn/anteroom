from __future__ import annotations

import importlib.util
import unittest

from fastapi.testclient import TestClient

from anteroom.main import app


class SuggestionsRouteRemovedTest(unittest.TestCase):
    def test_desktop_suggestions_route_and_service_are_removed(self):
        client = TestClient(app)
        self.assertEqual(client.get("/api/suggestions").status_code, 404)
        self.assertIsNone(importlib.util.find_spec("anteroom.services.suggestions"))
        self.assertIsNone(importlib.util.find_spec("anteroom.routes.suggestions"))


if __name__ == "__main__":
    unittest.main()
