"""运行 kd-ksm 子进程，管理扫码授权和一次性提交预览。"""

import json
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from accounts import Account, Accounts
from audit_log import CURRENT, audit_scope
from cli_contract import Command, RequestError


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
STATUS_NOT_LOGGED_IN = "云客服会话未登录或已失效"
CLOSED_STATES = {"处理完成", "处理关闭"}
LEGACY_OPERATOR = "legacy"
UNKNOWN_STATE = ("unknown", "尚未检查云客服会话。")
READY_STATE = ("ready", "云客服会话有效。")
NO_DEFAULT = "请在会话管理中设置默认操作账号。"
HTTP_TRACE_PREFIX = "KSM_HTTP_TRACE "


class CliError(RequestError):
    def __init__(self, message, status, trace):
        super().__init__(message, status)
        self.trace = trace


@dataclass
class Scan:
    directory: Path
    target: Account | None = None
    id: str = field(default_factory=lambda: secrets.token_urlsafe(18))
    cancel: threading.Event = field(default_factory=threading.Event)
    phase: str = "scanning"
    message: str = "正在获取云之家二维码。"
    operator_id: str | None = None
    finished_at: float = 0
    thread: threading.Thread | None = None


@dataclass(frozen=True)
class Preview:
    expires_at: float
    command: Command
    owner: str | None
    account: Account | None


def cli_message(output):
    for line in reversed(output.splitlines()):
        line = line.strip()
        if not line or not re.search(r"[\u3400-\u9fff]", line) or "二维码位于" in line:
            continue
        line = re.sub(r"https?://[^\s）)]+", "[地址]", line)
        return line[:500]
    return "CLI 执行失败，请检查本机服务配置。"


def audit_stderr(output, audit):
    messages = []
    for line in output.decode("utf-8", "replace").splitlines():
        if not line.startswith(HTTP_TRACE_PREFIX):
            messages.append(line)
            continue
        if audit is None or len(line) > 128_000:
            continue
        try:
            item = json.loads(line[len(HTTP_TRACE_PREFIX):])
        except (ValueError, RecursionError):
            continue
        if not isinstance(item, dict) or not isinstance(item.get("response"), dict):
            continue
        response = item["response"]
        status = response.get("http_status")
        failure = (isinstance(status, int) and status >= 400 or bool(response.get("exception"))
                   or response.get("business_failure") is True)
        reason = None
        if failure:
            reason = response.get("network_error") or response.get("exception") or "上游返回业务错误。"
            if isinstance(status, int) and status >= 400:
                reason = f"上游返回 HTTP {status}。"
        audit.event("http.outbound", failure=failure, method=item.get("method"), url=item.get("url"),
                    parameters=item.get("parameters"), response=response, duration_ms=item.get("duration_ms"),
                    result="failure" if failure else "success", reason=reason)
    return "\n".join(messages)


