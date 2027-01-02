"""Static contracts for Daily Operation rendering decisions."""

import re
from pathlib import Path


PANEL = Path("custom_components/omnibattery/frontend/marstek-panel.js")


def test_delayed_solar_opportunity_keeps_yellow_window_and_clock_context():
    panel = PANEL.read_text(encoding="utf-8")

    assert "const solarOpportunity = !snapshot.isSkipped[index]" in panel
    assert "const solarWindow = solarOpportunity;" in panel
    assert "cell.classList.toggle(\"daily-op-delay\", item.delay);" in panel
    assert "delayMark.hidden = !item.delay;" in panel


def test_daily_operation_action_colours_follow_the_visual_contract():
    panel = PANEL.read_text(encoding="utf-8")

    assert 'return bit === 1 ? "solar" : bit === 2 ? "grid" : "discharge";' in panel
    assert 'solar: "var(--daily-op-solar-charge)"' in panel
    assert 'grid: "var(--daily-op-grid)"' in panel
    assert 'discharge: "var(--daily-op-discharge)"' in panel
    assert 'item.decision === "not_needed" ? "not-needed" : "neutral"' in panel
    assert "const baseAction = item.solarWindow" in panel


def test_lines_are_drawn_over_the_action_blocks_and_under_the_price_labels():
    # Under the blocks, a line takes their tint and no longer matches its legend.
    panel = PANEL.read_text(encoding="utf-8")

    def layer(cls):
        return int(re.search(rf"\n      \.{cls} {{[^}}]*z-index: (\d+)", panel).group(1))

    assert layer("daily-op-grid") < layer("daily-op-svg") < layer("daily-op-price-scale")


def test_plot_stretches_with_the_card():
    # 190 px is only the least the stage takes; a fixed height anywhere in the
    # stack leaves a taller card with the same small chart.
    panel = PANEL.read_text(encoding="utf-8")

    def rule(cls):
        return re.search(rf"\n      \.{cls} {{([^}}]*)}}", panel).group(1)

    assert "height: 100%; min-height: 190px;" in rule("daily-op-stage")
    for cls in ("daily-op-svg", "daily-op-grid", "daily-op-cell", "daily-op-yaxis", "daily-op-soc-axis", "daily-op-price-scale"):
        assert not re.search(r"height: \d+px", rule(cls)), cls


def test_disabled_charge_delay_suppresses_stale_clock_markers():
    panel = PANEL.read_text(encoding="utf-8")

    assert "const delayEnabled = !snapshot.delayInfo" in panel
    assert "const delay = delayEnabled && !weeklyDelayBypassed" in panel


def test_hourly_balance_history_survives_the_feature_being_switched_off():
    """The per-cell context bit is the evidence, not the live switch.

    Turning hourly balance off (or a restart with it off) used to erase the
    cause row and the orange marker from every past cell that was recorded
    while the feature was running.
    """
    panel = PANEL.read_text(encoding="utf-8")

    assert "daily-op-legend-hourly-balance" in panel
    assert 'const hourlyBalanceState = this._stateFor(this._index().byKey, "hourly_balance");' in panel
    assert "hourlyBalanceEnabled: Boolean(hourlyBalanceState" in panel
    assert "ref.hourlyBalanceLegend.hidden = !snapshot.hourlyBalanceEnabled;" in panel
    assert (
        "hourlyBalance: ((context || 0) & DAILY_OPERATION_CONTEXT_HOURLY_BALANCE) !== 0,"
        in panel
    )
    # The legend must follow the evidence, otherwise the marker has no key.
    assert "|| actualContext.some((value) =>" in panel


