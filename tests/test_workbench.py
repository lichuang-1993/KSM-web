import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import EXTERNAL_TRANSFER, EXTERNAL_TRANSFER_OPTIONS, WorkbenchServer, load_external_token
from audit_log import AuditLog, LOCAL_TIME
from cli_contract import RequestError, read_command, write_command
from gateway import Gateway
from web_access import WebAccess


CREATE = {"title": "联调测试", "description": "验证\n回执", "product": "prod-1", "version": "ver-1",
          "module": "v-mod-1", "flow_type": "4"}


TRANSFER = {"number": "R00000000-0081", "product_id": "prod-1", "version_id": "ver-1",
            "module": "v-mod-2", "assignee": "assignee-1", "reason": "模拟模块调整"}
CLOSE = {"number": TRANSFER["number"], "reason": "reason-1", "function_point": "f-1",
         "problem_type": "p-1", "opinion": "模拟关单"}
EXTERNAL_TOKEN = "fixture-external-token-" + "x" * 24


def write_profile(directory, user_id, name):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "session.cookies").write_text(json.dumps({"id": user_id, "name": name}), encoding="utf-8")


def wait_for_scan(gateway, owner=None):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        scan = gateway.status(owner)["scan"]
        if scan["phase"] != "scanning":
            return scan
        time.sleep(0.02)
    raise AssertionError("扫码夹具超时")


class CommandsTest(unittest.TestCase):
    def test_audit_rotates_by_day_and_keeps_files_private(self):
        at = datetime(2026, 12, 14, 23, 59, tzinfo=LOCAL_TIME)
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory) / "log"
            audit = AuditLog(base, clock=lambda: at)
            audit.append({"event": "before-midnight"})
            at += timedelta(minutes=2)
            audit.append({"event": "after-midnight"}, failure=True)
            self.assertEqual((base / "2026-12-14/error.log").read_text(), "")
            line = json.loads((base / "2026-12-15/error.log").read_text())
            self.assertEqual((line["event"], line["level"]), ("after-midnight", "ERROR"))
            self.assertEqual((base / "2026-12-15/info.log").read_text(), (base / "2026-12-15/error.log").read_text())
            self.assertEqual((base / "2026-12-15").stat().st_mode & 0o777, 0o700)
            self.assertEqual((base / "2026-12-15/error.log").stat().st_mode & 0o777, 0o600)

    def test_external_token_loads_only_from_private_config(self):
        with tempfile.TemporaryDirectory() as directory:
            filename = Path(directory) / ".env"
            self.assertEqual(load_external_token(filename), "")
            line = f'KSM_WEB_EXTERNAL_TOKEN="{EXTERNAL_TOKEN}" # 配置示例\n'
            filename.write_text(line, encoding="utf-8")
            filename.chmod(0o644)
            with self.assertRaises(ValueError):
                load_external_token(filename)
            filename.chmod(0o600)
            self.assertEqual(load_external_token(filename), EXTERNAL_TOKEN)
            filename.write_text(line + line, encoding="utf-8")
            with self.assertRaises(ValueError):
                load_external_token(filename)

    def test_create_passes_method_only_when_selected(self):
        self.assertNotIn("method", json.loads(write_command("create", CREATE).stdin))
        self.assertNotIn("method", json.loads(write_command("create", {**CREATE, "method": ""}).stdin))
        selected = write_command("create", {**CREATE, "method": "method-1"})
        self.assertEqual(json.loads(selected.stdin)["method"], "method-1")

    def test_queries_validate_context_and_keep_full_catalog_flags(self):
        operation = read_command({"command": "options", "kind": "transfer-assignee", "number": "R00000000-0081",
                                  "product_id": "abc+/=", "version_id": "ver", "module_id": "mid", "all": True})
        self.assertIn("--product-id=abc+/=", operation.args)
        self.assertIn("--all", operation.args)
        with self.assertRaises(RequestError):
            read_command({"command": "options", "kind": "transfer-assignee", "number": "R00000000-0081"})
        products = read_command({"command": "options", "kind": "transfer-product", "number": "R00000000-0081"})
        self.assertIn("--number=R00000000-0081", products.args)
        with self.assertRaises(RequestError):
            read_command({"command": "options", "kind": "transfer-product"})

    def test_payload_values_cannot_add_apply_before_preview(self):
        transfer = write_command("transfer", {"number": "R1", "product_id": "prod", "version_id": "ver",
                                               "module": "vm", "assignee": "user", "reason": "--apply"})
        self.assertIn("--reason=--apply", transfer.args)
        self.assertNotIn("--apply", transfer.args)
        with self.assertRaises(RequestError):
            write_command("create", {**CREATE, "args": "--apply"})
        with self.assertRaises(RequestError):
            read_command({"command": "show", "number": "--apply"})

    def test_transfer_lookup_default_is_scoped_to_external_calls_without_claim(self):
        preview = write_command("transfer", TRANSFER)
        automatic = write_command("transfer", TRANSFER, external_transfer=True)
        claim = write_command("transfer", {**TRANSFER, "claim": True}, external_transfer=True)
        self.assertIn("--view=available", preview.args)
        self.assertIn("--view=auto", automatic.args)
        self.assertNotIn("--claim", automatic.args)
        self.assertIn("--view=available", claim.args)
        self.assertIn("--claim", claim.args)

    def test_close_preserves_conditional_fields_for_cli(self):
        common = {"number": "R1", "reason": "reason", "function_point": "point", "problem_type": "kind", "opinion": "已处理"}
        self.assertNotIn("--method", write_command("close", common).display())
        delay = write_command("close", {**common, "delay_reason": "第一行\n第二行"})
        self.assertIn("--delay-reason=第一行\n第二行", delay.args)
        service = read_command({"command": "options", "kind": "close-service", "module_id": "raw", "customer_product_id": "legacy"})
        self.assertIn("--module-id=raw", service.args)
        with self.assertRaises(RequestError):
            read_command({"command": "options", "kind": "close-service"})


