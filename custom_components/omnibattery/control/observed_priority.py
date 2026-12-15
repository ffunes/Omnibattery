"""Who charges first: the batteries nobody commands, or the fleet.

A battery this integration only observes regulates the same meter as the fleet.
Left alone, a surplus goes to whoever moves first and stays there: a race. The
fleet cannot command the other one; all it can do is leave something on the
meter for it to act on. That is the *offer*, a shift of the reading the fleet
regulates on:

* observed first: the fleet reads less export than there is, so it hands its
  charge over ``OFFER_W`` at a time, and it starts nothing on a new surplus
  until the other one has had ``NO_ANSWER_S`` to take it;
* fleet first: the fleet reads part of the other one's charge as surplus and
  takes it; the import that appears makes the other one let go.

An offer nobody answers (the other one is full, at its power limit, or does not
follow the meter at all) is withdrawn after ``NO_ANSWER_S``, so it leaves
neither an export nor an import standing. It is made again when the observed
charge moves, and otherwise after a wait that doubles with each failure.

Charging only: who discharges first is not decided here.

Pure functions: the control cycle owns the state and the clock.
"""
from __future__ import annotations

from dataclasses import dataclass

NONE, OBSERVED_FIRST, FLEET_FIRST, BY_SOC = "none", "observed_first", "fleet_first", "by_soc"
MODES = (NONE, OBSERVED_FIRST, FLEET_FIRST, BY_SOC)

# shortcut: 100 W clears the default 40 W deadband of both regulators, raise it
# if an observed battery with a wider one never answers.
OFFER_W = 100.0
NO_ANSWER_S = 30.0
PROGRESS_W = 30.0       # the observed charge moving this much is an answer
RETRY_S, RETRY_MAX_S = 300.0, 3600.0
MOVED_W = 100.0         # observed charge this far from where an offer failed: try again
SOC_HYSTERESIS = 5.0    # the one ahead keeps the lead this long, as in the fleet's own split


@dataclass
class PriorityState:
    """What the rule remembers between cycles."""

    leader: str | None = None           # by SOC: who leads, kept through the hysteresis
    waiting_since: float | None = None  # the offer has gone unanswered since
    progress_w: float = 0.0             # observed charge at its last answer
    retry_at: float = 0.0               # no offer before this
    failures: int = 0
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


def shift(state, now, lead, error_w, fleet_w, observed_charge_w, *, deadband_w, min_charge_w):
    """Watts to add to the reading the fleet regulates on; 0 is no offer.

    ``error_w`` is that reading less its target, ``fleet_w`` the fleet's running
    command (+ = charge), ``observed_charge_w`` what the observed batteries take.
    """
    if abs(observed_charge_w - state.level_w) > MOVED_W:
        # Whatever kept the offer unanswered has changed.
        state.retry_at, state.failures = 0.0, 0
    offer = 0.0
    if lead is not None and now >= state.retry_at:
        if lead == FLEET_FIRST:
            if fleet_w >= 0 and observed_charge_w >= deadband_w:
                # No smaller than the fleet's minimum charge: it could not start
                # on less, nor keep what it took while the other one lets go.
                offer = -min(observed_charge_w, max(OFFER_W, float(min_charge_w)))
        elif fleet_w > 0:
            offer = min(OFFER_W, fleet_w)
        elif fleet_w == 0 and error_w <= -deadband_w:
            offer = -error_w    # the whole export: start nothing yet
    if offer == 0.0:
        state.waiting_since = None
        return 0.0
    # An answer moves the observed charge the way the offer asks.
    gained = (observed_charge_w - state.progress_w) * (1 if lead == OBSERVED_FIRST else -1)
    if state.waiting_since is None or gained >= PROGRESS_W:
        state.waiting_since, state.progress_w = now, observed_charge_w
    if now - state.waiting_since < NO_ANSWER_S:
        return offer
    state.retry_at = now + min(RETRY_MAX_S, RETRY_S * 2 ** state.failures)
    state.failures += 1
    state.level_w = observed_charge_w
    state.waiting_since = None
    return 0.0
