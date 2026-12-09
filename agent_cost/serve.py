import functools
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from . import paths
from .console import use_utf8

DEFAULT_PORT = 8765


def server(port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(paths.report_dir()))
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


def main() -> None:
    use_utf8()
    port = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PORT
    paths.report_dir().mkdir(parents=True, exist_ok=True)
    with server(port) as httpd:
        print(f"report: http://127.0.0.1:{port}/report.html ({paths.report_dir()})", flush=True)
        httpd.serve_forever()


if __name__ == "__main__":
    main()
