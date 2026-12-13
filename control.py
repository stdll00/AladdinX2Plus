"""Local web control and LAN relay for an Aladdin X2 Plus."""
import argparse
import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import tempfile
import threading
import time
import zipfile
import zlib
from contextlib import ExitStack
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from apk import CHUNK, MAX_UPLOAD, apk_details, receive_file, split_inputs

CONTROL_PORT = 16750
REPLY_PORT = 16751
IMAGE_PORT = 16741
MAX_IMAGE = 8 * 1024 * 1024
HELPER_PACKAGE = "local.aladdinx2.control.splitinstaller"
SPLIT_MIME = "application/vnd.aladdin.split-apks"
WEB = Path(__file__).resolve().parent / "web"
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8")}
TERMINAL = {"succeeded", "failed", "unconfirmed", "expired", "cancelled"}
SPLIT_TRANSITIONS = {
    "uploaded": {"permission", "ready", "installing"},
    "permission": {"ready", "installing"},
    "ready": {"installing"},
    "installing": {"confirm", "succeeded", "failed"},
    "confirm": {"succeeded", "failed"},
}
CONNECT = {"action": 10000, "msgid": "1", "version": "1"}


class RequestError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def command(mode, kind=0, **fields):
    return {"action": 20000, "msgid": "2", "controlCmd": {
        "mode": mode, "type": kind, "time": 0, "delayTime": 0, **fields,
    }}


@dataclass
class Part:
    file: object
    size: int
    split: str | None


@dataclass
class Job:
    id: str
    kind: str
    package: str
    name: str
    parts: list[Part]
    files: ExitStack
    deadline: float
    status: str
    progress: int | None = None
    message: str | None = None

    def view(self):
        return {"id": self.id, "kind": self.kind, "package": self.package,
                "status": self.status, "progress": self.progress, "message": self.message,
                "count": len(self.parts), "size": sum(part.size for part in self.parts),
                "files": [{"size": part.size} for part in self.parts]}

    def finish(self, status, message=None):
        self.status = status
        self.message = message
        self.files.close()


