"""Local HTTP server for the probe page that records the request headers the browser sends."""

import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WWW_PATH = Path(__file__).parent / 'www'

ACCEPT_CH = 'Sec-CH-UA-Full-Version-List, Sec-CH-UA-Platform-Version, Sec-CH-UA-Arch, Sec-CH-UA-Bitness, Sec-CH-UA-Model'


class ProbeRequestHandler(SimpleHTTPRequestHandler):
    """Static handler that keeps the headers of every request."""

    def __init__(self, *args, request_log: list[dict], **kwargs):
        self.request_log = request_log
        super().__init__(*args, **kwargs)

    def end_headers(self):
        self.send_header('Cache-Control', 'no-store')
        if self.path.endswith('.html'):
            self.send_header('Accept-CH', ACCEPT_CH)
        super().end_headers()

    def do_GET(self):
        headers: dict[str, str] = {name.lower(): value for name, value in self.headers.items()}
        self.request_log.append({'path': self.path, 'headers': headers})
        super().do_GET()

    def log_message(self, format, *args):
        pass


class ProbeServer:
    """Serve bench/www on 127.0.0.1 with a random port."""

    def __init__(self):
        self.request_log: list[dict] = []
        handler = partial(ProbeRequestHandler, request_log=self.request_log, directory=str(WWW_PATH))
        self.server: ThreadingHTTPServer = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        self.thread: threading.Thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f'http://127.0.0.1:{self.server.server_port}'

    def start(self):
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
