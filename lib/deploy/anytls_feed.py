"""Single private feed for the local 3x-ui subscription server."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets


class Feed(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(3)

    def log_message(self, *args):
        pass  # Never log the private path.

    def do_GET(self):
        if not secrets.compare_digest(self.path.encode(), self.server.path):
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(self.server.body)))
        self.end_headers()
        self.wfile.write(self.server.body)


def server(feed):
    http = HTTPServer(("127.0.0.1", feed["port"]), Feed)
    http.path = ("/" + feed["token"]).encode()
    http.body = (feed["uri"] + "\n").encode()
    return http


if __name__ == "__main__":
    data = json.loads((Path(os.environ["CREDENTIALS_DIRECTORY"]) / "feed").read_text())
    with server(data) as http:
        http.serve_forever()
