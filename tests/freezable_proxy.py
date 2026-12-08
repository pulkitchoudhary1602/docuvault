"""A server that can hang, like a container after `docker pause`."""

import socket
import threading


class FreezableProxy:
    """Passes on everything to another server.

    While it's frozen, clients can still connect and send, but never get an answer.
    """

    def __init__(self, target: tuple[str, int]) -> None:
        self.target = target
        self._running = threading.Event()
        self._running.set()
        self._sockets: list[socket.socket] = []
        self._listener = socket.create_server(("127.0.0.1", 0), backlog=500)
        self.port: int = self._listener.getsockname()[1]
        self._start(self._accept)

    def freeze(self) -> None:
        self._running.clear()

    def thaw(self) -> None:
        self._running.set()

    def close(self) -> None:
        self._running.set()
        for sock in (self._listener, *self._sockets):
            sock.close()

    @staticmethod
    def _start(function, *args) -> None:
        threading.Thread(target=function, args=args, daemon=True).start()

    def _accept(self) -> None:
        try:
            while True:
                client, _ = self._listener.accept()
                self._sockets.append(client)
                self._start(self._connect, client)
        except OSError:
            pass  # closed

    def _connect(self, client: socket.socket) -> None:
        self._running.wait()
        try:
            server = socket.create_connection(self.target)
        except OSError:
            client.close()
            return
        self._sockets.append(server)
        self._start(self._copy, client, server)
        self._copy(server, client)

    def _copy(self, source: socket.socket, target: socket.socket) -> None:
        try:
            while data := source.recv(65536):
                self._running.wait()
                target.sendall(data)
        except OSError:
            pass
        finally:
            for sock in (source, target):
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
