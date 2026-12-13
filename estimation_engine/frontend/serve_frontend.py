"""Serve the local dashboard or the restricted customer workspace."""
from __future__ import annotations

import argparse
import os
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


CUSTOMER_ASSETS = {
    "/knowledge.html",
    "/knowledge.css",
    "/knowledge.js",
    "/customer_api_security.js",
}


def customer_mode_enabled(value: str | None = None) -> bool:
    return str(os.getenv("CUSTOMER_MODE", "false") if value is None else value).strip().lower() in {
        "1", "true", "yes", "on",
    }


def request_action(request_target: str, *, customer_mode: bool) -> str:
    """Return a static-serving action, keeping legacy assets out of customer deployments."""
    if not customer_mode:
        return "serve"
    path = urlsplit(request_target).path or "/"
    if path in {"/", "/index.html"}:
        return "redirect"
    return "serve" if path in CUSTOMER_ASSETS else "not_found"


class BuniveraStaticHandler(SimpleHTTPRequestHandler):
    customer_mode = False

    def _gate(self) -> bool:
        action = request_action(self.path, customer_mode=self.customer_mode)
        if action == "redirect":
            self.send_response(302)
            self.send_header("Location", "/knowledge.html")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return False
        if action == "not_found":
            self.send_error(404, "Not found")
            return False
        return True

    def do_GET(self) -> None:
        if self._gate():
            super().do_GET()

    def do_HEAD(self) -> None:
        if self._gate():
            super().do_HEAD()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8502)
    parser.add_argument("--directory", default=os.path.dirname(__file__))
    args = parser.parse_args()
    BuniveraStaticHandler.customer_mode = customer_mode_enabled()
    handler = partial(BuniveraStaticHandler, directory=args.directory)
    server = ThreadingHTTPServer((args.bind, args.port), handler)
    print(f"Serving Bunivera frontend on {args.bind}:{args.port} (customer_mode={BuniveraStaticHandler.customer_mode})", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
