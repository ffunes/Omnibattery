"""Single gateway for persistent notifications, gated by category."""
from __future__ import annotations

from collections.abc import Mapping

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback

from ..const import (
    CONF_NOTIFY_EV_PLAN_ENABLED,
    CONF_NOTIFY_EXECUTION_ENABLED,
    CONF_NOTIFY_MODES_ENABLED,
    CONF_NOTIFY_PLAN_INFO_ENABLED,
    CONF_NOTIFY_PLAN_WARNING_ENABLED,
    CONF_NOTIFY_PREDICTIVE_OFF_ENABLED,
    CONF_NOTIFY_SLOT_CONFIRMED_ENABLED,
    CONF_NOTIFY_WEEKLY_CHARGE_ENABLED,
    CONF_PREDICTIVE_CHARGING_NOTIFICATIONS_ENABLED,
    DOMAIN,
)

PLAN_CHARGE = "plan_charge"
PLAN_INFO = "plan_info"  # no charge needed, cheapest hours, cheaper to import
PLAN_WARNING = "plan_warning"  # waiting for prices, no slots, safe mode, postponed
EXECUTION = "execution"  # charging started
SLOT_CONFIRMED = "slot_confirmed"
MODES = "modes"  # manual mode; the name is the stored key and the entity id
PREDICTIVE_OFF = "predictive_off"
WEEKLY_CHARGE = "weekly_charge"
EV_PLAN = "ev_plan"
HEALTH = "health"

# category: (entry key, the category it follows while its own key is missing).
# A category comes after the one it follows. HEALTH is absent on purpose:
# alarms and failures cannot be muted.
_CATEGORIES = {
    PLAN_CHARGE: (CONF_PREDICTIVE_CHARGING_NOTIFICATIONS_ENABLED, None),
    PLAN_INFO: (CONF_NOTIFY_PLAN_INFO_ENABLED, PLAN_CHARGE),
    PLAN_WARNING: (CONF_NOTIFY_PLAN_WARNING_ENABLED, PLAN_INFO),
    EXECUTION: (CONF_NOTIFY_EXECUTION_ENABLED, PLAN_CHARGE),
    SLOT_CONFIRMED: (CONF_NOTIFY_SLOT_CONFIRMED_ENABLED, EXECUTION),
    MODES: (CONF_NOTIFY_MODES_ENABLED, None),
    PREDICTIVE_OFF: (CONF_NOTIFY_PREDICTIVE_OFF_ENABLED, MODES),
    WEEKLY_CHARGE: (CONF_NOTIFY_WEEKLY_CHARGE_ENABLED, MODES),
    EV_PLAN: (CONF_NOTIFY_EV_PLAN_ENABLED, PLAN_CHARGE),
}
CATEGORY_KEYS = {category: key for category, (key, _follows) in _CATEGORIES.items()}


def _store(hass: HomeAssistant) -> dict | None:
    """hass.data[DOMAIN], or None for hass objects without data (tests)."""
    data = getattr(hass, "data", None)
    if not isinstance(data, dict):
        return None
    return data.setdefault(DOMAIN, {})


def _resolve(data: Mapping) -> dict:
    resolved: dict = {}
    for category, (key, follows) in _CATEGORIES.items():
        resolved[category] = bool(data.get(key, resolved[follows] if follows else True))
    return resolved


def load_categories(hass: HomeAssistant, data: Mapping) -> None:
    """Read the category switches from the entry data into hass.data.

    A missing key follows the category it was split from (``_CATEGORIES``), so
    installs that muted notifications before keep them muted; plan-charge and
    modes default on.
    """
    store = _store(hass)
    if store is None:
        return
    store["notification_categories"] = _resolve(data)


def category_enabled(hass: HomeAssistant, category: str) -> bool:
    """Whether a category may notify (HEALTH always may)."""
    if category == HEALTH:
        return True
    store = _store(hass)
    if store is None or "notification_categories" not in store:
        return True
    return store["notification_categories"].get(category, True)



def _remember(hass: HomeAssistant, category: str, notification_id: str) -> None:
    # ponytail: in memory only; HA's persistent notifications do not survive a
    # restart either, so there is nothing to dismiss after one.
    store = _store(hass)
    if store is not None:
        store.setdefault("notification_shown", {})[notification_id] = category


def _forget(hass: HomeAssistant, notification_id: str) -> None:
    store = _store(hass)
    if store is not None:
        store.setdefault("notification_shown", {}).pop(notification_id, None)


async def async_notify(
    hass: HomeAssistant, category: str, notification_id: str, title: str, message: str
) -> bool:
    """Create a notification; False when the category is off."""
    if not category_enabled(hass, category):
        return False
    await hass.services.async_call(
        "persistent_notification",
        "create",
        {"title": title, "message": message, "notification_id": notification_id},
    )
    _remember(hass, category, notification_id)
    return True


async def async_dismiss(hass: HomeAssistant, notification_id: str) -> None:
    """Dismiss a notification."""
    await hass.services.async_call(
        "persistent_notification", "dismiss", {"notification_id": notification_id}
    )
    _forget(hass, notification_id)


async def async_set_category_enabled(
    hass: HomeAssistant, entry: ConfigEntry, category: str, enabled: bool
) -> None:
    """Switch a category on or off, persist every key (ends the inheritance), clear its notices."""
    if category not in CATEGORY_KEYS:
        raise ValueError(f"Category {category!r} cannot be switched")
    store = _store(hass)
    if store is not None and "notification_categories" not in store:
        load_categories(hass, entry.data)
    if store is not None:
        store["notification_categories"][category] = enabled
    # Every key: the load-time inheritance must only seed missing keys.
    if store is not None:
        current = dict(store["notification_categories"])
    else:
        current = _resolve(entry.data)
        current[category] = enabled
    resolved = {CATEGORY_KEYS[c]: v for c, v in current.items()}
    hass.config_entries.async_update_entry(entry, data={**entry.data, **resolved})
    if not enabled and store is not None:
        shown = store.get("notification_shown", {})
        for notification_id in [i for i, c in shown.items() if c == category]:
            await async_dismiss(hass, notification_id)


@callback
def notify(
    hass: HomeAssistant, category: str, notification_id: str, title: str, message: str
) -> bool:
    """Synchronous twin of async_notify for @callback emitters."""
    if not category_enabled(hass, category):
        return False
    persistent_notification.async_create(
        hass, message, title=title, notification_id=notification_id
    )
    _remember(hass, category, notification_id)
    return True


@callback
def dismiss(hass: HomeAssistant, notification_id: str) -> None:
    """Synchronous twin of async_dismiss."""
    persistent_notification.async_dismiss(hass, notification_id)
    _forget(hass, notification_id)
