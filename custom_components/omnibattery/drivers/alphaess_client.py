"""Async Modbus TCP client for AlphaESS (and rebranded Zinvolt) storage systems.

AlphaESS exposes everything as holding registers (FC03) and takes control
commands as one multi-register write (FC16) to the dispatch block. The
transport, pacing and pymodbus-version handling are identical to the Anker
client, so this subclasses it and only adds a generic multi-register write.

Field notes (SMILE-class unit, firmware V1.04.030):
  * The device accepts a single Modbus TCP client. A second client is refused.
  * Rapid connect/disconnect cycles are answered with "connection refused" for
    a while, so the coordinator's persistent connection is the right model.
"""

from __future__ import annotations

import asyncio
import logging

from pymodbus.exceptions import ConnectionException, ModbusIOException

from .anker_client import AnkerModbusClient

_LOGGER = logging.getLogger(__name__)


class AlphaEssModbusClient(AnkerModbusClient):
    """Thin async Modbus TCP transport for AlphaESS devices."""

    _brand = "AlphaESS"

    async def async_write_registers(self, address: int, values: list[int]) -> bool:
        """FC16: write consecutive uint16 holding registers in one request."""
        if self._client is None or not self.connected:
            return False
        words = [int(v) & 0xFFFF for v in values]
        kwargs = {self._slave_kwarg: self.unit_id}
        try:
            try:
                result = await asyncio.wait_for(
                    self._client.write_registers(address=address, values=words, **kwargs),
                    timeout=self._timeout,
                )
            finally:
                await self._pace()
            return not result.isError()
        except (ConnectionException, ModbusIOException, asyncio.TimeoutError):
            if not self._is_shutting_down:
                _LOGGER.debug(
                    "AlphaESS Modbus connection error writing %d registers at 0x%04X",
                    len(words), address,
                )
            return False
        except Exception as err:  # noqa: BLE001 - mirror the Anker client
            if not self._is_shutting_down:
                _LOGGER.exception("AlphaESS Modbus exception writing at 0x%04X: %s", address, err)
            return False
