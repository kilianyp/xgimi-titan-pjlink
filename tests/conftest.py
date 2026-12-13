"""Home Assistant fixtures and a real TCP PJLink simulator."""

import asyncio
from collections.abc import AsyncIterator, Callable
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.xgimi_titan_pjlink.const import DOMAIN
from custom_components.xgimi_titan_pjlink.pjlink import PJLinkClient, PowerState


@pytest.fixture(autouse=True)
def custom_integrations(enable_custom_integrations):
    """Allow Home Assistant to load the custom component."""
    yield


@pytest.fixture
def mock_client():
    """Replace the network client for Home Assistant integration tests."""
    client = AsyncMock(spec=PJLinkClient)
    client.get_power.return_value = PowerState.STANDBY
    with (
        patch("custom_components.xgimi_titan_pjlink.PJLinkClient", return_value=client),
        patch(
            "custom_components.xgimi_titan_pjlink.config_flow.PJLinkClient",
            return_value=client,
        ),
    ):
        yield client


@pytest.fixture
def config_entry(hass):
    """A configured projector with the same data produced by the UI."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Titan Noir Max",
        data={
            "name": "Titan Noir Max",
            "host": "192.0.2.10",
            "port": 4352,
            "scan_interval": 10,
        },
    )
    entry.add_to_hass(hass)
    return entry


class SimulatedProjector:
    """A local projector that speaks only PJLink power commands."""

    def __init__(
        self,
        *,
        state: PowerState = PowerState.STANDBY,
        greeting: bytes = b"PJLINK 0\r",
        response: bytes | None = None,
        fragmented: bool = False,
        hang_greeting: bool = False,
        hang_response: bool = False,
        reply_gate: asyncio.Event | None = None,
    ) -> None:
        self.state = state
        self.greeting = greeting
        self.response = response
        self.fragmented = fragmented
        self.hang_greeting = hang_greeting
        self.hang_response = hang_response
        self.reply_gate = reply_gate
        self.commands: list[bytes] = []
        self.command_received = asyncio.Event()
        self.writers: set[asyncio.StreamWriter] = set()
        self.tasks: set[asyncio.Task] = set()

    async def start(self, port: int = 0) -> None:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", port)
        self.port = self.server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        self.server.close()
        await self.server.wait_closed()
        for writer in self.writers:
            writer.close()
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _write(self, writer: asyncio.StreamWriter, frame: bytes) -> None:
        if self.fragmented:
            for byte in frame:
                writer.write(bytes([byte]))
                await writer.drain()
                await asyncio.sleep(0)
        else:
            writer.write(frame)
            await writer.drain()

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        self.tasks.add(task)
        self.writers.add(writer)
        try:
            if self.hang_greeting:
                await reader.read()
                return
            await self._write(writer, self.greeting)
            command = await reader.readuntil(b"\r")
            self.commands.append(command)
            self.command_received.set()
            if self.hang_response:
                await reader.read()
                return
            if self.reply_gate is not None:
                await self.reply_gate.wait()
            if self.response is not None:
                response = self.response
            elif command == b"%1POWR ?\r":
                response = f"%1POWR={int(self.state)}\r".encode("ascii")
            elif command in (b"%1POWR 1\r", b"%1POWR 0\r"):
                self.state = (
                    PowerState.RUNNING
                    if command == b"%1POWR 1\r"
                    else PowerState.STANDBY
                )
                response = b"%1POWR=OK\r"
            else:
                raise AssertionError(f"Unexpected command: {command!r}")
            await self._write(writer, response)
            await reader.read()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()
            await writer.wait_closed()
            self.writers.discard(writer)
            self.tasks.discard(task)


@pytest.fixture
async def projector_server(socket_enabled) -> AsyncIterator[Callable]:
    """Create and clean up loopback TCP projectors."""
    projectors = []

    async def create(**kwargs) -> SimulatedProjector:
        projector = SimulatedProjector(**kwargs)
        await projector.start()
        projectors.append(projector)
        return projector

    yield create
    for projector in projectors:
        await projector.close()
