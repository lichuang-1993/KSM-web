"""云之家二维码和当前账号的查询。"""

import json
import os
import re
import subprocess as _subprocess
import sys
import time
import urllib.request

YZJ_BASE = "https://yunzhijia.com"
QR_PNG = os.path.join(os.path.dirname(__file__), "qr_login.png")
_opener = urllib.request.build_opener()
_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
)


def _request(url, data=None, headers=None):
    hdrs = {'User-Agent': _UA, 'Accept': '*/*'}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=data, headers=hdrs,
                                 method='POST' if data is not None else 'GET')
    return _opener.open(req, timeout=15)


def _get_json(url, headers=None):
    with _request(url, headers=headers) as r:
        return json.loads(r.read().decode('utf-8'))


def _post_json(url, body='', headers=None):
    data = body.encode() if isinstance(body, str) else body
    hdrs = {
        'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
        'Origin': YZJ_BASE,
        'Referer': f'{YZJ_BASE}/cloud-office/pc/index.html',
        'X-Requested-With': 'XMLHttpRequest',
    }
    if headers:
        hdrs.update(headers)
    with _request(url, data=data, headers=hdrs) as r:
        return json.loads(r.read().decode('utf-8'))


def get_my_info() -> dict:
    """拉取当前 Web 会话用户信息（myinfo 响应为 JS 变量赋值格式，非 JSON）"""
    try:
        with _request(f'{YZJ_BASE}/im/api/myinfo',
                      headers={'Referer': f'{YZJ_BASE}/cloud-office/pc/index.html'}) as r:
            body = r.read().decode('utf-8', 'replace')
        user_info = {}
        for key in ('name', 'id'):
            m = re.search(r"\b%s:\s*'([^']*)'" % key, body)
            if m:
                user_info[key] = m.group(1)
        return user_info
    except Exception:
        return {}


def get_qr_code():
    """获取登录二维码 token 并下载图片到 QR_PNG，返回 (token, png_size)"""
    now = int(time.time() * 1000)
    res = _get_json(f'{YZJ_BASE}/space/c/getloginercode?time={now}',
                    headers={'Referer': f'{YZJ_BASE}/home/saas/singe_private',
                             'X-Requested-With': 'XMLHttpRequest'})
    token = None
    if isinstance(res, dict):
        data = res.get('data', res)
        if isinstance(data, dict):
            token = data.get('token') or data.get('code') or data.get('id')
        elif isinstance(data, str):
            token = data
    if not token:
        raise RuntimeError('云之家未返回二维码标识')
    with _request(f'{YZJ_BASE}/image/erloginpic/{token}?_now={now}',
                  headers={'Referer': f'{YZJ_BASE}/home/saas/singe_private'}) as r:
        png = r.read()
    with open(QR_PNG, 'wb') as f:
        f.write(png)
    return token, len(png)


def _show_qr_image(path):
    """调用系统图片查看器展示二维码（失败不影响流程，可手动打开该文件）"""
    try:
        if sys.platform == 'darwin':
            _subprocess.run(['open', path], timeout=5,
                            stdout=_subprocess.DEVNULL, stderr=_subprocess.DEVNULL)
        elif os.name == 'nt':
            os.startfile(path)
        else:
            _subprocess.run(['xdg-open', path], timeout=5,
                            stdout=_subprocess.DEVNULL, stderr=_subprocess.DEVNULL)
    except (OSError, _subprocess.SubprocessError):
        pass


def poll_login_status(token, timeout=180, interval=2.0) -> bool:
    """轮询扫码状态：确认登录返回 True；超时/二维码过期返回 False"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        now = int(time.time() * 1000)
        try:
            res = _get_json(
                f'{YZJ_BASE}/space/c/checkloginstatus?token={token}&time={now}&_={now}',
                headers={'Referer': f'{YZJ_BASE}/home/saas/singe_private',
                         'X-Requested-With': 'XMLHttpRequest'})
        except Exception:
            time.sleep(interval)
            continue
        if isinstance(res, dict) and res.get('success') is True:
            return True
        state = str(res.get('errorcode') or res.get('error') or '') if isinstance(res, dict) else str(res)
        if any(k in state.lower() for k in ('expire', 'invalid')) or '过期' in state:
            return False
        time.sleep(interval)
    return False
