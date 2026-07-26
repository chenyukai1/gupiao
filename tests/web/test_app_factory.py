import unittest

from ashare_quant.web.app import create_app
from ashare_quant.web.auth import SESSION_USER_KEY


EXPECTED_ROUTES = {
    ("/", ("GET",)),
    ("/api/action_plan", ("GET",)),
    ("/api/backtest", ("POST",)),
    ("/api/backtest_result", ("GET",)),
    ("/api/backtest_status", ("GET",)),
    ("/api/cross", ("GET",)),
    ("/api/export", ("GET",)),
    ("/api/favorites", ("POST",)),
    ("/api/kline/<code>", ("GET",)),
    ("/api/me", ("GET",)),
    ("/api/news/<code>", ("GET",)),
    ("/api/p4_streak", ("GET",)),
    ("/api/p5_settings", ("GET", "POST")),
    ("/api/positions", ("GET", "POST")),
    ("/api/positions/<int:pid>", ("DELETE",)),
    ("/api/rescan", ("GET",)),
    ("/api/scheduler/run_now", ("POST",)),
    ("/api/scheduler/status", ("GET",)),
    ("/api/search", ("GET",)),
    ("/api/shadow", ("GET",)),
    ("/api/shadow/replay", ("POST",)),
    ("/api/shadow/replay_status", ("GET",)),
    ("/api/shadow/reset", ("POST",)),
    ("/api/status", ("GET",)),
    ("/api/stock/<code>", ("GET",)),
    ("/api/strategy/<sid>", ("GET",)),
    ("/api/update", ("GET",)),
    ("/api/update_status", ("GET",)),
    ("/login", ("GET", "POST")),
    ("/logout", ("GET", "POST")),
}


class AppFactoryTest(unittest.TestCase):
    def test_factory_preserves_public_route_contract(self):
        app = create_app({"TESTING": True})
        actual = set()
        for rule in app.url_map.iter_rules():
            if rule.endpoint == "static":
                continue
            methods = tuple(sorted(rule.methods - {"HEAD", "OPTIONS"}))
            actual.add((str(rule), methods))

        self.assertEqual(actual, EXPECTED_ROUTES)

    def test_status_endpoint_is_available_without_starting_background_jobs(self):
        app = create_app({"TESTING": True})

        response = app.test_client().get("/api/status")

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertIn(payload["status"], {"loading", "ready", "error"})

    def test_packaged_frontend_assets_are_served(self):
        app = create_app({"TESTING": True})
        client = app.test_client()

        self.assertEqual(client.get("/").status_code, 200)
        javascript = client.get("/static/app.js")
        stylesheet = client.get("/static/style.css")
        self.addCleanup(javascript.close)
        self.addCleanup(stylesheet.close)

        self.assertEqual(javascript.status_code, 200)
        self.assertEqual(stylesheet.status_code, 200)
        self.assertIn("javascript", javascript.content_type)
        self.assertIn("text/css", stylesheet.content_type)

    def test_auth_protects_pages_and_apis_when_enabled(self):
        app = create_app(
            {
                "TESTING": True,
                "AUTH_ENABLED": True,
                "SECRET_KEY": "test-secret",
            }
        )
        client = app.test_client()

        home = client.get("/")
        self.assertEqual(home.status_code, 302)
        self.assertIn("/login", home.headers.get("Location", ""))

        api = client.get("/api/status")
        self.assertEqual(api.status_code, 401)
        self.assertTrue(api.get_json().get("login_required"))

        login_page = client.get("/login")
        self.assertEqual(login_page.status_code, 200)
        self.assertIn("登录", login_page.get_data(as_text=True))


class AuthFlowTest(unittest.TestCase):
    def test_login_logout_roundtrip(self):
        app = create_app(
            {
                "TESTING": True,
                "AUTH_ENABLED": True,
                "SECRET_KEY": "test-secret",
            }
        )
        client = app.test_client()

        # 默认账号 admin / admin123
        bad = client.post(
            "/login",
            data={"username": "admin", "password": "wrong", "next": "/"},
            follow_redirects=False,
        )
        self.assertEqual(bad.status_code, 200)
        self.assertIn("用户名或密码错误", bad.get_data(as_text=True))

        ok = client.post(
            "/login",
            data={"username": "admin", "password": "admin123", "next": "/"},
            follow_redirects=False,
        )
        self.assertEqual(ok.status_code, 302)
        self.assertTrue((ok.headers.get("Location") or "").endswith("/"))

        with client.session_transaction() as sess:
            self.assertEqual(sess.get(SESSION_USER_KEY), "admin")

        status = client.get("/api/status")
        self.assertEqual(status.status_code, 200)

        me = client.get("/api/me")
        self.assertEqual(me.status_code, 200)
        self.assertTrue(me.get_json()["authenticated"])

        logout = client.get("/logout", follow_redirects=False)
        self.assertEqual(logout.status_code, 302)
        blocked = client.get("/api/status")
        self.assertEqual(blocked.status_code, 401)


if __name__ == "__main__":
    unittest.main()

