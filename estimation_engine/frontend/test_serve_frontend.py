from serve_frontend import customer_mode_enabled, request_action
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import urlopen
import pytest


def test_customer_mode_restricts_static_entrypoint_and_assets():
    assert request_action("/", customer_mode=True) == "redirect"
    assert request_action("/index.html", customer_mode=True) == "redirect"
    for path in ("/knowledge.html", "/knowledge.css", "/knowledge.js", "/customer_api_security.js"):
        assert request_action(path, customer_mode=True) == "serve"
    for path in ("/app.js", "/styles.css", "/README.md", "/../bunivera-archive.rar"):
        assert request_action(path, customer_mode=True) == "not_found"


def test_local_mode_keeps_existing_static_app_and_flag_parser():
    assert request_action("/", customer_mode=False) == "serve"
    assert request_action("/app.js", customer_mode=False) == "serve"
    assert customer_mode_enabled("TRUE")
    assert customer_mode_enabled("1")
    assert not customer_mode_enabled("false")


def test_customer_mode_http_server_redirects_root_and_hides_legacy_files(tmp_path):
    import serve_frontend

    (tmp_path / "knowledge.html").write_text("customer workspace", encoding="utf-8")
    (tmp_path / "index.html").write_text("legacy dashboard", encoding="utf-8")
    (tmp_path / "app.js").write_text("legacy client", encoding="utf-8")
    old_mode = serve_frontend.BuniveraStaticHandler.customer_mode
    serve_frontend.BuniveraStaticHandler.customer_mode = True
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(serve_frontend.BuniveraStaticHandler, directory=str(tmp_path)))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        response = urlopen(base + "/")
        assert response.status == 200
        assert response.url.endswith("/knowledge.html")
        assert response.read() == b"customer workspace"
        with pytest.raises(HTTPError) as error:
            urlopen(base + "/app.js")
        assert error.value.code == 404
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        serve_frontend.BuniveraStaticHandler.customer_mode = old_mode
