"""Omnibattery as a home CSMS: an OCPP 1.6J WebSocket listener (plan phase 7).

Runs on HA's own aiohttp, on a separate port (default 9000): chargers carry no
HA token, so HA's authenticated WebSocket cannot be reused. Only configured
charge point ids are accepted; an optional per-charger secret is checked as
HTTP Basic auth (constant-time). A busy port disables OCPP only and raises a
Repair; the batteries keep running. The ids of the stations it refuses are
kept for a while, so the setup form can offer them instead of asking for one.
"""
from __future__ import annotations

import base64
import hmac
import logging
import re
from datetime import datetime, timedelta
from typing import Any

from aiohttp import WSMsgType, web
from homeassistant.util import dt as dt_util

from .ocpp16 import Ocpp16ChargerDriver, Ocpp16Station, StationState

_LOGGER = logging.getLogger(__name__)

DEFAULT_PORT = 9000
SUBPROTOCOL = "ocpp1.6"
MAX_FRAME = 64 * 1024
UNKNOWN_KEPT = 20      # refused ids remembered; the oldest goes first
UNKNOWN_OFFER_S = 600  # how long the setup form offers one
# What a form may show: the id comes from whoever reaches the port.
_OFFERABLE_ID = re.compile(r"[A-Za-z0-9._:*=+|@#-]{1,48}")


class _WsAdapter:
    """The ``send``/``recv`` connection the ``ocpp`` library expects."""

    def __init__(self, ws: web.WebSocketResponse) -> None:
        self._ws = ws

    async def send(self, message: str) -> None:
        await self._ws.send_str(message)

    async def recv(self) -> str:
        msg = await self._ws.receive()
        if msg.type == WSMsgType.TEXT:
            return msg.data
        raise ConnectionError(f"websocket {msg.type.name.lower()}")


