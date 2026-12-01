#!/usr/bin/python3
import select
import socket
import socketserver
import sys

SOCKET_PATH = '/run/npcore-browsec-proxy/socks5.sock'


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as upstream:
            try:
                upstream.settimeout(3)
                upstream.connect(SOCKET_PATH)
                upstream.settimeout(None)
            except OSError:
                return

            streams = [self.request, upstream]

            while streams:
                try:
                    ready, _, _ = select.select(streams, [], [], 60)
                    if not ready:
                        return

                    for source in ready:
                        target = upstream if source is self.request else self.request
                        data = source.recv(32768)

                        if not data:
                            streams.remove(source)
                            target.shutdown(socket.SHUT_WR)
                        else:
                            target.sendall(data)
                except (OSError, ValueError):
                    return


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 32


with Server(("127.0.0.1", 1086), Handler) as server:
    server.serve_forever()
