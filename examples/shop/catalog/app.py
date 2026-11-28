"""Shop catalog: read products. Standard library only."""
import json, os, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PRODUCTS = {"1": {"id": "1", "name": "Bread", "price": 3.5}, "2": {"id": "2", "name": "Cheese", "price": 6.9}}


def route(path):
    if path == "/health":
        return 200, {"status": "UP", "service": "catalog", "version": os.environ.get("APP_VERSION", "dev")}
    if path == "/products":
        return 200, list(PRODUCTS.values())
    if path.startswith("/products/"):
        p = PRODUCTS.get(path.rsplit("/", 1)[1])
        return (200, p) if p else (404, {"error": "unknown product"})
    return 404, {"error": "not found"}


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        code, body = route(self.path)
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        assert route("/products/1")[1]["name"] == "Bread" and route("/products/9")[0] == 404
        print("selftest ok")
    else:
        ThreadingHTTPServer(("0.0.0.0", 8080), H).serve_forever()
