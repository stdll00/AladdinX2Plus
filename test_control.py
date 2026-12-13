import base64
import http.client
import io
import json
import socket
import struct
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import urlsplit

import control

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNwfLwKAAM3Ac/tZD7GAAAAAElFTkSuQmCC"
)
PC = "127.0.0.1"


def apk_fixture(split=None, version=42, *, package="com.example.fixture"):
    strings = ("manifest", "package", package, "versionCode", "http://schemas.android.com/apk/res/android")
    if split:
        strings += ("split", split)
    pool, offsets = b"", []
    for value in strings:
        data = value.encode()
        offsets.append(len(pool))
        pool += bytes((len(value), len(data))) + data + b"\0"
    string_start = 28 + 4 * len(offsets)
    pool_header = struct.pack("<HHIIIIII", 1, 28, string_start + len(pool), len(offsets), 0, 0x100, string_start, 0)
    string_pool = pool_header + struct.pack("<" + "I" * len(offsets), *offsets) + pool
    attrs = [(0xffffffff, 1, 2, 8, 0, 3, 2), (4, 3, 0xffffffff, 8, 0, 16, version)]
    if split:
        attrs.append((0xffffffff, 5, 6, 8, 0, 3, 6))
    manifest = struct.pack("<HHIIIIIHHHHHH", 0x102, 16, 36 + 20 * len(attrs), 0, 0xffffffff,
                           0xffffffff, 0, 20, 20, len(attrs), 0, 0, 0)
    manifest += b"".join(struct.pack("<IIIHBBI", *attr) for attr in attrs)
    binary = string_pool + manifest
    binary = struct.pack("<HHI", 3, 8, 8 + len(binary)) + binary
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as apk:
        apk.writestr("AndroidManifest.xml", binary)
    return archive.getvalue()


def split_batch(*parts):
    header = json.dumps([len(part) for part in parts]).encode()
    return len(header).to_bytes(4, "big") + header + b"".join(parts)


