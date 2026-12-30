"""Who charges first: the batteries nobody commands, or the fleet.

A battery this integration only observes regulates the same meter as the fleet.
Left alone, a surplus goes to whoever moves first and stays there: a race. The
fleet cannot command the other one; all it can do is leave something on the
meter for it to act on. That is the *offer*, a shift of the reading the fleet
regulates on:

* observed first: the fleet reads less export than there is, so it hands its
  charge over a step at a time, and it starts nothing on a new surplus until
  the other one has had ``NO_ANSWER_S`` to take it;
* fleet first: the fleet reads a step of the other one's charge as surplus and
  takes it; the import that appears makes the other one let go.

An offer is withdrawn once the meter has carried it for ``NO_ANSWER_S`` with
no answer, so that it leaves neither an export nor an import standing. An
answer is the observed charge moving the way the offer asks; the meter moving
is not one, because a battery that ignores the meter moves it too. The seconds
need not be consecutive, and an offer the fleet cannot act on (it is at its
power limit) never reaches the meter, so it is never withdrawn. A withdrawn
offer is made again after a wait that doubles with each failure, and at once
when a battery that was steadily at its limit loses charge.

Charging only: who discharges first is not decided here.

Pure functions: the control cycle owns the state and the clock.
"""
from __future__ import annotations

from dataclasses import dataclass

NONE, OBSERVED_FIRST, FLEET_FIRST, BY_SOC = "none", "observed_first", "fleet_first", "by_soc"
MODES = (NONE, OBSERVED_FIRST, FLEET_FIRST, BY_SOC)

OFFER_W = 100.0         # the step; never less than the fleet's deadband plus 50 W
# shortcut: a slow battery whose power is also reported less often than this
# shows no answer in time, raise it for such sources.
NO_ANSWER_S = 30.0
PROGRESS_W = 30.0       # the observed charge moving this much is an answer
MAX_CYCLE_S = 15.0      # a longer gap between cycles counts as this much carrying
RETRY_S, RETRY_MAX_S = 300.0, 3600.0
MOVED_W = 100.0         # a battery at its limit losing this much: offer again
SOC_HYSTERESIS = 5.0    # the one ahead keeps the lead this long, as in the fleet's own split


@dataclass
class PriorityState:
    """What the rule remembers between cycles."""

    leader: str | None = None           # by SOC: who leads, kept through the hysteresis
    lead: str | None = None             # whom the timers below were learnt for
    carried_s: float | None = None      # seconds on the meter since the last answer; None: no offer
    steady_since: float | None = None   # the meter has carried it without a break since
    offered_at: float = 0.0             # last cycle with an offer on the reading
    progress_w: float = 0.0             # observed charge at the last answer
    retry_at: float = 0.0               # no offer before this
    failures: int = 0
    steady: bool = False                # the last offer failed with the meter still: at its limit
    engaged: bool = False               # fleet first: the fleet has charged under this offer
    level_w: float = 0.0                # observed charge when the last offer was withdrawn
    shift_w: float = 0.0                # last shift handed to the control cycle


def leader(state, mode, observed_soc, fleet_soc):
    """OBSERVED_FIRST, FLEET_FIRST, or None when nobody leads (the race)."""
    if mode != BY_SOC:
        state.leader = mode if mode in (OBSERVED_FIRST, FLEET_FIRST) else None
    elif observed_soc is None or fleet_soc is None:
        state.leader = None
    elif state.leader == OBSERVED_FIRST:
        if observed_soc > fleet_soc + SOC_HYSTERESIS:
            state.leader = FLEET_FIRST
    elif state.leader == FLEET_FIRST:
        if fleet_soc > observed_soc + SOC_HYSTERESIS:
            state.leader = OBSERVED_FIRST
    else:
        state.leader = OBSERVED_FIRST if observed_soc <= fleet_soc else FLEET_FIRST
    return state.leader


