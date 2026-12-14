"""云客服 CLI 工作台。"""

import json
import os
import re
import secrets
import shlex
import signal
import stat
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from audit_log import AuditLog, RequestAudit, audit_scope
from cli_contract import (
    CREATE_FIELDS, FEEDBACK_VIEWS, FIELDS, OPTIONS, VIEWS, WORK_VIEWS, RequestError, checked_keys, read_command, text,
    transfer_option_query, write_command,
)
from gateway import CliError, Gateway
from web_access import WebAccess


ROOT = Path(__file__).resolve().parent
PUBLIC = ROOT / "public"
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/login.js": ("login.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
}
MAX_BODY = 96 * 1024
EXTERNAL_TRANSFER = "/api/external/module-change"
EXTERNAL_TRANSFER_OPTIONS = EXTERNAL_TRANSFER + "/options"
EXTERNAL_PATHS = {EXTERNAL_TRANSFER, EXTERNAL_TRANSFER_OPTIONS}
TOKEN_KEY = "KSM_WEB_EXTERNAL_TOKEN"
OPERATIONS = {
    "/": "打开工作台", "/app.js": "读取页面资源", "/login.js": "读取登录页面资源",
    "/styles.css": "读取页面样式", "/api/health": "健康检查", "/api/meta": "读取页面配置",
    "/api/session": "读取授权状态", "/api/session/qr": "读取扫码二维码",
    "/api/web/login": "网页登录", "/api/web/logout": "网页退出",
    "/api/session/login": "开始扫码授权", "/api/session/cancel": "取消扫码授权",
    "/api/session/check": "检查云客服授权", "/api/session/logout": "移除云客服授权",
    "/api/session/default": "设置默认操作账号", "/api/cli": "查询工单或选项",
    "/api/preview": "预览工单操作", "/api/apply": "提交工单操作",
    EXTERNAL_TRANSFER: "外部模块转移", EXTERNAL_TRANSFER_OPTIONS: "外部模块转移选项查询",
}
LOG_FIELDS = set(FIELDS) | CREATE_FIELDS | {
    "action", "all", "apply", "claim", "command", "kind", "page", "password", "preview_id",
    "problem_detail", "search", "username", "values",
}


def request_parameters(values):
    selected = {key: value for key, value in values.items() if key in LOG_FIELDS}
    unknown = sorted(values.keys() - LOG_FIELDS)
    if unknown:
        selected["_unknown_fields"] = unknown[:25]
    if isinstance(selected.get("values"), dict):
        nested = selected["values"]
        selected["values"] = {key: value for key, value in nested.items() if key in LOG_FIELDS and key != "values"}
        nested_unknown = sorted(nested.keys() - selected["values"].keys())
        if nested_unknown:
            selected["values"]["_unknown_fields"] = nested_unknown[:25]
    return selected


