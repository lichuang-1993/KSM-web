"""把云客服 CLI 的 HTTP 诊断通过私有子进程管道交给工作台。"""

import http.client
import json
import os
import re
import sys
import time
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlsplit


TRACE_PREFIX = "KSM_HTTP_TRACE "
TRACE_ENV = "KD_KSM_HTTP_TRACE"
MASK = "[已脱敏]"
SENSITIVE = re.compile(
    r"token|cookie|password|passwd|passphrase|authorization|secret|sessionid|sessionkey|"
    r"apikey|privatekey|csrf|^ticket$|^pwd$|previewid|^session$|^qr|"
    r"phone|mobile|email|^contact$|description|feedbackcontent|customername|loginurl|redirecturl",
    re.I,
)
CREDENTIAL_PAIR = re.compile(
    r"(?i)\b(?:bearer\s+[a-z0-9._~+/=-]+|(?:password|cookie|token|ticket|secret|authorization)"
    r"\s*(?:=|:|%3d)\s*[^\s,;&]+|eyJ[a-z0-9_-]+\.[a-z0-9_-]+\.[a-z0-9_-]+)"
)


def filtered(value, depth=0):
    if isinstance(value, str):
        clean = CREDENTIAL_PAIR.sub(MASK, value)
        return clean if len(clean) <= 480 else clean[:480] + "…"
    if depth >= 5:
        return "[层级过深]"
    if isinstance(value, dict):
        fields = {}
        for index, (name, item) in enumerate(value.items()):
            if index == 24:
                fields["_remaining_fields"] = len(value) - index
                break
            key = str(name)
            fields[filtered(key)] = (MASK if SENSITIVE.search(re.sub(r"[^a-zA-Z0-9]", "", key))
                                     else filtered(item, depth + 1))
        return fields
    if isinstance(value, list):
        items = [filtered(item, depth + 1) for item in value[:12]]
        if len(value) > 12:
            items.append({"_remaining_items": len(value) - 12})
        return items
    return value


def address(url):
    parts = urlsplit(url)
    path = re.sub(r";[^/]*", "", parts.path)
    if path.startswith("/image/erloginpic/"):
        path = "/image/erloginpic/" + MASK
    host = parts.hostname
    return (f"{parts.scheme}://{host}{path}" if host else path), parts


def form(body):
    try:
        pairs = parse_qsl(body, keep_blank_values=True, max_num_fields=240)
    except (UnicodeError, ValueError):
        return {"field_values": "[无法解析]"}
    parameters = {}
    for name, value in pairs:
        if name in parameters:
            prior = parameters[name]
            parameters[name] = [*prior, value] if isinstance(prior, list) else [prior, value]
        else:
            parameters[name] = value
    return filtered(parameters)


def summarize(body, content_type, *, auth_endpoint):
    summary = {"content_type": content_type, "body_bytes": len(body)}
    if len(body) <= 512 * 1024 and (content_type == "application/json" or body.lstrip()[:1] in (b"{", b"[")):
        try:
            payload = json.loads(body)
        except (ValueError, RecursionError):
            summary["body_kind"] = "invalid_json"
        else:
            summary["body_kind"] = "json"
            if auth_endpoint:
                if isinstance(payload, dict):
                    summary["body"] = {
                        key: value for key, value in payload.items()
                        if key in {"ok", "success", "errorCode", "errorcode"}
                        and (type(value) in {int, bool} or isinstance(value, str) and
                             re.fullmatch(r"-?[0-9]{1,10}", value))
                    }
            else:
                summary["body"] = filtered(payload)
    else:
        summary["body_kind"] = "html" if content_type == "text/html" else "metadata"
    return summary


def http_error_summary(exc, auth_endpoint):
    response = {"http_status": exc.code, "exception": "HTTPError"}
    if exc.headers is None:
        return response
    content_type = exc.headers.get_content_type()
    response["content_type"] = content_type
    size = exc.headers.get("Content-Length", "")
    if exc.fp is not None and content_type == "application/json" and re.fullmatch(r"[0-9]{1,5}", size):
        length = int(size)
        if length <= 16_384:
            try:
                body = exc.read(length)
            except (OSError, ValueError, http.client.HTTPException) as error:
                response["body_error"] = type(error).__name__
            else:
                response.update(summarize(body, content_type, auth_endpoint=auth_endpoint))
    return response


def emit(event):
    try:
        line = json.dumps(event, ensure_ascii=True, separators=(",", ":"))
        if len(line) > 24_000:
            event["response"].pop("body", None)
            event["response"]["body_limited"] = True
            line = json.dumps(event, ensure_ascii=True, separators=(",", ":"))
        print(TRACE_PREFIX + line, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


class TracedResponse:
    def __init__(self, response, event, began, auth_endpoint):
        self.response = response
        self.event = event
        self.began = began
        self.auth_endpoint = auth_endpoint
        self.body = b""

    def __enter__(self):
        self.response.__enter__()
        return self

    def __getattr__(self, name):
        return getattr(self.response, name)

    def read(self, *args, **kwargs):
        data = self.response.read(*args, **kwargs)
        self.body = data
        return data

    def __exit__(self, exc_type, exc, traceback):
        try:
            content_type = self.response.headers.get_content_type()
            result = summarize(self.body, content_type, auth_endpoint=self.auth_endpoint)
            final_url, _ = address(self.response.geturl())
            result["http_status"] = self.response.getcode()
            if final_url != self.event["url"]:
                result["final_url"] = final_url
            body = result.get("body")
            if isinstance(body, dict) and (body.get("success") is False or body.get("ok") is False
                                          or body.get("isOk") in ("0", 0)):
                result["business_failure"] = True
            if exc_type is not None:
                result["exception"] = exc_type.__name__
            emit({**self.event, "duration_ms": round((time.monotonic() - self.began) * 1000), "response": result})
        except (AttributeError, OSError, TypeError, ValueError, RecursionError):
            pass
        return self.response.__exit__(exc_type, exc, traceback)


class TracedOpener:
    def __init__(self, opener):
        self.opener = opener

    def open(self, request, **kwargs):
        began = time.monotonic()
        url, parts = address(request.full_url)
        parameters = {"query": form(parts.query)} if parts.query else {}
        if request.data:
            try:
                parameters["form"] = form(request.data.decode("utf-8"))
            except UnicodeError:
                parameters["form"] = {"body_bytes": len(request.data)}
        event = {"url": url, "method": request.get_method(), "parameters": parameters}
        auth_endpoint = parts.hostname != "ksm.kingdee.com"
        try:
            reply = self.opener.open(request, **kwargs)
        except HTTPError as exc:
            response = http_error_summary(exc, auth_endpoint)
            emit({**event, "duration_ms": round((time.monotonic() - began) * 1000), "response": response})
            raise
        except (OSError, ValueError, http.client.HTTPException) as exc:
            response = {"exception": type(exc).__name__}
            reason = getattr(exc, "reason", None)
            if isinstance(reason, OSError):
                response["network_error"] = type(reason).__name__
            emit({**event, "duration_ms": round((time.monotonic() - began) * 1000), "response": response})
            raise
        return TracedResponse(reply, event, began, auth_endpoint)


def trace_opener(opener):
    return TracedOpener(opener) if os.environ.get(TRACE_ENV) == "1" else opener
