"""Exercise the wire protocol against an asyncio TCP server."""

import asyncio
from unittest.mock import patch

import pytest

from custom_components.xgimi_titan_pjlink.pjlink import (
    AuthenticationRequired,
    PJLinkClient,
    PJLinkCommandError,
    PJLinkConnectionError,
    PJLinkProtocolError,
    PowerState,
)


@pytest.mark.parametrize(
    ("power", "is_on", "transitioning"),
    [(0, False, False), (1, True, False), (2, False, True), (3, True, True)],
)
async def test_power_states(projector_server, power, is_on, transitioning):
    projector = await projector_server(state=PowerState(power), fragmented=True)
    state = await PJLinkClient("127.0.0.1", projector.port).get_power()
    assert state == power
    assert state.is_on is is_on
    assert state.is_transitioning is transitioning
    assert projector.commands == [b"%1POWR ?\r"]


async def test_power_cycle_uses_only_powr(projector_server):
    projector = await projector_server()
    client = PJLinkClient("127.0.0.1", projector.port)
    await client.set_power(True)
    assert await client.get_power() == PowerState.RUNNING
    await client.set_power(False)
    assert await client.get_power() == PowerState.STANDBY
    assert projector.commands == [
        b"%1POWR 1\r",
        b"%1POWR ?\r",
        b"%1POWR 0\r",
        b"%1POWR ?\r",
    ]


async def test_authentication_required_sends_no_command(projector_server):
    projector = await projector_server(greeting=b"PJLINK 1 1234abcd\r")
    with pytest.raises(AuthenticationRequired, match="authentication is required"):
        await PJLinkClient("127.0.0.1", projector.port).get_power()
    assert not projector.commands


@pytest.mark.parametrize("code", ["ERR1", "ERR2", "ERR3", "ERR4"])
@pytest.mark.parametrize("operation", ["get", "set"])
async def test_command_errors(projector_server, code, operation):
    projector = await projector_server(response=f"%1POWR={code}\r".encode())
    client = PJLinkClient("127.0.0.1", projector.port)
    with pytest.raises(PJLinkCommandError) as raised:
        if operation == "get":
            await client.get_power()
        else:
            await client.set_power(True)
    assert raised.value.code == code


@pytest.mark.parametrize(
    "response",
    [
        b"%1INST=31\r",
        b"%2POWR=1\r",
        b"%1POWR=4\r",
        b"%1POWR=OK\r",
        b"%1POWR=01\r",
        b"%1POWR=\xff\r",
        b"%1POWR=\r",
        b"x" * 256 + b"\r",
    ],
)
async def test_invalid_responses(projector_server, response):
    projector = await projector_server(response=response)
    with pytest.raises(PJLinkProtocolError):
        await PJLinkClient("127.0.0.1", projector.port).get_power()


async def test_invalid_acknowledgement(projector_server):
    projector = await projector_server(response=b"%1POWR=1\r")
    with pytest.raises(PJLinkProtocolError, match="acknowledgement"):
        await PJLinkClient("127.0.0.1", projector.port).set_power(True)


@pytest.mark.parametrize("greeting", [b"garbage\r", b"PJLINK 2\r"])
async def test_invalid_greeting(projector_server, greeting):
    projector = await projector_server(greeting=greeting)
    with pytest.raises(PJLinkProtocolError, match="greeting"):
        await PJLinkClient("127.0.0.1", projector.port).get_power()
    assert not projector.commands


@pytest.mark.parametrize("phase", ["greeting", "response"])
async def test_timeouts_and_recovery(projector_server, phase):
    projector = await projector_server(**{f"hang_{phase}": True})
    client = PJLinkClient("127.0.0.1", projector.port, timeout=0.05)
    with pytest.raises(PJLinkConnectionError):
        await client.get_power()
    projector.hang_greeting = projector.hang_response = False
    assert await client.get_power() == PowerState.STANDBY


async def test_incomplete_frame(projector_server):
    projector = await projector_server()

    async def close_early(reader, writer):
        writer.write(b"PJLINK")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    projector.server.close()
    await projector.server.wait_closed()
    projector.server = await asyncio.start_server(close_early, "127.0.0.1", 0)
    port = projector.server.sockets[0].getsockname()[1]
    with pytest.raises(PJLinkProtocolError, match="incomplete"):
        await PJLinkClient("127.0.0.1", port).get_power()


async def test_connection_refused(projector_server):
    projector = await projector_server()
    projector.server.close()
    await projector.server.wait_closed()
    with pytest.raises(PJLinkConnectionError):
        await PJLinkClient("127.0.0.1", projector.port).get_power()


async def test_connection_timeout():
    async def slow_connect(*args, **kwargs):
        await asyncio.Event().wait()

    with patch("asyncio.open_connection", side_effect=slow_connect):
        with pytest.raises(PJLinkConnectionError):
            await PJLinkClient("127.0.0.1", timeout=0.01).get_power()


async def test_requests_are_serialized(projector_server):
    gate = asyncio.Event()
    projector = await projector_server(reply_gate=gate)
    client = PJLinkClient("127.0.0.1", projector.port)
    first = asyncio.create_task(client.get_power())
    await projector.command_received.wait()
    second = asyncio.create_task(client.set_power(True))
    await asyncio.sleep(0)
    assert projector.commands == [b"%1POWR ?\r"]
    assert len(projector.writers) == 1
    gate.set()
    assert await first == PowerState.STANDBY
    await second
    assert projector.commands == [b"%1POWR ?\r", b"%1POWR 1\r"]


async def test_cancellation_releases_socket_and_lock(projector_server):
    projector = await projector_server(hang_response=True)
    client = PJLinkClient("127.0.0.1", projector.port)
    task = asyncio.create_task(client.get_power())
    await projector.command_received.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    projector.hang_response = False
    assert await client.get_power() == PowerState.STANDBY
