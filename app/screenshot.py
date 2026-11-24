#!/usr/bin/env python3
"""Screenshots of the app through the Chrome DevTools protocol with device-metrics emulation (stdlib only).

Headless Chrome's --window-size will not go below 500 px wide, so phone widths (390, 360) need this.

    python3 app/screenshot.py out.png "http://127.0.0.1:8765/?demo=swing&theme=light" 390 844 [wait_s] [full] [scale]

Environment: SCHEME=light|dark emulates prefers-color-scheme; MOTION=reduce|no-preference (default reduce,
so the ticker tape is still); JS="<expression>" runs after the wait (JSWAIT seconds before the shot);
SLICE=<px> with "full" also writes out_s0.png, out_s1.png ... slices; CDP_PORT (default 9444).
Run the server with --mock-delay 0 for demo pages. Prints {"w", "sw", "y"}: sw > w means a horizontal
scroll.
"""
import base64, json, os, socket, struct, subprocess, sys, tempfile, time, urllib.request

CH = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
PORT = int(os.environ.get("CDP_PORT", "9444"))


class WS:
    def __init__(self, url):
        assert url.startswith("ws://")
        hostport, path = url[5:].split("/", 1)
        host, port = hostport.split(":")
        self.s = socket.create_connection((host, int(port)), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        req = ("GET /%s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (path, hostport, key))
        self.s.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.s.recv(4096)
        self.rest = buf.split(b"\r\n\r\n", 1)[1]
        self.id = 0

    def _recv_exact(self, n):
        while len(self.rest) < n:
            chunk = self.s.recv(1 << 20)
            if not chunk:
                raise EOFError
            self.rest += chunk
        out, self.rest = self.rest[:n], self.rest[n:]
        return out

    def send(self, obj):
        data = json.dumps(obj).encode()
        hdr = bytearray([0x81])
        n = len(data)
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126); hdr += struct.pack(">H", n)
        else:
            hdr.append(0x80 | 127); hdr += struct.pack(">Q", n)
        mask = os.urandom(4)
        hdr += mask
        self.s.sendall(bytes(hdr) + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self):
        msg = b""
        while True:
            b1, b2 = self._recv_exact(2)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._recv_exact(8))[0]
            msg += self._recv_exact(n)
            if b1 & 0x80:
                return json.loads(msg)

    def call(self, method, **params):
        self.id += 1
        mid = self.id
        self.send({"id": mid, "method": method, "params": params})
        while True:
            m = self.recv()
            if m.get("id") == mid:
                if "error" in m:
                    raise RuntimeError(m["error"])
                return m.get("result", {})


def main():
    out, url, w, hgt = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
    wait = float(sys.argv[5]) if len(sys.argv) > 5 else 6
    full = len(sys.argv) > 6 and sys.argv[6] == "full"
    scale = float(sys.argv[7]) if len(sys.argv) > 7 else 1
    proc = subprocess.Popen([CH, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--remote-debugging-port=%d" % PORT,
                             "--user-data-dir=" + os.environ.get("CDP_PROFILE", os.path.join(tempfile.gettempdir(), "nsetrader-cdp-profile")), "--no-first-run", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                tabs = json.loads(urllib.request.urlopen("http://127.0.0.1:%d/json/list" % PORT, timeout=2).read())
                pages = [t for t in tabs if t.get("type") == "page"]
                if pages:
                    break
            except Exception:
                pass
            time.sleep(0.2)
        ws = WS(pages[0]["webSocketDebuggerUrl"])
        ws.call("Emulation.setDeviceMetricsOverride", width=w, height=hgt, deviceScaleFactor=scale, mobile=w < 600)
        feats = [{"name": "prefers-reduced-motion", "value": os.environ.get("MOTION", "reduce")}]
        if os.environ.get("SCHEME"):
            feats.append({"name": "prefers-color-scheme", "value": os.environ["SCHEME"]})
        ws.call("Emulation.setEmulatedMedia", features=feats)
        ws.call("Page.enable")
        ws.call("Page.navigate", url=url)
        time.sleep(wait)
        if os.environ.get("JS"):
            r = ws.call("Runtime.evaluate", expression=os.environ["JS"], returnByValue=True, awaitPromise=True)
            print("js:", r.get("result", {}).get("value"))
            time.sleep(float(os.environ.get("JSWAIT", "2")))
        height = hgt
        if full:
            r = ws.call("Runtime.evaluate", expression="Math.max(document.documentElement.scrollHeight, document.body.scrollHeight)", returnByValue=True)
            height = int(r["result"]["value"])
            ws.call("Emulation.setDeviceMetricsOverride", width=w, height=height, deviceScaleFactor=scale, mobile=w < 600)
            time.sleep(1.0)
        r = ws.call("Runtime.evaluate", expression="JSON.stringify({w: innerWidth, sw: document.documentElement.scrollWidth, y: scrollY})", returnByValue=True)
        print(r["result"]["value"])
        shot = ws.call("Page.captureScreenshot", format="png")
        with open(out, "wb") as f:
            f.write(base64.b64decode(shot["data"]))
        if full and os.environ.get("SLICE"):
            step = int(os.environ["SLICE"])
            k = 0
            for y in range(0, height, step):
                hh = min(step, height - y)
                part = ws.call("Page.captureScreenshot", format="png", captureBeyondViewport=True,
                               clip={"x": 0, "y": y, "width": w, "height": hh, "scale": 1})
                with open(out.replace(".png", "_s%d.png" % k), "wb") as f:
                    f.write(base64.b64decode(part["data"]))
                k += 1
            print("slices", k)
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    main()
