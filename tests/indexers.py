"""Local HTTP fixtures for Comet's two indexer protocols, only in tests."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


def serve_indexers(file, btih):
    calls = set()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            path = urlsplit(self.path).path
            if path.endswith("/torznab/api"):
                self.reply(
                    b'<indexers><indexer id="authorized"><title>Local</title></indexer></indexers>',
                    "application/xml",
                )
                return
            if path == "/api/v2.0/indexers/all/results":
                calls.add("jackett")
                data = {
                    "Results": [
                        dict(
                            Details="local",
                            Title=file.name,
                            Seeders=1,
                            Size=file.stat().st_size,
                            Tracker="Local",
                            InfoHash=btih,
                        )
                    ]
                }
            elif path == "/api/v1/indexer":
                data = [dict(name="Local", id=1, enable=True, protocol="torrent")]
            elif path == "/api/v1/indexerstatus":
                data = []
            elif path == "/api/v1/search":
                calls.add("prowlarr")
                data = [
                    dict(
                        infoUrl="local",
                        title=file.name,
                        seeders=1,
                        size=file.stat().st_size,
                        indexer="Local",
                        infoHash=btih,
                    )
                ]
            else:
                self.send_error(404)
                return
            self.reply(json.dumps(data).encode(), "application/json")

        def reply(self, body, content_type):
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    service = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=service.serve_forever, daemon=True).start()
    return service, calls