class Projector:
    def __init__(self, target, source):
        self.target, self.source = target, source
        self.state = threading.Condition()
        self.query_lock = threading.Lock()
        self.upload_lock = threading.Lock()
        self.expect = None
        self.reply = None
        self.job = None
        self.closing = threading.Event()
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.udp.bind((source, REPLY_PORT))
            self.udp.settimeout(0.5)
        except OSError:
            self.udp.close()
            raise
        self.listener = threading.Thread(target=self.listen)
        self.listener.start()

    def close(self):
        self.closing.set()
        self.listener.join()
        self.udp.close()
        if self.job:
            self.job.files.close()

    def send(self, payload):
        self.udp.sendto(json.dumps(payload, ensure_ascii=False).encode(), (self.target, CONTROL_PORT))

    def ask(self, payload, expect, timeout):
        with self.state:
            self.expect, self.reply = expect, None
            try:
                self.send(payload)
                if not self.state.wait_for(lambda: self.reply is not None, timeout):
                    raise RequestError("本体から応答がありません。電源と LAN 接続を確認してください。", 504)
                return self.reply
            finally:
                self.expect, self.reply = None, None

    def listen(self):
        while not self.closing.is_set():
            try:
                data, (peer, _) = self.udp.recvfrom(65535)
                if peer == self.target:
                    packet = json.loads(data)
                    if isinstance(packet, dict):
                        with self.state:
                            self.expire()
                            self.handle_reply(packet)
            except (TimeoutError, ValueError, RecursionError):
                pass
            with self.state:
                self.expire()

    def expire(self):
        job = self.job
        if job and job.status not in TERMINAL and time.monotonic() >= job.deadline:
            job.finish("unconfirmed" if job.kind == "apk" else "expired",
                       "本体からインストール完了の応答を確認できませんでした。")

    def handle_reply(self, packet):
        action = packet.get("action")
        if type(action) is int and action == self.expect and self.reply is None:
            self.reply = packet
            self.state.notify_all()
        job = self.job
        if not job or job.kind != "apk" or job.status in TERMINAL:
            return
        if action == 30234 and isinstance(info := packet.get("downloadInfo"), dict):
            package = info.get("packagename")
            progress = info.get("progress")
            if (package == job.package or (not package and info.get("filename") in (job.name, Path(job.name).stem))):
                if type(progress) is int and -2 <= progress <= 100:
                    if progress == -1:
                        job.finish("failed", "本体が APK の転送失敗を報告しました。")
                    else:
                        job.progress = max(job.progress or 0, progress)
                        job.status = "downloaded" if job.progress == 100 else "downloading"
                        job.deadline = time.monotonic() + (90 if job.progress == 100 else 900)
        if action == 30231 and isinstance(info := packet.get("installInfo"), dict):
            result = info.get("stat")
            if info.get("packagename") == job.package and type(result) is int:
                if result == 1:
                    job.progress = 100
                    job.finish("succeeded")
                else:
                    job.finish("failed", f"本体がインストールに失敗しました（応答コード {result}）。")

    def info(self):
        with self.query_lock:
            reply = self.ask(command(32), 30410, 5)
        fields = ("deviceModel", "productName", "androidVersion", "systemVersion")
        return {field: reply[field] for field in fields if type(reply.get(field)) in (str, int)}

    def capture(self):
        with self.query_lock:
            self.ask(CONNECT, 10001, 3)
            reply = self.ask(command(9, 1), 30235, 12)
            try:
                value = reply.get("imagePath")
                if not isinstance(value, str):
                    raise ValueError()
                url = urlsplit(value.replace("%1$s", self.target).replace("%s", self.target))
                if url.scheme != "http" or url.netloc != f"{self.target}:{IMAGE_PORT}" or url.fragment:
                    raise ValueError()
                path = (url.path or "/") + ("?" + url.query if url.query else "")
            except ValueError:
                raise RequestError("本体が返した画像 URL が不正です。", 502) from None
            connection = http.client.HTTPConnection(self.target, IMAGE_PORT, timeout=5,
                                                    source_address=(self.source, 0))
            try:
                connection.request("GET", path)
                response = connection.getresponse()
                if response.status != 200:
                    raise RequestError(f"本体の画像取得に失敗しました（HTTP {response.status}）。", 502)
                image = response.read(MAX_IMAGE + 1)
            finally:
                connection.close()
            if len(image) <= MAX_IMAGE:
                if image.startswith(b"\x89PNG\r\n\x1a\n"):
                    return "image/png", image
                if image.startswith(b"\xff\xd8\xff"):
                    return "image/jpeg", image
            raise RequestError("本体の画像形式またはサイズに対応していません。", 502)

    def upload(self, source, size, kind, archive, relay_url):
        if not self.upload_lock.acquire(blocking=False):
            raise RequestError("別のアップロードを処理しています。", 409)
        try:
            with self.state:
                if self.job and self.job.status not in TERMINAL:
                    raise RequestError("前のインストールが進行中です。", 409)
            with ExitStack() as inputs, ExitStack() as staged:
                streams = split_inputs(inputs, source, size, archive) if kind == "split" else [(size, source)]
                identity, parts, splits = None, [], set()
                for count, stream in streams:
                    apk = staged.enter_context(tempfile.TemporaryFile())
                    receive_file(stream, apk, count)
                    package, version, split = apk_details(apk)
                    if kind == "apk" and split:
                        raise ValueError("分割 APK はベース APK と一緒に送信してください。")
                    if kind == "split" and (version is None or (identity and identity != (package, version))):
                        raise ValueError("同じパッケージとバージョンの APK を選択してください。")
                    if split in splits:
                        raise ValueError("同じ分割名の APK が複数あります。")
                    identity = (package, version)
                    splits.add(split)
                    parts.append(Part(apk, count, split))
                if None not in splits:
                    raise ValueError("ベース APK が必要です。")
                parts.sort(key=lambda part: part.split is not None)
                job_id = secrets.token_hex(16)
                # A unique transfer name avoids collisions with the device's previous downloads.
                name = f"{job_id}.apk"
                if kind == "apk":
                    payload = {"action": 30200, "msgid": "2", "customPlay": {
                        "mediatype": 3, "mode": 0, "type": 0, "pos": 0, "playlist": [{
                            "num": 0, "mimetype": ".apk", "title": name, "packagename": package,
                            "url": f"{relay_url}/transfer/{job_id}/{name}",
                        }],
                    }}
                else:
                    payload = command(7, 1, data=HELPER_PACKAGE)
                with self.state:
                    self.send(payload)
                    self.job = Job(job_id, kind, package, name, parts, staged.pop_all(),
                                   time.monotonic() + (90 if kind == "apk" else 900),
                                   "sent" if kind == "apk" else "uploaded")
                    return self.job.view()
        finally:
            self.upload_lock.release()

    def view(self, split_only=False):
        with self.state:
            job = self.job
            return job.view() if job and (not split_only or job.kind == "split") else None

    def cancel(self, identifier):
        with self.state:
            job = self.job
            if not job or job.id != identifier or job.status not in {"uploaded", "ready", "permission"}:
                raise RequestError("現在の転送は取り消せません。", 409)
            job.finish("cancelled")
            return job.view()

    def result(self, identifier, payload):
        with self.state:
            self.expire()
            job = self.job
            if not job or job.id != identifier or job.kind != "split":
                raise RequestError("転送が見つかりません。", 404)
            status = payload.get("status") if isinstance(payload, dict) else None
            if not isinstance(status, str) or status not in SPLIT_TRANSITIONS.get(job.status, set()):
                raise RequestError("転送状態が変わりました。", 409)
            if status in TERMINAL:
                detail = payload.get("message")
                job.finish(status, detail[:300] if isinstance(detail, str) else None)
            else:
                job.status = status

    def download(self, identifier, *, name=None, index=0):
        with self.state:
            self.expire()
            job = self.job
            if not job or job.id != identifier or job.status in TERMINAL:
                raise RequestError("APK が見つかりません。", 404)
            if name is not None and job.kind == "apk" and name == job.name:
                job.deadline = time.monotonic() + 900
            elif name is not None or job.kind != "split" or job.status != "installing" or index >= len(job.parts):
                raise RequestError("APK が見つかりません。", 404)
            part = job.parts[index]
            return os.dup(part.file.fileno()), part.size


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler, projector):
        super().__init__(address, handler)
        self.projector = projector

    def get_request(self):
        connection, peer = super().get_request()
        connection.settimeout(20)
        return connection, peer


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def headers_for(self, status, mime, size, **headers):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'")
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()

    def send_bytes(self, status, mime, body):
        self.headers_for(status, mime, len(body))
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, status, payload):
        self.send_bytes(status, "application/json; charset=utf-8",
                        json.dumps(payload, ensure_ascii=False).encode())

    def length(self, maximum):
        value = self.headers.get("Content-Length", "")
        if self.headers.get("Transfer-Encoding") or not re.fullmatch(r"[0-9]{1,10}", value):
            raise RequestError("リクエストのサイズが不正です。", 411)
        size = int(value)
        if not 0 < size <= maximum:
            raise RequestError("ファイルが空か、サイズ上限を超えています。", 413)
        return size

    def do_GET(self):
        try:
            self.route()
        except RequestError as error:
            self.send_json(error.status, {"error": str(error)})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (ValueError, RecursionError, zipfile.BadZipFile, EOFError, RuntimeError, NotImplementedError, zlib.error) as error:
            detail = str(error) if type(error) is ValueError else "分割アーカイブを読み込めませんでした。"
            self.send_json(400, {"error": detail})
        except (OSError, http.client.HTTPException):
            self.send_json(502, {"error": "通信中にエラーが発生しました。LAN 接続を確認してください。"})

    do_POST = do_HEAD = do_GET


