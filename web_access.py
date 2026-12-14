"""通过服务器本机 KBC 登录接口验证工作台账号。"""

import hashlib
from http.client import HTTPConnection, HTTPException
from http.cookies import CookieError, SimpleCookie
import json
import re
import secrets
import threading
import time
from urllib.parse import urlsplit

from audit_log import CURRENT
from cli_contract import RequestError


COOKIE = "kd_ksm_web_session"
SESSION_SECONDS = 12 * 60 * 60


class WebAccess:
    def __init__(self, public_url, kbc_port):
        site = urlsplit(public_url)
        if (site.scheme != "https" or not re.fullmatch(r"[a-zA-Z0-9.-]+(?::[0-9]+)?", site.netloc)
                or not re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)*", site.path)
                or public_url != f"https://{site.netloc}{site.path}" or not 1 <= kbc_port <= 65535):
            raise ValueError("请设置有效的 KSM_WEB_PUBLIC_URL 和 KSM_WEB_KBC_PORT")
        self.host = site.netloc
        self.origin = f"https://{self.host}"
        self.base_path = site.path
        self.kbc_port = kbc_port
        self.sessions = {}
        self.lock = threading.Lock()

    def _verify(self, username, password):
        if (not isinstance(username, str) or not 1 <= len(username) <= 64
                or not isinstance(password, str) or not 1 <= len(password) <= 256):
            raise RequestError("请填写有效的工作台账号和密码。", 400)
        connection = HTTPConnection("127.0.0.1", self.kbc_port, timeout=5)
        audit = CURRENT.get()
        started = time.monotonic()
        status = None
        reason = None
        exception = None
        verified = False
        try:
            body = json.dumps({"username": username, "password": password}).encode()
            connection.request("POST", "/api/access", body, {"Content-Type": "application/json", "Origin": self.origin})
            response = connection.getresponse()
            status = response.status
            result = json.loads(response.read(4096)) if status == 200 else None
            if status == 401:
                raise RequestError("工作台账号或密码不正确。", 401)
            if status == 429:
                raise RequestError("登录尝试次数过多，请稍后再试。", 429)
            verified = isinstance(result, dict) and result.get("ok") is True
            if not verified:
                raise RequestError("暂时无法核验工作台账号，请稍后再试。", 503)
        except RequestError as exc:
            reason = str(exc)
            raise
        except (OSError, ValueError, HTTPException) as exc:
            exception = type(exc).__name__
            reason = "暂时无法核验工作台账号，请稍后再试。"
            raise RequestError(reason, 503) from None
        finally:
            connection.close()
            if audit:
                result = {"http_status": status, "verified": verified}
                if exception:
                    result["exception"] = exception
                audit.event("http.outbound", failure=not verified, url=f"http://127.0.0.1:{self.kbc_port}/api/access",
                            method="POST", parameters={"username": username}, response=result,
                            reason=reason, result="success" if verified else "failure",
                            duration_ms=round((time.monotonic() - started) * 1000))

    def _cookie(self, token, age):
        return f"{COOKIE}={token}; Path={self.base_path}; Max-Age={age}; Secure; HttpOnly; SameSite=Strict"

    def login(self, username, password):
        self._verify(username, password)
        token = secrets.token_urlsafe(32)
        key = hashlib.sha256(token.encode("ascii")).hexdigest()
        with self.lock:
            now = time.monotonic()
            self.sessions = {ident: value for ident, value in self.sessions.items() if value[0] > now}
            if len(self.sessions) >= 64:
                del self.sessions[next(iter(self.sessions))]
            self.sessions[key] = (now + SESSION_SECONDS, username)
        return self._cookie(token, SESSION_SECONDS)

    def session(self, raw):
        cookies = SimpleCookie()
        try:
            cookies.load(raw or "")
        except CookieError:
            return None
        item = cookies.get(COOKIE)
        if not item or not re.fullmatch(r"[A-Za-z0-9_-]{43}", item.value):
            return None
        key = hashlib.sha256(item.value.encode("ascii")).hexdigest()
        with self.lock:
            session = self.sessions.get(key)
            return key if session and session[0] > time.monotonic() else None

    def session_user(self, key):
        with self.lock:
            session = self.sessions.get(key)
            return session[1] if session and session[0] > time.monotonic() else None

    def logout(self, session):
        with self.lock:
            self.sessions.pop(session, None)
        return self._cookie("", 0)
