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
        try:
            body = json.dumps({"username": username, "password": password}).encode()
            connection.request("POST", "/api/access", body, {"Content-Type": "application/json", "Origin": self.origin})
            response = connection.getresponse()
            status = response.status
            result = json.loads(response.read(4096)) if status == 200 else None
        except (OSError, ValueError, HTTPException):
            raise RequestError("暂时无法核验工作台账号，请稍后再试。", 503) from None
        finally:
            connection.close()
        if status == 401:
            raise RequestError("工作台账号或密码不正确。", 401)
        if status == 429:
            raise RequestError("登录尝试次数过多，请稍后再试。", 429)
        if isinstance(result, dict) and result.get("ok") is True:
            return
        raise RequestError("暂时无法核验工作台账号，请稍后再试。", 503)

    def _cookie(self, token, age):
        return f"{COOKIE}={token}; Path={self.base_path}; Max-Age={age}; Secure; HttpOnly; SameSite=Strict"

    def login(self, username, password):
        self._verify(username, password)
        token = secrets.token_urlsafe(32)
        key = hashlib.sha256(token.encode("ascii")).hexdigest()
        with self.lock:
            now = time.monotonic()
            self.sessions = {ident: until for ident, until in self.sessions.items() if until > now}
            if len(self.sessions) >= 64:
                del self.sessions[next(iter(self.sessions))]
            self.sessions[key] = now + SESSION_SECONDS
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
            return key if self.sessions.get(key, 0) > time.monotonic() else None

    def logout(self, session):
        with self.lock:
            self.sessions.pop(session, None)
        return self._cookie("", 0)