def load_external_token(filename):
    try:
        with filename.open(encoding="utf-8") as config:
            mode = os.fstat(config.fileno()).st_mode
            lines = config.read().splitlines()
    except FileNotFoundError:
        return ""
    values = []
    for line in lines:
        key, sep, value = line.partition("=")
        if sep and key.strip() == TOKEN_KEY:
            values.append(shlex.split(value, comments=True))
    if not values or values in ([[]], [[""]]):
        return ""
    if (len(values) != 1 or len(values[0]) != 1 or not stat.S_ISREG(mode)
            or mode & 0o077 or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", values[0][0])):
        raise ValueError("外部接口令牌或 .env 文件权限有误。")
    return values[0][0]


class WorkbenchServer(ThreadingHTTPServer):
    # 关闭时等正在处理的 HTTP 请求完成。
    daemon_threads = False

    def __init__(self, port, gateway, access=None, *, external_token="", audit=None):
        super().__init__(("127.0.0.1", port), WorkbenchHandler)
        self.gateway = gateway
        self.access = access
        self.external_token = external_token
        self.audit_log = audit
        self.local_hosts = {f"127.0.0.1:{self.server_port}", f"localhost:{self.server_port}"}
        if self.server_port == 80:
            self.local_hosts.update(("127.0.0.1", "localhost"))
        self.hosts = {access.host} if access else self.local_hosts


class WorkbenchHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(15)
        super().setup()

    def log_message(self, *args):
        pass

    def do_GET(self):
        self._handle(False)

    def do_POST(self):
        self._handle(True)

    def _handle(self, post):
        try:
            path = urlsplit(self.path).path
        except ValueError:
            path = ""
        access = self.server.access
        external = path in EXTERNAL_PATHS
        owner = access.session(self.headers.get("Cookie")) if access and not external else None
        user = "外部调用" if external else "本机用户"
        if access and not external:
            user = access.session_user(owner) or "匿名"
        origin = access.origin + access.base_path if access else f"http://127.0.0.1:{self.server.server_port}/"
        route = path.lstrip("/") if path in OPERATIONS else "[未知路由]"
        self.audit = RequestAudit(self.server.audit_log, OPERATIONS.get(path, "未识别请求"),
                                  self.command, origin + route, user, external=external,
                                  hidden=(self.server.external_token,))
        self.audit_status = None
        self.audit_payload = {}
        transfer_error = None
        exception = None
        with audit_scope(self.audit):
            try:
                if not path:
                    raise RequestError("请求地址格式无效。")
                self._check_origin(post, path)
                self._dispatch(path, post, access, owner)
            except CliError as exc:
                error = {"error": str(exc)}
                if not external:
                    error["trace"] = exc.trace
                self._json(exc.status, error)
            except RequestError as exc:
                self._json(exc.status, {"error": str(exc)})
            except (ConnectionError, TimeoutError) as exc:
                transfer_error = "客户端连接中断或响应传输超时。"
                exception = type(exc).__name__
            except Exception as exc:
                exception = type(exc).__name__
                self._json(500, {"error": "工作台无法完成请求。"})
            finally:
                self.audit.finish(self.audit_status or (499 if transfer_error else 500), self.audit_payload,
                                  error=transfer_error, exception=exception)

    def _dispatch(self, path, post, access, owner):
        if path in EXTERNAL_PATHS:
            return self._external_request(path, post)
        if not post and path in ASSETS:
            self.audit.begin()
            filename, media_type = ASSETS[path]
            if path == "/" and access and not owner:
                filename = "login.html"
            return self._bytes(200, (PUBLIC / filename).read_bytes(), media_type)
        if access and (post or path != "/api/health"):
            if post and path == "/api/web/login":
                values = self._json_body()
                checked_keys(values, ("username", "password"))
                if isinstance(values.get("username"), str):
                    self.audit.user = values["username"]
                if isinstance(values.get("password"), str):
                    self.audit.hidden += (values["password"],)
                self.audit.begin()
                cookie = access.login(values.get("username"), values.get("password"))
                return self._json(200, {"ok": True}, cookie)
            if not owner:
                return self._json(401, {"error": "请先登录工作台。", "web_login_required": True})
            if post and path == "/api/web/logout":
                checked_keys(self._json_body(), ())
                self.audit.begin()
                self.server.gateway.stop_login(owner)
                return self._json(200, {"ok": True}, access.logout(owner))
        if not post and path == "/api/session/qr":
            self.audit.begin()
            try:
                values = parse_qs(urlsplit(self.path).query, keep_blank_values=True, max_num_fields=16)
            except ValueError as exc:
                raise RequestError("二维码请求参数有误。") from exc
            scan_ids = values.get("scan_id", [])
            if scan_ids and (len(scan_ids) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{24}", scan_ids[0])):
                raise RequestError("二维码编号格式有误。")
            image = self.server.gateway.qr(owner, scan_id=scan_ids[0] if scan_ids else None)
            if image is None:
                raise RequestError("当前没有可用的登录二维码。", 404)
            return self._bytes(200, image, "image/png")
        data = self._json_body() if post else None
        if path == "/api/session/login" and data is not None and "operator_id" in data:
            self.audit.operation = "重新扫码授权"
        self.audit.begin()
        self._json(200, self._route(path, post, data, owner))

    def _check_origin(self, post, path):
        host = self.headers.get("Host")
        local_health = not post and path == "/api/health" and host in self.server.local_hosts
        if host not in self.server.hosts and not local_health:
            raise RequestError("请通过正式工作台地址访问。", 403)
        if (post or path.startswith("/api/")) and self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site"):
            raise RequestError("请求来源与工作台地址不同。", 403)
        origin = self.server.access.origin if self.server.access else f"http://{host}"
        actual_origin = self.headers.get("Origin")
        if post and actual_origin != origin and not (path in EXTERNAL_PATHS and actual_origin is None):
            raise RequestError("请求来源与工作台地址不同。", 403)

    def _external_request(self, path, post):
        if not post:
            return self._json(405, {"error": "请使用 POST 调用模块变更接口。"}, allow="POST")
        token = self.server.external_token
        if not token:
            raise RequestError("外部模块变更接口尚未启用。", 503)
        headers = self.headers.get_all("Authorization", [])
        parts = headers[0].split() if len(headers) == 1 else []
        if (len(parts) != 2 or parts[0].lower() != "bearer"
                or not secrets.compare_digest(parts[1].encode("utf-8"), token.encode("ascii"))):
            raise RequestError("外部接口令牌无效。", 401)
        values = self._json_body()
        operator_name = text(values, "operator_name", required=True)
        if len(operator_name) > 120:
            raise RequestError("操作人姓名长度有误。")
        self.audit.user = operator_name
        self.audit.context["requested_operator"] = operator_name
        self.audit.begin()
        del values["operator_name"]
        gateway = self.server.gateway
        if path == EXTERNAL_TRANSFER_OPTIONS:
            result = gateway.external_transfer_options(transfer_option_query(values), operator_name)
        else:
            command = write_command("transfer", values, external_transfer=True)
            result = gateway.external_transfer(command, operator_name)
        return self._json(200, result)

    def _json_body(self):
        self.audit.context["content_type"] = self.headers.get_content_type()
        if self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding"):
            raise RequestError("请求须使用 JSON。", 415)
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError as exc:
            raise RequestError("请求长度无效。") from exc
        self.audit.context["content_length"] = size
        if not 1 <= size <= MAX_BODY:
            raise RequestError("请求内容为空或超过大小限制。", 413)
        try:
            body = json.loads(self.rfile.read(size).decode("utf-8"))
        except (ValueError, RecursionError) as exc:
            raise RequestError("请求内容不是有效的 JSON。") from exc
        if not isinstance(body, dict):
            raise RequestError("请求内容应为 JSON 对象。")
        self.audit.parameters = request_parameters(body)
        return body

    def _route(self, path, post, data, owner):
        gateway = self.server.gateway
        if not post:
            if path == "/api/meta":
                options = {key: {"label": label, "fields": fields} for key, (label, fields) in OPTIONS.items()}
                return {"views": VIEWS, "feedback_views": FEEDBACK_VIEWS, "work_views": WORK_VIEWS,
                        "options": options, "fields": FIELDS,
                        "form_rules": gateway.form_rules, "session": gateway.status(owner), "web_login": owner is not None}
            if path == "/api/session":
                return gateway.status(owner)
            if path == "/api/health":
                return {"service": "ksm-web", "cli_version": gateway.version}
        elif path == "/api/cli":
            operator_id = text(data, "operator_id")
            query = {key: value for key, value in data.items() if key != "operator_id"}
            return gateway.read(read_command(query), operator_id)
        elif path == "/api/preview":
            checked_keys(data, ("action", "values", "operator_id"))
            command = write_command(text(data, "action", required=True), data.get("values"))
            return gateway.preview(command, operator_id=text(data, "operator_id"), owner=owner)
        elif path == "/api/apply":
            checked_keys(data, ("preview_id",))
            return gateway.apply(text(data, "preview_id", required=True), owner=owner)
        elif path == "/api/session/login":
            checked_keys(data, ("operator_id",))
            operator_id = text(data, "operator_id", required="operator_id" in data)
            return gateway.start_login(owner, operator_id=operator_id)
        elif path == "/api/session/cancel":
            checked_keys(data, ())
            return gateway.stop_login(owner)
        elif path in ("/api/session/check", "/api/session/logout", "/api/session/default"):
            checked_keys(data, ("operator_id",))
            commands = {"/api/session/check": gateway.check, "/api/session/logout": gateway.logout,
                        "/api/session/default": gateway.set_default}
            operator_id = text(data, "operator_id", required=path == "/api/session/default")
            return commands[path](operator_id, owner=owner)
        raise RequestError("页面或接口不存在。", 404)

    def _json(self, status, payload, cookie=None, *, allow=None):
        self.audit_payload = payload
        self._bytes(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8", cookie, allow=allow)

    def _bytes(self, status, data, media_type, cookie=None, *, allow=None):
        self.audit_status = status
        self.send_response(status)
        self.send_header("X-Request-ID", self.audit.request_id)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        if allow:
            self.send_header("Allow", allow)
        self.end_headers()
        self.wfile.write(data)


def main():
    cli = os.environ.get("KSM_CLI_PATH") or ROOT / "kd-ksm-mac/dist/kd-ksm.pyz"
    data = os.environ.get("KSM_WEB_DATA_DIR") or ROOT / "data"
    try:
        port = int(os.environ.get("KSM_WEB_PORT", "8863"))
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError as exc:
        raise SystemExit("KSM_WEB_PORT 必须是 1 到 65535 的端口号。") from exc
    public_url = os.environ.get("KSM_WEB_PUBLIC_URL")
    try:
        access = WebAccess(public_url, int(os.environ.get("KSM_WEB_KBC_PORT", "18783"))) if public_url else None
    except ValueError as exc:
        raise SystemExit("请检查 KSM_WEB_PUBLIC_URL 和 KSM_WEB_KBC_PORT。") from exc
    try:
        external_token = load_external_token(ROOT / ".env")
    except (OSError, ValueError) as exc:
        raise SystemExit("请检查服务 .env 中的 KSM_WEB_EXTERNAL_TOKEN 和文件权限。") from exc
    try:
        gateway = Gateway(cli, data)
    except (OSError, ValueError) as exc:
        raise SystemExit("请检查工作台数据目录和云客服账号名单。") from exc

    def stop(_signum, _frame):
        raise KeyboardInterrupt

    try:
        audit = AuditLog(ROOT / "log")
    except OSError as exc:
        raise SystemExit("无法初始化工作台 log 目录，请检查目录及文件权限。") from exc

    signal.signal(signal.SIGTERM, stop)
    with WorkbenchServer(port, gateway, access, external_token=external_token, audit=audit) as server:
        print(f"云客服工作台 {public_url or f'http://127.0.0.1:{port}/'}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            gateway.close()


if __name__ == "__main__":
    main()
