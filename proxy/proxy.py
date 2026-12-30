import http.client, socket, socketserver, urllib.parse

ALLOWED = ("deb.debian.org", "security.debian.org", "deb.debian.org")

def allowed(host):
    h = host.split(":", 1)[0].lower().rstrip(".")
    return h in ALLOWED

class Proxy(socketserver.StreamRequestHandler):
    def handle(self):
        line = self.rfile.readline(65536).decode("latin1", "replace")
        if not line:
            return
        method, target, version = line.strip().split(" ", 2)
        headers = {}
        while True:
            raw = self.rfile.readline(65536)
            if raw in (b"\r\n", b"\n", b""):
                break
            k, v = raw.decode("latin1").split(":", 1)
            headers[k.lower()] = v.strip()
        parsed = urllib.parse.urlsplit(target)
        host = parsed.hostname or headers.get("host", "")
        if not allowed(host):
            self.wfile.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return
        port = parsed.port or (443 if method == "CONNECT" else 80)
        if method == "CONNECT":
            self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            with socket.create_connection((host, port), timeout=20) as upstream:
                self.connection.settimeout(20)
                import selectors
                sel = selectors.DefaultSelector()
                sel.register(self.connection, selectors.EVENT_READ)
                sel.register(upstream, selectors.EVENT_READ)
                while True:
                    events = sel.select(20)
                    if not events: break
                    for key, _ in events:
                        data = key.fileobj.recv(65536)
                        if not data: return
                        (upstream if key.fileobj is self.connection else self.connection).sendall(data)
            return
        path = urllib.parse.urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
        conn = http.client.HTTPConnection(host, port, timeout=30)
        clean = {k: v for k, v in headers.items() if k not in ("proxy-connection", "connection")}
        conn.request(method, path, headers=clean)
        res = conn.getresponse()
        body = res.read()
        self.wfile.write(f"HTTP/1.1 {res.status} {res.reason}\r\n".encode())
        self.wfile.write(f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode())
        self.wfile.write(body)

class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True

Server(("0.0.0.0", 3142), Proxy).serve_forever()