def shift(state, now, lead, error_w, import_w, fleet_w, observed_charge_w, *,
          deadband_w, min_charge_w):
    """Watts to add to the reading the fleet regulates on; 0 is no offer.

    ``error_w`` is that reading less its target and ``import_w`` the same of the
    physical meter, ``fleet_w`` the fleet's running command (+ = charge),
    ``observed_charge_w`` what the observed batteries take.
    """
    if lead is not None and lead != state.lead:
        # What was learnt offering one way says nothing about the other.
        state.lead, state.retry_at, state.failures = lead, 0.0, 0
        state.steady, state.engaged, state.level_w = False, False, 0.0
        state.carried_s = state.steady_since = None
    if lead == OBSERVED_FIRST and state.steady and observed_charge_w < state.level_w - MOVED_W:
        state.retry_at = 0.0    # it was at its limit and lost charge: give way again
    step = max(OFFER_W, deadband_w + 50.0)
    offer = 0.0
    if lead is not None and now >= state.retry_at:
        if lead == FLEET_FIRST:
            if fleet_w <= min_charge_w:
                # It could not start on less than its minimum charge, nor keep
                # what it took while the other one lets go.
                step = max(step, float(min_charge_w))
            # An import beyond the last offer is not its doing: the other one
            # charges from the grid, or the house needs covering.
            # From idle only for a whole step: less would leave the fleet
            # charging a trickle once the other one stops.
            if (
                fleet_w >= 0
                and observed_charge_w >= (deadband_w if fleet_w > 0 else step)
                and import_w <= abs(state.shift_w) + deadband_w
            ):
                offer = -min(observed_charge_w, step)
        elif fleet_w > 0:
            offer = min(step, fleet_w)
        elif fleet_w == 0 and error_w <= -deadband_w:
            offer = -error_w    # the whole export: start nothing yet
    if offer == 0.0:
        done = observed_charge_w < deadband_w if lead == FLEET_FIRST else fleet_w == 0
        if lead is not None and done and state.carried_s is not None:
            # Nothing left to hand over: the offer was taken.
            state.failures, state.carried_s, state.engaged = 0, None, False
        # Otherwise only interrupted (an import of the house's, a cycle sat
        # out): what it has carried so far still counts.
        state.steady_since = None
        return 0.0
    if state.carried_s is None or now - state.offered_at > NO_ANSWER_S:
        # A new offer, or one too old to go on with.
        state.carried_s, state.engaged = 0.0, False
        state.offered_at = now
    if state.carried_s == 0.0:
        # Nothing pending: an answer is counted from where the charge is now,
        # not from where it was when the meter last carried an offer.
        state.progress_w = observed_charge_w
    gained = (observed_charge_w - state.progress_w) * (1 if lead == OBSERVED_FIRST else -1)
    if gained >= PROGRESS_W:
        state.carried_s, state.progress_w = 0.0, observed_charge_w
    # Carried: the offer is on the meter (idle: an export the fleet would start
    # on), so the fleet has acted on it and nobody has taken it.
    if lead == FLEET_FIRST:
        carried = error_w + offer > -deadband_w
    elif fleet_w == 0:
        carried = error_w <= -deadband_w
    else:
        carried = error_w + offer < deadband_w
    if not carried:
        state.steady_since = None
    else:
        state.carried_s += min(now - state.offered_at, MAX_CYCLE_S)
        if state.steady_since is None:
            state.steady_since = state.offered_at
    state.offered_at = now
    # Fleet first, and the fleet stopped under the offer: the other one did not
    # let go of enough to keep it at its minimum charge. Offering on would
    # start it again, and again.
    dropped = lead == FLEET_FIRST and min_charge_w > 0 and state.engaged and fleet_w == 0
    state.engaged = lead == FLEET_FIRST and (state.engaged or fleet_w > 0)
    if state.carried_s < NO_ANSWER_S and not dropped:
        return offer
    state.retry_at = now + min(RETRY_MAX_S, RETRY_S * 2 ** state.failures)
    state.failures += 1
    state.steady = (
        state.steady_since is not None and now - state.steady_since >= NO_ANSWER_S
    )
    state.level_w = observed_charge_w
    state.carried_s = state.steady_since = None
    state.engaged = False
    return 0.0
