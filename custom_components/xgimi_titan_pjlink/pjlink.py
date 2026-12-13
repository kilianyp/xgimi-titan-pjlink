"""Small, dependency-free PJLink power client.

Each request opens a fresh connection. Only POWR is supported; notably, input
discovery (INST) is never sent. All frames are terminated by a carriage return.
"""

import asyncio
from enum import IntEnum

from .const import DEFAULT_PORT, REQUEST_TIMEOUT

_FRAME_LIMIT = 128
_COMMAND_ERRORS = {
    "ERR1": "Power command is not supported",
    "ERR2": "Power command parameter is invalid",
    "ERR3": "Projector cannot accept the command in its current state",
    "ERR4": "Projector reported a device failure",
}


class PJLinkError(Exception):
    """Base error for PJLink requests."""


class PJLinkConnectionError(PJLinkError):
    """The projector could not be reached within the request timeout."""


class PJLinkProtocolError(PJLinkError):
    """The projector returned an invalid or incomplete frame."""


class AuthenticationRequired(PJLinkError):
    """The projector requires PJLink authentication, which is not supported."""


class PJLinkCommandError(PJLinkError):
    """The projector rejected a validly framed command."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f"{_COMMAND_ERRORS[code]} ({code})")


class PowerState(IntEnum):
    """The four power states defined by PJLink Class 1."""

    STANDBY = 0
    RUNNING = 1
    COOLING = 2
    WARMING = 3

    @property
    def is_on(self) -> bool:
        """Map running and warming up to an on switch."""
        return self in (PowerState.RUNNING, PowerState.WARMING)

    @property
    def is_transitioning(self) -> bool:
        """Return whether the projector is starting up or shutting down."""
        return self in (PowerState.COOLING, PowerState.WARMING)


class PJLinkClient:
    """Serialize power requests to one unauthenticated PJLink endpoint."""

    def __init__(
        self,
        host: str,
        port: int = DEFAULT_PORT,
        *,
        timeout: float = REQUEST_TIMEOUT,
    ) -> None:
        self._host = host
        self._port = port
        self._timeout = timeout
        self._lock = asyncio.Lock()

    async def get_power(self) -> PowerState:
        """Read and validate the actual power state."""
        response = await self._request("?")
        if response not in ("0", "1", "2", "3"):
            raise PJLinkProtocolError(f"Invalid power state: {response!r}")
        return PowerState(int(response))

    async def set_power(self, on: bool) -> None:
        """Request a power change without assuming that it has completed."""
        response = await self._request("1" if on else "0")
        if response != "OK":
            raise PJLinkProtocolError(f"Invalid power acknowledgement: {response!r}")

    async def _request(self, parameter: str) -> str:
        """Connect, consume the greeting, exchange one command, and disconnect."""
        async with self._lock:
            writer: asyncio.StreamWriter | None = None
            try:
                async with asyncio.timeout(self._timeout):
                    reader, writer = await asyncio.open_connection(
                        self._host, self._port, limit=_FRAME_LIMIT
                    )
                    greeting = await reader.readuntil(b"\r")
                    if greeting.startswith(b"PJLINK 1 "):
                        raise AuthenticationRequired(
                            "PJLink authentication is required. Disable PJLink "
                            "authentication on the projector to use this integration."
                        )
                    if greeting != b"PJLINK 0\r":
                        raise PJLinkProtocolError(
                            f"Invalid PJLink greeting: {greeting!r}"
                        )

                    writer.write(f"%1POWR {parameter}\r".encode("ascii"))
                    await writer.drain()
                    frame = await reader.readuntil(b"\r")
                    response = frame.decode("ascii")
                    if not response.startswith("%1POWR="):
                        raise PJLinkProtocolError(
                            f"Unexpected PJLink response: {response!r}"
                        )
                    value = response[len("%1POWR=") : -1]
                    if value in _COMMAND_ERRORS:
                        raise PJLinkCommandError(value)
                    return value
            except (TimeoutError, OSError) as err:
                raise PJLinkConnectionError(
                    f"Cannot communicate with {self._host}:{self._port}: {err}"
                ) from err
            except (
                asyncio.IncompleteReadError,
                asyncio.LimitOverrunError,
                UnicodeDecodeError,
            ) as err:
                raise PJLinkProtocolError("Invalid or incomplete PJLink frame") from err
            finally:
                if writer is not None:
                    writer.close()
                    # Bound cleanup independently so it cannot hang on a dead peer.
                    try:
                        async with asyncio.timeout(self._timeout):
                            await writer.wait_closed()
                    except (TimeoutError, OSError):
                        pass
