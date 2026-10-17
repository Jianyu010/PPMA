"""App-owned pairing credential storage; connectors can keep it in the Bridge vault."""

from typing import Any, Protocol


class ConnectionStorage(Protocol):
    """The SDK knows the connection shape, while the hosting App chooses its storage."""

    def read(self) -> dict[str, Any] | None: ...
    def write(self, connection: dict[str, str]) -> None: ...
    def clear(self) -> None: ...
