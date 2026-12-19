"""登录壳。只管理本机账户，并把已登录用户的请求转给他的服务进程。"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.agent.health.local_user import (  # noqa: E402
    LocalUserError,
    delete_user,
    enter_user,
    list_users,
    register_user,
    set_password,
)
from tools.agent.session.kit import store_data_dir  # noqa: E402
from tools.frontend.server import load_config  # noqa: E402

_LOCK = threading.Lock()
_CHILD: dict[str, Any] = {"proc": None, "user_id": ""}


def _serving(user_id: str) -> bool:
    try:
        return _bound_user(int(_cfg()["user_port"])) == user_id
    except (urllib.error.URLError, OSError, json.JSONDecodeError, TimeoutError, KeyError):
        return False


def _alive() -> bool:
    proc = _CHILD.get("proc")
    if proc is not None and proc.poll() is None:
        return True
    user_id = str(_CHILD.get("user_id") or "")
    return bool(user_id) and _serving(user_id)


def _cfg() -> dict[str, Any]:
    return load_config()


def _data() -> Path:
    return store_data_dir()


def _bound_user(port: int) -> str:
    cfg = _cfg()
    url = "http://%s:%s/api/user/session" % (cfg["bind"], port)
    with urllib.request.urlopen(url, timeout=2) as response:
        loaded = json.loads(response.read().decode("utf-8"))
    if not isinstance(loaded, dict):
        return ""
    return str(loaded.get("user_id") or "")


def _wait_port(port: int, proc: subprocess.Popen[bytes], user_id: str) -> None:
    """端口上必须已经是这个用户的进程，不能把上一个用户当成启动成功。"""
    deadline = time.time() + 8
    while time.time() < deadline:
        if proc.poll() is not None:
            raise LocalUserError("用户服务没有起来")
        try:
            if _bound_user(port) == user_id:
                return
        except (urllib.error.URLError, OSError, json.JSONDecodeError, TimeoutError):
            pass
        time.sleep(0.05)
    raise LocalUserError("用户服务没有起来")


def _wait_port_closed(port: int) -> None:
    deadline = time.time() + 8
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.2):
                time.sleep(0.05)
        except OSError:
            return
    raise LocalUserError("上一个用户还没退出")


def _start_child(user_id: str) -> None:
    cfg = _cfg()
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "tools/frontend/server.py"), "--user", user_id],
        cwd=str(ROOT),
    )
    try:
        _wait_port(int(cfg["user_port"]), proc, user_id)
    except Exception:
        proc.terminate()
        raise
    _CHILD["proc"] = proc
    _CHILD["user_id"] = user_id


def _stop_child(mode: str) -> None:
    cfg = _cfg()
    port = int(cfg["user_port"])
    proc = _CHILD.get("proc")
    if _alive():
        url = "http://%s:%s/api/user/shutdown" % (cfg["bind"], port)
        body = json.dumps({"mode": mode}).encode("utf-8")
        request = urllib.request.Request(url, data=body, method="POST")
        request.add_header("Content-Type", "application/json")
        # 拒绝关闭或请求超时交给 do_POST。回退可能还在执行，不能杀进程。
        with urllib.request.urlopen(request, timeout=30) as response:
            try:
                ack = json.loads(response.read().decode("utf-8"))
            except (UnicodeError, json.JSONDecodeError) as exc:
                raise LocalUserError("用户服务没有确认退出") from exc
            if response.status != 200 or not isinstance(ack, dict) or ack.get("closed") is not True:
                raise LocalUserError("用户服务没有确认退出")
    if proc is not None and proc.poll() is None:
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired as exc:
            raise LocalUserError("上一个用户还没退出") from exc
    _wait_port_closed(port)
    _CHILD["proc"] = None
    _CHILD["user_id"] = ""


def _exit_state() -> dict[str, Any]:
    if not _alive():
        return {"running": False, "confirm": False, "archive_busy": False}
    cfg = _cfg()
    url = "http://%s:%s/api/user/exit-state" % (cfg["bind"], cfg["user_port"])
    with urllib.request.urlopen(url, timeout=5) as response:
        loaded = json.loads(response.read().decode("utf-8"))
    if not isinstance(loaded, dict):
        raise LocalUserError("退出状态不合法")
    return loaded


class ShellHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        del fmt, args

    def _json(self, code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length < 1:
            return {}
        loaded = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(loaded, dict):
            raise LocalUserError("请求体必须是 JSON 对象")
        return loaded

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            if path == "/home-api/account/users":
                self._json(200, {"users": list_users(_data())})
                return
            if path.startswith("/home-api/api/"):
                self._forward("GET", b"")
                return
        except LocalUserError as exc:
            self._json(400, {"error": str(exc)})
            return
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            self._json(502, {"error": "用户服务没有响应"})
            del exc
            return
        self._json(404, {"error": "没有这个路径"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            if path.startswith("/home-api/api/"):
                length = int(self.headers.get("Content-Length") or "0")
                body = self.rfile.read(length) if length else b""
                self._forward("POST", body)
                return
            data = self._read()
            if path == "/home-api/account/register":
                self._register(data)
                return
            if path == "/home-api/account/login":
                self._login(data)
                return
            if path == "/home-api/account/open":
                self._open(data)
                return
            if path == "/home-api/account/password":
                self._password(data)
                return
            if path == "/home-api/account/delete":
                self._delete(data)
                return
            if path == "/home-api/account/logout":
                self._logout(data)
                return
        except LocalUserError as exc:
            self._json(400, {"error": str(exc)})
            return
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            self.send_response(exc.code)
            self.send_header("Content-Type", exc.headers.get("Content-Type") or "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        except (urllib.error.URLError, OSError, TimeoutError):
            self._json(502, {"error": "用户服务没有响应"})
            return
        self._json(404, {"error": "没有这个路径"})

    def _require_logged_out(self) -> None:
        if _alive():
            raise LocalUserError("先退出当前用户")

    def _register(self, data: dict[str, Any]) -> None:
        self._require_logged_out()
        bundle = data.get("bundle")
        path = None
        if isinstance(bundle, str) and bundle:
            if Path(bundle).name != bundle:
                raise LocalUserError("导出文件打不开")
            path = _data() / "exports" / bundle
        created = register_user(
            _data(),
            display_name=str(data.get("display_name") or ""),
            audience=str(data.get("audience") or ""),
            password=str(data.get("password") or "") or None,
            iterations=int(_cfg()["password_iterations"]),
            bundle=path,
            bundle_passphrase=str(data.get("bundle_passphrase") or "") or None,
            confirm=data.get("confirm") is True,
        )
        self._json(200, created)

    def _open(self, data: dict[str, Any]) -> None:
        """按地址接通这个用户。端口上已是此人就沿用，否则拉起他的服务。"""
        user_id = str(data.get("user_id") or "")
        from tools.agent.health.archive import DEMO_USERS

        if user_id in DEMO_USERS:
            found = {
                "user_id": user_id,
                "display_name": user_id,
                "audience": DEMO_USERS[user_id],
            }
        else:
            found = next((row for row in list_users(_data()) if row["user_id"] == user_id), None)
        if found is None:
            raise LocalUserError("还没有这个用户")
        with _LOCK:
            serving = _serving(user_id)
            if found.get("has_password") and (_CHILD["user_id"] != user_id or not serving):
                raise LocalUserError("请回到登录页输入密码")
            if not serving:
                if _alive() and _CHILD["user_id"] != user_id:
                    state = _exit_state()
                    if state["running"] or state["confirm"] or state["archive_busy"]:
                        raise LocalUserError("上一个用户还在进行，请先退出")
                    _stop_child("idle")
                if not _serving(user_id):
                    _start_child(user_id)
            _CHILD["user_id"] = user_id
        self._json(200, {
            "user_id": user_id,
            "display_name": found["display_name"],
            "audience": found["audience"],
        })

    def _login(self, data: dict[str, Any]) -> None:
        user_id = str(data.get("user_id") or "")
        entered = enter_user(
            _data(),
            user_id,
            password=str(data.get("password") or "") or None,
            passphrase=str(data.get("passphrase") or "") or None,
        )
        with _LOCK:
            if _alive() and _CHILD["user_id"] != user_id:
                _stop_child("idle")
            if not _alive():
                _start_child(user_id)
        self._json(200, entered)

    def _password(self, data: dict[str, Any]) -> None:
        self._require_logged_out()
        set_password(
            _data(),
            str(data.get("user_id") or ""),
            current=str(data.get("current") or "") or None,
            passphrase=str(data.get("passphrase") or "") or None,
            new_password=str(data.get("new_password") or "") or None,
            iterations=int(_cfg()["password_iterations"]),
        )
        self._json(200, {"ok": True})

    def _delete(self, data: dict[str, Any]) -> None:
        self._require_logged_out()
        delete_user(
            _data(),
            str(data.get("user_id") or ""),
            confirm=data.get("confirm") is True,
            current=str(data.get("current") or "") or None,
            passphrase=str(data.get("passphrase") or "") or None,
        )
        self._json(200, {"users": list_users(_data())})

    def _logout(self, data: dict[str, Any]) -> None:
        with _LOCK:
            page_user = self.headers.get("X-MediRAG-User")
            if page_user is not None and _CHILD["user_id"] and page_user != _CHILD["user_id"]:
                raise LocalUserError("登录账号已切换，请关闭旧页面")
            state = _exit_state()
            busy = bool(state["running"] or state["confirm"] or state["archive_busy"])
            if busy and data.get("confirm") is not True:
                self._json(200, {"needs_confirm": True})
                return
            _stop_child("force" if busy else "idle")
        self._json(200, {"closed": True})

    def _forward(self, method: str, body: bytes) -> None:
        if not _alive():
            raise LocalUserError("还没有登录")
        cfg = _cfg()
        target = "http://%s:%s%s" % (cfg["bind"], cfg["user_port"], self.path[len("/home-api"):])
        request = urllib.request.Request(target, data=body if method == "POST" else None, method=method)
        page_user = self.headers.get("X-MediRAG-User")
        if page_user is not None:
            request.add_header("X-MediRAG-User", page_user)
        if body:
            request.add_header("Content-Type", self.headers.get("Content-Type") or "application/json")
        try:
            response = urllib.request.urlopen(request, timeout=None)
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            self.send_response(exc.code)
            self.send_header("Content-Type", exc.headers.get("Content-Type") or "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        content_type = response.headers.get("Content-Type") or "application/json"
        if "text/event-stream" in content_type:
            self.close_connection = True
            self.send_response(response.status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                while True:
                    # 按行转发。一次读满 1024 字节会把画像和召回的短事件攒住。
                    line = response.readline()
                    if not line:
                        break
                    self.wfile.write(line)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            finally:
                response.close()
            return
        payload = response.read()
        self.send_response(response.status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def main() -> None:
    cfg = _cfg()
    httpd = ThreadingHTTPServer((cfg["bind"], int(cfg["shell_port"])), ShellHandler)
    sys.stderr.write("登录壳 http://%s:%s/home-api\n" % (cfg["bind"], cfg["shell_port"]))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.server_close()


if __name__ == "__main__":
    main()