class WorkbenchTest(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.gateway = Gateway(ROOT / "tests/fixture_cli.py", self.scratch.name, timeout=10)
        self.server = WorkbenchServer(0, self.gateway)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.worker.join(timeout=2)
        self.gateway.close()
        self.scratch.cleanup()

    def call(self, path, values=None, *, origin=None):
        req = Request(self.origin + path)
        if values is not None:
            req.data = json.dumps(values).encode()
            req.add_header("Content-Type", "application/json")
            req.add_header("Origin", self.origin if origin is None else origin)
        with urlopen(req, timeout=6) as reply:
            return json.load(reply)

    def test_cross_origin_and_unknown_commands_are_rejected(self):
        with self.assertRaises(HTTPError) as result:
            self.call("/api/cli", {"command": "list"}, origin="https://example.invalid")
        self.assertEqual(result.exception.code, 403)
        with self.assertRaises(HTTPError) as result:
            self.call("/api/cli", {"command": "login"})
        self.assertEqual(result.exception.code, 400)

    def test_receipt_invocation_preserves_exact_process_args_session_and_working_directory(self):
        profile = {"id": "receipt-actor", "name": "回执测试账号"}
        source = self.gateway.state_dir / "seed"
        write_profile(source, profile["id"], profile["name"])
        account = self.gateway._register(profile, source)
        self.server.audit_log = AuditLog(Path(self.scratch.name) / "log")
        search = "报价 '版本' $测试"
        values = {"command": "options", "kind": "flow-type", "search": search, "operator_id": account.id}
        with patch.dict(os.environ, {"KSM_RECEIPT_PRIVATE_FIXTURE": "private-fixture-value"}):
            with patch("gateway.subprocess.Popen", wraps=subprocess.Popen) as process:
                trace = self.call("/api/cli", values)["trace"]
        spawn = process.call_args
        args = shlex.split(trace["invocation"])
        self.assertEqual(args[:4], ["cd", str(spawn.kwargs["cwd"]), "&&", "env"])
        self.assertEqual(args[4:6], [
            "KD_KSM_STATE_DIR=" + str(self.gateway.accounts.session_dir(account)), "KD_KSM_HTTP_TRACE=1",
        ])
        self.assertEqual(args[6:], spawn.args[0])
        self.assertIn("--search=" + search, args)
        self.assertEqual(trace["operator"], account.public())
        self.assertFalse(trace["uses_stdin"])
        self.assertNotIn("private-fixture-value", trace["invocation"])
        self.assertNotIn("KSM_RECEIPT_PRIVATE_FIXTURE", trace["invocation"])

    def test_failed_process_start_does_not_claim_an_invocation(self):
        (self.gateway.state_dir / "fixture-active").touch()
        with patch("gateway.subprocess.Popen", side_effect=OSError):
            with self.assertRaises(HTTPError) as rejected:
                self.call("/api/cli", {"command": "list"})
        self.assertEqual(rejected.exception.code, 503)
        trace = json.load(rejected.exception)["trace"]
        self.assertIsNone(trace["invocation"])
        self.assertIsNone(trace["exit_code"])
        self.assertEqual(trace["operator"]["name"], "原有授权")

    def test_form_metadata_uses_cli_rules_and_current_defaults(self):
        (self.gateway.state_dir / "fixture-active").touch()
        rules = self.call("/api/meta")["form_rules"]
        self.assertNotIn("method", rules["create"]["required"])
        self.assertIn("contact", rules["create"]["required"])
        self.assertIn("assignee", rules["transfer"]["required"])
        self.assertEqual(rules["close"]["detail_required"], ["problem_detail"])
        initial = self.call("/api/cli", {"command": "create-defaults"})["result"]
        self.assertTrue(initial["contacts"]["mobile"])
        transfer = self.call("/api/cli", {"command": "transfer-defaults", "number": "R00000000-0081"})["result"]
        self.assertEqual(transfer["version"]["id"], "ver-1")
        close = self.call("/api/cli", {"command": "close-defaults", "number": "R00000000-0081"})["result"]
        self.assertEqual(close["node_code"], "N024")
        self.assertTrue(close["delay_required"])

    def test_form_queries_use_selections_to_return_next_fields(self):
        (self.gateway.state_dir / "fixture-active").touch()
        create = self.call("/api/cli", {"command": "create-defaults", "flow_type": "4", "handling_result": "2",
                                        "subtype": "type-1"})["result"]
        self.assertIn("close_reason", create["visible_fields"])
        self.assertIn("opinion", create["required_fields"])
        self.assertNotIn("method", create["required_fields"])
        number = "R00000000-0081"
        transfer = self.call("/api/cli", {"command": "transfer-defaults", "number": number, "product_id": "prod-1",
                                          "version_id": "ver-1", "module": "v-mod-2"})["result"]
        self.assertEqual(transfer["default_assignee"], transfer["options"]["assignee"][0])
        close = {"command": "close-defaults", "number": number, "options": True}
        self.assertIsNone(self.call("/api/cli", close)["result"]["final_step"])
        final = self.call("/api/cli", {**close, "subtype": "type-1", "service_item": "item-1"})["result"]
        self.assertTrue(final["final_step"])
        self.assertIn("deduct_amount", final["required_fields"])
        preview = self.call("/api/preview", {"action": "close", "values": {
            "number": number, "subtype": "type-1", "reason": "reason-1", "function_point": "f-1", "problem_type": "p-1",
            "opinion": "预览验证", "service_item": "item-1", "deduct_amount": "0.5",
        }})
        self.assertEqual(preview["result"]["deduct_amount"], "0.5")
        self.assertFalse(preview["result"]["submitted"])
        self.assertNotIn("--apply", preview["trace"]["command"])

    def test_my_feedback_has_separate_read_views(self):
        (self.gateway.state_dir / "fixture-active").touch()
        metadata = self.call("/api/meta")
        self.assertEqual(list(metadata["feedback_views"]), ["unsubmitted", "submitted", "supplement", "returned"])
        self.assertNotIn("unsubmitted", metadata["work_views"])
        rows = self.call("/api/cli", {"command": "list", "view": "unsubmitted"})["result"]["items"]
        self.assertEqual([(row["number"], row["status"]) for row in rows], [("", "未提交")])
        number = "R00000000-0081"
        reply = self.call("/api/cli", {"command": "show", "view": "returned", "number": number})["result"]
        self.assertEqual((reply["number"], reply["status"]), (number, "已退回"))
        self.assertEqual(self.call("/api/cli", {"command": "list", "view": "supplement"})["result"]["total"], 0)
        transfer = {"number": number, "view": "returned", "product_id": "prod-1", "version_id": "ver-1",
                    "module": "v-mod-2", "assignee": "assignee-1", "reason": "验证"}
        with self.assertRaises(HTTPError) as rejected:
            self.call("/api/preview", {"action": "transfer", "values": transfer})
        self.assertEqual(rejected.exception.code, 400)

    def test_browser_navigation_can_open_shell_and_cannot_read_api_from_other_origins(self):
        navigation = Request(self.origin + "/", headers={"Sec-Fetch-Site": "cross-site"})
        with urlopen(navigation, timeout=3) as page:
            self.assertIn("云客服工单工作台".encode(), page.read())
        api = Request(self.origin + "/api/session", headers={"Sec-Fetch-Site": "cross-site"})
        with self.assertRaises(HTTPError) as result:
            urlopen(api, timeout=3)
        self.assertEqual(result.exception.code, 403)

    def test_login_qr_transitions_to_ready_and_is_removed(self):
        initial = self.call("/api/session/check", {})
        self.assertEqual(initial["phase"], "signed-out")
        self.assertEqual(self.call("/api/session/login", {})["scan"]["phase"], "scanning")
        deadline = time.monotonic() + 5
        qr_seen = False
        while time.monotonic() < deadline:
            session = self.call("/api/session")
            if session["scan"]["qr_ready"] and not qr_seen:
                with urlopen(self.origin + "/api/session/qr", timeout=2) as image:
                    self.assertEqual(image.headers.get_content_type(), "image/png")
                    self.assertTrue(image.read().startswith(b"\x89PNG"))
                qr_seen = True
            if session["phase"] == "ready":
                break
            time.sleep(0.05)
        self.assertTrue(qr_seen)
        self.assertEqual(session["phase"], "ready")
        with self.assertRaises(HTTPError) as result:
            urlopen(self.origin + "/api/session/qr", timeout=2)
        self.assertEqual(result.exception.code, 404)
        self.assertEqual(self.call("/api/cli", {"command": "list"})["result"]["total"], 2)

    def test_expired_account_renews_in_place_after_same_name_scanner_is_rejected(self):
        default = {"id": "legacy-fixture", "name": "默认账号"}
        write_profile(self.gateway.state_dir, default["id"], default["name"])
        default_id = self.call("/api/session/check", {})["default_operator_id"]
        target_profile = {"id": "renew-target", "name": "待续期账号"}
        source = self.gateway.state_dir / "seed-renew-target"
        write_profile(source, target_profile["id"], target_profile["name"])
        target = self.gateway._register(target_profile, source)
        cookie = self.gateway.accounts.session_dir(target) / "session.cookies"
        cookie.unlink()
        request = {"operator_id": target.id}
        checked = self.call("/api/session/check", request)
        self.assertEqual(next(row["phase"] for row in checked["accounts"] if row["id"] == target.id), "signed-out")
        account_file = self.gateway.accounts.path.read_bytes()
        profile = self.gateway.state_dir / "fixture-scan-profile.json"
        profile.write_text(json.dumps({**target_profile, "id": "another-cloud-user"}), encoding="utf-8")

        first = self.call("/api/session/login", request)["scan"]
        self.assertEqual(first["target_operator"], target.public())
        self.assertEqual(self.call("/api/session/login", request)["scan"]["id"], first["id"])
        with self.assertRaises(HTTPError) as already_scanning:
            self.call("/api/session/login", {})
        self.assertEqual(already_scanning.exception.code, 409)
        with self.assertRaises(RequestError) as other_browser:
            self.gateway.start_login("another-browser", operator_id=target.id)
        self.assertEqual(other_browser.exception.status, 409)
        self.assertIsNone(self.gateway.status("another-browser")["scan"])
        self.assertIsNone(self.gateway.qr("another-browser", scan_id=first["id"]))
        failure = wait_for_scan(self.gateway)
        self.assertEqual(failure["phase"], "error")
        self.assertIn("扫码账号", failure["message"])
        self.assertFalse(cookie.exists())
        self.assertEqual(self.gateway.accounts.path.read_bytes(), account_file)

        profile.write_text(json.dumps({**target_profile, "name": "更新后的扫码显示名"}), encoding="utf-8")
        retry = self.call("/api/session/login", request)["scan"]
        self.assertNotEqual(retry["id"], first["id"])
        self.assertEqual(retry["target_operator"], target.public())
        deadline = time.monotonic() + 4
        qr = None
        while time.monotonic() < deadline and not qr:
            qr = self.gateway.qr(scan_id=retry["id"])
            time.sleep(0.01)
        self.assertTrue(qr and qr.startswith(b"\x89PNG"))
        with self.assertRaises(HTTPError) as old_qr:
            urlopen(self.origin + "/api/session/qr?scan_id=" + first["id"], timeout=2)
        self.assertEqual(old_qr.exception.code, 404)
        result = wait_for_scan(self.gateway)
        self.assertEqual((result["phase"], result["operator_id"]), ("ready", target.id))
        self.assertEqual(json.loads(cookie.read_text())["id"], target_profile["id"])
        current = self.call("/api/session")
        self.assertEqual(current["default_operator_id"], default_id)
        self.assertEqual(next(row["phase"] for row in current["accounts"] if row["id"] == target.id), "ready")
        self.assertEqual(self.gateway.accounts.path.read_bytes(), account_file)
        self.assertEqual(json.loads((self.gateway.state_dir / "session.cookies").read_text()), default)
        self.assertEqual(self.call("/api/cli", {"command": "list", "operator_id": target.id})["result"]["total"], 2)

    def test_pending_renewal_cannot_restore_removed_account(self):
        profile = {"id": "removed-cloud-user", "name": "待移除账号"}
        write_profile(self.gateway.state_dir, profile["id"], profile["name"])
        target_id = self.call("/api/session/check", {})["default_operator_id"]
        (self.gateway.state_dir / "fixture-scan-profile.json").write_text(json.dumps(profile), encoding="utf-8")
        self.call("/api/session/login", {"operator_id": target_id})
        state = self.call("/api/session/logout", {"operator_id": target_id})
        self.assertEqual(state["accounts"], [])
        scan = wait_for_scan(self.gateway)
        self.assertEqual(scan["phase"], "error")
        self.assertIn("发生变更", scan["message"])
        self.assertFalse((self.gateway.state_dir / "session.cookies").exists())
        self.assertEqual(self.call("/api/session")["accounts"], [])
        with self.assertRaises(HTTPError) as removed:
            self.call("/api/session/login", {"operator_id": target_id})
        self.assertEqual(removed.exception.code, 409)

    def test_legacy_session_is_recognized_without_rescanning_and_survives_restart(self):
        write_profile(self.gateway.state_dir, "legacy-fixture", "原有用户")
        checked = self.call("/api/session/check", {})
        legacy_id = checked["default_operator_id"]
        self.assertEqual([(row["id"], row["name"]) for row in checked["accounts"]], [(legacy_id, "原有用户")])
        self.assertEqual(self.gateway.accounts.session_dir(self.gateway.accounts.items[legacy_id]), self.gateway.state_dir)
        restarted = Gateway(ROOT / "tests/fixture_cli.py", self.scratch.name, timeout=10)
        self.assertEqual(restarted.status()["default_operator_id"], legacy_id)
        self.assertEqual(restarted.read(read_command({"command": "list"}), legacy_id)["result"]["total"], 2)

    def test_each_operation_reuses_the_preview_account_when_default_changes(self):
        write_profile(self.gateway.state_dir, "legacy-fixture", "默认用户")
        default_id = self.call("/api/session/check", {})["default_operator_id"]
        profile = {"id": "second-fixture", "name": "另一用户"}
        (self.gateway.state_dir / "fixture-scan-profile.json").write_text(json.dumps(profile), encoding="utf-8")
        self.call("/api/session/login", {})
        other_id = wait_for_scan(self.gateway)["operator_id"]
        self.assertNotEqual(default_id, other_id)
        status = self.call("/api/session")
        self.assertEqual([account["name"] for account in status["accounts"]], ["默认用户", "另一用户"])
        account = self.gateway.accounts.items[other_id]
        other_dir = self.gateway.accounts.session_dir(account)
        for action, values in (("create", CREATE), ("close", CLOSE), ("transfer", TRANSFER)):
            preview = self.call("/api/preview", {"action": action, "values": values, "operator_id": other_id})
            self.assertEqual(preview["operator"]["id"], other_id)
            result = self.call("/api/apply", {"preview_id": preview["preview_id"]})
            self.assertTrue(result["result"]["submitted"])
            self.assertEqual(result["operator"]["id"], other_id)
        default_preview = self.call("/api/preview", {"action": "transfer", "values": TRANSFER})
        self.call("/api/session/default", {"operator_id": other_id})
        self.assertEqual(self.call("/api/apply", {"preview_id": default_preview["preview_id"]})["operator"]["id"], default_id)
        self.assertEqual((other_dir / "fixture-applies").read_text(), "create\nclose\ntransfer\n")
        self.assertEqual((self.gateway.state_dir / "fixture-applies").read_text(), "transfer\n")
        pending = self.call("/api/preview", {"action": "transfer", "values": TRANSFER, "operator_id": other_id})
        self.assertIsNone(self.call("/api/session/logout", {"operator_id": other_id})["default_operator_id"])
        with self.assertRaises(HTTPError) as removed:
            self.call("/api/apply", {"preview_id": pending["preview_id"]})
        self.assertEqual(removed.exception.code, 409)

    def test_application_reuses_exact_preview_and_does_not_repeat(self):
        (self.gateway.state_dir / "fixture-active").touch()
        preview = self.call("/api/preview", {"action": "create", "values": CREATE})
        self.assertFalse(preview["result"]["submitted"])
        self.assertEqual(preview["result"]["subject"], CREATE["title"])
        self.assertTrue(preview["trace"]["uses_stdin"])
        self.assertEqual(shlex.split(preview["trace"]["invocation"])[-3:], ["create", "--input", "-"])
        self.assertNotIn(CREATE["description"], preview["trace"]["invocation"])
        self.assertFalse((self.gateway.state_dir / "fixture-applies").exists())
        result = self.call("/api/apply", {"preview_id": preview["preview_id"]})
        self.assertTrue(result["result"]["submitted"])
        self.assertIn("--apply", result["trace"]["command"])
        self.assertTrue(result["trace"]["uses_stdin"])
        self.assertEqual(shlex.split(result["trace"]["invocation"])[-4:], ["create", "--input", "-", "--apply"])
        with self.assertRaises(HTTPError) as rejected:
            self.call("/api/apply", {"preview_id": preview["preview_id"]})
        self.assertEqual(rejected.exception.code, 409)
        self.assertEqual((self.gateway.state_dir / "fixture-applies").read_text(), "create\n")

    def test_logout_invalidates_unsubmitted_preview(self):
        (self.gateway.state_dir / "fixture-active").touch()
        preview = self.call("/api/preview", {"action": "create", "values": CREATE})
        self.assertEqual(self.call("/api/session/logout", {})["phase"], "signed-out")
        with self.assertRaises(HTTPError) as rejected:
            self.call("/api/apply", {"preview_id": preview["preview_id"]})
        self.assertEqual(rejected.exception.code, 409)
        self.assertFalse((self.gateway.state_dir / "fixture-applies").exists())


class KbcLoginFixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        values = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        valid = (self.path == "/api/access" and self.headers["Origin"] == "https://console.example.test"
                 and values == {"username": "fixture-admin", "password": "fixture-password"})
        data = json.dumps({"ok": valid}).encode()
        self.send_response(200 if valid else 401)
        self.send_header("Content-Length", str(len(data)))
        if valid:
            self.send_header("Set-Cookie", "kd_kbc_web_session=fixture-value; Path=/ontology/kbc/")
        self.end_headers()
        self.wfile.write(data)


class PublicWorkbenchTest(unittest.TestCase):
    origin = "https://console.example.test"
    login = {"username": "fixture-admin", "password": "fixture-password"}

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        upstream = ThreadingHTTPServer(("127.0.0.1", 0), KbcLoginFixture)
        access = WebAccess(self.origin + "/ontology/ksm/", upstream.server_port)
        self.gateway = Gateway(ROOT / "tests/fixture_cli.py", scratch.name, timeout=10)
        self.server = WorkbenchServer(0, self.gateway, access)
        for server in (upstream, self.server):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        self.addCleanup(self.gateway.close)

    def call(self, path, values=None, *, cookie="", origin=None, host="console.example.test",
             authorization="", machine=False):
        headers = {"Host": host}
        if cookie:
            headers["Cookie"] = cookie
        if authorization:
            headers["Authorization"] = authorization
        if values is not None:
            headers["Content-Type"] = "application/json"
            if not machine or origin is not None:
                headers["Origin"] = self.origin if origin is None else origin
        req = Request(f"http://127.0.0.1:{self.server.server_port}{path}",
                      data=None if values is None else json.dumps(values).encode(), headers=headers)
        with urlopen(req, timeout=5) as response:
            return response.read(), response.headers

    def log_in(self):
        _, headers = self.call("/api/web/login", self.login)
        return headers["Set-Cookie"]

    def test_audit_correlates_users_external_parameters_replies_and_failures(self):
        audit_dir = self.gateway.state_dir.parent / "log"
        self.server.audit_log = AuditLog(audit_dir)
        self.server.external_token = EXTERNAL_TOKEN
        write_profile(self.gateway.state_dir, "audit-fixture", "授权测试员")
        self.gateway.check()
        cookie = self.log_in().split(";", 1)[0]
        _, page = self.call("/api/meta", cookie=cookie)
        auth = f"Bearer {EXTERNAL_TOKEN}"
        params = {**TRANSFER, "operator_name": "未登记"}
        result, headers = self.call(EXTERNAL_TRANSFER, params, authorization=auth, machine=True)
        self.assertTrue(json.loads(result)["result"]["submitted"])
        with self.assertRaises(HTTPError) as bad_request:
            self.call(EXTERNAL_TRANSFER, {**params, "badField": "fixture-unknown-secret"},
                      authorization=auth, machine=True)
        with self.assertRaises(HTTPError) as unauthorized:
            self.call(EXTERNAL_TRANSFER, params, authorization="Bearer fixture-invalid-token", machine=True)
        paths = {path.name: path for path in audit_dir.glob("*/*.log")}
        stop = time.monotonic() + 2
        while True:
            info = paths["info.log"].read_text()
            errors = paths["error.log"].read_text()
            if unauthorized.exception.headers["X-Request-ID"] in errors:
                break
            if time.monotonic() >= stop:
                self.fail("工作台未写入请求审计")
            time.sleep(0.02)
        records = [json.loads(line) for line in info.splitlines()]
        records_for = lambda response: [record for record in records if record["request_id"] == response["X-Request-ID"]]
        browser = records_for(page)
        self.assertEqual([row["user"] for row in browser], ["fixture-admin", "fixture-admin"])
        self.assertEqual([row["event"] for row in browser], ["request.start", "request.end"])
        start, upstream, end = records_for(headers)
        self.assertEqual((start["user"], end["operator"], end["used_default"]), ("未登记", "授权测试员", True))
        self.assertEqual(end["parameters"]["number"], TRANSFER["number"])
        self.assertEqual(upstream["url"], "https://ksm.example.com/ccsp/module-change")
        self.assertEqual(upstream["response"]["body"]["accepted"], True)
        self.assertEqual(end["response"]["result"]["submitted"], True)
        failure_records = {row["request_id"]: row for row in map(json.loads, errors.splitlines())}
        invalid = failure_records[bad_request.exception.headers["X-Request-ID"]]
        self.assertEqual((invalid["http_status"], invalid["reason"]), (400, "请求包含不支持的字段"))
        self.assertEqual(invalid["parameters"]["_unknown_fields"], ["badField"])
        unauthenticated = failure_records[unauthorized.exception.headers["X-Request-ID"]]
        self.assertEqual((unauthenticated["http_status"], unauthenticated["parameters"]), (401, {}))
        kbc = next(row for row in records if row["event"] == "http.outbound" and row["url"].endswith("/api/access"))
        self.assertEqual((kbc["user"], kbc["response"]["verified"]), ("fixture-admin", True))
        for private_value in (EXTERNAL_TOKEN, self.login["password"], cookie, "fixture-unknown-secret",
                          "fixture-pipe-secret", "fixture-pipe-cookie", "fixture-invalid-token"):
            self.assertNotIn(private_value, info + errors)

    def test_public_entry_requires_ksm_session_and_delegates_login_to_kbc(self):
        page, _ = self.call("/")
        self.assertIn(b'./login.js', page)
        for path in ("/api/meta", "/api/session", "/api/session/qr"):
            with self.assertRaises(HTTPError) as denied:
                self.call(path)
            self.assertEqual(denied.exception.code, 401)
        with self.assertRaises(HTTPError) as denied:
            self.call("/api/web/login", self.login, origin="https://another.example.test")
        self.assertEqual(denied.exception.code, 403)
        with self.assertRaises(HTTPError) as rejected:
            self.call("/api/web/login", {**self.login, "password": "invalid-password"})
        self.assertEqual(rejected.exception.code, 401)
        self.assertIsNone(rejected.exception.headers.get("Set-Cookie"))
        issued = self.log_in()
        self.assertTrue(issued.startswith("kd_ksm_web_session="))
        for attribute in ("Path=/ontology/ksm/", "Secure", "HttpOnly", "SameSite=Strict"):
            self.assertIn(attribute, issued)
        cookie = issued.split(";", 1)[0]
        self.assertIn(b'./app.js', self.call("/", cookie=cookie)[0])
        self.assertTrue(json.loads(self.call("/api/meta", cookie=cookie)[0])["web_login"])
        _, headers = self.call("/api/web/logout", {}, cookie=cookie)
        self.assertIn("Max-Age=0", headers["Set-Cookie"])
        with self.assertRaises(HTTPError) as denied:
            self.call("/api/meta", cookie=cookie)
        self.assertEqual(denied.exception.code, 401)
        local_host = f"127.0.0.1:{self.server.server_port}"
        self.assertEqual(json.loads(self.call("/api/health", host=local_host)[0])["service"], "ksm-web")
        with self.assertRaises(HTTPError) as denied:
            self.call("/", host=local_host)
        self.assertEqual(denied.exception.code, 403)

    def test_scans_are_isolated_by_web_login(self):
        owner_cookie, other_cookie = (self.log_in().split(";", 1)[0] for _ in range(2))
        access = self.server.access
        owner, other = access.session(owner_cookie), access.session(other_cookie)
        self.call("/api/session/login", {}, cookie=owner_cookie)
        deadline = time.monotonic() + 2
        while not self.gateway.status(owner)["scan"]["qr_ready"] and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertIsNone(self.gateway.status(other)["scan"])
        with self.assertRaises(HTTPError) as qr:
            self.call("/api/session/qr", cookie=other_cookie)
        self.assertEqual(qr.exception.code, 404)
        self.assertTrue(self.call("/api/session/qr", cookie=owner_cookie)[0].startswith(b"\x89PNG"))
        profile = {"id": "another-scanner", "name": "其他扫码人"}
        (self.gateway.state_dir / "fixture-scan-profile.json").write_text(json.dumps(profile), encoding="utf-8")
        self.call("/api/session/login", {}, cookie=other_cookie)
        self.call("/api/session/cancel", {}, cookie=owner_cookie)
        self.assertEqual(wait_for_scan(self.gateway, owner)["phase"], "cancelled")
        self.assertEqual(wait_for_scan(self.gateway, other)["phase"], "ready")
        self.assertEqual([row["name"] for row in self.gateway.status(other)["accounts"]], ["其他扫码人"])

    def test_external_transfer_uses_named_operators_and_falls_back_only_for_missing_names(self):
        values = {**TRANSFER, "operator_name": "第二用户"}
        auth = f"Bearer {EXTERNAL_TOKEN}"
        with self.assertRaises(HTTPError) as disabled:
            self.call(EXTERNAL_TRANSFER, values, authorization=auth, machine=True)
        self.assertEqual(disabled.exception.code, 503)
        self.server.external_token = EXTERNAL_TOKEN
        with self.assertRaises(HTTPError) as method:
            self.call(EXTERNAL_TRANSFER, authorization=auth, machine=True)
        self.assertEqual((method.exception.code, method.exception.headers["Allow"]), (405, "POST"))
        cookie = self.log_in().split(";", 1)[0]
        with self.assertRaises(HTTPError) as denied:
            self.call(EXTERNAL_TRANSFER, values, cookie=cookie, machine=True)
        self.assertEqual(denied.exception.code, 401)
        with self.assertRaises(HTTPError) as denied:
            self.call("/api/cli", {"command": "list"}, authorization=auth)
        self.assertEqual(denied.exception.code, 401)
        for request, token, code in ((values, "Bearer wrong", 401), ({**values, "apply": True}, auth, 400),
                                     (TRANSFER, auth, 400), (values, auth, 409)):
            with self.assertRaises(HTTPError) as rejected:
                self.call(EXTERNAL_TRANSFER, request, authorization=token, machine=True)
            self.assertEqual(rejected.exception.code, code)

        write_profile(self.gateway.state_dir, "default-fixture", "默认用户")
        self.gateway.check()
        write_profile(self.gateway.state_dir / "fixture-staging", "second-fixture", "第二用户")
        second = self.gateway._register({"id": "second-fixture", "name": "第二用户"}, self.gateway.state_dir / "fixture-staging")
        second_dir = self.gateway.accounts.session_dir(second)
        named = json.loads(self.call(EXTERNAL_TRANSFER, values, authorization=auth, machine=True)[0])
        self.assertEqual((named["operator_name"], named["used_default"], named["result"]["submitted"]), ("第二用户", False, True))
        fallback = json.loads(self.call(EXTERNAL_TRANSFER, {**values, "operator_name": "未登记"}, authorization=auth, machine=True)[0])
        self.assertEqual((fallback["operator_name"], fallback["used_default"]), ("默认用户", True))
        (second_dir / "session.cookies").unlink()
        with self.assertRaises(HTTPError) as expired:
            self.call(EXTERNAL_TRANSFER, values, authorization=auth, machine=True)
        self.assertEqual(expired.exception.code, 409)
        source = self.gateway.state_dir / "another-fixture-staging"
        write_profile(source, "duplicate-fixture", "第二用户")
        self.gateway._register({"id": "duplicate-fixture", "name": "第二用户"}, source)
        with self.assertRaises(HTTPError) as duplicate:
            self.call(EXTERNAL_TRANSFER, values, authorization=auth, machine=True)
        self.assertEqual(duplicate.exception.code, 409)
        self.assertEqual((second_dir / "fixture-applies").read_text(), "transfer\n")
        self.assertEqual((self.gateway.state_dir / "fixture-applies").read_text(), "transfer\n")

    def test_external_options_follow_the_ticket_and_the_selected_operator(self):
        self.server.external_token = EXTERNAL_TOKEN
        auth = f"Bearer {EXTERNAL_TOKEN}"
        query = {"operator_name": "另一用户", "number": TRANSFER["number"]}
        with self.assertRaises(HTTPError) as denied:
            self.call(EXTERNAL_TRANSFER_OPTIONS, {**query, "kind": "product"}, machine=True)
        self.assertEqual(denied.exception.code, 401)
        write_profile(self.gateway.state_dir, "default-fixture", "默认用户")
        self.gateway.check()
        staging = self.gateway.state_dir / "staging-second"
        write_profile(staging, "operator-fixture", "另一用户")
        account = self.gateway._register({"id": "operator-fixture", "name": "另一用户"}, staging)
        account_dir = self.gateway.accounts.session_dir(account)

        def options(kind, expected_id, **values):
            body = json.loads(self.call(EXTERNAL_TRANSFER_OPTIONS, {**query, **values, "kind": kind},
                                        authorization=auth, machine=True)[0])
            self.assertEqual(body["operator_name"], "另一用户")
            self.assertEqual(body["result"]["kind"], kind)
            self.assertEqual(body["result"]["items"][0]["id"], expected_id)
            return body

        items = options("product", "prod-1", all=True)
        self.assertFalse(items["used_default"])
        options("version", "ver-1", product_id="prod-1")
        options("module", "v-mod-2", product_id="prod-1", version_id="ver-1")
        selection = {"product_id": "prod-1", "version_id": "ver-1", "module": "v-mod-2"}
        reply = options("assignee", "assignee-1", **selection)
        self.assertEqual(reply["result"]["default_assignee"]["id"], "assignee-1")
        default_result = json.loads(self.call(EXTERNAL_TRANSFER_OPTIONS, {**query, "operator_name": "未登记", "kind": "product"},
                                              authorization=auth, machine=True)[0])
        self.assertEqual((default_result["operator_name"], default_result["used_default"]), ("默认用户", True))

        for values, code in (
            ({"kind": "customer"}, 400),
            ({"kind": "product", "claim": True}, 400),
            ({"kind": "version"}, 400),
            ({"kind": "version", "product_id": "金蝶发票云"}, 400),
            ({"kind": "module", "product_id": "prod-1", "version_id": "bad-version"}, 422),
            ({"kind": "assignee", **selection, "number": "R00000000-0080"}, 422),
        ):
            with self.assertRaises(HTTPError) as rejected:
                self.call(EXTERNAL_TRANSFER_OPTIONS, {**query, **values}, authorization=auth, machine=True)
            self.assertEqual(rejected.exception.code, code)
            self.assertNotIn("trace", json.load(rejected.exception))
        (account_dir / "fixture-no-assignee").touch()
        empty = json.loads(self.call(EXTERNAL_TRANSFER_OPTIONS, {**query, "kind": "assignee", **selection},
                                     authorization=auth, machine=True)[0])["result"]
        self.assertEqual((empty["items"], empty["default_assignee"]), ([], None))
        (account_dir / "session.cookies").unlink()
        with self.assertRaises(HTTPError) as expired:
            self.call(EXTERNAL_TRANSFER_OPTIONS, {**query, "kind": "product"}, authorization=auth, machine=True)
        self.assertEqual(expired.exception.code, 409)
        self.assertFalse((account_dir / "fixture-applies").exists())
        self.assertFalse((self.gateway.state_dir / "fixture-applies").exists())

    def test_external_lookup_finds_handled_ticket_and_explains_closure(self):
        self.server.external_token = EXTERNAL_TOKEN
        auth = f"Bearer {EXTERNAL_TOKEN}"
        write_profile(self.gateway.state_dir, "default-fixture", "默认用户")
        self.gateway.check()
        number = "R00000000-0568"
        request = {"number": number, "operator_name": "默认用户", "kind": "product"}

        reply = json.loads(self.call(EXTERNAL_TRANSFER_OPTIONS, request, authorization=auth, machine=True)[0])
        self.assertEqual(reply["result"]["items"][0]["id"], "prod-1")
        with self.assertRaises(HTTPError) as explicit:
            self.call(EXTERNAL_TRANSFER_OPTIONS, {**request, "view": "available"}, authorization=auth, machine=True)
        self.assertEqual(explicit.exception.code, 422)
        self.assertIn("当前视图未找到", json.load(explicit.exception)["error"])

        write_request = {**TRANSFER, "number": number, "operator_name": "默认用户"}
        submitted = json.loads(self.call(EXTERNAL_TRANSFER, write_request, authorization=auth, machine=True)[0])
        self.assertTrue(submitted["result"]["submitted"])
        self.assertFalse((self.gateway.state_dir / "fixture-claimed").exists())

        (self.gateway.state_dir / "fixture-transferred-ticket-closed").touch()
        for path, values in ((EXTERNAL_TRANSFER_OPTIONS, request), (EXTERNAL_TRANSFER, write_request)):
            with self.assertRaises(HTTPError) as closed:
                self.call(path, values, authorization=auth, machine=True)
            self.assertEqual(closed.exception.code, 422)
            self.assertIn("工单已关闭", json.load(closed.exception)["error"])
        self.assertEqual((self.gateway.state_dir / "fixture-applies").read_text(), "transfer\n")

    def test_external_transfer_default_assignee_only_when_omitted(self):
        self.server.external_token = EXTERNAL_TOKEN
        auth = f"Bearer {EXTERNAL_TOKEN}"
        write_profile(self.gateway.state_dir, "default-fixture", "默认用户")
        self.gateway.check()
        request = {key: value for key, value in TRANSFER.items() if key != "assignee"}
        request["operator_name"] = "默认用户"
        result = json.loads(self.call(EXTERNAL_TRANSFER, request, authorization=auth, machine=True)[0])
        self.assertEqual(result["result"]["assignee_id"], "assignee-1")
        explicit = json.loads(self.call(EXTERNAL_TRANSFER, {**request, "assignee": "assignee-2"},
                                       authorization=auth, machine=True)[0])
        self.assertEqual(explicit["result"]["assignee_id"], "assignee-2")
        with self.assertRaises(HTTPError) as unknown:
            self.call(EXTERNAL_TRANSFER, {**request, "assignee": "other"}, authorization=auth, machine=True)
        self.assertEqual(unknown.exception.code, 422)
        (self.gateway.state_dir / "fixture-no-assignee").touch()
        with self.assertRaises(HTTPError) as empty:
            self.call(EXTERNAL_TRANSFER, request, authorization=auth, machine=True)
        self.assertEqual(empty.exception.code, 422)
        self.assertEqual((self.gateway.state_dir / "fixture-applies").read_text(), "transfer\ntransfer\n")

    def test_preview_belongs_to_the_login_that_generated_it(self):
        (self.gateway.state_dir / "fixture-active").touch()
        owner, other = (self.log_in().split(";", 1)[0] for _ in range(2))
        command = {"action": "create", "values": CREATE}
        preview = json.loads(self.call("/api/preview", command, cookie=owner)[0])
        values = {"preview_id": preview["preview_id"]}
        with self.assertRaises(HTTPError) as denied:
            self.call("/api/apply", values, cookie=other)
        self.assertEqual(denied.exception.code, 409)
        self.assertFalse((self.gateway.state_dir / "fixture-applies").exists())
        self.assertTrue(json.loads(self.call("/api/apply", values, cookie=owner)[0])["result"]["submitted"])


if __name__ == "__main__":
    unittest.main()
