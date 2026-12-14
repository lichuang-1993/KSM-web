"""云之家扫码与云客服独立会话。"""

import fcntl
import http.client
import http.cookiejar
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import warnings
from contextlib import contextmanager
from pathlib import Path

import yzj_web_auth as cloud
from ksm_http_audit import trace_opener


APP_ID = "500031785"
KSM_ORIGIN = "https://ksm.kingdee.com"
WORKSPACE_PATH = "/index.action"
WORKSPACE_PAGES = {WORKSPACE_PATH, "/ccsp/feedBack!countAll.action"}
PASSPORT_HOST = "passport.kingdee.com"
PASSPORT_PATH = "/passport/thirdpart/connect/yzj_login"
CLOUD_HOSTS = {"yunzhijia.com", "www.yunzhijia.com"}
KSM_HOSTS = {"ksm.kingdee.com"}
LOGIN_HOSTS = KSM_HOSTS | {PASSPORT_HOST}
NETWORK_ERRORS = (OSError, ValueError, http.client.HTTPException)


class KsmError(Exception):
    """可直接显示给使用者的错误。"""


class HttpsRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, hosts):
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urlsplit(newurl)
        if target.scheme == "https" and target.netloc in self.hosts:
            return super().redirect_request(req, fp, code, msg, headers, newurl)
        return None


def app_login_url(reply):
    if not isinstance(reply, dict):
        raise KsmError("获取云客服入口失败，云之家返回格式异常")
    code = reply.get("errorCode")
    if reply.get("success") is not True or not (code is None or type(code) is int and code == 0):
        suffix = f"（业务码 {code}）" if type(code) is int else ""
        raise KsmError(f"获取云客服入口失败{suffix}，请检查应用权限")
    data = reply.get("data")
    if not isinstance(data, dict) or str(data.get("appid")) != APP_ID:
        raise KsmError("云之家返回的应用与云客服不符")
    url = data.get("url")
    if not isinstance(url, str) or not url.isascii() or any(
        char.isspace() or char in '\\"' or ord(char) < 32 or ord(char) == 127 for char in url
    ):
        raise KsmError("云之家返回的云客服地址无效")
    try:
        target = urllib.parse.urlsplit(url)
    except ValueError as exc:
        raise KsmError("云之家返回的云客服地址无效") from exc
    if (target.scheme, target.netloc, target.path) != ("https", PASSPORT_HOST, PASSPORT_PATH) or target.fragment:
        raise KsmError("云之家返回的地址与云客服登录入口不符")
    query = urllib.parse.parse_qs(target.query, keep_blank_values=True)
    if query.get("appid") != [APP_ID] or query.get("client_id") != [APP_ID]:
        raise KsmError("云客服登录地址的应用 ID 无效")
    tickets = query.get("ticket", [])
    if len(tickets) != 1 or not tickets[0].strip():
        raise KsmError("云之家未返回有效的云客服登录票据")
    try:
        expiration, = query["expire_time"]
        expires_ms = int(expiration)
    except (KeyError, ValueError) as exc:
        raise KsmError("云客服登录票据的有效期无效") from exc
    if expires_ms <= time.time() * 1000:
        raise KsmError("云客服登录票据已过期，请重新运行命令")
    return url


def read_html(opener, url, phase, *, workspace=False, session_check=False, form=None, writing=False):
    headers = {"User-Agent": cloud._UA, "Accept": "text/html,application/xhtml+xml"}
    if workspace:
        headers["Referer"] = f"{KSM_ORIGIN}{WORKSPACE_PATH}"
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        headers.update({
            "Accept": "application/json,text/javascript,text/html,*/*",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Origin": KSM_ORIGIN,
            "X-Requested-With": "XMLHttpRequest",
        })
    try:
        with opener.open(urllib.request.Request(url, data=data, headers=headers), timeout=20) as reply:
            target = urllib.parse.urlsplit(reply.geturl())
            encoding = reply.headers.get_content_charset() or "utf-8"
            return target, reply.read().decode(encoding)
    except urllib.error.HTTPError as exc:
        # 会话检查需要区分登录跳转和网络、权限错误。
        if session_check and (exc.code == 401 or 300 <= exc.code < 400):
            return None, ""
        if writing:
            raise KsmError(f"{phase}结果未确认（HTTP {exc.code}），请先通过工单查询核对") from exc
        raise KsmError(f"{phase}失败（HTTP {exc.code}）") from exc
    except (*NETWORK_ERRORS, LookupError) as exc:
        if writing:
            raise KsmError(f"{phase}结果未确认，请先通过工单查询核对") from exc
        raise KsmError(f"{phase}失败，请检查网络或服务响应") from exc


