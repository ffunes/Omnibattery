"""The charger brand registry: the one place a brand is described."""
from __future__ import annotations

from types import SimpleNamespace

from custom_components.omnibattery.chargers import brands
from custom_components.omnibattery.chargers import flow as charger_flow
from custom_components.omnibattery.chargers.brands import BRANDS, InstalledBrand, installed_brand


def _entry(entity_id, translation_key, platform="zaptec", device_id="charger"):
    return SimpleNamespace(entity_id=entity_id, translation_key=translation_key, unique_id=None,
                           platform=platform, device_id=device_id, disabled_by=None)


def _registry(monkeypatch, *entries):
    """Home Assistant's entity registry holding ``entries``."""
    by_id = {e.entity_id: e for e in entries}
    monkeypatch.setattr(brands.er, "async_get", lambda hass: SimpleNamespace(async_get=by_id.get))
    monkeypatch.setattr(
        brands.er, "async_entries_for_device",
        lambda registry, device_id: [e for e in entries if e.device_id == device_id],
    )


def test_a_stored_charger_is_recognised_by_the_integration_of_its_switch(monkeypatch):
    """D#1136: set up before the registry, so nothing about its brand is stored."""
    _registry(
        monkeypatch,
        _entry("switch.go_laden", "charger_operation_mode"),
        _entry("binary_sensor.go_geautoriseerd", "authorized"),
        _entry("binary_sensor.go_autorisatie", "authorization_required"),
        _entry("binary_sensor.other_geautoriseerd", "authorized", device_id="another charger"),
    )
    cfg = {"switch_entity": "switch.go_laden", "current_entity": "number.helper"}
    assert installed_brand(None, cfg) == InstalledBrand(
        BRANDS["zaptec"], "binary_sensor.go_geautoriseerd")


def test_a_brand_without_a_switch_is_recognised_by_its_current_entity(monkeypatch):
    _registry(monkeypatch, _entry("number.a_socket", None, platform="alfen_wallbox"))
    assert installed_brand(None, {"current_entity": "number.a_socket"}) == InstalledBrand(
        BRANDS["alfen_wallbox"])


def test_a_charger_of_another_integration_has_no_brand(monkeypatch):
    _registry(monkeypatch, _entry("switch.x", "charge", platform="easee"))
    # "number.helper" is in no registry: a template or a YAML entity.
    assert installed_brand(None, {"switch_entity": "switch.x", "current_entity": "number.helper"}) is None


def test_every_brand_is_described_with_what_the_shared_code_reads():
    for name, brand in BRANDS.items():
        assert brand.integration == name
        assert set(brand.roles) <= set(charger_flow._ROLES), name
        assert brand.authorized_sensor or not brand.stop_blocks_authorization, name