class Web(Handler):
    def route(self):
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != host:
            raise RequestError("起動時に表示された URL を開いてください。", 403)
        if self.command == "POST":
            if self.headers.get("X-Aladdin-Control") != "1" or self.headers.get("Origin") != f"http://{host}":
                raise RequestError("コントロールページから操作してください。", 403)
        projector = self.server.projector
        if self.command in ("GET", "HEAD") and self.path in STATIC:
            filename, mime = STATIC[self.path]
            self.send_bytes(200, mime, (WEB / filename).read_bytes())
        elif self.command == "GET" and self.path == "/api/job":
            self.send_json(200, {"job": projector.view(), "relay": self.server.relay_url})
        elif self.command == "POST" and self.path == "/api/info":
            self.send_json(200, projector.info())
        elif self.command == "POST" and self.path == "/api/screenshot":
            self.send_bytes(200, *projector.capture())
        elif self.command == "POST" and self.path in ("/api/apk", "/api/split"):
            kind = self.path.rsplit("/", 1)[1]
            mime = self.headers.get("Content-Type")
            if mime not in (("application/octet-stream", SPLIT_MIME) if kind == "split"
                            else ("application/octet-stream",)):
                raise RequestError("アップロード形式に対応していません。", 415)
            self.send_json(202, projector.upload(self.rfile, self.length(MAX_UPLOAD), kind,
                                                 mime == SPLIT_MIME, self.server.relay_url))
        elif self.command == "POST" and (match := re.fullmatch(r"/api/cancel/([a-f0-9]{32})", self.path)):
            self.send_json(200, projector.cancel(match[1]))
        else:
            raise RequestError("ページが見つかりません。", 404)


