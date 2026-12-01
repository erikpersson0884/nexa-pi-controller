import importlib
import runpy
import unittest
import re
import os
import tempfile
import warnings
from collections import deque
from unittest.mock import Mock, call, patch

os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.setdefault("AUTH_USERNAME", "admin")
os.environ.setdefault("AUTH_PASSWORD", "test-password")

from nexa_pi_controller import webui


class WebUiTestCase(unittest.TestCase):
    def setUp(self):
        self.previous_users_file = webui.USERS_FILE
        self.previous_username = webui.AUTH_USERNAME
        self.previous_password = webui.AUTH_PASSWORD
        self.addCleanup(setattr, webui, "USERS_FILE", self.previous_users_file)
        self.addCleanup(setattr, webui, "AUTH_USERNAME", self.previous_username)
        self.addCleanup(setattr, webui, "AUTH_PASSWORD", self.previous_password)
        self.user_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.user_directory.cleanup)
        webui.USERS_FILE = os.path.join(self.user_directory.name, "users.sqlite3")
        webui.AUTH_USERNAME = "admin"
        webui.AUTH_PASSWORD = "test-password"
        webui.user_store.initialize(
            webui.USERS_FILE, webui.AUTH_USERNAME, webui.AUTH_PASSWORD
        )
        self.admin = webui.user_store.get_user_by_username(
            webui.USERS_FILE, "admin"
        )
        self.client = webui.app.test_client()
        self.client.application.config["WTF_CSRF_ENABLED"] = False
        with self.client.session_transaction() as session:
            session["user_id"] = self.admin["id"]
            session["session_version"] = self.admin["session_version"]
        self.devices = webui.configured_devices
        self.state = webui.state
        self.timers = webui.timers
        webui.configured_devices = [{"unit": 0, "name": "Test outlet"}]
        webui.state = {}
        webui.timers = {"schedules": [], "countdowns": []}

    def tearDown(self):
        webui.configured_devices = self.devices
        webui.state = self.state
        webui.timers = self.timers

    def test_homepage_references_logo_as_favicon(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn(
            '<link rel="icon" type="image/svg+xml" href="/static/logo.svg">',
            html,
        )
        self.assertIn(
            '<link rel="icon" type="image/png" href="/static/logo.png">',
            html,
        )
        self.assertIn('id="outlet-list"', html)
        self.assertIn('id="timer-sheet"', html)
        self.assertIn('<h2 id="timer-sheet-title">All timers</h2>', html)
        self.assertIn('id="editor-sheet"', html)
        self.assertIn('id="pair-modal"', html)
        self.assertIn('id="pair-name"', html)
        self.assertIn('id="rename-modal"', html)
        self.assertIn('id="remove-modal"', html)
        self.assertIn('href="/account" aria-label="Current account"', html)
        self.assertNotIn('href="/account/password"', html)
        self.assertNotIn("Signed in as", html)
        self.assertIn('rel="manifest"', html)
        self.assertIn('>Pair</button>', html)
        self.assertIn('<script src="/static/app.js"></script>', html)

    def test_homepage_contains_csrf_token_for_api_requests(self):
        response = self.client.get("/")

        self.assertIn('name="csrf-token"', response.get_data(as_text=True))

    def test_api_requires_authentication(self):
        with self.client.session_transaction() as session:
            session.clear()
        response = self.client.get("/api/devices")
        self.assertEqual(response.status_code, 401)

    def test_api_key_authenticates_api_requests_without_a_browser_session(self):
        webui.API_KEY = "test-api-key"
        self.addCleanup(setattr, webui, "API_KEY", None)
        with self.client.session_transaction() as session:
            session.clear()

        response = self.client.get(
            "/api/devices",
            headers={"Authorization": "Bearer test-api-key"},
        )

        self.assertEqual(response.status_code, 200)

    def test_api_key_can_make_mutating_requests_without_a_csrf_token(self):
        webui.API_KEY = "test-api-key"
        self.addCleanup(setattr, webui, "API_KEY", None)
        self.client.application.config["WTF_CSRF_ENABLED"] = True
        with self.client.session_transaction() as session:
            session.clear()

        with patch.object(webui, "apply") as apply:
            response = self.client.post(
                "/api/0/on",
                headers={"Authorization": "Bearer test-api-key"},
            )

        self.assertEqual(response.status_code, 200)
        apply.assert_called_once_with(0, True)

    def test_api_rejects_an_invalid_api_key(self):
        webui.API_KEY = "test-api-key"
        self.addCleanup(setattr, webui, "API_KEY", None)

        response = self.client.get(
            "/api/devices",
            headers={"Authorization": "Bearer wrong-key"},
        )

        self.assertEqual(response.status_code, 401)

    def test_api_authentication_middleware_handles_invalid_sessions(self):
        with self.client.session_transaction() as session:
            session["user_id"] = "not-an-integer"
        response = self.client.get("/api/devices")
        self.assertEqual(response.status_code, 401)
        with self.client.session_transaction() as session:
            self.assertNotIn("user_id", session)

    def test_password_change_required_api_access_and_login_page(self):
        with webui.app.test_request_context("/api/devices"):
            webui.g.current_user = {"must_change_password": True}
            response = webui.require_login()
            self.assertEqual(response[1], 403)
            self.assertEqual(response[0].get_json(), {"error": "password change required"})

        with self.client.session_transaction() as session:
            session.clear()
        response = self.client.get("/login")
        self.assertEqual(response.status_code, 200)

        with self.client.session_transaction() as session:
            session["user_id"] = self.admin["id"]
            session["session_version"] = self.admin["session_version"] + 1
        response = self.client.get("/api/devices")
        self.assertEqual(response.status_code, 401)
        with self.client.session_transaction() as session:
            self.assertNotIn("user_id", session)

    def test_user_store_initialization_failures_return_setup_responses(self):
        for error, expected_message in (
            (webui.user_store.BootstrapRequiredError(), "Initial administrator setup is required"),
            (webui.user_store.LastAdminError(), "No active administrator is configured"),
        ):
            with self.subTest(error=type(error).__name__):
                with patch.object(webui.user_store, "initialize", side_effect=error), \
                        patch.object(webui.logger, "error"), \
                        patch.object(webui.logger, "exception"):
                    api_response = self.client.get("/api/devices")
                    page_response = self.client.get("/")
                self.assertEqual(api_response.status_code, 503)
                self.assertEqual(api_response.json, {"error": expected_message})
                self.assertEqual(page_response.status_code, 503)
                self.assertIn("setup", page_response.get_data(as_text=True).lower())

    def test_webui_helpers_delegate_and_receiver_handles_start_failures(self):
        with patch.object(webui.storage, "save_state") as save_state, \
                patch.object(webui.storage, "save_timers") as save_timers, \
                patch.object(webui.radio, "transmit", return_value="sent") as transmit, \
                patch.object(webui.radio, "apply", return_value="applied") as apply:
            webui.save_state({"0": True})
            webui.save_timers()
            self.assertEqual(webui.transmit(True, 0), "sent")
            self.assertEqual(webui.apply(0, True), "applied")
        save_state.assert_called_once_with({"0": True})
        save_timers.assert_called_once_with(webui.timers)
        transmit.assert_called_once_with(True, 0, 0)
        apply.assert_called_once()

        webui.receiver_listener = None
        listener = Mock()
        listener.start.side_effect = RuntimeError("start failed")
        listener.stop.side_effect = RuntimeError("stop failed")
        with patch.object(webui.receiver, "Receiver", return_value=listener), \
                patch.object(webui.logger, "warning") as warning, \
                patch.object(webui.logger, "exception") as exception:
            self.assertIsNone(webui.start_receiver())
        warning.assert_called_once()
        exception.assert_called_once()
        listener.stop.assert_called_once()

        with patch.object(
            webui.receiver, "Receiver", side_effect=RuntimeError("constructor failed")
        ), patch.object(webui.logger, "warning") as warning:
            self.assertIsNone(webui.start_receiver())
        warning.assert_called_once()

    def test_receiver_start_stop_and_background_services_are_idempotent(self):
        previous_listener = webui.receiver_listener
        previous_started = webui.services_started
        self.addCleanup(setattr, webui, "receiver_listener", previous_listener)
        self.addCleanup(setattr, webui, "services_started", previous_started)
        listener = Mock()
        webui.receiver_listener = None
        with patch.object(webui.receiver, "Receiver", return_value=listener):
            self.assertIs(webui.start_receiver(), listener)
            self.assertIs(webui.start_receiver(), listener)
        listener.start.assert_called_once()
        webui.stop_receiver()
        listener.stop.assert_called_once()
        self.assertIsNone(webui.receiver_listener)
        webui.stop_receiver()

        webui.services_started = False
        with patch.object(webui.threading, "Thread") as thread, \
                patch.object(webui, "start_receiver") as start_receiver, \
                patch.object(webui.atexit, "register") as register:
            webui.start_background_services()
            webui.start_background_services()
        thread.assert_called_once_with(
            target=webui.scheduler, name="nexa-scheduler", daemon=True
        )
        thread.return_value.start.assert_called_once()
        start_receiver.assert_called_once()
        register.assert_called_once_with(webui.stop_receiver)

    def test_scheduler_wrapper_and_remote_log_route(self):
        expected = object()
        with patch.object(webui.scheduler_module, "scheduler", return_value=expected) as run:
            self.assertIs(webui.scheduler(), expected)
        run.assert_called_once_with(
            webui.timers, webui.apply, webui.save_timers, webui.timer_lock,
            webui.last_fired,
        )

        commands = deque([{"unit": 0, "on": True}])
        with patch.object(webui, "receiver_log", commands):
            self.assertEqual(self.client.get("/api/remote/log").json, list(commands))

    def test_login_accepts_valid_credentials(self):
        with self.client.session_transaction() as session:
            session.clear()
        response = self.client.post(
            "/login",
            data={"username": "admin", "password": "test-password"},
        )
        self.assertEqual(response.status_code, 302)
        with self.client.session_transaction() as session:
            self.assertEqual(session["user_id"], self.admin["id"])
            self.assertIn("session_version", session)

    def test_login_redirect_accepts_only_same_origin_paths(self):
        cases = (
            ("/account", "/account"),
            ("/\\attacker.example", "/"),
            ("//attacker.example", "/"),
            ("https://attacker.example", "/"),
        )
        for next_url, expected_location in cases:
            with self.subTest(next_url=next_url):
                with self.client.session_transaction() as session:
                    session.clear()
                response = self.client.post(
                    "/login",
                    data={
                        "username": "admin",
                        "password": "test-password",
                        "next": next_url,
                    },
                )
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.location, expected_location)

    def test_login_falls_back_for_malformed_next_url_and_redirects_signed_in_user(self):
        with self.client.session_transaction() as session:
            session.clear()
        response = self.client.post("/login", data={
            "username": "admin", "password": "test-password", "next": "//[",
        })
        self.assertEqual(response.location, "/")
        self.assertEqual(self.client.get("/login").location, "/")

    def test_webui_entrypoint_and_required_secret_key(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            with patch("threading.Thread.start"), \
                    patch("nexa_pi_controller.receiver.Receiver"), \
                    patch("atexit.register"), \
                    patch("flask.Flask.run") as run:
                runpy.run_module("nexa_pi_controller.webui", run_name="__main__")
        run.assert_called_once_with(host=webui.HOST, port=webui.PORT)

        with patch.object(webui.config, "SECRET_KEY", None):
            with self.assertRaisesRegex(RuntimeError, "SECRET_KEY must be configured"):
                importlib.reload(webui)
        importlib.reload(webui)

    def test_mock_remote_command_endpoint(self):
        previous_client = self.client
        try:
            with patch.object(webui.config, "GPIO_MODE", "mock"), \
                    patch.object(webui.config, "USERS_FILE", webui.USERS_FILE):
                importlib.reload(webui)
                self.client = webui.app.test_client()
                self.client.application.config["WTF_CSRF_ENABLED"] = False
                with self.client.session_transaction() as session:
                    session["user_id"] = self.admin["id"]
                    session["session_version"] = self.admin["session_version"]

                self.assertEqual(
                    self.client.post("/api/debug/remote", json={}).status_code,
                    400,
                )
                self.assertEqual(
                    self.client.post("/api/debug/remote", json={
                        "transmitter": 123, "group": False, "on": True, "unit": 0,
                    }).status_code,
                    503,
                )
                listener = Mock()
                webui.receiver_listener = listener
                response = self.client.post("/api/debug/remote", json={
                    "transmitter": 123, "group": False, "on": True, "unit": 0,
                })
                self.assertEqual(response.status_code, 200)
                listener.simulate.assert_called_once_with(123, False, True, 0)
        finally:
            importlib.reload(webui)
            self.client = previous_client

    def test_timer_validation_and_missing_schedule_routes(self):
        self.assertEqual(webui.device_name(99), "Unit 99")
        self.assertEqual(self.client.post("/api/countdowns", json={
            "units": [0], "action": "toggle", "minutes": 5,
        }).status_code, 400)
        self.assertEqual(self.client.post("/api/schedules", json={
            "units": [0], "action": "toggle", "time": "08:00", "days": [0],
        }).status_code, 400)
        self.assertEqual(
            self.client.post("/api/schedules/missing/toggle").status_code, 404
        )
        self.assertEqual(self.client.patch("/api/schedules/missing", json={
            "units": [0], "action": "on", "time": "08:00", "days": [],
        }).status_code, 400)

    def test_password_change_rejects_wrong_current_password_short_and_mismatched_values(self):
        cases = (
            ({"current_password": "wrong", "new_password": "new-password",
              "confirm_password": "new-password"}, "Current password is incorrect"),
            ({"current_password": "test-password", "new_password": "short",
              "confirm_password": "short"}, "Password must be at least 6 characters"),
            ({"current_password": "test-password", "new_password": "new-password",
              "confirm_password": "different"}, "Passwords do not match"),
        )
        for data, message in cases:
            with self.subTest(message=message):
                response = self.client.post("/account/password", data=data)
                self.assertEqual(response.status_code, 400)
                self.assertIn(message, response.get_data(as_text=True))

    def test_account_mutations_handle_missing_accounts(self):
        with patch.object(
            webui.user_store, "complete_welcome",
            side_effect=webui.user_store.UserNotFoundError(),
        ):
            self.assertEqual(
                self.client.post("/account/welcome/complete").status_code, 404
            )

        with patch.object(
            webui.user_store, "set_username",
            side_effect=webui.user_store.UserNotFoundError(),
        ):
            response = self.client.post("/account/username", data={
                "username": "new-name", "current_password": "test-password",
            })
        self.assertEqual(response.status_code, 404)

    def test_admin_account_actions_cover_validation_and_store_errors(self):
        operator = webui.user_store.create_user(
            webui.USERS_FILE, "operator", "operator-password", "operator",
            must_change_password=False,
        )
        operator_id = operator["id"]

        invalid_creation = self.client.post("/admin/users", data={
            "username": "another-user", "role": "owner",
            "temporary_password": "temporary-passphrase",
        })
        self.assertIn("create=1", invalid_creation.location)
        with patch.object(
            webui.user_store, "create_user",
            side_effect=webui.user_store.DuplicateUsernameError(),
        ):
            duplicate_creation = self.client.post("/admin/users", data={
                "username": "operator", "role": "operator",
                "temporary_password": "temporary-passphrase",
            })
        self.assertIn("create=1", duplicate_creation.location)

        self.assertEqual(self.client.post(
            f"/admin/users/{operator_id}/role", data={"role": "invalid"},
        ).status_code, 302)
        self.assertEqual(self.client.post(
            f"/admin/users/{self.admin['id']}/role", data={"role": "operator"},
        ).status_code, 302)
        self.assertEqual(self.client.post(
            f"/admin/users/{operator_id}/role", data={"role": "admin"},
        ).status_code, 302)
        with patch.object(
            webui.user_store, "update_user",
            side_effect=webui.user_store.LastAdminError("last admin"),
        ):
            self.assertEqual(self.client.post(
                f"/admin/users/{operator_id}/role", data={"role": "operator"},
            ).status_code, 302)
        with patch.object(
            webui.user_store, "update_user",
            side_effect=webui.user_store.UserNotFoundError(),
        ):
            self.assertEqual(self.client.post(
                "/admin/users/9999/role", data={"role": "operator"},
            ).status_code, 404)

        self.assertEqual(self.client.post(
            f"/admin/users/{operator_id}/active", data={"active": "invalid"},
        ).status_code, 302)
        self.assertEqual(self.client.post(
            f"/admin/users/{self.admin['id']}/active", data={"active": "false"},
        ).status_code, 302)
        for active in ("false", "true"):
            self.assertEqual(self.client.post(
                f"/admin/users/{operator_id}/active", data={"active": active},
            ).status_code, 302)
        with patch.object(
            webui.user_store, "update_user",
            side_effect=webui.user_store.LastAdminError("last admin"),
        ):
            self.assertEqual(self.client.post(
                f"/admin/users/{operator_id}/active", data={"active": "false"},
            ).status_code, 302)
        with patch.object(
            webui.user_store, "update_user",
            side_effect=webui.user_store.UserNotFoundError(),
        ):
            self.assertEqual(self.client.post(
                "/admin/users/9999/active", data={"active": "true"},
            ).status_code, 404)

        self.assertEqual(self.client.post(
            f"/admin/users/{self.admin['id']}/reset-password",
            data={"temporary_password": "temporary-passphrase"},
        ).status_code, 302)
        self.assertEqual(self.client.post(
            f"/admin/users/{operator_id}/reset-password",
            data={"temporary_password": "short"},
        ).status_code, 302)
        self.assertEqual(self.client.post(
            f"/admin/users/{operator_id}/reset-password",
            data={"temporary_password": "temporary-passphrase"},
        ).status_code, 302)
        with patch.object(
            webui.user_store, "set_password",
            side_effect=webui.user_store.UserNotFoundError(),
        ):
            self.assertEqual(self.client.post(
                "/admin/users/9999/reset-password",
                data={"temporary_password": "temporary-passphrase"},
            ).status_code, 404)

    def test_temporary_password_requires_change_before_app_access(self):
        operator = webui.user_store.create_user(
            webui.USERS_FILE, "operator", "temporary-passphrase", "operator"
        )
        with self.client.session_transaction() as session:
            session.clear()
        login = self.client.post("/login", data={
            "username": "operator", "password": "temporary-passphrase",
        })
        self.assertEqual(login.status_code, 302)
        self.assertEqual(login.location, "/account/password")
        self.assertEqual(self.client.get("/").location, "/account/password")
        self.assertEqual(self.client.get("/account").location, "/account/password")
        self.assertEqual(self.client.get("/account/username").location, "/account/password")
        self.assertEqual(self.client.post("/account/welcome/complete").location, "/account/password")

        changed = self.client.post("/account/password", data={
            "new_password": "123456",
            "confirm_password": "123456",
        })
        self.assertEqual(changed.status_code, 302)
        self.assertEqual(self.client.get("/").status_code, 200)
        updated = webui.user_store.get_user_by_id(
            webui.USERS_FILE, operator["id"]
        )
        self.assertFalse(updated["must_change_password"])

    def test_welcome_is_completed_per_account_and_requires_authentication_and_csrf(self):
        operator = webui.user_store.create_user(
            webui.USERS_FILE, "operator", "operator-password", "operator",
            must_change_password=False,
        )
        self.assertIn('data-welcome-pending="true"', self.client.get("/").get_data(as_text=True))
        self.client.application.config["WTF_CSRF_ENABLED"] = True
        self.assertEqual(self.client.post("/account/welcome/complete").status_code, 400)
        self.assertFalse(webui.user_store.get_user_by_id(
            webui.USERS_FILE, self.admin["id"]
        )["welcome_completed"])
        self.client.application.config["WTF_CSRF_ENABLED"] = False
        self.assertEqual(self.client.post("/account/welcome/complete").status_code, 200)
        self.assertIn('data-welcome-pending="false"', self.client.get("/").get_data(as_text=True))
        with self.client.session_transaction() as session:
            session["user_id"] = operator["id"]
            session["session_version"] = operator["session_version"]
        self.assertIn('data-welcome-pending="true"', self.client.get("/").get_data(as_text=True))
        with self.client.session_transaction() as session:
            session.clear()
        self.assertTrue(self.client.post("/account/welcome/complete").location.startswith("/login?"))

    def test_password_change_has_a_cancel_action(self):
        response = self.client.get("/account/password")
        html = response.get_data(as_text=True)
        self.assertRegex(
            html,
            r'<a class="settings-back-link" href="/account">\s*'
            r'<span class="material-symbols-outlined" aria-hidden="true">arrow_back</span>'
            r'\s*Your account\s*</a>',
        )
        self.assertIn('<header class="topbar">', html)
        self.assertIn("<h1>Change password</h1>", html)

        with self.client.session_transaction() as session:
            session.clear()
        temporary = webui.user_store.create_user(
            webui.USERS_FILE, "temporary", "temporary-passphrase", "operator"
        )
        with self.client.session_transaction() as session:
            session["user_id"] = temporary["id"]
            session["session_version"] = temporary["session_version"]
        response = self.client.get("/account/password")
        html = response.get_data(as_text=True)
        self.assertIn("<h1>Set your password</h1>", html)
        self.assertIn('form="cancel-form">Cancel and sign out</button>', html)
        self.assertIn('src="/static/theme.js" data-autoload="true"', html)

        cancelled = self.client.post("/logout")
        self.assertEqual(cancelled.status_code, 302)
        page = self.client.get("/")
        self.assertEqual(page.status_code, 302)
        self.assertTrue(page.location.startswith("/login?"))
        self.assertNotIn("password", page.location)

    def test_account_pages_load_saved_theme(self):
        for path in ("/account", "/account/password", "/account/username"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(
                    'src="/static/theme.js" data-autoload="true"',
                    response.get_data(as_text=True),
                )

    def test_admin_can_create_users_with_temporary_passwords(self):
        response = self.client.post("/admin/users", data={
            "username": "new-operator",
            "role": "operator",
            "temporary_password": "abcdef",
        })
        self.assertEqual(response.status_code, 302)
        created = webui.user_store.get_user_by_username(
            webui.USERS_FILE, "new-operator"
        )
        self.assertEqual(created["role"], "operator")
        self.assertTrue(created["must_change_password"])

    def test_admin_can_change_usernames_without_disrupting_sessions(self):
        operator = webui.user_store.create_user(
            webui.USERS_FILE, "operator", "operator-password", "operator",
            must_change_password=False,
        )
        operator_client = webui.app.test_client()
        with operator_client.session_transaction() as session:
            session["user_id"] = operator["id"]
            session["session_version"] = operator["session_version"]

        response = self.client.post(
            f"/admin/users/{operator['id']}/username", data={"username": " new-name "}
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn('<p class="username-updated">Username updated.</p>',
                      self.client.get(response.location).get_data(as_text=True))
        self.assertIsNone(webui.user_store.get_user_by_username(webui.USERS_FILE, "operator"))
        self.assertEqual(
            webui.user_store.get_user_by_id(webui.USERS_FILE, operator["id"])["username"],
            "new-name",
        )
        self.assertEqual(operator_client.get("/").status_code, 200)
        with operator_client.session_transaction() as session:
            session.clear()
        self.assertEqual(operator_client.post("/login", data={
            "username": "operator", "password": "operator-password",
        }).status_code, 401)
        self.assertEqual(operator_client.post("/login", data={
            "username": "new-name", "password": "operator-password",
        }).status_code, 302)

        response = self.client.post("/account/username", data={
            "username": "Admin", "current_password": "test-password",
        })
        self.assertEqual(response.status_code, 302)
        self.assertIn("Signed in as Admin", self.client.get("/admin/users").get_data(as_text=True))

    def test_operator_can_change_own_username_and_password_from_account_settings(self):
        operator = webui.user_store.create_user(
            webui.USERS_FILE, "operator", "operator-password", "operator",
            must_change_password=False,
        )
        with self.client.session_transaction() as session:
            session["user_id"] = operator["id"]
            session["session_version"] = operator["session_version"]
        html = self.client.get("/account").get_data(as_text=True)
        self.assertIn('href="/account/username"', html)
        self.assertIn('href="/account/password"', html)
        form = self.client.get("/account/username").get_data(as_text=True)
        self.assertIn('value="operator"', form)
        self.assertIn('name="current_password"', form)

        for username, password, message in [
            ("new-operator", "wrong", "Current password is incorrect"),
            ("bad name", "operator-password", "Username must be"),
            ("ADMIN", "operator-password", "That username is already in use."),
        ]:
            response = self.client.post("/account/username", data={
                "username": username, "current_password": password,
            })
            self.assertEqual(response.status_code, 400)
            self.assertIn(message, response.get_data(as_text=True))
            self.assertEqual(webui.user_store.get_user_by_id(
                webui.USERS_FILE, operator["id"]
            )["username"], "operator")

        response = self.client.post("/account/username", data={
            "username": "new-operator", "current_password": "operator-password",
        }, follow_redirects=True)
        self.assertIn('<p class="username-updated">Username updated.</p>', response.get_data(as_text=True))
        self.assertEqual(self.client.get("/").status_code, 200)
        response = self.client.post("/account/password", data={
            "current_password": "operator-password", "new_password": "new-password",
            "confirm_password": "new-password",
        }, follow_redirects=True)
        self.assertIn("Password updated.", response.get_data(as_text=True))
        with self.client.session_transaction() as session:
            session.clear()
        self.assertEqual(self.client.post("/login", data={
            "username": "new-operator", "password": "new-password",
        }).status_code, 302)

    def test_account_username_requires_login_and_csrf(self):
        self.client.application.config["WTF_CSRF_ENABLED"] = True
        self.addCleanup(self.client.application.config.__setitem__, "WTF_CSRF_ENABLED", False)
        self.assertEqual(self.client.post("/account/username", data={
            "username": "new-name", "current_password": "test-password",
        }).status_code, 400)
        self.client.application.config["WTF_CSRF_ENABLED"] = False
        with self.client.session_transaction() as session:
            session.clear()
        self.assertTrue(self.client.get("/account").location.startswith("/login?"))
        self.assertTrue(self.client.post("/account/username", data={
            "username": "new-name", "current_password": "test-password",
        }).location.startswith("/login?"))

    def test_admin_cannot_bypass_password_check_for_own_username(self):
        self.client.post(
            f"/admin/users/{self.admin['id']}/username", data={"username": "new-admin"}
        )
        self.assertEqual(webui.user_store.get_user_by_id(
            webui.USERS_FILE, self.admin["id"]
        )["username"], "admin")

    def test_username_change_rejects_invalid_duplicate_and_unauthorized_requests(self):
        operator = webui.user_store.create_user(
            webui.USERS_FILE, "operator", "operator-password", "operator",
            must_change_password=False,
        )
        url = f"/admin/users/{operator['id']}/username"
        for username, message in [
            ("bad name", "Username must be"),
            ("ADMIN", "That username is already in use."),
        ]:
            response = self.client.post(url, data={"username": username})
            self.assertIn(f"rename={operator['id']}", response.location)
            response = self.client.get(response.location)
            self.assertIn(message, response.get_data(as_text=True))
            self.assertEqual(
                webui.user_store.get_user_by_id(webui.USERS_FILE, operator["id"])["username"],
                "operator",
            )
        response = self.client.post("/admin/users/9999/username", data={"username": "valid-name"})
        self.assertEqual(response.status_code, 404)
        with self.client.session_transaction() as session:
            session["user_id"] = operator["id"]
            session["session_version"] = operator["session_version"]
        self.assertEqual(self.client.post(url, data={"username": "new-name"}).status_code, 403)

    def test_username_change_requires_csrf_token(self):
        self.client.application.config["WTF_CSRF_ENABLED"] = True
        self.addCleanup(self.client.application.config.__setitem__, "WTF_CSRF_ENABLED", False)
        response = self.client.post(
            f"/admin/users/{self.admin['id']}/username", data={"username": "new-name"}
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            webui.user_store.get_user_by_id(webui.USERS_FILE, self.admin["id"])["username"],
            "admin",
        )

    def test_temporary_password_requires_at_least_six_characters(self):
        response = self.client.post("/admin/users", data={
            "username": "short-password",
            "role": "operator",
            "temporary_password": "abcde",
        })

        self.assertEqual(response.status_code, 302)
        self.assertIn("create=1", response.location)
        self.assertIsNone(
            webui.user_store.get_user_by_username(
                webui.USERS_FILE, "short-password"
            )
        )

    def test_account_creation_is_opened_from_a_button(self):
        response = self.client.get("/admin/users")
        html = response.get_data(as_text=True)
        self.assertIn('<header class="topbar">', html)
        self.assertIn("<h1>User management</h1>", html)
        self.assertIn("1 account (1 active) · Signed in as admin", html)
        self.assertRegex(
            html,
            r'<a class="settings-back-link" href="/#settings">\s*'
            r'<span class="material-symbols-outlined" aria-hidden="true">arrow_back</span>'
            r'\s*Settings\s*</a>',
        )
        self.assertIn('id="open-create-account"', html)
        self.assertIn('<dialog id="create-account-dialog"', html)
        self.assertIn('src="/static/users.js"', html)
        self.assertIn('src="/static/theme.js"', html)

        with self.client.get("/static/users.js") as script:
            self.assertEqual(script.status_code, 200)
            self.assertIn(b"createAccountDialog.showModal()", script.data)

    def test_user_cards_keep_self_controls_out_and_other_actions_in_the_menu(self):
        response = self.client.get("/admin/users")
        html = response.get_data(as_text=True)
        current_card = html.split(
            '<article class="account-panel user-panel user-current-card">', 1
        )[1].split("</article>", 1)[0]
        self.assertIn('<span class="user-role-badge">Admin</span>', current_card)
        self.assertIn('href="/account">Account settings', current_card)
        self.assertNotIn("Change password", current_card)
        self.assertNotIn("Change username", current_card)
        self.assertNotIn("Save role", current_card)
        self.assertNotIn("Deactivate", current_card)
        self.assertNotIn("disabled", current_card)

        webui.user_store.create_user(
            webui.USERS_FILE, "operator", "temporary-passphrase", "operator"
        )
        response = self.client.get("/admin/users")
        html = response.get_data(as_text=True)
        self.assertIn("2 accounts (2 active) · Signed in as admin", html)
        self.assertIn('aria-label="More actions for operator"', html)
        self.assertIn("Password change required", html)
        self.assertIn("Deactivate account", html)
        self.assertIn('class="user-role-select"', html)
        self.assertIn('id="reset-password-dialog-2"', html)
        self.assertIn('data-dialog="rename-user-dialog-2"', html)
        self.assertIn('action="/admin/users/2/username"', html)

    def test_account_cards_put_current_user_first_then_inactive_users_last(self):
        webui.user_store.create_user(
            webui.USERS_FILE, "active-zulu", "temporary-passphrase", "operator"
        )
        webui.user_store.create_user(
            webui.USERS_FILE, "inactive-user", "temporary-passphrase", "operator"
        )
        webui.user_store.create_user(
            webui.USERS_FILE, "active-alpha", "temporary-passphrase", "operator"
        )
        inactive = webui.user_store.get_user_by_username(
            webui.USERS_FILE, "inactive-user"
        )
        webui.user_store.update_user(
            webui.USERS_FILE, inactive["id"], is_active=False
        )

        response = self.client.get("/admin/users")
        rendered_order = re.findall(
            r'<article class="account-panel user-panel(?: user-current-card)?">.*?<h3 class="user-account-name">([^<]+)</h3>',
            response.get_data(as_text=True),
            re.DOTALL,
        )

        self.assertEqual(
            rendered_order,
            ["admin", "active-alpha", "active-zulu", "inactive-user"],
        )

    def test_invalid_account_creation_reopens_the_dialog(self):
        response = self.client.post("/admin/users", data={
            "username": "ab",
            "role": "operator",
            "temporary_password": "temporary-passphrase",
        })

        self.assertEqual(response.status_code, 302)
        self.assertIn("create=1", response.location)

    def test_operator_cannot_manage_user_accounts(self):
        operator = webui.user_store.create_user(
            webui.USERS_FILE, "operator", "temporary-passphrase", "operator"
        )
        webui.user_store.set_password(
            webui.USERS_FILE, operator["id"], "operator-password", False
        )
        operator = webui.user_store.get_user_by_id(
            webui.USERS_FILE, operator["id"]
        )
        with self.client.session_transaction() as session:
            session["user_id"] = operator["id"]
            session["session_version"] = operator["session_version"]

        self.assertEqual(self.client.get("/admin/users").status_code, 403)

    def test_last_active_admin_cannot_be_deactivated(self):
        invalid = self.client.post(
            f"/admin/users/{self.admin['id']}/active",
            data={"active": "invalid"},
        )
        self.assertEqual(invalid.status_code, 302)
        self.assertTrue(
            webui.user_store.get_user_by_id(
                webui.USERS_FILE, self.admin["id"]
            )["is_active"]
        )

        response = self.client.post(
            f"/admin/users/{self.admin['id']}/active",
            data={"active": "false"},
        )
        self.assertEqual(response.status_code, 302)
        admin = webui.user_store.get_user_by_id(
            webui.USERS_FILE, self.admin["id"]
        )
        self.assertTrue(admin["is_active"])

    def test_api_key_does_not_authorize_account_management(self):
        webui.API_KEY = "test-api-key"
        self.addCleanup(setattr, webui, "API_KEY", None)
        with self.client.session_transaction() as session:
            session.clear()

        response = self.client.get(
            "/admin/users",
            headers={"Authorization": "Bearer test-api-key"},
        )
        self.assertEqual(response.status_code, 302)

    def test_login_rejects_wrong_password(self):
        with self.client.session_transaction() as session:
            session.clear()
        response = self.client.post(
            "/login",
            data={"username": "admin", "password": "wrong-password"},
        )
        self.assertEqual(response.status_code, 401)

    def test_homepage_explains_when_no_outlets_have_been_added(self):
        webui.configured_devices = []

        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        with self.client.get("/static/app.js") as js_response:
            app_js = js_response.get_data(as_text=True)
        page = response.get_data(as_text=True)
        self.assertIn(
            'No outlets configured',
            app_js,
        )
        self.assertIn('Put the outlet in learning mode.', page)
        self.assertIn('Press Pair.', page)

    def test_mutating_requests_require_a_csrf_token(self):
        self.client.application.config["WTF_CSRF_ENABLED"] = True

        rejected = self.client.post("/api/0/on")
        self.assertEqual(rejected.status_code, 400)

        page = self.client.get("/")
        token = re.search(
            r'<meta name="csrf-token" content="([^"]+)"', page.get_data(as_text=True)
        ).group(1)
        with patch.object(webui, "apply"):
            accepted = self.client.post(
                "/api/0/on",
                headers={"X-CSRFToken": token},
            )
        self.assertEqual(accepted.status_code, 200)

    def test_app_assets_are_served(self):
        with self.client.get("/static/app.css") as css:
            self.assertEqual(css.status_code, 200)
            self.assertIn(b"--bg:", css.data)
            self.assertRegex(
                css.get_data(as_text=True),
                r"\.account-panel \{[^}]*background:var\(--card\); color:var\(--text\);",
            )
        with self.client.get("/static/app.js") as js:
            self.assertEqual(js.status_code, 200)
            self.assertIn(b"function pairOutlet(event)", js.data)

        with self.client.get("/static/manifest.webmanifest") as manifest:
            self.assertEqual(manifest.status_code, 200)
            self.assertEqual(manifest.mimetype, "application/manifest+json")

        with self.client.get("/sw.js") as worker:
            self.assertEqual(worker.status_code, 200)
            self.assertIn(b"addEventListener('fetch'", worker.data)
            self.assertIn(
                b"if (schedules.length) parts.push(fmtDays(schedules[0].days).toLowerCase());",
                js.data,
            )

    def test_logo_assets_are_served(self):
        with self.client.get("/static/logo.svg") as svg:
            self.assertEqual(svg.status_code, 200)
            self.assertEqual(svg.mimetype, "image/svg+xml")
            self.assertTrue(svg.data.startswith(b"<svg"))
        with self.client.get("/static/logo.png") as png:
            self.assertEqual(png.status_code, 200)
            self.assertEqual(png.mimetype, "image/png")
            self.assertTrue(png.data)

    def test_device_list_returns_configured_devices_and_state(self):
        webui.state[0] = True

        response = self.client.get("/api/devices")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, [
            {"unit": 0, "name": "Test outlet", "state": True},
        ])

    def test_all_commands_transmit_and_update_each_configured_outlet(self):
        webui.configured_devices = [
            {"unit": 0, "name": "First"},
            {"unit": 2, "name": "Second"},
        ]
        with patch.object(webui, "transmit") as transmit, \
                patch.object(webui, "save_state"), \
                patch.object(webui.time, "sleep"):
            for action, on in (("off", False), ("on", True)):
                with self.subTest(action=action):
                    transmit.reset_mock()
                    response = self.client.post(f"/api/all/{action}")
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json, {"ok": True})
                    self.assertEqual(transmit.call_args_list, [call(on, 0), call(on, 2)])
                    self.assertEqual(webui.state, {0: on, 2: on})

    def test_all_on_reports_transmission_errors(self):
        with patch.object(webui, "transmit", side_effect=RuntimeError("Radio failed")):
            response = self.client.post("/api/all/on")

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json, {"error": "Radio failed"})
        self.assertEqual(webui.state, {})

    def test_received_command_updates_one_configured_outlet(self):
        with patch.object(webui, "save_state") as save_state:
            webui.receive_command(987654, False, True, 0)

        self.assertTrue(webui.state[0])
        save_state.assert_called_once_with(webui.state)

    def test_received_group_command_updates_all_configured_outlets(self):
        webui.configured_devices = [
            {"unit": 0, "name": "First"},
            {"unit": 1, "name": "Second"},
        ]
        with patch.object(webui, "save_state") as save_state:
            webui.receive_command(987654, True, False, 15)

        self.assertEqual(webui.state[0], False)
        self.assertEqual(webui.state[1], False)
        save_state.assert_called_once_with(webui.state)

    def test_mqtt_state_updates_cover_switches_receiver_and_commands(self):
        bridge = Mock()
        webui.configured_devices.append({"unit": 1, "name": "Second"})
        with patch.object(webui, "mqtt_bridge", bridge), \
                patch.object(webui, "transmit") as transmit, \
                patch.object(webui, "save_state"), \
                patch.object(webui.time, "sleep"):
            self.assertEqual(self.client.post("/api/0/on").status_code, 200)
            self.assertEqual(self.client.post("/api/all/off").status_code, 200)
            webui.receive_command(123, True, True, 0)
            webui.mqtt_command(0, False)
            webui.mqtt_command(9, True)
        self.assertEqual(transmit.call_args_list, [
            call(True, 0), call(False, 0), call(False, 1), call(False, 0),
        ])
        self.assertEqual(bridge.publish_state.call_args_list, [
            call(0, True), call(0, False), call(1, False),
            call(0, True), call(1, True), call(0, False),
        ])

    def test_mqtt_discovery_tracks_pair_rename_renumber_and_delete(self):
        bridge = Mock()
        with patch.object(webui, "mqtt_bridge", bridge), \
                patch.object(webui, "transmit"), \
                patch.object(webui, "save_devices"), \
                patch.object(webui, "save_state"), \
                patch.object(webui, "save_timers"), \
                patch.object(webui.storage, "save_map"):
            self.assertEqual(self.client.post("/api/pair", json={"name": "New"}).status_code, 200)
            self.assertEqual(self.client.patch("/api/devices/1", json={"name": "Renamed"}).status_code, 200)
            self.assertEqual(self.client.patch("/api/devices/1", json={"name": "Moved", "unit": 2}).status_code, 200)
            self.assertEqual(self.client.delete("/api/devices/2").status_code, 200)
        self.assertEqual(bridge.remove_device.call_args_list, [call(1), call(2)])
        self.assertEqual(bridge.publish_device.call_count, 3)
        self.assertEqual(bridge.publish_state.call_args_list, [
            call(1, True), call(1, True), call(2, True),
        ])

    def test_mqtt_reconnect_reconciles_missing_and_unknown_outlets(self):
        bridge = Mock()
        webui.configured_devices.append({"unit": 3, "name": "Known"})
        webui.state[3] = False
        webui.sync_mqtt(bridge)
        self.assertEqual(bridge.publish_state.call_args_list, [call(0, None), call(3, False)])
        self.assertEqual(bridge.remove_device.call_count, 14)
        bridge.remove_device.assert_any_call(1)

    def test_mqtt_errors_do_not_fail_switching(self):
        bridge = Mock()
        bridge.publish_state.side_effect = RuntimeError("broker failure")
        with patch.object(webui, "mqtt_bridge", bridge), \
                patch.object(webui, "transmit") as transmit, \
                patch.object(webui, "save_state"), \
                self.assertLogs(webui.logger, level="ERROR"):
            response = self.client.post("/api/0/on")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(webui.state[0])
        transmit.assert_called_once_with(True, 0)

    def test_mqtt_room_switch_publishes_all_states(self):
        bridge = Mock()
        webui.configured_devices.append({"unit": 1, "name": "Second"})
        rooms = [{"id": "room", "units": [0, 1]}]
        with patch.object(webui, "mqtt_bridge", bridge), \
                patch.object(webui, "configured_rooms", rooms), \
                patch.object(webui, "transmit"), \
                patch.object(webui, "save_state"), \
                patch.object(webui.time, "sleep"):
            self.assertEqual(self.client.post("/api/rooms/room/on").status_code, 200)
        self.assertEqual(bridge.publish_state.call_args_list, [call(0, True), call(1, True)])

    def test_mqtt_disabled_and_startup_failure_do_not_start_bridge(self):
        with patch.object(webui.config, "MQTT_ENABLED", False), \
                patch("nexa_pi_controller.mqtt.MqttBridge") as bridge:
            webui.start_mqtt()
            bridge.assert_not_called()
        with patch.object(webui.config, "MQTT_ENABLED", True), \
                patch("nexa_pi_controller.mqtt.MqttBridge", side_effect=ValueError("bad port")), \
                self.assertLogs(webui.logger, level="ERROR"):
            webui.start_mqtt()
        self.assertIsNone(webui.mqtt_bridge)

    def test_receiver_log_page_shows_received_commands_newest_first(self):
        with patch.object(webui, "receiver_log", deque(maxlen=50)), \
                patch.object(webui, "save_state"):
            self.assertIn("No received commands yet.", self.client.get(
                "/receiver-log"
            ).get_data(as_text=True))
            webui.receive_command(123, False, True, 0)
            webui.receive_command(789, False, False, 8)
            webui.receive_command(456, True, False, 15)
            html = self.client.get("/receiver-log").get_data(as_text=True)

        self.assertIn('src="/static/receiver_log.js"', html)
        self.assertEqual(html.count('<details class="account-panel receiver-entry">'), 3)
        self.assertEqual(html.count('<summary class="receiver-entry-heading">'), 3)
        self.assertIn(">ON</strong>", html)
        self.assertIn(">OFF</strong>", html)
        self.assertIn("Individual", html)
        self.assertIn("Group", html)
        self.assertIn('receiver-entry-name outlet-name">Test outlet</span>', html)
        self.assertIn('receiver-entry-name">Unknown outlet</span>', html)
        self.assertIn('receiver-entry-name">All configured outlets</span>', html)
        self.assertIn("<dt>Controller ID</dt><dd>123</dd>", html)
        self.assertIn("<dt>Controller ID</dt><dd>456</dd>", html)
        self.assertIn("<dt>Unit</dt><dd>0</dd>", html)
        self.assertIn("<dt>Unit</dt><dd>8</dd>", html)
        self.assertIn("<dt>Raw unit</dt><dd>15</dd>", html)
        self.assertLess(html.index("<dd>456</dd>"), html.index("<dd>123</dd>"))
        self.assertIn('href="/receiver-log"', self.client.get("/").get_data(as_text=True))
        self.assertIn('href="/#tools"', html)

    def test_receiver_log_page_requires_login(self):
        with self.client.session_transaction() as session:
            session.clear()
        response = self.client.get("/receiver-log")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.startswith("/login?"))

    def test_device_order_can_be_updated(self):
        webui.configured_devices[:] = [
            {"unit": 0, "name": "First"},
            {"unit": 1, "name": "Second"},
        ]
        with patch.object(webui, "save_devices") as save_devices:
            response = self.client.put(
                "/api/devices/order", json={"order": [1, 0]}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual([d["unit"] for d in webui.configured_devices], [1, 0])
        save_devices.assert_called_once_with(webui.configured_devices)

    def test_device_order_rejects_invalid_units(self):
        response = self.client.put("/api/devices/order", json={"order": [1]})
        self.assertEqual(response.status_code, 400)
        response = self.client.put("/api/devices/order", json={"order": [0, 0]})
        self.assertEqual(response.status_code, 400)

    def test_device_order_rejects_invalid_shapes_and_unit_sets(self):
        webui.configured_devices.append({"unit": 1, "name": "Second"})
        for order in (None, "0,1", [0, "1"], [0, 0], [0, 2]):
            with self.subTest(order=order):
                response = self.client.put(
                    "/api/devices/order", json={"order": order}
                )
                self.assertEqual(response.status_code, 400)

    def test_device_mutations_reject_invalid_or_missing_devices(self):
        self.assertEqual(
            self.client.patch("/api/devices/9", json={"name": "Unknown"}).status_code,
            404,
        )
        for body in (
            {"name": " "},
            {"name": "Valid", "unit": -1},
            {"name": "Valid", "unit": 16},
        ):
            with self.subTest(body=body):
                response = self.client.patch("/api/devices/0", json=body)
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.delete("/api/devices/9").status_code, 404)

    def test_switch_and_pair_routes_report_operation_failures(self):
        with patch.object(webui, "apply", side_effect=RuntimeError("radio failed")):
            response = self.client.post("/api/0/on")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json, {"error": "radio failed"})

        webui.configured_devices = [
            {"unit": unit, "name": f"Outlet {unit}"} for unit in range(16)
        ]
        self.assertEqual(
            self.client.post("/api/pair", json={"name": "Extra"}).status_code,
            409,
        )

        webui.configured_devices = [{"unit": 0, "name": "Test outlet"}]
        self.assertEqual(
            self.client.post(
                "/api/pair", json={"name": "Extra", "unit": 16}
            ).status_code,
            400,
        )
        with patch.object(webui, "transmit", side_effect=RuntimeError("pair failed")):
            response = self.client.post("/api/pair", json={"name": "Extra"})
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json, {"error": "pair failed"})

    def test_device_can_be_renamed_and_reassigned(self):
        webui.state[0] = True
        webui.timers["schedules"].append({
            "id": "schedule1", "units": [0, 1], "action": "off",
            "time": "08:00", "days": [0], "enabled": True,
        })
        with patch.object(webui, "save_devices"), \
                patch.object(webui, "save_state"), \
                patch.object(webui, "save_timers"):
            response = self.client.patch(
                "/api/devices/0", json={"name": "Kitchen", "unit": 2}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(webui.configured_devices[0], {"unit": 2, "name": "Kitchen"})
        self.assertTrue(webui.state[2])
        self.assertEqual(webui.timers["schedules"][0]["units"], [2, 1])

    def test_device_reassignment_rejects_used_unit(self):
        webui.configured_devices.append({"unit": 1, "name": "Second"})
        response = self.client.patch(
            "/api/devices/0", json={"name": "First", "unit": 1}
        )
        self.assertEqual(response.status_code, 409)

    def test_pair_can_use_requested_unit(self):
        with patch.object(webui, "transmit"), patch.object(webui, "save_devices"), \
                patch.object(webui, "save_state"):
            response = self.client.post(
                "/api/pair", json={"name": "Kitchen", "unit": 5}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"ok": True, "unit": 5})

    def test_switch_rejects_unknown_units_and_actions(self):
        self.assertEqual(self.client.post("/api/9/on").status_code, 400)
        self.assertEqual(self.client.post("/api/0/toggle").status_code, 400)

    def test_switch_applies_command(self):
        with patch.object(webui, "apply") as apply:
            response = self.client.post("/api/0/on")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"ok": True})
        apply.assert_called_once_with(0, True)

    def test_pair_requires_name_and_adds_next_available_unit(self):
        self.assertEqual(
            self.client.post("/api/pair", json={"name": " "}).status_code,
            400,
        )

        with patch.object(webui, "transmit"), patch.object(webui, "save_devices"), \
                patch.object(webui, "save_state"):
            response = self.client.post("/api/pair", json={"name": " Kitchen "})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"ok": True, "unit": 1})
        self.assertEqual(webui.configured_devices[-1], {
            "unit": 1, "name": "Kitchen",
        })
        self.assertTrue(webui.state[1])

    def test_device_can_be_renamed_and_removed_with_timers(self):
        with patch.object(webui, "save_devices"), \
                patch.object(webui, "save_state"), \
                patch.object(webui, "save_timers"):
            response = self.client.patch("/api/devices/0", json={"name": "Kitchen"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(webui.configured_devices[0]["name"], "Kitchen")

        webui.timers["schedules"].append({
            "id": "schedule1", "units": [0], "action": "on",
            "time": "08:00", "days": [0], "enabled": True,
        })
        webui.timers["schedules"].append({
            "id": "schedule2", "units": [0, 1], "action": "on",
            "time": "09:00", "days": [0], "enabled": True,
        })
        webui.configured_devices.append({"unit": 1, "name": "Second"})
        with patch.object(webui, "save_devices"), patch.object(webui, "save_state"), \
                patch.object(webui, "save_timers"):
            response = self.client.delete("/api/devices/0")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(webui.configured_devices, [{"unit": 1, "name": "Second"}])
        self.assertEqual(
            [(s["id"], s["units"]) for s in webui.timers["schedules"]],
            [("schedule2", [1])],
        )

    def test_schedule_can_be_updated(self):
        webui.configured_devices.append({"unit": 1, "name": "Second"})
        webui.timers["schedules"].append({
            "id": "schedule1", "units": [0], "action": "on",
            "time": "08:00", "days": [0], "enabled": True,
        })
        with patch.object(webui, "save_timers"):
            response = self.client.put(
                "/api/schedules/schedule1",
                json={"units": [1, 0], "action": "off", "time": "18:30", "days": [5, 6]},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(webui.timers["schedules"][0]["time"], "18:30")
        self.assertEqual(webui.timers["schedules"][0]["days"], [5, 6])
        self.assertEqual(webui.timers["schedules"][0]["units"], [1, 0])
        self.assertEqual(self.client.put(
            "/api/schedules/missing",
            json={"units": [0], "action": "off", "time": "18:30", "days": [5]},
        ).status_code, 404)

    def test_legacy_unit_key_is_still_accepted(self):
        with patch.object(webui, "save_timers"):
            response = self.client.post(
                "/api/schedules",
                json={"unit": 0, "action": "on", "time": "08:30", "days": [1]},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(webui.timers["schedules"][0]["units"], [0])

    def test_timers_require_valid_units(self):
        for units in ([], [9], [0, 9], ["0"], "0", [True]):
            response = self.client.post("/api/schedules", json={
                "units": units, "action": "on", "time": "08:30", "days": [1],
            })
            self.assertEqual(response.status_code, 400, units)
            response = self.client.post("/api/countdowns", json={
                "units": units, "action": "on", "minutes": 5,
            })
            self.assertEqual(response.status_code, 400, units)

    def test_countdown_can_be_added_read_and_deleted(self):
        webui.configured_devices.append({"unit": 1, "name": "Second"})
        with patch.object(webui, "save_timers"):
            response = self.client.post(
                "/api/countdowns",
                json={"units": [0, 1], "action": "off", "minutes": 5},
            )
        self.assertEqual(response.status_code, 200)
        countdown_id = response.json["ok"] and webui.timers["countdowns"][0]["id"]

        response = self.client.get("/api/timers")
        countdown = response.json["countdowns"][0]
        self.assertEqual(countdown["units"], [0, 1])
        self.assertEqual(countdown["names"], ["Test outlet", "Second"])
        self.assertGreaterEqual(countdown["remaining"], 299)

        with patch.object(webui, "save_timers"):
            response = self.client.delete(f"/api/countdowns/{countdown_id}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(webui.timers["countdowns"], [])

    def test_countdown_and_schedule_validation(self):
        self.assertEqual(self.client.post(
            "/api/countdowns",
            json={"units": [0], "action": "off", "minutes": 0},
        ).status_code, 400)
        self.assertEqual(self.client.post(
            "/api/schedules",
            json={"units": [0], "action": "on", "time": "25:00", "days": [1]},
        ).status_code, 400)
        self.assertEqual(self.client.post(
            "/api/schedules",
            json={"units": [0], "action": "on", "time": "08:30", "days": []},
        ).status_code, 400)

    def test_schedule_can_be_toggled_and_deleted(self):
        with patch.object(webui, "save_timers"):
            response = self.client.post(
                "/api/schedules",
                json={"units": [0], "action": "on", "time": "08:30", "days": [2, 1, 2]},
            )
        schedule_id = webui.timers["schedules"][0]["id"]
        self.assertEqual(webui.timers["schedules"][0]["days"], [1, 2])

        with patch.object(webui, "save_timers"):
            response = self.client.post(f"/api/schedules/{schedule_id}/toggle")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(webui.timers["schedules"][0]["enabled"])

        with patch.object(webui, "save_timers"):
            response = self.client.delete(f"/api/schedules/{schedule_id}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(webui.timers["schedules"], [])

    def test_rooms_are_validated_saved_and_switched(self):
        webui.configured_devices = [{"unit": 0, "name": "A"}, {"unit": 1, "name": "B"}]
        room = {"id": "r1", "name": " Kitchen ", "x": 0, "y": 0, "w": 40, "h": 30, "units": [0, 1, 1]}
        old = webui.configured_rooms
        webui.configured_rooms = []
        try:
            with patch.object(webui.storage, "save_map") as save:
                self.assertEqual(self.client.put("/api/rooms", json=[room]).status_code, 200)
            save.assert_called_once()
            self.assertEqual(self.client.get("/api/rooms").get_json()[0]["units"], [0, 1])
            self.assertEqual(webui.configured_rooms[0]["name"], "Kitchen")

            for bad in ({**room, "units": [9]}, {**room, "w": 150}, {**room, "name": " "}):
                self.assertEqual(self.client.put("/api/rooms", json=[bad]).status_code, 400)
            self.assertEqual(self.client.put("/api/rooms", json=[room, room]).status_code, 400)

            with patch.object(webui, "apply") as apply, patch.object(webui.time, "sleep"):
                self.assertEqual(self.client.post("/api/rooms/r1/on").status_code, 200)
                self.assertEqual(self.client.post("/api/rooms/nope/on").status_code, 404)
            apply.assert_has_calls([call(0, True), call(1, True)])

            with patch.object(webui.storage, "save_map"), \
                    patch.object(webui, "save_devices"), patch.object(webui, "save_state"):
                self.client.delete("/api/devices/1")
            self.assertEqual(webui.configured_rooms[0]["units"], [0])
        finally:
            webui.configured_rooms = old

    def test_room_and_map_routes_reject_invalid_shapes_and_report_switch_errors(self):
        for rooms in (None, [None]):
            response = self.client.put("/api/rooms", json=rooms)
            self.assertEqual(response.status_code, 400)
        valid_room = {
            "id": "room", "name": "Room", "x": 0, "y": 0, "w": 10, "h": 10,
            "units": [],
        }
        for room in (
            {**valid_room, "x": True},
            {**valid_room, "units": ["0"]},
        ):
            response = self.client.put("/api/rooms", json=[room])
            self.assertEqual(response.status_code, 400)

        for invalid_map in (
            [],
            {"floors": [None], "rooms": []},
            {"floors": [{"id": "ground", "name": " "}], "rooms": []},
        ):
            response = self.client.put("/api/map", json=invalid_map)
            self.assertEqual(response.status_code, 400)

        old_rooms = webui.configured_rooms
        webui.configured_rooms = [{"id": "room", "units": [0]}]
        try:
            self.assertEqual(
                self.client.post("/api/rooms/room/toggle").status_code, 400
            )
            with patch.object(
                webui, "apply", side_effect=RuntimeError("room failed")
            ):
                response = self.client.post("/api/rooms/room/on")
            self.assertEqual(response.status_code, 500)
            self.assertEqual(response.json, {"error": "room failed"})
        finally:
            webui.configured_rooms = old_rooms

    def test_map_api_saves_multiple_floors_and_rejects_invalid_floor_references(self):
        old_floors = webui.configured_floors
        old_rooms = webui.configured_rooms
        webui.configured_floors = [{"id": "ground-floor", "name": "Ground floor"}]
        webui.configured_rooms = []
        floors = [
            {"id": "ground-floor", "name": "Ground floor"},
            {"id": "upper", "name": "Upper floor"},
        ]
        rooms = [
            {"id": "r1", "floor_id": "ground-floor", "name": "Hall",
             "x": 0, "y": 0, "w": 30, "h": 30, "units": []},
            {"id": "r2", "floor_id": "upper", "name": "Bedroom",
             "x": 0, "y": 0, "w": 30, "h": 30, "units": []},
        ]
        try:
            with patch.object(webui.storage, "save_map") as save:
                response = self.client.put("/api/map", json={"floors": floors, "rooms": rooms})
            self.assertEqual(response.status_code, 200)
            save.assert_called_once_with(floors, rooms)
            self.assertEqual(self.client.get("/api/map").get_json(),
                             {"floors": floors, "rooms": rooms})

            invalid_maps = [
                {"floors": [], "rooms": []},
                {"floors": floors, "rooms": [{**rooms[0], "floor_id": "missing"}]},
                {"floors": [floors[0], floors[0]], "rooms": []},
            ]
            for invalid_map in invalid_maps:
                self.assertEqual(self.client.put("/api/map", json=invalid_map).status_code, 400)
        finally:
            webui.configured_floors = old_floors
            webui.configured_rooms = old_rooms


if __name__ == "__main__":
    unittest.main()