class OcppServer:
    def __init__(self, hass, port: int = DEFAULT_PORT, host: str = "0.0.0.0") -> None:
        self.hass = hass
        self.port = port
        self.host = host
        self.allowed: dict[str, dict] = {}       # cp_id -> charger cfg
        self.stations: dict[str, Ocpp16Station] = {}
        self.controlled: dict[str, bool] = {}    # cp_id -> Omnibattery control on
        self._states: dict[str, StationState] = {}
        self._drivers: list[Ocpp16ChargerDriver] = []
        self._runner: web.AppRunner | None = None
        self._refused: set[str] = set()
        self.unknown: dict[str, datetime] = {}   # refused cp_id -> its last call, oldest first
        self.error: str | None = None

    def state(self, cp_id: str) -> StationState:
        return self._states.setdefault(cp_id, StationState())

    def seen_unknown(self) -> list[str]:
        """Ids of the stations refused lately and still not set up, the latest first."""
        limit = dt_util.utcnow() - timedelta(seconds=UNKNOWN_OFFER_S)
        return [
            cp_id for cp_id, when in reversed(self.unknown.items())
            if when >= limit and cp_id not in self.allowed and _OFFERABLE_ID.fullmatch(cp_id)
        ]

    async def async_start(self) -> bool:
        app = web.Application()
        app.router.add_get("/{path:.*}", self._handle)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            await web.TCPSite(runner, self.host, self.port).start()
        except OSError as err:
            await runner.cleanup()
            self.error = str(err)
            _LOGGER.error("OCPP server cannot listen on port %s: %s", self.port, err)
            return False
        self._runner = runner
        self.error = None
        return True

    async def async_stop(self) -> None:
        for station in list(self.stations.values()):
            ws = getattr(station._connection, "_ws", None)
            if ws is not None:
                await ws.close()
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    def driver(self, cfg: dict) -> Ocpp16ChargerDriver:
        self.allowed[str(cfg["charge_point_id"])] = cfg
        # Known before the first control cycle, so a charger that connects
        # first is not treated as monitored (maximum default, session started).
        self.controlled.setdefault(str(cfg["charge_point_id"]), bool(cfg.get("control_enabled")))
        driver = Ocpp16ChargerDriver(self, cfg)
        self._drivers.append(driver)
        return driver

    async def release(self, driver: Ocpp16ChargerDriver) -> None:
        if driver in self._drivers:
            self._drivers.remove(driver)
        if not self._drivers:
            await self.async_stop()

    def _authorized(self, request: web.Request, cfg: dict) -> bool:
        secret = cfg.get("auth_secret")
        if not secret:
            return True
        header = request.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        try:
            user, _, password = base64.b64decode(header[6:]).decode().partition(":")
        except (ValueError, UnicodeDecodeError):
            return False
        return hmac.compare_digest(password.encode(), str(secret).encode()) and hmac.compare_digest(
            user.encode(), str(cfg["charge_point_id"]).encode()
        )

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        # The id is the last segment: a V2C Trydan forces a trailing "/" on the URL (GET //<id>).
        cp_id = request.match_info["path"].rstrip("/").rpartition("/")[2]
        cfg = self.allowed.get(cp_id)
        if cfg is None:
            # Unknown station: no entity, no session (never log its headers).
            if cp_id not in self._refused and len(self._refused) < 20:
                self._refused.add(cp_id)  # once each: chargers retry for ever
                _LOGGER.warning("OCPP: refused a charger with the unknown ID %r (path %r)",
                                cp_id, request.path)
            self.unknown.pop(cp_id, None)  # back in at the end: the dict runs oldest first
            if len(self.unknown) >= UNKNOWN_KEPT:
                self.unknown.pop(next(iter(self.unknown)))
            self.unknown[cp_id] = dt_util.utcnow()
            return web.Response(status=404)
        if not self._authorized(request, cfg):
            return web.Response(status=401, headers={"WWW-Authenticate": 'Basic realm="ocpp"'})
        requested = [p.strip() for p in request.headers.get("Sec-WebSocket-Protocol", "").split(",")]
        if SUBPROTOCOL not in requested:
            return web.Response(status=400, text="ocpp1.6 subprotocol required")
        ws = web.WebSocketResponse(protocols=(SUBPROTOCOL,), max_msg_size=MAX_FRAME, heartbeat=None)
        await ws.prepare(request)

        previous = self.stations.get(cp_id)
        if previous is not None:  # a reconnect replaces the stale session
            old_ws = getattr(previous._connection, "_ws", None)
            if old_ws is not None:
                await old_ws.close()
        state = self.state(cp_id)
        station = Ocpp16Station(
            cp_id, _WsAdapter(ws), state, float(cfg.get("safe_current_a", 6)),
            controlled=lambda: self.controlled.get(cp_id, False),
            max_current_a=float(cfg.get("max_current_a", 16)),
        )
        self.stations[cp_id] = station
        state.connected = True
        station._spawn(station.request_status())
        # A reconnect without BootNotification: bring our default in line.
        station._spawn(station.sync_default())
        _LOGGER.info("OCPP charge point connected")
        try:
            await station.start()
        except Exception as err:  # noqa: BLE001 - any close ends the session
            _LOGGER.debug("OCPP session ended: %s", err)
        finally:
            if self.stations.get(cp_id) is station:
                self.stations.pop(cp_id)
                state.connected = False
            for task in list(station._tasks):
                task.cancel()
        return ws

    def diagnostics(self) -> dict[str, Any]:
        return {
            "port": self.port,
            "listening": self._runner is not None,
            "error": self.error,
            "stations": {
                cp_id: {
                    "connected": state.connected,
                    "boot": state.boot,
                    "last_heartbeat": state.last_heartbeat,
                    "connectors": {k: vars(v) for k, v in state.connectors.items()},
                }
                for cp_id, state in self._states.items()
            },
            # cp ids are redacted by the caller (charge_point_id).
            "charge_point_id": list(self.allowed),
        }


async def async_get_ocpp_server(hass, entry, port: int = DEFAULT_PORT) -> OcppServer:
    """The entry's server, started on first use; its ``error`` says why it is not listening.

    The setup form calls it before any charger exists, to hear the charger's id.
    """
    from ..const import DOMAIN

    servers = hass.data.setdefault(DOMAIN, {}).setdefault("_ocpp_servers", {})
    server = servers.get(entry.entry_id)
    if server is None or server._runner is None:
        server = servers[entry.entry_id] = OcppServer(hass, port)
        await server.async_start()
    return server


async def async_get_ocpp_driver(hass, entry, cfg: dict) -> Ocpp16ChargerDriver:
    """A driver on the entry's server; a busy port raises a Repair."""
    from homeassistant.helpers import issue_registry as ir

    from ..const import DOMAIN

    port = int(cfg.get("ocpp_port") or DEFAULT_PORT)
    server = await async_get_ocpp_server(hass, entry, port)
    issue_id = "ocpp_port_unavailable"
    if server.error is None:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
    else:
        ir.async_create_issue(
            hass, DOMAIN, issue_id, is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="ocpp_port_unavailable",
            translation_placeholders={"port": str(port), "error": server.error or ""},
        )
    return server.driver(cfg)