class Relay(Handler):
    def route(self):
        projector = self.server.projector
        if self.client_address[0] != projector.target:
            raise RequestError("ページが見つかりません。", 404)
        if self.command == "GET" and self.path == "/split/current":
            job = projector.view(split_only=True)
            self.send_json(200 if job else 404, job)
        elif self.command == "POST" and (match := re.fullmatch(r"/split/([a-f0-9]{32})/result", self.path)):
            projector.result(match[1], json.loads(self.rfile.read(self.length(4096))))
            self.send_json(200, {"ok": True})
        elif self.command in ("GET", "HEAD"):
            if match := re.fullmatch(r"/transfer/([a-f0-9]{32})/([a-f0-9]{32}\.apk)", self.path):
                fd, size = projector.download(match[1], name=match[2])
            elif match := re.fullmatch(r"/split/([a-f0-9]{32})/apk/([0-9]{1,2})", self.path):
                fd, size = projector.download(match[1], index=int(match[2]))
            else:
                raise RequestError("APK が見つかりません。", 404)
            try:
                self.stream_apk(fd, size)
            finally:
                os.close(fd)
        else:
            raise RequestError("ページが見つかりません。", 404)

    def stream_apk(self, fd, size):
        start, end = 0, size
        status, headers = 200, {"Accept_Ranges": "bytes"}
        if value := self.headers.get("Range"):
            match = re.fullmatch(r"bytes=([0-9]{0,12})-([0-9]{0,12})", value)
            if match and match[1]:
                start = int(match[1])
                end = min(size, int(match[2]) + 1) if match[2] else size
            elif match and match[2]:
                start = max(0, size - int(match[2]))
            else:
                start = size
            if start >= end:
                self.headers_for(416, "text/plain", 0, Content_Range=f"bytes */{size}")
                return
            status = 206
            headers["Content_Range"] = f"bytes {start}-{end - 1}/{size}"
        self.headers_for(status, "application/vnd.android.package-archive", end - start, **headers)
        if self.command == "GET":
            while start < end:
                block = os.pread(fd, min(CHUNK, end - start), start)
                if not block:
                    break
                self.wfile.write(block)
                start += len(block)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--projector", required=True, type=ipaddress.IPv4Address, help="本体の IPv4 アドレス")
    parser.add_argument("--lan-ip", type=ipaddress.IPv4Address, help="中継 PC の IPv4 アドレス（通常は自動判定）")
    parser.add_argument("--port", type=int, default=8080, help="ローカル Web ポート")
    parser.add_argument("--relay-port", type=int, default=18787, help="本体への APK 配信ポート")
    args = parser.parse_args()
    if args.projector.is_unspecified or args.projector.is_multicast or args.projector.is_loopback:
        parser.error("--projector には本体の LAN アドレスを指定してください")
    if not 1 <= args.port <= 65535 or not 1 <= args.relay_port <= 65535:
        parser.error("ポートには 1〜65535 を指定してください")
    target = str(args.projector)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect((target, CONTROL_PORT))
            source = str(args.lan_ip) if args.lan_ip else route.getsockname()[0]
        address = ipaddress.IPv4Address(source)
        if address.is_unspecified or address.is_multicast or address.is_loopback or source == target:
            parser.error("--lan-ip にはこの PC の LAN アドレスを指定してください")
        projector = Projector(target, source)
        try:
            with Server((source, args.relay_port), Relay, projector) as relay:
                with Server(("127.0.0.1", args.port), Web, projector) as web:
                    web.relay_url = f"http://{source}:{args.relay_port}"
                    thread = threading.Thread(target=relay.serve_forever, daemon=True)
                    thread.start()
                    try:
                        print(f"http://127.0.0.1:{args.port}/", flush=True)
                        web.serve_forever()
                    finally:
                        relay.shutdown()
                        thread.join()
        finally:
            projector.close()
    except KeyboardInterrupt:
        pass
    except OSError as error:
        parser.exit(1, f"起動できませんでした。アドレスとポートを確認してください。\n{error}\n")


if __name__ == "__main__":
    main()
