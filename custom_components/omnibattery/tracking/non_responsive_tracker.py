"""Non-responsive battery tracking for Marstek Venus.

Excludes batteries that ACK charge/discharge commands but fail to deliver power
(e.g. firmware glitch, BMS lockout). Excluded batteries are retried after
a flat cooldown — the goal is to recover a battery as soon as possible, so
the penalty never grows across episodes.
"""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

# How long a battery has to stay non-delivering, without a single cycle in
# between where it did deliver, before the condition is raised as a Repair.
# The log line was the only signal until now, so a battery that never recovered
# sat dead for a day with nothing a user would ever see (issue #452). Long
# enough that an ordinary episode - excluded, cooled down, recovered on retry -
# never raises one.
NON_DELIVERY_REPAIR_AFTER_S = 30 * 60


class NonResponsiveTracker:
    """Track per-battery non-delivery events and gate exclusion via cooldown."""

    def __init__(
        self,
        fail_threshold: int = 3,
        cooldown_min: int = 5,
    ) -> None:
        self._fail_threshold = fail_threshold
        # Flat retry cooldown — never grows across episodes. Recovering the
        # battery fast matters more than penalising a chronically flaky one; a
        # still-dead battery just re-excludes on its next failed cycle.
        self._cooldown_min = cooldown_min
        # coordinator -> {"fail_count": int, "excluded_at": datetime|None}
        self.batteries: dict[Any, dict] = {}
        # Batteries whose Repair this run has confirmed cleared or deliberately
        # kept. The issue is persistent, so one raised before a restart comes back
        # as active while this object starts empty: nothing here would ever say
        # that battery recovered, and the stale warning stayed for good.
        self._repairs_synced: set = set()

    @property
    def cooldown_min(self) -> int:
        """Flat exclusion cooldown in minutes (read by the diagnostic sensor)."""
        return self._cooldown_min

    def last_reason(self, coordinator, default: str = "") -> str:
        """Return the reason category recorded for this battery's last fail.

        Charge-side reasons are prefixed ``charge_`` (see ``record_non_delivery``);
        discharge-side non-delivery and every ``record_comm_failure`` reason
        (``modbus_write_failed``, ``driver_exception``, ``feedback_timeout``,
        ``ack_mismatch``, ``comm_failure``) are not. Callers that only want to
        act on a charge-side exemption (e.g. a BMS full-charge cutoff) must not
        clear a battery whose last recorded reason isn't one, or a genuine
        discharge/comms fault on an otherwise-full battery is silently wiped
        every cycle and never reaches exclusion or a Repair.
        """
        info = self.batteries.get(coordinator)
        if not info:
            return default
        return info.get("reason") or default

    def is_excluded(self, coordinator) -> bool:
        """Return True if the battery is currently in non-responsive cooldown.

        When the cooldown expires, the battery is allowed one retry window:
        fail_count is reset so it re-enters the pool. The wake-grace budget also
        resets, so the next failure episode gets its own one-shot
        wake-before-exclude round.
        """
        info = self.batteries.get(coordinator)
        if not info or info["excluded_at"] is None:
            return False
        elapsed_min = (dt_util.utcnow() - info["excluded_at"]).total_seconds() / 60
        if elapsed_min >= self._cooldown_min:
            _LOGGER.info(
                "[%s] Non-responsive cooldown expired (%d min) - retrying battery",
                coordinator.name, self._cooldown_min,
            )
            info["excluded_at"] = None
            info["fail_count"] = 0
            info["wake_used"] = False
            return False
        return True

    def _record_fail(
        self, coordinator, reason: str, detail: str,
        *, retry_attempted: bool = False, allow_wake_grace: bool = False,
        comm: bool = False,
    ) -> str | None:
        """Increment the fail counter for a battery and exclude after threshold.

        ``reason`` is a stable category string surfaced on the diagnostic sensor:
        ``non_delivery`` / ``charge_non_delivery`` (ACK ok, awake, ~0 W),
        ``standby_no_delivery`` / ``charge_standby_no_delivery`` (ACK ok but the
        inverter sits in standby), ``modbus_write_failed`` /
        ``driver_exception`` (unexpected exception from driver), ``feedback_timeout`` (write
        accepted but the readback never followed) or ``ack_mismatch`` (readback did
        not match the command).

        When ``allow_wake_grace`` is set and the threshold is crossed for the
        first time this episode, the battery is NOT excluded yet: the fail
        counter is reset instead, so the very next cycle re-tries it in the pool
        (with a fresh reconnect/re-assert already attempted by the caller) rather
        than paying a 5-minute cooldown for a fault the wake may have already
        fixed. Only a second consecutive threshold-cross in the same episode
        actually excludes.

        Returns ``"wake"`` on the grace round, ``"excluded"`` on the call that
        excludes the battery, or ``None`` otherwise.
        """
        info = self.batteries.setdefault(
            coordinator,
            {
                "fail_count": 0,
                "excluded_at": None,
                "wake_used": False,
                # Start of the current unbroken non-delivery spell. Unlike
                # excluded_at it survives the cooldown expiring and the retry
                # that fails again, so it measures the fault, not the episode.
                "degraded_since": None,
            },
        )
        if not comm and info.get("degraded_since") is not None:
            # The battery took a command and delivered nothing: only a real
            # delivery may end this spell, not a write that merely went through.
            info["delivery_fault"] = True
        info["fail_count"] += 1
        info["reason"] = reason
        info["retry_attempted"] = retry_attempted
        _LOGGER.debug(
            "[%s] %s (fail %d/%d, reason=%s, retry=%s)",
            coordinator.name, detail, info["fail_count"], self._fail_threshold,
            reason, retry_attempted,
        )
        if info["fail_count"] >= self._fail_threshold and info["excluded_at"] is None:
            if allow_wake_grace and not info["wake_used"]:
                info["wake_used"] = True
                info["fail_count"] = 0
                _LOGGER.info(
                    "[%s] Non-responsive after %d consecutive cycles (reason=%s) — "
                    "attempting a wake nudge before excluding (grace round).",
                    coordinator.name, self._fail_threshold, reason,
                )
                return "wake"
            info["excluded_at"] = dt_util.utcnow()
            if info.get("degraded_since") is None:
                info["degraded_since"] = info["excluded_at"]
                info["delivery_fault"] = not comm
            _LOGGER.warning(
                "[%s] Non-responsive after %d consecutive cycles (reason=%s, "
                "retry_attempted=%s) — %s. Excluding from pool for %d minutes.",
                coordinator.name, self._fail_threshold, reason,
                retry_attempted, detail, self._cooldown_min,
            )
            return "excluded"
        return None

    def record_non_delivery(
        self, coordinator, commanded: float, actual: float,
        *, reason: str = "non_delivery", retry_attempted: bool = False,
    ) -> str | None:
        """Record a cycle where the battery took the command but delivered ~0 W.

        Returns ``"wake"`` on the grace round (caller should attempt a wake
        nudge and leave the battery in the pool), ``"excluded"`` on the call
        that excludes the battery for real, or ``None`` otherwise.
        """
        # Not phrased as "ACK ok": a fire-and-forget driver (Hoymiles publishes
        # the setpoint over MQTT and never reads it back) reaches here from the
        # poll-time delivery check, with no ACK to report either way.
        return self._record_fail(
            coordinator, reason,
            f"command accepted but power not delivered: "
            f"commanded={int(commanded)}W, actual={int(actual)}W",
            retry_attempted=retry_attempted,
            allow_wake_grace=True,
        )

    def record_comm_failure(
        self, coordinator, reason: str, *, retry_attempted: bool = True,
    ) -> bool:
        """Record a cycle where the write or its feedback failed at the Modbus level.

        Returns True on the call that just excluded the battery. No wake grace
        here — comm failures aren't fixed by the discharge wake nudge.
        """
        return self._record_fail(
            coordinator, reason, "Power write/feedback did not complete",
            retry_attempted=retry_attempted, comm=True,
        ) == "excluded"

    def record_write_ok(self, coordinator) -> None:
        """End a spell that only Modbus/comms failures started.

        A write that goes through (or a battery already sitting at the commanded
        set-points) proves the link works again. Without this, a spell opened by a
        short write glitch could only end on a real delivery, so a battery left
        idle or waiting its turn raised the Repair 30 minutes later (#945). A
        spell that saw a non-delivery is left alone: a working link says nothing
        about power actually flowing. Exclusion and fail count are untouched.
        """
        info = self.batteries.get(coordinator)
        if (
            info
            and info.get("degraded_since") is not None
            and not info.get("delivery_fault")
        ):
            info["degraded_since"] = None

    def set_wake_attempted(self, coordinator, value: bool) -> None:
        """Flag whether a wake nudge was sent at the moment of exclusion."""
        info = self.batteries.get(coordinator)
        if info:
            info["wake_attempted"] = value

    def clear(
        self, coordinator, *, delivering: bool = True,
        cause: str = "Commanded direction changed",
    ) -> None:
        """Reset a battery's exclusion state.

        ``delivering=False`` resets the episode bookkeeping without claiming the
        battery is healthy - used on a commanded direction flip (or the user's
        retry button, named by ``cause`` in the log), which starts a
        fresh engage grace but proves nothing about delivery. Only a real
        delivery ends the spell the Repair below is timed from, so a fault that
        survives every flip is still surfaced. The spell keeps its reason too:
        the full-battery exemption reads it to end a charge-side spell, and the
        Repair names it.
        """
        info = self.batteries.get(coordinator)
        if info:
            was_excluded = info["excluded_at"] is not None
            if delivering:
                info["degraded_since"] = None
            if info.get("degraded_since") is None:
                info["reason"] = None
                info["delivery_fault"] = False
            info["fail_count"] = 0
            info["excluded_at"] = None
            info["retry_attempted"] = False
            info["wake_attempted"] = False
            info["wake_used"] = False
            # delivering=True also comes from the full-battery, taper and
            # low-SOC exemptions, so neither line claims power is flowing.
            if was_excluded and delivering:
                _LOGGER.info(
                    "[%s] No longer non-responsive - returned to pool",
                    coordinator.name,
                )
            elif was_excluded:
                _LOGGER.info(
                    "[%s] %s - retrying battery",
                    coordinator.name, cause,
                )

    @staticmethod
    def _issue_id(entry_id: str, coordinator) -> str:
        device_key = getattr(coordinator, "device_key", None) or coordinator.name
        return f"battery_not_delivering_{entry_id}_{device_key}"

    def excluded_names(self) -> list[str]:
        """Return names of batteries currently excluded due to non-responsive behavior."""
        now = dt_util.utcnow()
        return [
            c.name
            for c, info in self.batteries.items()
            if info.get("excluded_at") is not None
            and (now - info["excluded_at"]).total_seconds() / 60 < self._cooldown_min
        ]

    def update_repairs(self, hass, entry_id: str, coordinators=()) -> None:
        """Raise or resolve a Repair per battery stuck non-delivering.

        Called once per control cycle, like the phase limiter's degraded-sensor
        warning, so create and delete both happen in one idempotent place.

        The first cycle of a run also clears whatever an earlier run left behind:
        the Repair is persistent, so after a restart it is restored as active
        while this tracker knows nothing about it. A battery that is still stuck
        raises it again after the usual 30 minutes.
        """
        now = dt_util.utcnow()
        for coordinator in coordinators:
            if coordinator in self.batteries or coordinator in self._repairs_synced:
                continue
            self._repairs_synced.add(coordinator)
            ir.async_delete_issue(hass, "omnibattery", self._issue_id(entry_id, coordinator))
        for coordinator, info in self.batteries.items():
            since = info.get("degraded_since")
            stuck = (
                since is not None
                and (now - since).total_seconds() >= NON_DELIVERY_REPAIR_AFTER_S
            )
            raised = info.get("repair_raised")
            # None means "not known this run", which is not the same as "not
            # raised": a persisted issue may exist, so the first look deletes.
            if raised is not None and stuck == raised:
                continue
            issue_id = self._issue_id(entry_id, coordinator)
            if stuck:
                ir.async_create_issue(
                    hass,
                    "omnibattery",
                    issue_id,
                    is_fixable=False,
                    is_persistent=True,
                    issue_domain="omnibattery",
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="battery_not_delivering",
                    translation_placeholders={
                        "battery": coordinator.name,
                        "minutes": f"{(now - since).total_seconds() / 60:.0f}",
                        "reason": str(info.get("reason") or "non_delivery"),
                        "cooldown": str(self._cooldown_min),
                    },
                )
            else:
                ir.async_delete_issue(hass, "omnibattery", issue_id)
            info["repair_raised"] = stuck
