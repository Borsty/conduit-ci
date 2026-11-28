"""Shop-Warenkorb: Positionen anlegen und lesen (im Speicher). Nur Standardbibliothek."""
import json, os, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CARTS, LOCK = {}, threading.Lock()


def handle(method, path, body):
    if path == "/health":
        return 200, {"status": "UP", "service": "cart", "version": os.environ.get("APP_VERSION", "dev")}
    parts = path.strip("/").split("/")
    if len(parts) == 2 and parts[0] == "carts":
        with LOCK:
            cart = CARTS.setdefault(parts[1], [])
            if method == "POST":
                if not body.get("product") or int(body.get("qty", 0)) < 1:
                    return 400, {"error": "product und qty >= 1 nötig"}
                cart.append({"product": str(body["product"]), "qty": int(body["qty"])})
                return 201, {"id": parts[1], "items": len(cart)}
            return 200, {"id": parts[1], "items": len(cart), "lines": cart}
    return 404, {"error": "nicht gefunden"}


class H(BaseHTTPRequestHandler):
    def _go(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            body = {}
        code, out = handle(self.command, self.path, body)
        data = json.dumps(out).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _go


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        assert handle("POST", "/carts/t", {"product": "1", "qty": 2})[0] == 201
        assert handle("POST", "/carts/t", {"product": "1", "qty": 0})[0] == 400
        assert handle("GET", "/carts/t", {})[1]["items"] == 1
        print("selftest ok")
    else:
        ThreadingHTTPServer(("0.0.0.0", 8080), H).serve_forever()
