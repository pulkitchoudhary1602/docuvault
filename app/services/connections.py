import asyncio
import uuid

from fastapi import WebSocket, status

MAX_CONNECTIONS_PER_USER = 5


class ConnectionManager:
    """Keeps track of the open WebSockets of each user, in this process."""

    def __init__(self) -> None:
        self._connections: dict[uuid.UUID, set[WebSocket]] = {}

    def add(self, user_id: uuid.UUID, websocket: WebSocket) -> bool:
        """Register a connection. Returns False if the user has too many."""
        connections = self._connections.setdefault(user_id, set())
        if len(connections) >= MAX_CONNECTIONS_PER_USER:
            return False
        connections.add(websocket)
        return True

    def remove(self, user_id: uuid.UUID, websocket: WebSocket) -> None:
        connections = self._connections.get(user_id, set())
        connections.discard(websocket)
        if not connections:
            self._connections.pop(user_id, None)

    def count(self, user_id: uuid.UUID) -> int:
        return len(self._connections.get(user_id, ()))

    def total(self) -> int:
        # list(): the event loop may add connections while another thread counts.
        return sum(len(group) for group in list(self._connections.values()))

    async def close_all(self) -> None:
        """Close every connection, for when the server shuts down."""
        websockets = [ws for group in self._connections.values() for ws in group]
        await asyncio.gather(
            *(
                ws.close(status.WS_1001_GOING_AWAY, "Server is shutting down")
                for ws in websockets
            ),
            return_exceptions=True,  # some may be closed already
        )


manager = ConnectionManager()
