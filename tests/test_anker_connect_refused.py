"""Connection handling for the shared Anker and AlphaESS transport."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

import custom_components.omnibattery.drivers.anker_client as anker_client
from custom_components.omnibattery.drivers.alphaess_client import AlphaEssModbusClient


def _client_factory(connect_result):
    created = []

    def factory(**_kwargs):
        client = MagicMock()
        client.connect = AsyncMock(return_value=connect_result)
        client.close = MagicMock(return_value=None)
        created.append(client)
        return client

    return factory, created


@pytest.mark.parametrize(
    ("client_type", "brand"),
    [(anker_client.AnkerModbusClient, "Anker"), (AlphaEssModbusClient, "AlphaESS")],
)
def test_a_refused_connection_closes_its_client(monkeypatch, caplog, client_type, brand):
    factory, created = _client_factory(False)
    monkeypatch.setattr(anker_client, "AsyncModbusTcpClient", factory)
    client = client_type("1.2.3.4", 502, 1)

    assert asyncio.run(client.async_connect()) is False

    created[0].close.assert_called_once()
    assert client.connected is False
    assert f"{brand} Modbus connect refused 1.2.3.4:502" in caplog.messages


def test_a_successful_connection_keeps_its_client(monkeypatch):
    factory, created = _client_factory(True)
    monkeypatch.setattr(anker_client, "AsyncModbusTcpClient", factory)
    client = anker_client.AnkerModbusClient("1.2.3.4", 502, 1)

    assert asyncio.run(client.async_connect()) is True

    created[0].close.assert_not_called()