class ImageServer(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/screenshot.png":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(PNG)))
        self.end_headers()
        self.wfile.write(PNG)

    def log_message(self, *_):
        pass


class LanControlTest(unittest.TestCase):
    def server(self, app):
        app = self.enterContext(app)
        thread = threading.Thread(target=app.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(app.shutdown)
        return app

    def setUp(self):
        self.device = self.enterContext(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        self.device.bind((PC, 0))
        self.device.settimeout(2)
        self.enterContext(patch.multiple(control, CONTROL_PORT=self.device.getsockname()[1], REPLY_PORT=0))
        self.projector = control.Projector(PC, PC)
        self.addCleanup(self.projector.close)
        self.relay = self.server(control.Server((PC, 0), control.Relay, self.projector))
        self.web = self.server(control.Server((PC, 0), control.Web, self.projector))
        self.web.relay_url = f"http://{PC}:{self.relay.server_port}"

    def request(self, method, path, body=None, *, headers=None, relay=False):
        port = self.relay.server_port if relay else self.web.server_port
        if method == "POST" and not relay:
            headers = {"Origin": f"http://{PC}:{port}", "X-Aladdin-Control": "1", **(headers or {})}
        connection = http.client.HTTPConnection(PC, port, timeout=3)
        try:
            connection.request(method, path, body, headers or {})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def packet(self):
        packet, peer = self.device.recvfrom(65535)
        self.assertEqual(peer, self.projector.udp.getsockname())
        return json.loads(packet)

    def reply(self, action, **payload):
        self.device.sendto(json.dumps({"action": action, **payload}).encode(), self.projector.udp.getsockname())

    def upload(self, kind, content, mime="application/octet-stream"):
        return self.request("POST", f"/api/{kind}", content, headers={"Content-Type": mime})

    def test_device_info_and_screenshot_use_native_packets(self):
        image = self.server(ThreadingHTTPServer((PC, 0), ImageServer))
        self.enterContext(patch.object(control, "IMAGE_PORT", image.server_port))
        received = []

        def simulate():
            try:
                received.append(self.packet())
                self.reply(30410, androidVersion="9", systemVersion="fixture", wifiMac="private")
                received.append(self.packet())
                self.reply(10001)
                received.append(self.packet())
                self.reply(30235, imagePath=f"http://%1$s:{image.server_port}/screenshot.png")
            except (OSError, AssertionError) as error:
                received.append(error)

        worker = threading.Thread(target=simulate)
        worker.start()
        self.addCleanup(worker.join)
        status, _, body = self.request("POST", "/api/info")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"androidVersion": "9", "systemVersion": "fixture"})
        status, headers, body = self.request("POST", "/api/screenshot")
        self.assertEqual((status, headers["Content-Type"], body), (200, "image/png", PNG))
        worker.join()
        self.assertEqual(received, [control.command(32), control.CONNECT, control.command(9, 1)])

    def test_single_install_uses_receiver_report_and_ranges(self):
        apk = apk_fixture()
        status, _, body = self.upload("apk", apk)
        self.assertEqual(status, 202)
        self.assertEqual(json.loads(body)["status"], "sent")
        packet = self.packet()
        self.assertEqual(packet["action"], 30200)
        item = packet["customPlay"]["playlist"][0]
        self.assertEqual(item["packagename"], "com.example.fixture")
        path = urlsplit(item["url"]).path
        with patch.object(self.projector, "target", "192.0.2.10"):
            self.assertEqual(self.request("GET", path, relay=True)[0], 404)
        self.assertEqual(self.request("HEAD", path, relay=True)[1]["Content-Length"], str(len(apk)))
        status, headers, body = self.request("GET", path, headers={"Range": "bytes=5-24"}, relay=True)
        self.assertEqual((status, headers["Content-Range"], body), (206, f"bytes 5-24/{len(apk)}", apk[5:25]))
        self.assertEqual(self.request("GET", path, relay=True)[-1], apk)
        self.reply(30231, installInfo={"packagename": "com.example.unrelated", "stat": 1})
        self.reply(30231, installInfo={"packagename": "com.example.fixture", "stat": 1})
        with self.projector.state:
            # The listener processes asynchronous reports while the condition is released.
            for _ in range(30):
                if self.projector.job.status == "succeeded":
                    break
                self.projector.state.wait(0.02)
        self.assertEqual(json.loads(self.request("GET", "/api/job")[-1])["job"]["status"], "succeeded")
        self.assertEqual(self.request("GET", path, relay=True)[0], 404)

    def test_split_archive_handoff_orders_base_first_and_reports_result(self):
        archive = io.BytesIO()
        base, split = apk_fixture(), apk_fixture("config.arm64_v8a")
        with zipfile.ZipFile(archive, "w") as zipped:
            zipped.writestr("dir/config.apk", split)
            zipped.writestr("dir/base.apk", base)
            zipped.writestr("metadata.json", "{}")
        status, _, body = self.upload("split", archive.getvalue(), control.SPLIT_MIME)
        self.assertEqual(status, 202)
        self.assertEqual(self.packet(), control.command(7, 1, data=control.HELPER_PACKAGE))
        job = json.loads(body)
        self.assertEqual(json.loads(self.request("GET", "/split/current", relay=True)[-1]), job)
        prefix = f"/split/{job['id']}"
        self.assertEqual(self.request("GET", prefix + "/apk/0", relay=True)[0], 404)
        for phase in ("installing", "confirm", "succeeded"):
            result = json.dumps({"status": phase})
            self.assertEqual(self.request("POST", prefix + "/result", result, relay=True)[0], 200)
            if phase == "installing":
                self.assertEqual(self.request("GET", prefix + "/apk/0", relay=True)[-1], base)
                self.assertEqual(self.request("GET", prefix + "/apk/1", relay=True)[-1], split)
                self.assertEqual(self.request("GET", prefix + "/apk/2", relay=True)[0], 404)
        self.assertEqual(json.loads(self.request("GET", "/api/job")[-1])["job"]["status"], "succeeded")

    def test_upload_validates_split_identity_base_and_duplicates(self):
        base = apk_fixture()
        split = apk_fixture("config.arm64_v8a")
        invalid = [
            (base, apk_fixture("config.arm64_v8a", version=43)),
            (base, apk_fixture("config.arm64_v8a", package="com.example.other")),
            (base, split, split),
            (split, apk_fixture("config.en")),
        ]
        for parts in invalid:
            with self.subTest(parts=len(parts)):
                self.assertEqual(self.upload("split", split_batch(*parts))[0], 400)
        self.assertEqual(self.upload("apk", split)[0], 400)
        self.assertEqual(self.upload("split", b"invalid zip", control.SPLIT_MIME)[0], 400)
        self.assertIsNone(self.projector.view())
        status, _, body = self.upload("split", split_batch(base, split))
        self.assertEqual(status, 202)
        self.assertEqual(self.upload("apk", base)[0], 409)
        job = json.loads(body)
        self.assertEqual(self.request("POST", f"/api/cancel/{job['id']}")[0], 200)
        self.assertEqual(self.upload("apk", base)[0], 202)

    def test_web_rejects_other_origins_and_host_names(self):
        self.assertEqual(self.request("GET", "/")[0], 200)
        self.assertEqual(self.request("GET", "/", headers={"Host": "example.com"})[0], 403)
        self.assertEqual(self.request("POST", "/api/info", headers={"Origin": "https://example.com"})[0], 403)
        self.assertEqual(self.request("POST", "/api/info", headers={"X-Aladdin-Control": ""})[0], 403)


if __name__ == "__main__":
    unittest.main()