class Gateway:
    def __init__(self, package, data_dir, timeout=240):
        self.package = Path(package).expanduser().resolve()
        self.state_dir = Path(data_dir).expanduser().resolve() / "session"
        self.state_dir.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.state_dir.mkdir(mode=0o700, exist_ok=True)
        self.accounts = Accounts(self.state_dir)
        self.timeout = timeout
        self.slot = threading.Lock()
        self.lock = threading.Lock()
        self.phases = {}
        self.scans = {}
        self.previews = {}
        self.version = self._version()
        self.form_rules = self._form_rules()

    def _argv(self, command, *, scanning=False):
        flags = ["--no-open"] if scanning else ["--no-open", "--no-scan"]
        return [sys.executable, "-I", "-u", str(self.package), *flags, *command.args]

    @staticmethod
    def _session_env(directory, *, trace=False):
        return {"KD_KSM_STATE_DIR": str(directory), "KD_KSM_HTTP_TRACE": "1" if trace else "0"}

    def _version(self):
        version = self._startup_read("--version")
        return version if re.fullmatch(r"\d+\.\d+\.\d+", version) else None

    def _form_rules(self):
        if not self.version:
            return {}
        try:
            rules = json.loads(self._startup_read("form-contract"))
        except ValueError:
            return {}
        return rules if isinstance(rules, dict) else {}

    def _startup_read(self, command):
        try:
            result = subprocess.run(self._argv(Command((command,))), env={**os.environ, **self._session_env(self.state_dir)},
                                    text=True, capture_output=True, timeout=5, check=True)
        except (OSError, subprocess.SubprocessError):
            return ""
        return result.stdout.strip()

    @contextmanager
    def _operation(self):
        if not self.slot.acquire(blocking=False):
            raise RequestError("已有 CLI 操作在运行，请等待当前操作结束。", 409)
        try:
            yield
        finally:
            self.slot.release()

    def _drop_previews(self, account):
        account_id = account.id if account else None
        self.previews = {key: record for key, record in self.previews.items()
                         if (record.account.id if record.account else None) != account_id}

    def _set_session(self, account, phase, message):
        with self.lock:
            self.phases[account.id if account else None] = (phase, message)
            if phase != "ready":
                self._drop_previews(account)

    @staticmethod
    def _qr(directory):
        for path in directory.glob("qr-*/qr_login.png"):
            try:
                if path.is_symlink() or path.parent.is_symlink() or not path.resolve().is_relative_to(directory):
                    continue
                with path.open("rb") as image:
                    content = image.read(512_001)
                if 8 < len(content) <= 512_000 and content.startswith(PNG_SIGNATURE):
                    return content
            except OSError:
                continue
        return None

    def qr(self, owner=None, *, scan_id=None):
        with self.lock:
            scan = self.scans.get(owner)
            if (not scan or scan.phase != "scanning" or scan.cancel.is_set()
                    or scan_id is not None and scan.id != scan_id):
                return None
            directory = scan.directory
        return self._qr(directory)

    def status(self, owner=None):
        with self.lock:
            default_id = self.accounts.default_id
            legacy = self.accounts.legacy_mode
            phase, message = self.phases.get(default_id, UNKNOWN_STATE)
            if not default_id and not legacy:
                phase, message = "signed-out", NO_DEFAULT
            accounts = []
            for account in self.accounts.items.values():
                account_phase, account_message = self.phases.get(account.id, UNKNOWN_STATE)
                accounts.append({**account.public(), "phase": account_phase, "message": account_message})
            scan = self.scans.get(owner)
            scan_state = ({
                "id": scan.id, "phase": scan.phase, "message": scan.message, "operator_id": scan.operator_id,
                "target_operator": scan.target.public() if scan.target else None,
            } if scan else None)
        if scan_state is not None:
            scan_state["qr_ready"] = self.qr(owner, scan_id=scan_state["id"]) is not None
        return {"phase": phase, "message": message, "version": self.version, "busy": self.slot.locked(),
                "accounts": accounts, "default_operator_id": default_id, "legacy": legacy, "scan": scan_state}

    def _selected(self, operator_id):
        with self.lock:
            if operator_id == LEGACY_OPERATOR and self.accounts.legacy_mode:
                return None
            if operator_id:
                account = self.accounts.items.get(operator_id)
                if not account:
                    raise RequestError("所选操作账号已被移除，请重新选择。", 409)
                return account
            if self.accounts.default_id:
                return self.accounts.items[self.accounts.default_id]
            if self.accounts.legacy_mode:
                return None
        raise RequestError(NO_DEFAULT, 409)

    @staticmethod
    def _interrupt(process):
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
        try:
            return process.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            return process.communicate()

    def _run(self, command, directory, *, scan=None, expect_json=True, deadline=None):
        began = time.monotonic()
        trace = {"command": command.display(), "invocation": None, "uses_stdin": False,
                 "exit_code": None, "duration_ms": 0}
        audit = CURRENT.get()
        if audit:
            audit.context["cli_command"] = command.args[0]
            if command.args[0] == "options":
                audit.context["cli_option"] = command.args[1]
            else:
                audit.context.pop("cli_option", None)
        stderr = b""
        messages = ""
        if self.version is None:
            raise CliError("CLI 不可用，请检查 KSM_CLI_PATH。", 503, trace)
        if deadline is None:
            deadline = began + (210 if scan else self.timeout)
        if deadline <= began:
            raise CliError("CLI 操作超时，请检查网络后再试。", 504, trace)
        data = command.stdin.encode("utf-8") if command.stdin is not None else None
        argv = self._argv(command, scanning=scan is not None)
        cwd = self.package.parent
        overrides = self._session_env(directory, trace=audit is not None and audit.writer is not None)
        shell_args = ("env", *(f"{key}={value}" for key, value in overrides.items()), *argv)
        invocation = f"cd {shlex.quote(str(cwd))} && {shlex.join(shell_args)}"
        try:
            with subprocess.Popen(argv, env={**os.environ, **overrides}, cwd=cwd,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
                trace["invocation"] = invocation
                trace["uses_stdin"] = data is not None
                while True:
                    try:
                        stdout, stderr = process.communicate(input=data, timeout=0.4)
                        break
                    except subprocess.TimeoutExpired:
                        data = None
                        if scan and scan.cancel.is_set():
                            _, stderr = self._interrupt(process)
                            raise CliError("已取消扫码。", 409, trace)
                        if time.monotonic() >= deadline:
                            _, stderr = self._interrupt(process)
                            if "--apply" in command.args:
                                raise CliError("提交结果未确认，请先查询原工单状态。", 504, trace)
                            raise CliError("CLI 操作超时，请检查网络后再试。", 504, trace)
                trace["exit_code"] = process.returncode
        except OSError as exc:
            raise CliError("无法启动或读取 CLI 子进程。", 503, trace) from exc
        finally:
            trace["duration_ms"] = round((time.monotonic() - began) * 1000)
            messages = audit_stderr(stderr, audit)

        if trace["exit_code"] != 0:
            message = cli_message(messages)
            raise CliError(message, 401 if STATUS_NOT_LOGGED_IN in message else 422, trace)

        output = stdout.decode("utf-8", "replace").strip()
        if not expect_json:
            return trace, output[:500]
        try:
            result = json.loads(output)
        except ValueError:
            result = None
        if not isinstance(result, dict):
            message = "CLI 未返回预期的 JSON 对象。"
            if "--apply" in command.args:
                message = "提交结果未确认，请先查询原工单状态。"
            raise CliError(message, 502, trace)
        return trace, result

    def _call(self, account, command, *, expect_json=True, deadline=None):
        audit = CURRENT.get()
        if audit:
            audit.select(account)
        operator = account.public() if account else {"id": LEGACY_OPERATOR, "name": "原有授权"}
        try:
            trace, result = self._run(command, self.accounts.session_dir(account), expect_json=expect_json, deadline=deadline)
        except CliError as exc:
            exc.trace["operator"] = operator
            if exc.status == 401:
                self._set_session(account, "signed-out", "云客服会话已失效，请重新扫码授权。")
            raise
        trace["operator"] = operator
        self._set_session(account, *READY_STATE)
        return trace, result

    def _register(self, identity, source=None, *, scan=None):
        account = Account.from_identity(identity, legacy=source is None)
        if account is None:
            return None
        target = scan.target if scan else None
        if target and account.id != target.id:
            raise RequestError(f"扫码账号与「{target.name}」的授权账号不一致，请由对应人员重新扫码。", 409)
        with self.lock:
            if scan and scan.cancel.is_set():
                return None
            old = self.accounts.items.get(account.id)
            if target:
                if old is not target:
                    raise RequestError("目标授权已发生变更，请刷新授权列表后重新扫码。", 409)
                account = target
            elif old:
                account = replace(account, legacy=old.legacy)
            if source:
                cookies = self.accounts.session_dir(account) / "session.cookies"
                cookies.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                (source / "session.cookies").replace(cookies)
            if target is None:
                default_id = self.accounts.default_id if self.accounts.items else account.id
                try:
                    self.accounts.save({**self.accounts.items, account.id: account}, default_id)
                except OSError:
                    if source and old is None:
                        cookies.unlink(missing_ok=True)
                    raise
            self.phases[account.id] = READY_STATE
            self._drop_previews(account)
            if account.legacy:
                self._drop_previews(None)
            if scan:
                scan.operator_id = account.id
            return account

    def _check_account(self, account):
        command = Command(("login",)) if account else Command(("login", "--json"))
        trace, result = self._call(account, command, expect_json=account is None)
        if account is None and self._register(result.get("account")) is None:
            self._set_session(None, "ready", "原有云客服会话有效，重新扫码可保存姓名并用于外部接口。")
        return trace

    def check(self, operator_id="", *, owner=None):
        with self._operation():
            account = self._selected(operator_id)
            try:
                trace = self._check_account(account)
            except CliError as exc:
                if exc.status != 401:
                    self._set_session(account, "error", str(exc))
                trace = exc.trace
                audit = CURRENT.get()
                if audit:
                    audit.business_failure = str(exc)
        return {**self.status(owner), "trace": trace}

    def start_login(self, owner=None, *, operator_id=""):
        with self.lock:
            target = self.accounts.items.get(operator_id) if operator_id else None
            if operator_id and target is None:
                raise RequestError("所选授权已被移除，请刷新授权列表。", 409)
            audit = CURRENT.get()
            if audit and target:
                audit.select(target)
            scan = self.scans.get(owner)
            if scan and scan.phase == "scanning":
                if (scan.target.id if scan.target else "") != operator_id:
                    raise RequestError("请先完成或取消当前扫码。", 409)
            else:
                if target and any(item.phase == "scanning" and item.target and item.target.id == target.id
                                  for item in self.scans.values()):
                    raise RequestError("该账号正在重新授权，请等待当前扫码结束。", 409)
                cutoff = time.monotonic() - 600
                self.scans = {key: item for key, item in self.scans.items()
                              if item.finished_at >= cutoff or item.phase == "scanning"}
                scan = Scan(Path(tempfile.mkdtemp(prefix="scan-", dir=self.state_dir)), target=target)
                operation = "重新扫码授权结果" if target else "扫码授权结果"
                worker_audit = audit.fork(operation) if audit and audit.writer else None
                worker = threading.Thread(target=self._finish_login, args=(scan, worker_audit), daemon=True)
                scan.thread = worker
                self.scans[owner] = scan
                worker.start()
        return self.status(owner)

    def _finish_login(self, scan, audit=None):
        with audit_scope(audit):
            if audit and scan.target:
                audit.select(scan.target)
            account = None
            message = "无法保存云客服授权。"
            try:
                _, result = self._run(Command(("login", "--json")), scan.directory, scan=scan)
                with self.slot:
                    if not scan.cancel.is_set():
                        if scan.target is None and self.accounts.legacy_mode and (self.state_dir / "session.cookies").is_file():
                            try:
                                self._check_account(None)
                            except CliError:
                                pass
                        if not scan.cancel.is_set():
                            account = self._register(result.get("account"), scan.directory, scan=scan)
                            if account is None:
                                message = "未能核对扫码人的云之家姓名或账号，请重新扫码。"
            except RequestError as exc:
                message = str(exc)
            except OSError:
                pass
            finally:
                shutil.rmtree(scan.directory, ignore_errors=True)
                with self.lock:
                    if account:
                        scan.phase = "ready"
                        scan.message = f"{account.name} 已恢复授权。" if scan.target else f"已授权 {account.name}。"
                    elif scan.cancel.is_set():
                        scan.phase, scan.message = "cancelled", "已取消扫码。"
                    else:
                        scan.phase, scan.message = "error", message
                    scan.finished_at = time.monotonic()
            if audit:
                if account:
                    audit.select(account)
                phase = scan.phase
                audit.event("scan.end", failure=phase == "error", result=phase,
                            reason=scan.message if phase != "ready" else None)

    def stop_login(self, owner=None):
        with self.lock:
            scan = self.scans.get(owner)
            if scan and scan.phase == "scanning" and scan.operator_id is None:
                scan.cancel.set()
                scan.message = "正在取消扫码。"
        return self.status(owner)

    def close(self):
        with self.lock:
            scans = [scan for scan in self.scans.values() if scan.phase == "scanning"]
            for scan in scans:
                scan.cancel.set()
        for scan in scans:
            scan.thread.join()

    def logout(self, operator_id="", *, owner=None):
        with self._operation():
            account = self._selected(operator_id)
            audit = CURRENT.get()
            if audit:
                audit.select(account)
            self._run(Command(("logout",)), self.accounts.session_dir(account), expect_json=False)
            self._set_session(account, "signed-out", "已退出原有云客服会话。")
            if account:
                with self.lock:
                    items = {key: item for key, item in self.accounts.items.items() if key != account.id}
                    default_id = self.accounts.default_id
                    self.accounts.save(items, default_id if default_id != account.id else None)
                    self.phases.pop(account.id, None)
        return self.status(owner)

    def set_default(self, operator_id, *, owner=None):
        with self._operation():
            account = self._selected(operator_id)
            if account is None:
                raise RequestError("请扫码验证原有会话的账号姓名。", 409)
            try:
                self._check_account(account)
            except CliError as exc:
                if exc.status == 401:
                    raise RequestError("授权已失效，请重新扫码后再设置默认账号。", 409) from exc
                raise
            with self.lock:
                self.accounts.save(self.accounts.items, account.id)
        return self.status(owner)

    def read(self, command, operator_id=""):
        with self._operation():
            trace, result = self._call(self._selected(operator_id), command)
        return {"trace": trace, "result": result}

    def preview(self, command, *, operator_id="", owner=None):
        with self._operation():
            account = self._selected(operator_id)
            trace, result = self._call(account, command)
            if result.get("submitted") is not False:
                raise CliError("CLI 未返回可确认的操作预览。", 502, trace)
            preview_id = None
            if command.args[0] != "close" or result.get("status") not in CLOSED_STATES:
                preview_id = secrets.token_urlsafe(24)
                now = time.monotonic()
                with self.lock:
                    self.previews = {key: record for key, record in self.previews.items() if record.expires_at > now}
                    if len(self.previews) >= 24:
                        self.previews.pop(next(iter(self.previews)))
                    self.previews[preview_id] = Preview(now + 600, command, owner, account)
        return {"trace": trace, "result": result, "preview_id": preview_id,
                "operator": account.public() if account else None}

    def apply(self, preview_id, *, owner=None):
        with self._operation():
            with self.lock:
                record = self.previews.get(preview_id)
                if record is None or record.owner != owner or record.expires_at <= time.monotonic():
                    raise RequestError("预览已失效或已经提交，请核对状态后重新预览。", 409)
                del self.previews[preview_id]
            trace, result = self._call(record.account, record.command.apply())
        return {"trace": trace, "result": result, "operator": record.account.public() if record.account else None}

    @contextmanager
    def _external_operation(self, operator_name):
        with self._operation():
            with self.lock:
                matches = [account for account in self.accounts.items.values() if account.name == operator_name]
                if len(matches) > 1:
                    raise RequestError("找到多位同名授权人，无法确定操作账号。", 409)
                account = matches[0] if matches else self.accounts.items.get(self.accounts.default_id)
            if account is None:
                raise RequestError(NO_DEFAULT, 409)
            audit = CURRENT.get()
            if audit:
                audit.select(account, used_default=not matches)
            try:
                yield account, {"operator_name": account.name, "used_default": not matches}
            except CliError as exc:
                if exc.status == 401:
                    raise RequestError(f"操作账号 {account.name} 的云客服授权已失效，请重新扫码。", 409) from exc
                raise

    def external_transfer(self, command, operator_name):
        with self._external_operation(operator_name) as (account, operator):
            trace, result = self._call(account, command.apply())
            if result.get("submitted") is not True:
                raise CliError("提交结果未确认，请先查询原工单状态。", 502, trace)
        return {**operator, "result": result}

    def external_transfer_options(self, query, operator_name):
        with self._external_operation(operator_name) as (account, operator):
            deadline = time.monotonic() + self.timeout
            context = {}
            if query.context:
                trace, context = self._call(account, query.context, deadline=deadline)
                target = context.get("target")
                if not isinstance(target, dict):
                    raise CliError("当前工单没有可查询的模块变更选项，请核对工单状态。", 422, trace)
                for name, identifier in query.selected:
                    option = target.get(name)
                    if not isinstance(option, dict) or option.get("id") != identifier:
                        raise RequestError("请传入级联选项的 ID。")
            if query.catalog:
                trace, result = self._call(account, query.catalog, deadline=deadline)
                if not isinstance(result.get("items"), list):
                    raise CliError("CLI 未返回预期的模块变更选项。", 502, trace)
                result = {**result, "kind": query.kind}
            else:
                options = context.get("options")
                items = options.get("assignee") if isinstance(options, dict) else None
                if not isinstance(items, list):
                    raise RequestError("CLI 未返回预期的目标处理人。", 502)
                result = {"kind": query.kind, "page": 1, "total": len(items), "items": items,
                          "default_assignee": items[0] if items else None}
        return {**operator, "result": result}
