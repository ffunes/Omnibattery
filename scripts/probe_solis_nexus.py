#!/usr/bin/env python3
"""Read-only Modbus probe for a Solis S6-EH3P10K-H-ZP / Zonneplan Nexus.

This script NEVER writes Modbus registers. Run it from a host/container that can
reach the inverter on TCP port 502. Requires pymodbus >= 3.8.
"""
from __future__ import annotations

import argparse
import asyncio
import inspect
import sys

from pymodbus.client import AsyncModbusTcpClient


REGISTERS = (
    ("battery_voltage", 33133, 1, 0.1, "V"),
    ("battery_current", 33134, 1, 0.1, "A"),
    ("battery_current_direction", 33135, 1, 1.0, ""),
    ("battery_soc", 33139, 1, 1.0, "%"),
    ("battery_power", 33149, 2, 1.0, "W"),
    ("inverting_rectifying_power", 33157, 1, 10.0, "W"),
)


def unit_kwarg(client) -> str:
    """Handle pymodbus' slave -> device_id keyword rename."""
    try:
        params = inspect.signature(client.read_holding_registers).parameters
        if "device_id" in params:
            return "device_id"
    except (TypeError, ValueError):
        pass
    return "slave"


def decode_u32(words: list[int]) -> int:
    return (words[0] << 16) | words[1]


def decode_i16(word: int) -> int:
    return word - 0x10000 if word & 0x8000 else word


async def read_one(client, address: int, count: int, unit_arg: str, unit_id: int):
    """Try holding registers first, then input registers; read only."""
    kwargs = {unit_arg: unit_id}
    for kind, method_name in (
        ("holding", "read_holding_registers"),
        ("input", "read_input_registers"),
    ):
        method = getattr(client, method_name)
        try:
            response = await method(address=address, count=count, **kwargs)
            if response is not None and not response.isError():
                words = getattr(response, "registers", None)
                if words is not None and len(words) >= count:
                    return kind, list(words[:count]), None
            error = str(response)
        except Exception as exc:  # noqa: BLE001 - diagnostic script
            error = f"{type(exc).__name__}: {exc}"
    return None, None, error


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="192.168.1.117")
    parser.add_argument("--port", type=int, default=502)
    parser.add_argument("--unit", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=3.0)
    args = parser.parse_args()

    client = AsyncModbusTcpClient(
        host=args.host,
        port=args.port,
        timeout=args.timeout,
        retries=0,
        reconnect_delay=0,
        reconnect_delay_max=0,
    )
    try:
        print(f"Connecting read-only to {args.host}:{args.port}, unit ID {args.unit}...")
        if not await client.connect():
            print("ERROR: TCP/Modbus connection failed.")
            return 2

        unit_arg = unit_kwarg(client)
        results: dict[str, int | float] = {}
        for name, address, count, scale, unit in REGISTERS:
            kind, words, error = await read_one(
                client, address, count, unit_arg, args.unit
            )
            if words is None:
                print(f"{name:30} register {address}: READ FAILED ({error})")
                continue

            if name == "battery_current":
                raw = decode_i16(words[0])
            elif name == "battery_power":
                raw = decode_u32(words)
            else:
                raw = words[0]

            value = raw * scale
            results[name] = value
            suffix = f" {unit}" if unit else ""
            print(
                f"{name:30} register {address} ({kind:7}) "
                f"raw={words!s:18} value={value}{suffix}"
            )

        direction = results.get("battery_current_direction")
        power = results.get("battery_power")
        if direction is not None:
            print(f"Direction interpretation: {int(direction)} "
                  f"({'charging' if int(direction) == 0 else 'discharging' if int(direction) == 1 else 'unknown'})")
        if power is not None and direction in (0, 1):
            # Omnibattery convention: positive = charging, negative = discharging.
            net_power = int(power) if int(direction) == 0 else -int(power)
            print(f"Omnibattery-normalized battery power: {net_power} W")

        successful = sum(1 for name, *_ in REGISTERS if name in results)
        print(f"\nRead-only probe complete: {successful}/{len(REGISTERS)} registers/groups read.")
        if successful == 0:
            return 3
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("Interrupted.")
        raise SystemExit(130)
