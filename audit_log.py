"""按请求关联工作台日志，记录业务回执并保护凭据。"""

import json
import math
import os
import re
import secrets
import stat
import sys
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


LOCAL_TIME = ZoneInfo("Asia/Shanghai")
MASK = "[已脱敏]"
CURRENT = ContextVar("ksm_request_audit", default=None)
SECRET_PARTS = (
    "authorization", "cookie", "password", "passwd", "passphrase", "token", "secret",
    "sessionid", "sessionkey", "previewid", "apikey", "privatekey", "csrf",
)
PRIVATE_FIELDS = {
    "ticket", "session", "pwd", "qr", "qrurl", "qrcode", "phone", "mobile", "email", "contact",
    "description", "feedbackcontent", "customername", "redirecturl", "loginurl",
}
CREDENTIAL_TEXT = re.compile(
    r"(?i)\b(?:bearer\s+[a-z0-9._~+/=-]+|"
    r"(?:password|passwd|cookie|token|secret|ticket|authorization|sess(?:ion)?id)"
    r"\s*(?:=|:|%3d)\s*[^\s,;&]+|"
    r"eyJ[a-z0-9_-]+\.[a-z0-9_-]+\.[a-z0-9_-]+)"
)
PERSONAL_TEXT = re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b|(?<!\d)1[3-9]\d{9}(?!\d)")


def _text(value, hidden=()):
    for secret in hidden:
        if len(secret) >= 8:
            value = value.replace(secret, MASK)
        elif secret and value == secret:
            value = MASK
    value = PERSONAL_TEXT.sub(MASK, CREDENTIAL_TEXT.sub(MASK, value))
    return value if len(value) <= 700 else value[:700] + "…"


def safe_data(value, hidden=(), depth=0):
    if isinstance(value, str):
        return _text(value, hidden)
    if value is None or type(value) in {bool, int}:
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if depth >= 7:
        return "[层级过深]"
    if isinstance(value, dict):
        result = {}
        for index, (key, item) in enumerate(value.items()):
            if index == 36:
                result["_remaining_fields"] = len(value) - index
                break
            normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
            label = _text(str(key), hidden)
            if normalized in PRIVATE_FIELDS or any(part in normalized for part in SECRET_PARTS):
                result[label] = MASK
            else:
                result[label] = safe_data(item, hidden, depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        page = [safe_data(item, hidden, depth + 1) for item in value[:20]]
        if len(value) > 20:
            page.append({"_remaining_items": len(value) - 20})
        return page
    return f"[{type(value).__name__}]"


def business_summary(payload):
    result = payload.get("result", payload)
    summary = {"error": payload["error"]} if "error" in payload else {}
    if isinstance(result, dict):
        for key in ("ok", "service", "cli_version", "number", "status", "submitted", "success", "kind", "total", "page"):
            if key in result:
                summary[key] = result[key]
        for key in ("accounts", "items"):
            if isinstance(result.get(key), list):
                summary[f"{key}_count"] = len(result[key])
        scan = result.get("scan")
        if isinstance(scan, dict):
            summary["scan_phase"] = scan.get("phase")
    return summary


class AuditLog:
    def __init__(self, directory, *, clock=None):
        self.directory = Path(directory)
        self.clock = clock or (lambda: datetime.now(LOCAL_TIME))
        self.lock = threading.Lock()
        self.day = None
        self._prepare(self.clock().date())

    @staticmethod
    def _directory(path):
        path.mkdir(mode=0o700, exist_ok=True)
        if not stat.S_ISDIR(path.lstat().st_mode):
            raise OSError("日志路径须为普通目录")
        path.chmod(0o700)

    @staticmethod
    def _open(path):
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        descriptor = os.open(path, flags, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise OSError("日志文件须为普通文件")
            os.fchmod(descriptor, 0o600)
            return os.fdopen(descriptor, "ab")
        except BaseException:
            os.close(descriptor)
            raise

    def _prepare(self, day):
        self._directory(self.directory)
        directory = self.directory / day.isoformat()
        self._directory(directory)
        for name in ("info.log", "error.log"):
            with self._open(directory / name):
                pass
        self.day = day
        return directory

    def append(self, event, failure=False):
        now = self.clock()
        record = {"time": now.isoformat(timespec="milliseconds"), "level": "ERROR" if failure else "INFO", **event}
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        if len(line) > 24_000:
            for name in ("response", "parameters"):
                section = record.get(name)
                if section and len(json.dumps(section, ensure_ascii=False)) > 9_000:
                    record[name] = {"limited": True, "fields": list(section)[:36]} if isinstance(section, dict) else {"limited": True}
            line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        try:
            with self.lock:
                day = now.date()
                directory = self.directory / day.isoformat() if self.day == day else self._prepare(day)
                for name in ("info.log", "error.log") if failure else ("info.log",):
                    with self._open(directory / name) as log:
                        log.write(line.encode("utf-8", errors="backslashreplace"))
        except OSError as exc:
            # 保留业务结果，改由服务标准错误保存已脱敏的事件。
            self.day = None
            try:
                print(f"KSM 日志写入失败 ({type(exc).__name__}) {line}", file=sys.stderr, end="", flush=True)
            except (OSError, ValueError):
                pass


class RequestAudit:
    def __init__(self, writer, operation, method, url, user, *, external=False, request_id=None, hidden=()):
        self.writer = writer
        self.request_id = request_id or secrets.token_hex(12)
        self.operation = operation
        self.method = method
        self.url = url
        self.user = user
        self.external = external
        self.hidden = tuple(hidden)
        self.parameters = {}
        self.context = {}
        self.started = False
        self.began = time.monotonic()
        self.business_failure = None

    def event(self, name, *, failure=False, **details):
        if self.writer:
            base = {
                "request_id": self.request_id, "event": name, "user": self.user, "operation": self.operation,
                "method": self.method, "url": self.url, **self.context, **details,
            }
            self.writer.append(safe_data(base, self.hidden), failure=failure)

    def begin(self):
        if not self.started:
            self.started = True
            self.event("request.start", parameters=self.parameters)

    def finish(self, status, payload, *, error=None, exception=None):
        self.begin()
        reason = error or self.business_failure or payload.get("error")
        if not reason and status >= 400:
            reason = f"请求返回 HTTP {status}。"
        failure = bool(reason)
        response = payload if self.external else business_summary(payload)
        fields = {
            "result": "failure" if failure else "success", "http_status": status,
            "duration_ms": round((time.monotonic() - self.began) * 1000),
            "parameters": self.parameters, "response": response,
        }
        if reason:
            fields["reason"] = reason
        if exception:
            fields["exception"] = exception
        self.event("request.end", failure=failure, **fields)

    def select(self, account, *, used_default=None):
        self.context["operator"] = account.name if account else "原有授权"
        if used_default is not None:
            self.context["used_default"] = used_default
        if self.external:
            self.user = self.context["operator"]

    def fork(self, operation):
        return RequestAudit(self.writer, operation, self.method, self.url, self.user,
                            request_id=self.request_id, hidden=self.hidden)


@contextmanager
def audit_scope(request):
    previous = CURRENT.set(request)
    try:
        yield
    finally:
        CURRENT.reset(previous)
