import asyncio
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import AsyncMock, patch
from pathlib import Path
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer

from web.auth import AuthStore
from web.main import _password, provision
from web.controller import MinerController
from web.server import create_app


class AuthStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = AuthStore(Path(self.temp.name, "auth.sqlite3"))

    def tearDown(self):
        self.temp.cleanup()

    def test_password_session_and_recovery_rotation(self):
        self.assertTrue(self.store.provision("correct horse battery", "recovery-code-long-enough"))
        self.assertFalse(self.store.provision("another strong password", "another-recovery-code"))
        self.assertTrue(self.store.verify_password("correct horse battery"))
        self.assertFalse(self.store.verify_password("wrong password"))

        token, session = self.store.create_session()
        self.assertEqual(self.store.get_session(token), session)

        next_recovery = self.store.reset_password(
            "recovery-code-long-enough", "new correct horse battery"
        )
        self.assertIsNotNone(next_recovery)
        self.assertIsNone(self.store.get_session(token))
        self.assertTrue(self.store.verify_password("new correct horse battery"))
        self.assertIsNone(
            self.store.reset_password("recovery-code-long-enough", "third correct horse battery")
        )


class PasswordPromptTests(unittest.TestCase):
    def test_fresh_web_install_uses_device_login_and_updates_preserve_existing_auth(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch("web.main.WORKING_DIR", Path(directory)), patch.dict(
            "os.environ", {"TDMINER_ADMIN_PASSWORD": "correct horse battery", "TDMINER_RECOVERY_CODE": "test-recovery-long-enough"}
        ), redirect_stdout(io.StringIO()):
            self.assertEqual(provision(), 0)
            store = AuthStore(Path(directory, "web-auth.sqlite3"))
            self.assertEqual(store.get_settings({"twitch_login_method": "browser"})["twitch_login_method"], "device")
            token, session = store.create_session()
            store.update_settings({"twitch_login_method": "browser"})
            self.assertEqual(provision(), 0)
            self.assertTrue(store.verify_password("correct horse battery"))
            self.assertEqual(store.get_session(token), session)
            self.assertEqual(store.get_settings({"twitch_login_method": "device"})["twitch_login_method"], "browser")

    def test_short_password_exits_without_reaching_confirmation(self) -> None:
        with patch("web.main.getpass.getpass", return_value="short"):
            with self.assertRaisesRegex(SystemExit, "Invalid password: Password must be at least 12"):
                _password()


class WebStateTests(unittest.TestCase):
    def test_stopped_miner_does_not_expose_stale_state(self):
        controller = MinerController()
        controller.manager = SimpleNamespace(
            snapshot=lambda: {
                "status": "Watching: stale-channel",
                "login": {
                    "status": "Login required",
                    "user_id": "-",
                    "activation_url": "https://www.twitch.tv/activate",
                    "user_code": "ABCDEFGH",
                }
            }
        )

        snapshot = controller.snapshot()

        self.assertEqual(snapshot["status"], "Stopped")
        self.assertEqual(snapshot["campaigns"], [])
        self.assertEqual(snapshot["predictions"], [])
        self.assertEqual(snapshot["login"]["activation_url"], "")
        self.assertEqual(snapshot["login"]["user_code"], "")


class MinerSupervisorTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_engine_restarts_until_stopped(self) -> None:
        controller = MinerController()
        controller._run_once = AsyncMock(side_effect=[True, False])

        async def timeout(awaitable, **_kwargs):
            awaitable.close()
            raise asyncio.TimeoutError

        with patch(
            "web.controller.asyncio.wait_for",
            new=timeout,
        ):
            await controller._run()

        self.assertEqual(controller._run_once.await_count, 2)

    async def test_manual_stop_prevents_restart(self) -> None:
        controller = MinerController()

        async def stopped_attempt():
            controller._stop_requested.set()
            return True

        controller._run_once = AsyncMock(side_effect=stopped_attempt)
        await controller._run()

        controller._run_once.assert_awaited_once()


class WebResponseTests(unittest.IsolatedAsyncioTestCase):
    async def test_health_check_does_not_require_login(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Path(directory, "auth.sqlite3"), Path(directory), auto_start=False)
            async with TestClient(TestServer(app)) as client:
                response = await client.get("/healthz")
                self.assertEqual(response.status, 200)
                self.assertEqual(await response.json(), {"ok": True})

    async def test_api_responses_are_never_cached(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(
                Path(directory, "auth.sqlite3"),
                Path(directory),
                auto_start=False,
            )
            async with TestClient(TestServer(app)) as client:
                response = await client.get("/api/session")
                self.assertEqual(response.headers["Cache-Control"], "no-store")

    async def test_twitch_login_can_be_reset_while_miner_is_stopped(self):
        with tempfile.TemporaryDirectory() as directory:
            auth_path = Path(directory, "auth.sqlite3")
            cookies_path = Path(directory, "cookies.jar")
            cookies_path.write_text("saved Twitch session", encoding="utf8")
            AuthStore(auth_path).provision(
                "correct horse battery", "recovery-code-long-enough"
            )
            app = create_app(auth_path, Path(directory), auto_start=False)
            controller = app["controller"]
            controller.start = AsyncMock(return_value=True)
            with patch("web.controller.COOKIES_PATH", cookies_path):
                async with TestClient(TestServer(app)) as client:
                    login = await client.post(
                        "/api/login", json={"password": "correct horse battery"}
                    )
                    csrf = (await login.json())["csrf_token"]
                    response = await client.post(
                        "/api/miner/invalidate-auth",
                        headers={"X-CSRF-Token": csrf},
                    )

            self.assertEqual(response.status, 200)
            self.assertFalse(cookies_path.exists())
            controller.start.assert_awaited_once()

    async def test_twitch_token_import_never_echoes_secret(self):
        with tempfile.TemporaryDirectory() as directory:
            auth_path = Path(directory, "auth.sqlite3")
            AuthStore(auth_path).provision(
                "correct horse battery", "recovery-code-long-enough"
            )
            app = create_app(auth_path, Path(directory), auto_start=False)
            app["controller"].import_twitch_token = AsyncMock(
                return_value={"client": "Twitch web", "user_id": 123, "campaign_count": 42}
            )
            async with TestClient(TestServer(app)) as client:
                login = await client.post(
                    "/api/login", json={"password": "correct horse battery"}
                )
                csrf = (await login.json())["csrf_token"]
                secret = "temporary_auth_token_value_12345"
                response = await client.post(
                    "/api/twitch/import-token",
                    headers={"X-CSRF-Token": csrf},
                    json={"token": secret},
                )
                body = await response.json()

            self.assertEqual(response.status, 200)
            self.assertNotIn(secret, str(body))
            app["controller"].import_twitch_token.assert_awaited_once_with(secret)

    async def test_mobile_login_imports_final_redirect_without_echoing_it(self):
        with tempfile.TemporaryDirectory() as directory:
            auth_path = Path(directory, "auth.sqlite3")
            AuthStore(auth_path).provision(
                "correct horse battery", "recovery-code-long-enough"
            )
            app = create_app(auth_path, Path(directory), auto_start=False)
            app["controller"].import_twitch_redirect = AsyncMock(
                return_value={"client": "Twitch Android", "user_id": 123, "campaign_count": 42}
            )
            async with TestClient(TestServer(app)) as client:
                login = await client.post(
                    "/api/login", json={"password": "correct horse battery"}
                )
                csrf = (await login.json())["csrf_token"]
                redirect = "https://www.twitch.tv/#access_token=secret_mobile_token&scope="
                response = await client.post(
                    "/api/twitch/android-login",
                    headers={"X-CSRF-Token": csrf},
                    json={"redirect_url": redirect},
                )
                body = await response.json()

            self.assertEqual(response.status, 200)
            self.assertNotIn("secret_mobile_token", str(body))
            app["controller"].import_twitch_redirect.assert_awaited_once_with(redirect)


if __name__ == "__main__":
    unittest.main()
