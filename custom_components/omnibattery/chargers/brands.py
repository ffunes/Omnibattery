"""Registry of charger brands driven through their Home Assistant integration.

The one place a brand is described. The setup flow and the entity driver read
a brand's fields and never name one: a new brand is an entry in ``BRANDS``, and
a behaviour no field can say yet is a new field, used by the shared code for
every brand that sets it. Same rule as ``drivers/registry.py`` for batteries.

Every key was read from the integration's source, so nothing is guessed:
``(entity domain, key)``, the key being the entity's translation key, or the
tail of its unique id where the integration sets none.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from homeassistant.helpers import entity_registry as er

EntityKey = tuple[str, str]


@dataclass(frozen=True)
class ChargerBrand:
    """A charger as one integration exposes it."""

    integration: str  # the integration's domain: the platform of its entities
    # The entity of each role the setup asks for. A role left out stays empty:
    # no entity is guessed for a known brand.
    roles: Mapping[str, EntityKey] = field(default_factory=dict)
    # Its only switch pauses: on = paused.
    switch_inverted: bool = False
    # Binary sensor that is on once the session is authorised, off while it
    # waits; any other state = this charger asks for no authorisation.
    authorized_sensor: EntityKey | None = None
    # A stop order keeps the charger from asking for authorisation: the stop
    # is lifted while the session is not authorised. Needs authorized_sensor.
    stop_blocks_authorization: bool = False

    def find(self, entries, domain: str, key: str) -> str | None:
        """This brand's entity with that key among a device's registry entries."""
        same = [
            e for e in entries
            if getattr(e, "platform", None) == self.integration
            and not getattr(e, "disabled_by", None)
            and e.entity_id.split(".")[0] == domain
        ]
        # By translation key; the unique id carries the key where the integration sets none.
        hits = [e for e in same if e.translation_key == key] or [
            e for e in same
            if str(e.unique_id or "").endswith((f"_{key}", f"-{key}"))
            or str(e.unique_id or "").startswith(f"{key}-")
        ]
        return hits[0].entity_id if len(hits) == 1 else None


# Read from each integration's source in 2026-12. Left out on purpose: Wallbox's
# status ("Ready" there is a charger with no car) and the per-phase current
# sensors, which no single field can take.
BRANDS: dict[str, ChargerBrand] = {brand.integration: brand for brand in (
    ChargerBrand(
        "v2c",
        roles={
            "current_entity": ("number", "intensity"), "power_sensor": ("sensor", "charge_power"),
            "switch_entity": ("switch", "paused"),
            "status_sensor": ("binary_sensor", "connected"),
            "session_energy_sensor": ("sensor", "charge_energy"),
        },
        switch_inverted=True,
    ),
    ChargerBrand(
        "wallbox",
        roles={
            "current_entity": ("number", "maximum_charging_current"),
            "power_sensor": ("sensor", "charging_power"),
            "switch_entity": ("switch", "pause_resume"),
            "session_energy_sensor": ("sensor", "added_energy"),
        },
    ),
    ChargerBrand(
        "peblar",
        roles={
            "current_entity": ("number", "charge_current_limit"),
            "power_sensor": ("sensor", "power_total"),
            "switch_entity": ("switch", "charge"), "status_sensor": ("sensor", "cp_state"),
            "current_sensor": ("sensor", "current_total"),
            "session_energy_sensor": ("sensor", "energy_session"),
        },
    ),
    ChargerBrand(
        "zaptec",
        roles={
            # The charger's own maximum: "available_current" is the installation's,
            # and writes to it fail.
            "current_entity": ("number", "charger_max_current"),
            "power_sensor": ("sensor", "total_charge_power"),
            "switch_entity": ("switch", "charger_operation_mode"),
            "status_sensor": ("sensor", "charger_operation_mode"),
            "session_energy_sensor": ("sensor", "total_charge_power_session"),
        },
        # D#1136: its stop (command 506) outlives the session, and a stopped
        # charger offers no authorisation in its app; the API refuses it too.
        authorized_sensor=("binary_sensor", "authorized"),
        stop_blocks_authorization=True,
    ),
    ChargerBrand(
        "alfen_wallbox",
        roles={
            "current_entity": ("number", "main_normal_max_current_socket_1"),
            "power_sensor": ("sensor", "active_power_total_socket_1"),
            "status_sensor": ("sensor", "status_socket_1"),
            "session_energy_sensor": ("sensor", "session_energy"),
        },
    ),
)}


def brand_of(entries) -> ChargerBrand | None:
    """The registered brand that owns one of these registry entries."""
    return next(
        (BRANDS[p] for p in (getattr(e, "platform", None) for e in entries) if p in BRANDS), None
    )


@dataclass(frozen=True)
class InstalledBrand:
    """A brand as found on one charger: its fields, and the entities the driver
    reads that the setup does not ask for."""

    brand: ChargerBrand
    authorized_sensor: str | None = None


def installed_brand(hass, cfg: Mapping[str, Any]) -> InstalledBrand | None:
    """The brand behind a stored charger, by the integration that owns the
    entities it is driven with: a charger set up before this registry, or with
    its entities picked by hand, is recognised too."""
    registry = er.async_get(hass)
    for role in ("switch_entity", "current_entity"):
        entry = registry.async_get(cfg[role]) if cfg.get(role) else None
        brand = BRANDS.get(entry.platform) if entry is not None else None
        if brand is None:
            continue
        entries = er.async_entries_for_device(registry, entry.device_id) if entry.device_id else []
        key = brand.authorized_sensor
        return InstalledBrand(brand, brand.find(entries, *key) if key else None)
    return None
