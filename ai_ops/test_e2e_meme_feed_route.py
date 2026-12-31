import ast
import json
import unittest
import urllib
import urllib.parse
from pathlib import Path
from types import SimpleNamespace


SCRIPT = Path(__file__).with_name("vk_e2e.py")


def load_route_handler():
    #НП: Загружаем только безопасный обработчик запросов без запуска Chromium и E2E.
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    runner = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "run_mode"
    )
    route_node = next(
        node for node in runner.body
        if isinstance(node, ast.FunctionDef) and node.name == "on_route"
    )
    state = {"writes_blocked": []}
    scope = {"urllib": urllib, "json": json, "st": state}
    module = ast.fix_missing_locations(ast.Module(body=[route_node], type_ignores=[]))
    exec(compile(module, str(SCRIPT), "exec"), scope)
    return scope["on_route"], state


class FakeRoute:
    def __init__(self, method, path):
        self.request = SimpleNamespace(
            method=method,
            url="http://127.0.0.1:8081" + path,
        )
        self.fulfilled = None
        self.continued = False

    def fulfill(self, **kwargs):
        self.fulfilled = kwargs
        return "fulfilled"

    def continue_(self):
        self.continued = True
        return "continued"


class ReadOnlyMemeFeedRouteTests(unittest.TestCase):
    def test_meme_feed_post_is_mocked_without_server_write(self):
        handler, state = load_route_handler()
        route = FakeRoute("POST", "/api/memes/online/feed")

        self.assertEqual(handler(route), "fulfilled")
        self.assertFalse(route.continued)
        self.assertEqual(route.fulfilled["status"], 200)
        self.assertEqual(route.fulfilled["headers"]["Cache-Control"], "no-store")
        response = json.loads(route.fulfilled["body"])
        self.assertTrue(response["ok"])
        self.assertTrue(response["exhausted"])
        self.assertEqual(response["page"], 1)
        self.assertEqual(len(response["items"]), 1)
        item = response["items"][0]
        self.assertEqual(item["kind"], "image")
        self.assertTrue(item["id"])
        self.assertTrue(item["title"])
        self.assertNotIn("preview_token", item)
        self.assertEqual(state["writes_blocked"], ["POST /api/memes/online/feed"])

    def test_other_post_remains_blocked(self):
        handler, state = load_route_handler()
        route = FakeRoute("POST", "/api/notes")

        self.assertEqual(handler(route), "fulfilled")
        self.assertEqual(json.loads(route.fulfilled["body"])["e2e_blocked"], True)
        self.assertEqual(state["writes_blocked"], ["POST /api/notes"])

    def test_runner_session_is_blocked_and_state_remains_a_real_read(self):
        handler, state = load_route_handler()
        session = FakeRoute("POST", "/api/nprunner/v2/session")
        self.assertEqual(handler(session), "fulfilled")
        self.assertTrue(state["runner_launch_mocked"])
        self.assertFalse(session.continued)
        self.assertNotIn("Set-Cookie", session.fulfilled.get("headers", {}))
        self.assertEqual(handler(FakeRoute("GET", "/api/nprunner/v2/state")), "continued")
        save = FakeRoute("POST", "/api/nprunner/v2/state")
        self.assertEqual(handler(save), "fulfilled")
        self.assertFalse(save.continued)

    def test_regular_get_is_not_mocked(self):
        handler, state = load_route_handler()
        route = FakeRoute("GET", "/api/memes/online/feed")

        self.assertEqual(handler(route), "continued")
        self.assertTrue(route.continued)
        self.assertIsNone(route.fulfilled)
        self.assertEqual(state["writes_blocked"], [])

    def test_restart_remains_blocked(self):
        handler, state = load_route_handler()
        route = FakeRoute("GET", "/restart/dashboard")

        self.assertEqual(handler(route), "fulfilled")
        self.assertEqual(json.loads(route.fulfilled["body"])["e2e_blocked"], True)
        self.assertEqual(state["writes_blocked"], ["GET /restart/dashboard"])


if __name__ == "__main__":
    unittest.main()