def test_open_cell_is_completed_from_the_previous_quarter_never_dropped():
    """No hole and no spike at the now marker: the open cell is always plotted.

    Dropping it below a minute of coverage left a 30-minute gap straddling the
    marker, and scaling it by 900 / seconds collapsed the point on a young
    quarter, so the forecast hand-off looked like a spike.
    """
    panel = PANEL.read_text(encoding="utf-8")

    assert (
        "if (seconds != null && seconds < 900 && (value != null || previous != null)) {"
        in panel
    )
    assert (
        "plotted[index] = (value ?? 0) + (previous ?? 0) * (900 - seconds) / 900;"
        in panel
    )
    assert "const previous = this._dailyOperationValueAt(plotted, index - 1);" in panel
    # The two shapes that produced the artefacts must not come back.
    assert "plotted[index] = seconds >= 60" not in panel
    assert "* 900 / seconds;" not in panel


def test_forecast_handoff_drops_the_open_cell_when_there_is_no_observed_point():
    panel = PANEL.read_text(encoding="utf-8")

    assert "if (!snapshot.isSkipped[index]) plotted[index] = observed;" in panel
    assert "if (observed != null && !snapshot.isSkipped[index]) plotted[index] = observed;" not in panel


def test_solar_forecast_needs_a_sustained_zero_run_before_erasing_the_day():
    panel = PANEL.read_text(encoding="utf-8")

    assert "const DAILY_OPERATION_SUNSET_ZERO_INTERVALS = 4;" in panel
    assert "// ponytail:" in panel
    assert (
        'return zeroIntervals >= DAILY_OPERATION_SUNSET_ZERO_INTERVALS ? "after" : "during";'
        in panel
    )
    assert 'if (this._dailyOperationSolarPhase(snapshot) !== "after") return plotted;' in panel
    assert "if (zeroIntervals < 1 || !priorProduction)" not in panel


def test_daily_forecast_rows_open_the_configured_forecast_entities():
    panel = PANEL.read_text(encoding="utf-8")

    assert "this._r.dForecastRow = rows[7];" in panel
    assert "this._r.dRemainingRow = rows[8];" in panel
    assert "this._linkMoreInfo(this._r.dForecastRow, cfg.solar_forecast_entity);" in panel
    assert (
        "this._linkMoreInfo(this._r.dRemainingRow, cfg.solar_forecast_remaining_entity);"
        in panel
    )


def test_solar_phase_skips_an_open_cell_without_a_minute_of_coverage():
    panel = PANEL.read_text(encoding="utf-8")

    # Otherwise the phase would flip back to "during" for the first minute of
    # every quarter, making the post-sunset suppression flicker.
    assert (
        "const last = openCoverage != null && openCoverage >= 60 ? index : index - 1;"
        in panel
    )


def test_no_sun_left_reasons_are_silenced_outside_the_producing_window():
    panel = PANEL.read_text(encoding="utf-8")

    assert (
        'if (reason === "zero_budget") return phase === "during" && this._isDaytime();'
        in panel
    )
    # The phase needs an hour of zero production to settle, so without the sun
    # check the empty-budget notice stayed on screen after sunset.
    assert "_isDaytime()" in panel
    assert (
        'if (reason === "learned_shape_no_future_energy") return phase !== "after";'
        in panel
    )
    assert 'const solarPhase = this._dailyOperationSolarPhase(snapshot);' in panel
    assert "this._dailyOperationFallbackReasonLabel(reason, solarPhase)" in panel
    # The old unconditional filter hid a zero budget even at midday, which is
    # exactly when it is worth showing.
    assert 'part.toLowerCase() !== "zero_budget"' not in panel


def test_the_empty_solar_budget_reason_has_its_own_label():
    panel = PANEL.read_text(encoding="utf-8")

    # Without a key the notice rendered as the generic "the fallback estimate
    # is unavailable", which says nothing about the empty forecast.
    assert '  zero_budget: "zeroBudget",' in panel
    dictionaries = panel.split("const DAILY_OPERATION_REASON_I18N = {", 1)[1]
    for language in ("en", "es", "ca", "de", "fr", "nl"):
        block = dictionaries.split(f"  {language}: {{", 1)[1].split("  },", 1)[0]
        assert "zeroBudget:" in block, language