class KsmSession:
    def __init__(self, open_qr=True):
        default_dir = Path.home() / "Library/Application Support/kd-ksm"
        self.state_dir = Path(os.environ.get("KD_KSM_STATE_DIR") or default_dir).expanduser()
        self.session_file = self.state_dir / "session.cookies"
        self.jar = http.cookiejar.LWPCookieJar(self.session_file)
        self.open_qr = open_qr
        self.workspace = self._opener(KSM_HOSTS)

    def _opener(self, hosts):
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar), HttpsRedirect(hosts))
        return trace_opener(opener)

    @contextmanager
    def locked(self):
        self.state_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
        with os.fdopen(os.open(self.state_dir / "session.lock", flags, 0o600), "r+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            previous = cloud._opener
            cloud._opener = self._opener(CLOUD_HOSTS)
            try:
                yield
            finally:
                cloud._opener = previous

    def load(self):
        self.jar.clear()
        try:
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", module="http.cookiejar")
                self.jar.load(ignore_discard=True)
        except (FileNotFoundError, http.cookiejar.LoadError, UnicodeError):
            self.jar.clear()

    def save(self):
        with tempfile.NamedTemporaryFile(dir=self.state_dir, delete=False) as scratch:
            candidate = Path(scratch.name)
        try:
            self.jar.save(candidate, ignore_discard=True)
            candidate.replace(self.session_file)
        finally:
            candidate.unlink(missing_ok=True)

    def logout(self):
        self.jar.clear()
        self.session_file.unlink(missing_ok=True)

    def _has_workspace(self):
        target, body = read_html(
            self.workspace, f"{KSM_ORIGIN}{WORKSPACE_PATH}", "检查云客服会话",
            workspace=True, session_check=True,
        )
        return target is not None and target.path in WORKSPACE_PAGES and bool(
            re.search(r'''\bid\s*=\s*["']listDiv["']''', body)
        )

    def is_valid(self):
        return (
            any(cookie.domain.lstrip(".") in KSM_HOSTS | {"kingdee.com"} for cookie in self.jar)
            and self._has_workspace()
        )

    def _cloud_post(self, path, phase, body="", *, check=False):
        try:
            return cloud._post_json(f"{cloud.YZJ_BASE}{path}", body)
        except urllib.error.HTTPError as exc:
            content_type = exc.headers.get_content_type() if exc.headers is not None else ""
            if check and (exc.code == 401 or (exc.code == 403 and content_type == "application/json")):
                return {"success": False}
            raise KsmError(f"{phase}失败（HTTP {exc.code}）") from exc
        except NETWORK_ERRORS as exc:
            raise KsmError(f"{phase}失败，请检查网络或服务响应") from exc

    def _cloud_active(self):
        if not any(cookie.domain.lstrip(".") in CLOUD_HOSTS for cookie in self.jar):
            return False
        reply = self._cloud_post("/space/c/rest/user/checkLogin", "检查云之家会话", check=True)
        if not isinstance(reply, dict) or type(reply.get("success")) is not bool:
            raise KsmError("检查云之家会话失败，返回格式异常")
        data = reply.get("data")
        return reply["success"] and not (isinstance(data, dict) and data.get("kickOut"))

    def _scan(self):
        with tempfile.TemporaryDirectory(prefix="qr-", dir=self.state_dir) as directory:
            qr_file = Path(directory) / "qr_login.png"
            qr_file.touch(mode=0o600)
            previous = cloud.QR_PNG
            cloud.QR_PNG = str(qr_file)
            try:
                try:
                    token, _ = cloud.get_qr_code()
                    with qr_file.open("rb") as png:
                        if png.read(8) != b"\x89PNG\r\n\x1a\n":
                            raise KsmError("云之家返回的登录二维码格式异常")
                except urllib.error.HTTPError as exc:
                    raise KsmError(f"获取云之家二维码失败（HTTP {exc.code}）") from exc
                except (*NETWORK_ERRORS, RuntimeError) as exc:
                    raise KsmError("获取云之家二维码失败，请检查网络或服务响应") from exc
                print(f"请用云之家 App 扫码并确认登录，二维码位于 {qr_file}", file=sys.stderr, flush=True)
                if self.open_qr:
                    cloud._show_qr_image(str(qr_file))
                if not cloud.poll_login_status(token):
                    raise KsmError("云之家扫码未完成或二维码已过期")
            finally:
                cloud.QR_PNG = previous

    def identity(self):
        if not any(cookie.domain.lstrip(".") in CLOUD_HOSTS for cookie in self.jar):
            return None
        info = cloud.get_my_info()
        user_id = info.get("id", "").strip()
        name = info.get("name", "").strip()
        return {"id": user_id, "name": name} if user_id and name else None

    def ensure_login(self, *, allow_scan=True):
        if self.is_valid():
            return
        for domain in {cookie.domain for cookie in self.jar if cookie.domain.lstrip(".") not in CLOUD_HOSTS}:
            self.jar.clear(domain=domain)
        if not self._cloud_active():
            if not allow_scan:
                raise KsmError("云客服会话未登录或已失效，请运行 login")
            self.jar.clear()
            self._scan()
            if not self._cloud_active():
                raise KsmError("扫码后未取得有效云之家会话")
            self.save()

        form = urllib.parse.urlencode({"appId": APP_ID, "urlParam": "", "deviceType": "2"})
        reply = self._cloud_post("/gateway/ticket/terminal/lappAccess", "获取云客服入口", form)
        target, _ = read_html(self._opener(LOGIN_HOSTS), app_login_url(reply), "云客服换票登录")
        if target.netloc not in KSM_HOSTS or not self._has_workspace():
            raise KsmError("云之家已换票，云客服工单工作台验证失败，请检查应用权限")
        self.save()

    def get_page(self, path, phase, params):
        query = urllib.parse.urlencode(params)
        url = f"{KSM_ORIGIN}{path}" + (f"?{query}" if query else "")
        target, body = read_html(self.workspace, url, phase, workspace=True)
        if target.path != path:
            raise KsmError(f"{phase}跳离工单查看页面，请运行 status 检查会话")
        return body

    def post_form(self, path, phase, form, *, params=None, writing=False):
        query = urllib.parse.urlencode(params or {})
        url = f"{KSM_ORIGIN}{path}" + (f"?{query}" if query else "")
        _, body = read_html(self._opener(set()), url, phase, workspace=True, form=form, writing=writing)
        return body
