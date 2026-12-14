"""Island with a designated grid-forming battery: it charges first.

In off-grid mode the meter is the grid former's own port: negative while it
charges, positive while it carries the house. The batteries this controller
commands (the "supports") take only what the former leaves and give only while
the former is giving. Every figure here is in that meter's sign.

Pure functions: the control cycle owns the state and the clock.
"""
from __future__ import annotations

from dataclasses import dataclass
import math

PHASE_NORMAL, PHASE_FULL, PHASE_TOP = "normal", "full", "top"

# Former SOC bands (enter, leave), for a former that charges to 100 %. They
# hang from its max SOC: one that stops at 80 % is "full" from 70 %.
FULL_SOC, FULL_EXIT_SOC = 90.0, 85.0
TOP_SOC, TOP_EXIT_SOC = 97.0, 90.0

# shortcut: the 12 % margin is only proven on a 2500 W Venus (2200 W, peak seen
# 2105 W), widen it if a smaller former overshoots its limit.
CEILING_FRACTION = 0.88
SHARE_MARGIN_W = 100.0  # share to ceiling; must clear the PD deadband, hence watts

# "full": a trickle keeps the former on the charge side of zero, where hovering
# tripped the RCD three times on 2026-12-14. Supports do not discharge here.
FULL_CHARGE_W = -300.0
FULL_CEILING_W = -900.0
# "top": the limiter keeps the former giving a little; no battery-to-battery.
TOP_CEILING_W = 100.0
TOP_DISCHARGE_W = 300.0

START_HOLD_S = 10.0     # reading pinned at the ceiling this long before supports start
START_GRACE_S = 30.0    # a start keeps its minimum this long: the limiter needs it to release sun
FAILED_START_S = 60.0   # a charge that ends sooner had no sun behind it
RETRY_AFTER_S = 300.0


def next_phase(phase: str, soc: float, max_soc: float = 100.0) -> str:
    """Phase for the former's SOC, with the hysteresis of the two bands.

    Counted down from ``max_soc``: a former that stops charging below 90 %
    would otherwise stay in "normal", never reach its share, and the supports
    would wait for it all day with the surplus lost.
    """
    soc += 100.0 - max_soc
    if soc >= TOP_SOC or (phase == PHASE_TOP and soc >= TOP_EXIT_SOC):
        return PHASE_TOP
    if soc >= FULL_SOC or (phase != PHASE_NORMAL and soc >= FULL_EXIT_SOC):
        return PHASE_FULL
    return PHASE_NORMAL


def limits(phase, max_charge_w, min_charge_w, min_discharge_w, deadband_w):
    """(t_charge, t_discharge, ceiling) for a phase.

    Supports charge while the reading is under ``t_charge`` and discharge while
    it is over ``t_discharge`` (None: never). ``ceiling`` is what an external
    solar limiter should hold the reading at. Built so that, whatever the
    minimums and the deadband:

    * the ceiling stays under ``t_discharge`` by the minimum discharge plus the
      deadband, or the limiter would cut sun while the supports discharge;
    * in "normal" the share stays over the ceiling by more than the deadband,
      or the PD would see no error with the limiter cutting;
    * in "full" ``t_charge`` stays over the ceiling by the minimum charge plus
      100 W, so the supports see their minimum before the limiter cuts. Only a
      former too small for that minimum breaks it.
    """
    cap = -CEILING_FRACTION * float(max_charge_w)
    if phase == PHASE_TOP:
        ceiling = TOP_CEILING_W
        return 0.0, max(TOP_DISCHARGE_W, ceiling + min_discharge_w + deadband_w), ceiling
    if phase == PHASE_FULL:
        ceiling = max(cap, min(FULL_CEILING_W, FULL_CHARGE_W - min_charge_w - 100.0))
        return min(0.0, max(FULL_CHARGE_W, ceiling + min_charge_w + 100.0)), None, ceiling
    t_charge = min(0.0, cap + max(SHARE_MARGIN_W, deadband_w + 50.0))
    return t_charge, max(0.0, cap + min_discharge_w + deadband_w), cap


@dataclass
class FormerState:
    """What the rule remembers between cycles."""

    phase: str = PHASE_NORMAL
    mode: tuple | None = None           # last (phase, direction) regulated on
    below_since: float | None = None    # reading under the share since
    started_at: float | None = None     # last start out of the hold, while it lasts
    retry_at: float = 0.0               # no new start before this


def decide(state, now, reading, previous_power, t_charge, t_discharge, *,
           gated, min_charge_w, deadband_w):
    """(target, low, high): the PD target and the bounds on this cycle's command.

    One target per direction, and a command never changes sign in a cycle: the
    incremental PD holds its last order at zero error, so a single negative
    target would discharge the supports into the former. With the supports
    stopped and the reading between both thresholds the target is the reading
    itself, which the deadband turns into "stay at 0 W".

    ``gated`` ("normal" phase): the share sits 100 W inside the ceiling, too
    little for the PD to engage a minimum charge on its own, so the supports
    start at their minimum once the reading has stayed under the share for
    START_HOLD_S, and keep it for START_GRACE_S: the start itself lifts the
    reading off the share, and the PD would stop it before the limiter lets
    more sun through. A start that dies within FAILED_START_S had no sun behind
    it and is not retried for RETRY_AFTER_S.
    """
    if previous_power > 0:
        state.below_since = None
        # The former below its share: the charge may only come down.
        high = previous_power if reading > t_charge + deadband_w else math.inf
        starting = state.started_at is not None and now - state.started_at < START_GRACE_S
        return t_charge, float(min_charge_w) if starting else 0.0, high
    if state.started_at is not None:
        if now - state.started_at < FAILED_START_S:
            state.retry_at = now + RETRY_AFTER_S
        state.started_at = None
    if previous_power < 0:
        state.below_since = None
        if t_discharge is None:
            return reading, 0.0, 0.0
        # The former not giving: the discharge may only come down.
        low = previous_power if reading < t_discharge - deadband_w else -math.inf
        return t_discharge, low, 0.0
    if reading < t_charge:
        if not gated:
            return t_charge, 0.0, math.inf
        if state.below_since is None:
            state.below_since = now
        if now - state.below_since >= START_HOLD_S and now >= state.retry_at:
            state.started_at = now
            return t_charge, float(min_charge_w), math.inf
    else:
        state.below_since = None
        if t_discharge is not None and reading > t_discharge:
            return t_discharge, -math.inf, 0.0
    return reading, 0.0, 0.0