def test_unmeasured_quarter_has_one_action_row_and_no_raw_source():
    """A quarter without measured power shows one action row, "Commanded".

    No "Source" fallback on the action row, and no second row with the raw
    runtime string ("runtime command").
    """
    panel = PANEL.read_text(encoding="utf-8")

    assert ': this._t("dailyOperationSource");' not in panel
    assert (
        'return item.observationTrusted ? this._t("dailyOperationObserved") : this._t("dailyOperationCommanded");'
        in panel
    )
    assert panel.count("this._dailyOperationActionKind(item)") == 2
    assert panel.count("this._dailyOperationUntrustedSourceLabel(item);") == 2
    assert '      runtime_command: "dailyOperationRuntimeCommand",' in panel
    assert '      runtime_measured: "dailyOperationRuntimeMeasured",' in panel
    dictionaries = panel.split("const I18N = {", 1)[1]
    for language in ("en", "es", "ca", "de", "fr", "nl"):
        block = dictionaries.split(f"  {language}: {{", 1)[1].split("\n  },", 1)[0]
        for key in (
            "dailyOperationCommanded:",
            "dailyOperationRuntimeCommand:",
            "dailyOperationRuntimeMeasured:",
        ):
            assert key in block, (language, key)


def test_grid_price_label_exists_in_every_language():
    panel = PANEL.read_text(encoding="utf-8")

    for label in ("Grid price", "Precio de red", "Preu de xarxa", "Netzpreis", "Prix du réseau", "Netprijs"):
        assert f'dailyOperationPrice: "{label}"' in panel
    for label in ("Export price", "Precio de exportación", "Preu d'exportació", "Einspeisepreis", "Prix d'injection", "Terugleverprijs"):
        assert f'dailyOperationExportPrice: "{label}"' in panel
    assert 'rows.push(row(this._t("dailyOperationPrice"), this._dailyOperationFormatPrice(item.price)))' in panel


def test_the_legend_wraps_only_between_areas_and_lines():
    panel = PANEL.read_text(encoding="utf-8")
    group = '<span class="daily-op-legend-group">'
    first = panel.index(group)
    not_needed = panel.index("daily-op-swatch-not-needed\"></i>")
    second = panel.index('</span><span class="daily-op-legend-group">')
    first_line = panel.index('daily-op-line daily-op-line-solar"></i>')
    assert first < not_needed < second < first_line
    assert ".daily-op-legend, .daily-op-legend-group { display: flex;" in panel


def test_a_battery_held_in_reserve_has_its_own_cell_legend_and_label():
    """A quarter in which the integration blocks discharge to keep energy
    for later looked like a gap (the background colour, "No action")."""
    panel = PANEL.read_text(encoding="utf-8")

    assert "const DAILY_OPERATION_CONTEXT_BATTERY_HOLD = 64;" in panel
    assert "hold: ((context || 0) & DAILY_OPERATION_CONTEXT_BATTERY_HOLD) !== 0," in panel
    # A real action or a solar window still wins the base colour.
    assert (
        'item.actions[0] || (item.hold ? "hold" : item.decision === "not_needed"'
        in panel
    )
    assert ".daily-op-swatch-hold {" in panel
    assert "ref.holdLegend.hidden = !snapshot.holdSeen;" in panel
    assert panel.count('this._t("dailyOperationHold")') == 3  # legend, tip, aria
    assert panel.count("dailyOperationHold: ") == 6  # one per language


def test_the_plan_comes_right_after_the_status_card():
    panel = PANEL.read_text(encoding="utf-8")
    layout = panel[panel.index("  _renderResumen() {"):]
    layout = layout[: layout.index("\n  }\n")]
    order = [layout.index(card) for card in (
        "c.soc]", "c.dailyOperation]", "c.flow]", "c.savings]", "c.daily]", "c.weekly]", "c.mini]", "c.power]",
    )]
    assert order == sorted(order)
