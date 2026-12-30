"""Time slot step A: Manual mode must force a single direction."""
from custom_components.omnibattery.config_flow import _validate_slot_step_a


def _slot(**over):
    base = {
        "start_time": "05:30:00", "end_time": "05:55:00",
        "allow_charge": True, "allow_discharge": False,
        "power_override_enabled": True, "mode": "manual",
    }
    return {**base, **over}


def test_manual_with_both_directions_is_rejected():
    assert _validate_slot_step_a(_slot(allow_discharge=True)) == {
        "base": "manual_requires_single_direction"
    }


def test_manual_single_direction_is_valid():
    assert _validate_slot_step_a(_slot()) == {}


def test_pd_with_both_directions_is_valid():
    assert _validate_slot_step_a(_slot(mode="pd", allow_discharge=True)) == {}


def test_override_only_slot_is_valid():
    # Decoupled SOC override: a slot with neither allow-tick but a SOC override
    # still does something (caps charging inside its window), so it must not be
    # rejected as "does nothing". This is the "charge to X% without a whitelist"
    # configuration.
    assert _validate_slot_step_a(_slot(
        allow_charge=False, allow_discharge=False,
        power_override_enabled=False, mode="pd", soc_override_enabled=True,
    )) == {}


def test_slot_with_nothing_ticked_is_still_rejected():
    assert _validate_slot_step_a(_slot(
        allow_charge=False, allow_discharge=False,
        power_override_enabled=False, mode="pd", soc_override_enabled=False,
    )) == {"base": "slot_does_nothing"}
