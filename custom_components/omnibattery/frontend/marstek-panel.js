/*
 * Marstek Venus Energy Manager — custom sidebar panel.
 *
 * Faithful port of the "MVEM" high-fidelity design handoff (Resumen view).
 * Vanilla custom element, no build step, no external deps. Home Assistant
 * injects `hass`, `panel`, `narrow` and `route`. We read entities from the
 * frontend registry (hass.entities) filtered by this integration's platform,
 * match them by translation_key (language/rename independent), aggregate them
 * into a single state model and render the themed dashboard:
 *
 *   - animated energy-flow diagram (Solar · Red · Casa · Batería + núcleo)
 *   - SOC ring hero ("Estado del sistema")
 *   - Potencia / Balance neto / Energía hoy / SOC mini-histórico / Diagnóstico
 *
 * The flow Grid/Home nodes use the entities the integration was configured
 * with, forwarded through the panel `config` payload (grid_entity / home_entity).
 * Solar uses the configured production sensor (solar_entity, external inverter)
 * when present, else falls back to per-battery PV sensors when the model exposes
 * an independent source.
 *
 * Design tokens (OKLCH) are embedded so the look matches the handoff exactly;
 * dark/light follows the user's HA theme (hass.themes.darkMode).
 *
 * Tabs: Resumen (this overview), Baterías (per-device cards + controls) and
 * Control (system-level entities grouped by feature — each capability's on/off
 * switch plus its CONFIG params: PD tuning, limits, thresholds). The DOM is
 * built once and patched in place on every hass update so the SVG particle
 * animation and ring transitions never restart.
 */

const FALLBACK_DOMAIN = "omnibattery";
const FALLBACK_TITLE = "Omnibattery";
const DAILY_OPERATION_ACTION_MIN_KWH = 0.0025;
const DAILY_OPERATION_BASE_INTERVALS = 96;
// The part after midnight follows the plan: the timeline publishes how many
// quarters it covers (extended_horizon.interval_count), 48 by default and at
// most a whole day. The chart is built for the maximum and sized per snapshot.
const DAILY_OPERATION_EXTENSION_INTERVALS = 96;
const DAILY_OPERATION_DEFAULT_EXTENSION_INTERVALS = 48;
const DAILY_OPERATION_TOTAL_INTERVALS = DAILY_OPERATION_BASE_INTERVALS + DAILY_OPERATION_EXTENSION_INTERVALS;
const DAILY_OPERATION_TOTAL_HOURS = DAILY_OPERATION_TOTAL_INTERVALS / 4;
const DAILY_OPERATION_CONTEXT_HOURLY_BALANCE = 32;
const DAILY_OPERATION_CONTEXT_BATTERY_HOLD = 64;
const DAILY_OPERATION_CONTEXT_BATTERY_SALE = 128;
// Covered zero PV intervals (the open cell plus three completed quarters, so
// ~45-60 minutes) before the remaining solar forecast is treated as
// post-sunset and removed.
// ponytail: a clock-blind counter, so an outage longer than an hour at midday
// still erases the afternoon curve; the real fix is a sunset timestamp.
const DAILY_OPERATION_SUNSET_ZERO_INTERVALS = 4;

// --- i18n ------------------------------------------------------------------
// All user-facing panel strings, keyed by a stable id and resolved at render
// time from the HA UI language (hass.locale.language). English is the base/
// fallback; the integration ships de/en/es/fr/nl, mirrored here. `{var}`
// placeholders are filled by _t(key, vars). Terminology matches the entity
// names in translations/*.json so the panel reads consistently with HA.
// Ready-made accent colors of the Appearance card: hue and name. The first is the default.
const ACCENT_PRESETS = [
  ["155", "accentGreen"], ["200", "accentTurquoise"], ["245", "accentBlue"],
  ["300", "accentPurple"], ["345", "accentPink"], ["58", "accentOrange"],
];
const ACCENT_CHROMA = 0.15; // of the presets, and the most a picked color gets

/** Hue and chroma (OKLCH) of a "#rrggbb" color. Its lightness is not used: the
 *  theme sets that, so any color stays readable in dark and light. */
function hexToHueChroma(hex) {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const v = parseInt(hex.slice(i, i + 2), 16) / 255;
    return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  });
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  const a = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s;
  const bb = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s;
  return {
    hue: (Math.atan2(bb, a) * 180 / Math.PI + 360) % 360,
    chroma: Math.min(Math.hypot(a, bb), ACCENT_CHROMA),
  };
}

const I18N = {
  en: {
    subtitle: "Control Panel", statusSurplusHold: "Surplus price hold status", statusDischargeReserve: "Discharge reserve status", statusPredischarge: "Smart pre-discharge status", statusPredictive: "Predictive charging status", statusWeekly: "Weekly full charge status", typeExcluded: "excluded", typeAdditional: "additional", statusTempLimit: "Temperature charge limit status",
    live: "Live",
    evCharger: "EV charger",
    flowToggle: "Switch diagram",
    secAppearance: "Appearance", accentColor: "Accent color", accentCustom: "Custom color",
    accentGreen: "Green", accentTurquoise: "Turquoise", accentBlue: "Blue", accentPurple: "Purple", accentPink: "Pink", accentOrange: "Orange",
    evControlled: "Controlled", evMonitorOnly: "Monitor only", evOffline: "Offline", evCarUnknown: "Car not identified", evUnplugged: "Unplugged", tabCoche: "Car", evPlan: "Charging plan", evPlanEmpty: "No plan", evUncovered: "not covered", evCost: "est. cost", evProvisional: "provisional (tomorrow's prices missing)",
    evSlots: "Scheduled slots", evSlotsEmpty: "No scheduled slots. Outside slots the charger is off.", evSlotAdd: "Add slot", evSlotSave: "Save", evSlotCancel: "Cancel", evSlotEdit: "Edit slot", evSlotDelete: "Delete slot", evSlotActive: "Active", evSlotDays: "Days", evSlotStart: "Start", evSlotEnd: "End", evSlotMode: "Mode", evSlotLimit: "Current limit (optional)", evSlotLimitNone: "No limit", evSlotEnabled: "Enabled",
    evSlotModeOff: "Off", evSlotModeFast: "Fast", evSlotModeSolar: "Solar", evSlotModeSolarMin: "Solar + minimum", evSlotModeCheap: "Cheapest hours",
    evDayMon: "Mon", evDayTue: "Tue", evDayWed: "Wed", evDayThu: "Thu", evDayFri: "Fri", evDaySat: "Sat", evDaySun: "Sun",
    evSlotErrDays: "Select at least one day.", evSlotErrTime: "Start and end times must be different.", evSlotErrOverlap: "This slot overlaps with an existing slot.", evSlotErrMax: "Maximum {max} slots allowed.", evSlotErrLimit: "Current limit must be between {min} and {max} A.", evSlotErrMode: "Select a valid charging mode.", evSlotErrSave: "Could not save scheduled slots.",
    tabResumen: "Overview", tabBaterias: "Batteries", tabControl: "Control",
    moreInfo: "Show history",
    zoomReset: "All",
    infoModel: "Model", infoSoftware: "Software", infoSerial: "Serial", infoInverter: "Inverter", infoPowerModule: "Power module",
    placeholderMsg: "This view is coming in a future phase. For now, use the Overview view.",
    cardSavings: "Savings today", savCost: "Cost today", savPaid: "Paid", savDayPaid: "You have paid", savDayEarned: "You have earned", savWithoutPaid: "Without battery you would have paid", savWithoutEarned: "Without battery you would have earned", savBarePaid: "Without panels or battery you would have paid", savBareEarned: "Without panels or battery you would have earned", savBattery: "Battery saving", savSolar: "Panels saving", savHomeCover: "Battery covering the house", savGridSale: "Battery sold to the grid", savSolarSelf: "Sun used by the house", savSolarExport: "Surplus (what would sell with no battery)", savDayTotal: "Today's total", savSince: "Since {date}: {value} saved by the battery", savSinceBoth: "Since {date}: battery {battery} · panels {solar} · total {total}", savSellBuy: "Export valued at the buy price (no export price set).", savNoData: "{hours} h without data today.", savHistory: "By month", savMonth: "Month", savColBattery: "Battery", savColSolar: "Panels", savColTotal: "Total", savNetBalance: "Settled per hour (hourly net balance).", savDetails: "Details", savTiming: "The saving is counted when the stored energy is used, and what that energy cost on the day it is charged, so it is not the difference between these costs.",
    cardFlow: "Energy flow", cardSoc: "System status", cardDaily: "Energy today",
    cardWeekly: "Weekly energy", cardPower: "Power", cardSocToday: "SOC · today",
    dailyOperationTitle: "Daily operation", dailyOperationInterval: "15 min",
    dailyOperationReal: "Real", dailyOperationCurrent: "Current", dailyOperationForecast: "Forecast",
    dailyOperationStale: "Data may be outdated", dailyOperationNoData: "No daily operation data",
    dailyOperationSolarWindow: "Solar window", dailyOperationSolarCharge: "Solar charge", dailyOperationGridCharge: "Grid charge", dailyOperationDischarge: "Battery discharge", dailyOperationEnergyToBattery: "Energy to battery", dailyOperationEnergyFromBattery: "Energy from battery", dailyOperationCause: "Cause", dailyOperationHourlyBalance: "Hourly net balance", dailyOperationHold: "Battery held in reserve",
    dailyOperationNotNeeded: "Grid charge not needed", dailyOperationGridStandby: "Grid charge if the sun falls short", dailyOperationNoAction: "No action", dailyOperationSetpoint: "Until setpoint",
    dailyOperationDelay: "Charge delayed", dailyOperationUnlock: "Estimated unlock: {time}", dailyOperationAxis: "kWh/15 min",
    dailyOperationSolar: "Solar", dailyOperationConsumption: "Consumption", dailyOperationEv: "Car", dailyOperationPlannedLoad: "Planned load", dailyOperationPlannedEstimated: "estimated",dailyOperationSoc: "Total SOC", dailyOperationSocMargin: "SOC with solar margin", dailyOperationSolarMargin: "Solar with margin", dailyOperationPrice: "Grid price", dailyOperationExportPrice: "Export price", dailyOperationLearned: "Learned profile",
    dailyOperationSinusoidal: "Sinusoidal fallback", dailyOperationGenericFallback: "Fallback estimate", dailyOperationZeroFallback: "Zero-solar fallback", dailyOperationFallback: "Fallback: {reason}", dailyOperationPlan: "Plan", dailyOperationPlanChecked: "Plan checked at {time}",
    dailyOperationObserved: "Observed", dailyOperationProjected: "Projected", dailyOperationPrevious: "Previous",
    dailyOperationNext: "Next", dailyOperationBackToNow: "Back to now", dailyOperationNow: "Now", dailyOperationCoverage: "Coverage", dailyOperationMode: "Mode",
    dailyOperationSource: "Source", dailyOperationCommanded: "Commanded", dailyOperationRuntimeCommand: "Commanded setpoint, not measured", dailyOperationRuntimeMeasured: "Measured",
    dailyOperationDSTSkipped: "DST interval skipped", dailyOperationDSTRepeated: "Repeated local hour",
    dailyOperationProvider: "Provider forecast", dailyOperationConsumptionProfile: "Consumption profile", dailyOperationLegacyDaily: "Daily estimate", dailyOperationDynamicSchedule: "Dynamic schedule", dailyOperationTimeSlot: "Time slot", dailyOperationProfileProjection: "Profile projection", dailyOperationUnavailable: "Unavailable",
    dailyOperationRealtimeNoFuture: "Real-time price has no future calendar", dailyOperationUnknown: "Unknown",
    forecastToday: "Solar forecast · 00:05", solarRemaining: "Solar remaining", expectedConsumption: "Expected consumption",
    grid: "Grid", solar: "Solar", home: "Home", battery: "Battery",
    excludedDevices: "Excluded devices",
    importing: "Importing", exporting: "Exporting",
    charging: "Charging", discharging: "Discharging", idle: "Idle",
    selfSufficiencySuffix: "% self-sufficient", units: "units",
    charge: "Charge", discharge: "Discharge", availOf: "of {value} available",
    timeToFull: "Full in {value}", timeToSoc: "{soc}% in {value}", timeToTarget: "Target in {value}", hourShort: "h",
    charged: "Charged", discharged: "Discharged",
    gridImport: "Grid imported", gridExport: "Grid exported",
    now: "now", noData: "No data", imported: "Imported", exported: "Exported",
    nowNext: "Next: {action}, {when}", nowFull: "full", nowMin: "at minimum SOC", diagAll: "All features", diagQuiet: "No warnings",
    diagPhaseProtection: "Phase protection", diagPdState: "PD state", diagNetBalance: "Net balance", diagAlarm: "Alarm",
    limitedByTemp: "Limited by temperature",
    diagNonResponsive: "No response", batRetry: "Retry", batReadOnly: "Read-only", batReadOnlyOn: "Omnibattery will stop sending commands to this battery; its own app will run it. The integration reloads for a few seconds. Continue?", batReadOnlyOff: "Omnibattery will control this battery again. The integration reloads for a few seconds. Continue?",
    diagDischargeWindow: "Discharge window", diagPredictive: "Predictive charging", diagCurtailment: "Smart pre-discharge", diagSurplusHold: "Surplus price hold", highPriceSale: "High-price sale", diagHighPriceDischarge: "High-price sale status", diagDischargeReserve: "Discharge reserve",
    diagPeak: "Peak shaving reserve", diagWeeklyCharge: "Weekly charge", diagChargeDelay: "Charge delay",
    nResponsive: "{n} no response", none: "None", forceNone: "None", disabled: "Disabled",
    noBatteriesTitle: "No batteries",
    noBatteriesMsg: "No battery devices were detected in this integration.",
    healthCells: "Health & cells",
    mTemp: "Temperature", mVoltage: "Voltage", mSoh: "State of health (SoH)", mCellMax: "Cell max", mCellMin: "Cell min",
    mCellDelta: "Δ cell @100%", mCycles: "Cycles", mEfficiency: "Efficiency", mHysteresis: "Hysteresis",
    solarMppt: "Solar (MPPT)", controls: "Controls", deviceInfo: "Device information",
    acOutput: "AC output", acInput: "AC input", toHomeGrid: "To home / grid", fromAcBus: "From AC bus",
    inverterMode: "Inverter · {state}",
    offgrid: "Off-grid", infoComm: "Comm module",
    invBackup: "Backup", invUpdating: "Updating", invCalibrating: "Calibrating", invStandby: "Standby", invBypass: "Bypass",
    active: "Active", inactive: "Inactive",
    ctlEmpty: "No controls. If this battery has disabled ones, enable them on the device (Settings → disabled entities).",
    ctlAdvanced: "Advanced settings",
    ctlArrange: "Arrange", ctlArrangeHint: "Drag a card to move it (on a touch screen, by its handle) · drag its corner to resize · controls are locked",
    ctlResize: "Drag to resize · double-click for the default size",
    ctlHide: "Hide card", ctlShow: "Show card", ctlHidden: "Hidden cards",
    ctlLock: "Lock controls", ctlUnlock: "Unlock controls",
    sysEmptyTitle: "No controls available",
    sysEmptyMsg: "This integration exposes no system controls, or they are disabled. Enable them in Settings → entities.",
    bcOperatingMode: "Operating mode", bcAllowCharge: "Allow charge", bcAllowDischarge: "Allow discharge", bcBatteryManual: "Manual battery control",
    bcSocMax: "Max SOC", bcSocMin: "Min SOC", bcTargetSoc: "Target SOC", bcForceMode: "Force mode",
    bcChargePower: "Charge power", bcDischargePower: "Discharge power",
    bcMaxCharge: "Max charge", bcMaxDischarge: "Max discharge",
    bcChargeToSoc: "Charge to SOC", bcChargeHysteresis: "Charge hysteresis", bcBackup: "Backup function", bcOffgridMode: "Off-grid mode", bcOffgridModeWarn: "With the off-grid port on (normal or economy) and something plugged in, the firmware does not charge from the grid in its usual mode. Omnibattery then sends charge commands in manual mode, which the device may save to its flash memory on every power change. If you don't use this port, set it to off.", bcEnergyExport: "Energy export",
    bcVoltageTaper: "100% charge taper", bcBatteryPhase: "Battery phase",
    secPhaseProtection: "Three-phase protection", threePhaseProtection: "Three-phase current protection",
    secManual: "Manual mode", secOffgridMeter: "Off-grid meter mode", secVacation: "Vacation mode", itemEnable: "Enable",
    secTempLimit: "Temperature charge limit", itemTempLimitC: "Temperature limit", itemTempLimitBand: "Ramp band", itemTempLimitFloor: "Minimum charge power", itemTempApplyDischarge: "Also throttle discharge",
    itemMaxContracted: "Maximum grid import", itemGridImportWindow: "Grid Import 15-min Window", grpPlanning: "Planning", grpPriceTrade: "Price-based charge & discharge", grpGridSale: "Grid sale", itemSolarSafety: "Solar safety margin", itemMinSocFloorEnable: "Guaranteed minimum SOC", itemMinSocFloor: "Minimum SOC",
    itemSocThreshold: "SOC threshold",
    itemArbitrageMargin: "Min. arbitrage margin", itemRoundTripEfficiency: "Round-trip efficiency", tagMeasured: "measured", tagDefault: "default", actUseMeasured: "Use measured", itemMaxPrice: "Charge price ceiling", itemDischargePrice: "Discharge price floor", itemMaxPriceManual: "Manual charge price ceiling", valAutoCharge: "Automatic · cheapest hours", valAutoDischarge: "Automatic · charge ceiling or today's average", itemDischargePriceManual: "Manual discharge price floor", itemPriceDischarge: "Discharge only above price", itemReevaluatePrices: "Re-evaluate now", noNewPlan: "No new plan", itemNegativePriceCharging: "Charge at negative prices", itemNotifyPlanCharge: "Charge plan", itemNotifyPlanInfo: "Plan info", itemNotifyPlanWarning: "Plan warnings", itemNotifyExecution: "Charging started", itemNotifySlotConfirmed: "Slot confirmed", itemNotifyModes: "Manual mode", itemNotifyPredictiveOff: "Predictive charging off", itemNotifyWeekly: "Weekly full charge", itemNotifyEv: "EV charging plan", itemSmartPredischarge: "Smart pre-discharge", itemSolarOffNegative: "Solar off at negative export prices", itemNegativeThreshold: "Negative feed-in price threshold", itemPredischargeReserve: "Pre-discharge: lowest SOC", itemSurplusHoldSaving: "Surplus hold min. saving",
    itemDelaySafety: "Safety margin", itemDelaySoc: "Delay target SOC", itemDelaySocEnable: "Delay target SOC enabled", itemDelayDeadband: "Balance deadband",
    secHourly: "Hourly balance", hourlyEsOnly: "Only useful in Spain (RD 244/2019) · detected country: {c}", secWeeklyFull: "Weekly full charge", itemWeeklyDay: "Full charge day", itemWeeklyDelay: "Wait for solar charge delay", itemHourlyTarget: "Target net balance", itemHourlyMaxOffset: "Max power offset", itemHourlyDeadband: "Deadband", itemHourlyHysteresis: "Hysteresis",
    secSlots: "Configured slots", itemSlot: "Slot",
    secExcluded: "Excluded devices", itemExcludedDevice: "Excluded device", itemDeviceStatus: "Status", itemSolarSurplus: "Solar surplus", itemDynamicPowerControl: "Dynamic power control", itemCoverHome: "Cover home", itemExclusionPct: "Exclusion %",
    secSysLimits: "System power limits", itemSysMaxCharge: "System max charge", itemSysMaxDischarge: "System max discharge",
    secCommon: "Common control",
    secPd: "PD controller (advanced)", itemPdEnable: "Use PD controller",
    secPrimary: "Priority between batteries", itemPrimaryBattery: "Primary battery", itemDischargeLast: "Discharge last", itemPrimaryFeedforward: "Feed the real demand forward", itemChargePriority: "Charge priority", itemObservedChargePriority: "Priority with observed batteries",
    secNotifications: "Notifications",
    secNoPd: "No-PD direct tracking", itemNoPdDelay: "Command delay",
    itemPdProfile: "Tuning profile", itemPdQuality: "Control quality",
    itemPdKp: "Proportional gain (Kp)", itemPdKd: "Derivative gain (Kd)", itemPdDeadband: "Deadband",
    itemPdMaxChange: "Max power change", itemPdDirHyst: "Direction hysteresis",
    itemPdMinCharge: "Min charge power", itemPdMinDischarge: "Min discharge power", itemPdRelayCooldown: "Relay cooldown", itemPdMinCycle: "Min cycle interval", itemPdTargetGrid: "Target grid power",
    slotSchedule: "Schedule", slotDays: "Days", slotAll: "All", slotMode: "Mode", slotManual: "Manual", slotPd: "PD",
    slotAllows: "Allows", slotChargeWord: "charge", slotDischargeWord: "discharge", slotNothing: "nothing",
    slotSocOverride: "SOC override", slotYes: "yes", slotPowerOverride: "Power override",
    slotStateLabel: "State", slotActiveWord: "active", slotInactiveWord: "inactive",
  },
  es: {
    subtitle: "Panel de Control", statusSurplusHold: "Estado de retención de excedente por precio", statusDischargeReserve: "Estado de reserva de descarga", statusPredischarge: "Estado de predescarga inteligente", statusPredictive: "Estado de la carga predictiva", statusWeekly: "Estado de la carga semanal completa", typeExcluded: "excluido", typeAdditional: "adicional", statusTempLimit: "Estado del límite de carga por temperatura",
    live: "En vivo",
    evCharger: "Cargador VE",
    flowToggle: "Cambiar diagrama",
    secAppearance: "Apariencia", accentColor: "Color de acento", accentCustom: "Color personalizado",
    accentGreen: "Verde", accentTurquoise: "Turquesa", accentBlue: "Azul", accentPurple: "Morado", accentPink: "Rosa", accentOrange: "Naranja",
    evControlled: "Controlado", evMonitorOnly: "Solo monitor", evOffline: "Desconectado", evCarUnknown: "Coche no identificado", evUnplugged: "Desconectado", tabCoche: "Coche", evPlan: "Plan de carga", evPlanEmpty: "Sin plan", evUncovered: "sin cubrir", evCost: "coste est.", evProvisional: "provisional (faltan precios de mañana)",
    evSlots: "Franjas programadas", evSlotsEmpty: "Sin franjas programadas. Fuera de las franjas el cargador está apagado.", evSlotAdd: "Añadir franja", evSlotSave: "Guardar", evSlotCancel: "Cancelar", evSlotEdit: "Editar franja", evSlotDelete: "Eliminar franja", evSlotActive: "Activa", evSlotDays: "Días", evSlotStart: "Inicio", evSlotEnd: "Fin", evSlotMode: "Modo", evSlotLimit: "Límite de corriente (opcional)", evSlotLimitNone: "Sin límite", evSlotEnabled: "Activa",
    evSlotModeOff: "Apagado", evSlotModeFast: "Rápido", evSlotModeSolar: "Solar", evSlotModeSolarMin: "Solar + mínimo", evSlotModeCheap: "Horas baratas",
    evDayMon: "Lun", evDayTue: "Mar", evDayWed: "Mié", evDayThu: "Jue", evDayFri: "Vie", evDaySat: "Sáb", evDaySun: "Dom",
    evSlotErrDays: "Selecciona al menos un día.", evSlotErrTime: "La hora de inicio y fin deben ser distintas.", evSlotErrOverlap: "Esta franja se solapa con otra existente.", evSlotErrMax: "Máximo {max} franjas permitidas.", evSlotErrLimit: "El límite de corriente debe estar entre {min} y {max} A.", evSlotErrMode: "Selecciona un modo de carga válido.", evSlotErrSave: "No se pudieron guardar las franjas programadas.",
    tabResumen: "Resumen", tabBaterias: "Baterías", tabControl: "Control",
    moreInfo: "Ver histórico",
    zoomReset: "Todo",
    infoModel: "Modelo", infoSoftware: "Software", infoSerial: "N.º serie", infoInverter: "Inversor", infoPowerModule: "Módulo de potencia",
    placeholderMsg: "Esta vista llegará en una próxima fase. Por ahora, usa la vista Resumen.",
    cardSavings: "Ahorro de hoy", savCost: "Coste de hoy", savPaid: "Pagado", savDayPaid: "Has pagado", savDayEarned: "Has ganado", savWithoutPaid: "Sin batería habrías pagado", savWithoutEarned: "Sin batería habrías ganado", savBarePaid: "Sin placas ni batería habrías pagado", savBareEarned: "Sin placas ni batería habrías ganado", savBattery: "Ahorro de la batería", savSolar: "Ahorro de las placas", savHomeCover: "Cubrir la casa con la batería", savGridSale: "Venta a red desde la batería", savSolarSelf: "Sol consumido en casa", savSolarExport: "Excedente (lo que se vendería sin batería)", savDayTotal: "Total de hoy", savSince: "Desde el {date}: {value} de ahorro de la batería", savSinceBoth: "Desde el {date}: batería {battery} · placas {solar} · total {total}", savSellBuy: "Exportación valorada al precio de compra (no hay precio de venta).", savNoData: "{hours} h sin datos hoy.", savHistory: "Por meses", savMonth: "Mes", savColBattery: "Batería", savColSolar: "Placas", savColTotal: "Total", savNetBalance: "Liquidado por horas (balance neto horario).", savDetails: "Detalles", savTiming: "El ahorro se cuenta al usar la energía guardada, y lo que costó, el día que se carga: por eso no es la resta de estos costes.",
    cardFlow: "Flujo de energía", cardSoc: "Estado del sistema", cardDaily: "Energía hoy",
    cardWeekly: "Energía semanal", cardPower: "Potencias", cardSocToday: "SOC · hoy",
    dailyOperationTitle: "Operación diaria", dailyOperationInterval: "15 min",
    dailyOperationReal: "Real", dailyOperationCurrent: "Actual", dailyOperationForecast: "Previsto",
    dailyOperationStale: "Datos posiblemente obsoletos", dailyOperationNoData: "Sin datos de operación diaria",
    dailyOperationSolarWindow: "Ventana solar", dailyOperationSolarCharge: "Carga solar", dailyOperationGridCharge: "Carga de red", dailyOperationDischarge: "Descarga de batería", dailyOperationEnergyToBattery: "Energía a batería", dailyOperationEnergyFromBattery: "Energía desde batería", dailyOperationCause: "Causa", dailyOperationHourlyBalance: "Balance neto horario", dailyOperationHold: "Batería en reserva",
    dailyOperationNotNeeded: "Carga de red no necesaria", dailyOperationGridStandby: "Carga de red si falta sol", dailyOperationNoAction: "Sin acción", dailyOperationSetpoint: "Hasta el setpoint",
    dailyOperationDelay: "Carga retrasada", dailyOperationUnlock: "Desbloqueo estimado: {time}", dailyOperationAxis: "kWh/15 min",
    dailyOperationSolar: "Solar", dailyOperationConsumption: "Consumo", dailyOperationEv: "Coche", dailyOperationPlannedLoad: "Carga prevista", dailyOperationPlannedEstimated: "estimado",dailyOperationSoc: "SOC total", dailyOperationSocMargin: "SOC con margen solar", dailyOperationSolarMargin: "Solar con margen", dailyOperationPrice: "Precio de red", dailyOperationExportPrice: "Precio de exportación", dailyOperationLearned: "Perfil aprendido",
    dailyOperationSinusoidal: "Curva sinusoidal alternativa", dailyOperationGenericFallback: "Estimación alternativa", dailyOperationZeroFallback: "Previsión solar nula", dailyOperationFallback: "Estimación alternativa: {reason}", dailyOperationPlan: "Plan", dailyOperationPlanChecked: "Plan revisado a las {time}",
    dailyOperationObserved: "Observado", dailyOperationProjected: "Previsto", dailyOperationPrevious: "Anterior",
    dailyOperationNext: "Siguiente", dailyOperationBackToNow: "Volver a la hora actual", dailyOperationNow: "Ahora", dailyOperationCoverage: "Cobertura", dailyOperationMode: "Modo",
    dailyOperationSource: "Fuente", dailyOperationCommanded: "Comandado", dailyOperationRuntimeCommand: "Consigna enviada, sin medir", dailyOperationRuntimeMeasured: "Medido",
    dailyOperationDSTSkipped: "Intervalo DST omitido", dailyOperationDSTRepeated: "Hora local repetida",
    dailyOperationProvider: "Previsión del proveedor", dailyOperationConsumptionProfile: "Perfil de consumo", dailyOperationLegacyDaily: "Estimación diaria", dailyOperationDynamicSchedule: "Plan dinámico", dailyOperationTimeSlot: "Franja horaria", dailyOperationProfileProjection: "Proyección del perfil", dailyOperationUnavailable: "No disponible",
    dailyOperationRealtimeNoFuture: "El precio en tiempo real no tiene calendario futuro", dailyOperationUnknown: "Desconocido",
    forecastToday: "Previsión solar · 00:05", solarRemaining: "Solar restante", expectedConsumption: "Consumo esperado",
    grid: "Red", solar: "Solar", home: "Casa", battery: "Batería",
    excludedDevices: "Disp. excluidos",
    importing: "Importando", exporting: "Exportando",
    charging: "Cargando", discharging: "Descargando", idle: "Reposo",
    selfSufficiencySuffix: "% autosuficiencia", units: "uds",
    charge: "Carga", discharge: "Descarga", availOf: "de {value} disponibles",
    timeToFull: "Llena en {value}", timeToSoc: "Al {soc}% en {value}", timeToTarget: "Objetivo en {value}", hourShort: "h",
    charged: "Cargada", discharged: "Descargada",
    gridImport: "Red importada", gridExport: "Red exportada",
    now: "ahora", noData: "Sin datos", imported: "Importada", exported: "Exportada",
    nowNext: "Después: {action}, {when}", nowFull: "llena", nowMin: "en su mínimo", diagAll: "Todas las funciones", diagQuiet: "Sin avisos",
    diagPhaseProtection: "Protección trifásica", diagPdState: "Estado PD", diagNetBalance: "Balance neto", diagAlarm: "Alarma",
    limitedByTemp: "Limitado por temperatura",
    diagNonResponsive: "Sin respuesta", batRetry: "Reintentar", batReadOnly: "Solo lectura", batReadOnlyOn: "Omnibattery dejará de enviar órdenes a esta batería; la controlará su propia aplicación. La integración se recarga durante unos segundos. ¿Continuar?", batReadOnlyOff: "Omnibattery volverá a controlar esta batería. La integración se recarga durante unos segundos. ¿Continuar?",
    diagDischargeWindow: "Ventana de descarga", diagPredictive: "Carga predictiva", diagCurtailment: "Predescarga inteligente", diagSurplusHold: "Retención de excedente por precio", highPriceSale: "Venta a precio alto", diagHighPriceDischarge: "Estado de venta a precio alto", diagDischargeReserve: "Reserva de descarga",
    diagPeak: "Reserva para reducción de picos", diagWeeklyCharge: "Carga semanal", diagChargeDelay: "Retardo de carga",
    nResponsive: "{n} sin respuesta", none: "Ninguna", forceNone: "Ninguno", disabled: "Desactivado",
    noBatteriesTitle: "Sin baterías",
    noBatteriesMsg: "No se detectaron dispositivos de batería en esta integración.",
    healthCells: "Salud y celdas",
    mTemp: "Temperatura", mVoltage: "Voltaje", mSoh: "Estado de salud (SoH)", mCellMax: "Celda máx", mCellMin: "Celda mín",
    mCellDelta: "Δ celda @100%", mCycles: "Ciclos", mEfficiency: "Eficiencia", mHysteresis: "Histéresis",
    solarMppt: "Solar (MPPT)", controls: "Controles", deviceInfo: "Información del dispositivo",
    acOutput: "Salida AC", acInput: "Entrada AC", toHomeGrid: "A casa / red", fromAcBus: "Desde bus AC",
    inverterMode: "Inversor · {state}",
    offgrid: "Offgrid", infoComm: "Módulo com.",
    invBackup: "Respaldo", invUpdating: "Actualizando", invCalibrating: "Calibrando", invStandby: "En espera", invBypass: "Bypass",
    active: "Activa", inactive: "Inactiva",
    ctlEmpty: "Sin controles. Si esta batería tiene alguno deshabilitado, actívalo en el dispositivo (Ajustes → entidades deshabilitadas).",
    ctlAdvanced: "Ajustes avanzados",
    ctlArrange: "Reordenar", ctlArrangeHint: "Arrastra una tarjeta para moverla (en una pantalla táctil, por su asa) · arrastra su esquina para cambiar el tamaño · controles bloqueados",
    ctlResize: "Arrastra para cambiar el tamaño · doble clic para el tamaño por defecto",
    ctlHide: "Ocultar tarjeta", ctlShow: "Mostrar tarjeta", ctlHidden: "Tarjetas ocultas",
    ctlLock: "Bloquear controles", ctlUnlock: "Desbloquear controles",
    sysEmptyTitle: "Sin controles disponibles",
    sysEmptyMsg: "Esta integración no expone controles de sistema, o están deshabilitados. Actívalos en Ajustes → entidades.",
    bcOperatingMode: "Modo de operación", bcAllowCharge: "Permitir carga", bcAllowDischarge: "Permitir descarga", bcBatteryManual: "Control manual de batería",
    bcSocMax: "SOC máximo", bcSocMin: "SOC mínimo", bcTargetSoc: "SOC objetivo", bcForceMode: "Modo forzado",
    bcChargePower: "Potencia de carga", bcDischargePower: "Potencia de descarga",
    bcMaxCharge: "Máx. carga", bcMaxDischarge: "Máx. descarga",
    bcChargeToSoc: "Cargar hasta SOC", bcChargeHysteresis: "Histéresis de carga", bcBackup: "Función de respaldo", bcOffgridMode: "Modo off-grid", bcOffgridModeWarn: "Con el puerto off-grid activo (normal o económico) y algo enchufado, el firmware no carga desde la red en su modo habitual. Omnibattery envía entonces las órdenes de carga en modo manual, que el equipo puede guardar en su memoria flash en cada cambio de potencia. Si no usas este puerto, déjalo en off.", bcEnergyExport: "Exportación de energía",
    bcVoltageTaper: "Reducción carga 100%", bcBatteryPhase: "Fase de la batería",
    secPhaseProtection: "Protección trifásica", threePhaseProtection: "Protección de corriente trifásica",
    secManual: "Modo manual", secOffgridMeter: "Modo de medidor off-grid", secVacation: "Modo vacaciones", itemEnable: "Activar",
    secTempLimit: "Límite de carga por temperatura", itemTempLimitC: "Límite de temperatura", itemTempLimitBand: "Banda de reducción", itemTempLimitFloor: "Potencia de carga mínima", itemTempApplyDischarge: "Reducir también la descarga",
    itemMaxContracted: "Máximo de importación de red", itemGridImportWindow: "Ventana de 15 min de Importación de Red", grpPlanning: "Planificación", grpPriceTrade: "Carga y descarga según el precio", grpGridSale: "Venta a la red", itemSolarSafety: "Margen de seguridad solar", itemMinSocFloorEnable: "SOC mínimo garantizado", itemMinSocFloor: "SOC mínimo",
    itemSocThreshold: "Umbral de SOC",
    itemArbitrageMargin: "Margen mínimo de arbitraje", itemRoundTripEfficiency: "Eficiencia de ciclo completo", tagMeasured: "medido", tagDefault: "por defecto", actUseMeasured: "Usar la medida", itemMaxPrice: "Techo de precio de carga", itemDischargePrice: "Suelo de precio de descarga", itemMaxPriceManual: "Techo de precio de carga manual", valAutoCharge: "Automático · horas más baratas", valAutoDischarge: "Automático · techo de carga o media de hoy", itemDischargePriceManual: "Suelo de precio de descarga manual", itemPriceDischarge: "Descargar solo si precio alto", itemReevaluatePrices: "Reevaluar ahora", noNewPlan: "Sin plan nuevo", itemNegativePriceCharging: "Cargar con precios negativos", itemNotifyPlanCharge: "Plan con carga", itemNotifyPlanInfo: "Plan informativo", itemNotifyPlanWarning: "Avisos del plan", itemNotifyExecution: "Carga iniciada", itemNotifySlotConfirmed: "Tramo confirmado", itemNotifyModes: "Modo manual", itemNotifyPredictiveOff: "Predictiva desactivada", itemNotifyWeekly: "Carga completa semanal", itemNotifyEv: "Plan del coche", itemSmartPredischarge: "Predescarga inteligente", itemSolarOffNegative: "Solar apagada con precio de inyección negativo", itemNegativeThreshold: "Umbral de precio de inyección negativo", itemPredischargeReserve: "Predescarga: SOC más bajo", itemSurplusHoldSaving: "Ahorro mínimo para retener excedente",
    itemDelaySafety: "Margen de seguridad", itemDelaySoc: "SOC objetivo de retardo", itemDelaySocEnable: "SOC objetivo de retardo activo", itemDelayDeadband: "Banda muerta de balance",
    secHourly: "Balance horario", hourlyEsOnly: "Solo útil en España (RD 244/2019) · país detectado: {c}", secWeeklyFull: "Carga semanal completa", itemWeeklyDay: "Día de carga completa", itemWeeklyDelay: "Esperar al retraso por solar", itemHourlyTarget: "Objetivo de balance neto", itemHourlyMaxOffset: "Offset máx. de potencia", itemHourlyDeadband: "Banda muerta", itemHourlyHysteresis: "Histéresis",
    secSlots: "Franjas configuradas", itemSlot: "Franja",
    secExcluded: "Dispositivos excluidos", itemExcludedDevice: "Dispositivo excluido", itemDeviceStatus: "Estado", itemSolarSurplus: "Excedente solar", itemDynamicPowerControl: "Control dinámico de potencia", itemCoverHome: "Cubrir hogar", itemExclusionPct: "% excluido",
    secSysLimits: "Límites de potencia del sistema", itemSysMaxCharge: "Máx. carga del sistema", itemSysMaxDischarge: "Máx. descarga del sistema",
    secCommon: "Control común",
    secPd: "Controlador PD (avanzado)", itemPdEnable: "Usar controlador PD",
    secPrimary: "Prioridad entre baterías", itemPrimaryBattery: "Batería principal", itemDischargeLast: "Descargar la última", itemPrimaryFeedforward: "Anticipar la demanda real", itemChargePriority: "Prioridad de carga", itemObservedChargePriority: "Prioridad con baterías no controladas",
    secNotifications: "Notificaciones",
    secNoPd: "Seguimiento directo sin PD", itemNoPdDelay: "Retardo de orden",
    itemPdProfile: "Perfil de ajuste", itemPdQuality: "Calidad de control",
    itemPdKp: "Ganancia proporcional (Kp)", itemPdKd: "Ganancia derivativa (Kd)", itemPdDeadband: "Banda muerta",
    itemPdMaxChange: "Cambio máx. de potencia", itemPdDirHyst: "Histéresis de dirección",
    itemPdMinCharge: "Potencia mín. de carga", itemPdMinDischarge: "Potencia mín. de descarga", itemPdRelayCooldown: "Tiempo mín. de relé", itemPdMinCycle: "Intervalo mín. de ciclo", itemPdTargetGrid: "Potencia objetivo de red",
    slotSchedule: "Horario", slotDays: "Días", slotAll: "Todas", slotMode: "Modo", slotManual: "Manual", slotPd: "PD",
    slotAllows: "Permite", slotChargeWord: "carga", slotDischargeWord: "descarga", slotNothing: "nada",
    slotSocOverride: "SOC override", slotYes: "sí", slotPowerOverride: "Potencia override",
    slotStateLabel: "Estado", slotActiveWord: "activa", slotInactiveWord: "inactiva",
  },
  ca: {
    subtitle: "Tauler de control", statusSurplusHold: "Estat de retenció d'excedent per preu", statusDischargeReserve: "Estat de reserva de descàrrega", statusPredischarge: "Estat de predescàrrega intel·ligent", statusPredictive: "Estat de la càrrega predictiva", statusWeekly: "Estat de la càrrega setmanal completa", typeExcluded: "exclòs", typeAdditional: "addicional", statusTempLimit: "Estat del límit de càrrega per temperatura",
    ctlLock: "Bloqueja els controls", ctlUnlock: "Desbloqueja els controls",
    ctlArrange: "Reordena", ctlArrangeHint: "Arrossega una targeta per moure-la (en una pantalla tàctil, per la seva nansa) · arrossega'n la cantonada per canviar-ne la mida · controls bloquejats",
    ctlResize: "Arrossega per canviar la mida · doble clic per a la mida per defecte",
    ctlHide: "Amaga la targeta", ctlShow: "Mostra la targeta", ctlHidden: "Targetes amagades",
    live: "En directe",
    evCharger: "Carregador VE",
    flowToggle: "Canviar diagrama",
    secAppearance: "Aparença", accentColor: "Color d'accent", accentCustom: "Color personalitzat",
    accentGreen: "Verd", accentTurquoise: "Turquesa", accentBlue: "Blau", accentPurple: "Porpra", accentPink: "Rosa", accentOrange: "Taronja",
    evControlled: "Controlat", evMonitorOnly: "Només monitor", evOffline: "Desconnectat", evCarUnknown: "Cotxe no identificat", evUnplugged: "Desconnectat", tabCoche: "Cotxe", evPlan: "Pla de càrrega", evPlanEmpty: "Sense pla", evUncovered: "sense cobrir", evCost: "cost est.", evProvisional: "provisional (falten preus de demà)",
    evSlots: "Franges programades", evSlotsEmpty: "Sense franges programades. Fora de les franges el carregador està apagat.", evSlotAdd: "Afegeix franja", evSlotSave: "Desa", evSlotCancel: "Cancel·la", evSlotEdit: "Edita franja", evSlotDelete: "Suprimeix franja", evSlotActive: "Activa", evSlotDays: "Dies", evSlotStart: "Inici", evSlotEnd: "Fi", evSlotMode: "Mode", evSlotLimit: "Límit de corrent (opcional)", evSlotLimitNone: "Sense límit", evSlotEnabled: "Activa",
    evSlotModeOff: "Apagat", evSlotModeFast: "Ràpid", evSlotModeSolar: "Solar", evSlotModeSolarMin: "Solar + mínim", evSlotModeCheap: "Hores barates",
    evDayMon: "Dl", evDayTue: "Dm", evDayWed: "Dc", evDayThu: "Dj", evDayFri: "Dv", evDaySat: "Ds", evDaySun: "Dg",
    evSlotErrDays: "Selecciona almenys un dia.", evSlotErrTime: "L'hora d'inici i de fi han de ser diferents.", evSlotErrOverlap: "Aquesta franja es solapa amb una altra existent.", evSlotErrMax: "Màxim {max} franges permeses.", evSlotErrLimit: "El límit de corrent ha d'estar entre {min} i {max} A.", evSlotErrMode: "Selecciona un mode de càrrega vàlid.", evSlotErrSave: "No s'han pogut desar les franges programades.",
    tabResumen: "Resum", tabBaterias: "Bateries", tabControl: "Control",
    moreInfo: "Veure històric",
    zoomReset: "Tot",
    infoModel: "Model", infoSoftware: "Programari", infoSerial: "Núm. sèrie", infoInverter: "Inversor", infoPowerModule: "Mòdul de potència",
    placeholderMsg: "Aquesta vista arribarà en una fase futura. De moment, fes servir la vista Resum.",
    cardSavings: "Estalvi d'avui", savCost: "Cost d'avui", savPaid: "Pagat", savDayPaid: "Has pagat", savDayEarned: "Has guanyat", savWithoutPaid: "Sense bateria hauries pagat", savWithoutEarned: "Sense bateria hauries guanyat", savBarePaid: "Sense plaques ni bateria hauries pagat", savBareEarned: "Sense plaques ni bateria hauries guanyat", savBattery: "Estalvi de la bateria", savSolar: "Estalvi de les plaques", savHomeCover: "Cobrir la casa amb la bateria", savGridSale: "Venda a xarxa des de la bateria", savSolarSelf: "Sol consumit a casa", savSolarExport: "Excedent (el que es vendria sense bateria)", savDayTotal: "Total d'avui", savSince: "Des del {date}: {value} d'estalvi de la bateria", savSinceBoth: "Des del {date}: bateria {battery} · plaques {solar} · total {total}", savSellBuy: "Exportació valorada al preu de compra (no hi ha preu de venda).", savNoData: "{hours} h sense dades avui.", savHistory: "Per mesos", savMonth: "Mes", savColBattery: "Bateria", savColSolar: "Plaques", savColTotal: "Total", savNetBalance: "Liquidat per hores (balanç net horari).", savDetails: "Detalls", savTiming: "L'estalvi es compta en fer servir l'energia desada, i el que va costar, el dia que es carrega: per això no és la resta d'aquests costos.",
    cardFlow: "Flux d'energia", cardSoc: "Estat del sistema", cardDaily: "Energia avui",
    cardWeekly: "Energia setmanal", cardPower: "Potències", cardSocToday: "SOC · avui",
    dailyOperationTitle: "Operació diària", dailyOperationInterval: "15 min",
    dailyOperationReal: "Real", dailyOperationCurrent: "Actual", dailyOperationForecast: "Previst",
    dailyOperationStale: "Dades possiblement obsoletes", dailyOperationNoData: "Sense dades d'operació diària",
    dailyOperationSolarWindow: "Finestra solar", dailyOperationSolarCharge: "Càrrega solar", dailyOperationGridCharge: "Càrrega de xarxa", dailyOperationDischarge: "Descàrrega de bateria", dailyOperationEnergyToBattery: "Energia a la bateria", dailyOperationEnergyFromBattery: "Energia des de la bateria", dailyOperationCause: "Causa", dailyOperationHourlyBalance: "Balanç net horari", dailyOperationHold: "Bateria en reserva",
    dailyOperationNotNeeded: "Càrrega de xarxa no necessària", dailyOperationGridStandby: "Càrrega de xarxa si falta sol", dailyOperationNoAction: "Sense acció", dailyOperationSetpoint: "Fins al setpoint",
    dailyOperationDelay: "Càrrega retardada", dailyOperationUnlock: "Desbloqueig estimat: {time}", dailyOperationAxis: "kWh/15 min",
    dailyOperationSolar: "Solar", dailyOperationConsumption: "Consum", dailyOperationEv: "Cotxe", dailyOperationPlannedLoad: "Càrrega prevista", dailyOperationPlannedEstimated: "estimat",dailyOperationSoc: "SOC total", dailyOperationSocMargin: "SOC amb marge solar", dailyOperationSolarMargin: "Solar amb marge", dailyOperationPrice: "Preu de xarxa", dailyOperationExportPrice: "Preu d'exportació", dailyOperationLearned: "Perfil après",
    dailyOperationSinusoidal: "Corba sinusoidal alternativa", dailyOperationGenericFallback: "Estimació alternativa", dailyOperationZeroFallback: "Previsió solar nul·la", dailyOperationFallback: "Estimació alternativa: {reason}", dailyOperationPlan: "Pla", dailyOperationPlanChecked: "Pla revisat a les {time}",
    dailyOperationObserved: "Observat", dailyOperationProjected: "Previst", dailyOperationPrevious: "Anterior",
    dailyOperationNext: "Següent", dailyOperationBackToNow: "Torna a l'hora actual", dailyOperationNow: "Ara", dailyOperationCoverage: "Cobertura", dailyOperationMode: "Mode",
    dailyOperationSource: "Font", dailyOperationCommanded: "Comandat", dailyOperationRuntimeCommand: "Consigna enviada, sense mesurar", dailyOperationRuntimeMeasured: "Mesurat",
    dailyOperationDSTSkipped: "Interval DST omès", dailyOperationDSTRepeated: "Hora local repetida",
    dailyOperationProvider: "Previsió del proveïdor", dailyOperationConsumptionProfile: "Perfil de consum", dailyOperationLegacyDaily: "Estimació diària", dailyOperationDynamicSchedule: "Pla dinàmic", dailyOperationTimeSlot: "Franja horària", dailyOperationProfileProjection: "Projecció del perfil", dailyOperationUnavailable: "No disponible",
    dailyOperationRealtimeNoFuture: "El preu en temps real no té calendari futur", dailyOperationUnknown: "Desconegut",
    forecastToday: "Previsió solar · 00:05", solarRemaining: "Solar restant", expectedConsumption: "Consum esperat",
    grid: "Xarxa", solar: "Solar", home: "Casa", battery: "Bateria",
    excludedDevices: "Disp. exclosos",
    importing: "Important", exporting: "Exportant",
    charging: "Carregant", discharging: "Descarregant", idle: "Repòs",
    selfSufficiencySuffix: "% autosuficiència", units: "uts",
    charge: "Càrrega", discharge: "Descàrrega", availOf: "de {value} disponibles",
    timeToFull: "Plena en {value}", timeToSoc: "Al {soc}% en {value}", timeToTarget: "Objectiu en {value}", hourShort: "h",
    charged: "Carregada", discharged: "Descarregada",
    gridImport: "Xarxa importada", gridExport: "Xarxa exportada",
    now: "ara", noData: "Sense dades", imported: "Importada", exported: "Exportada",
    nowNext: "Després: {action}, {when}", nowFull: "plena", nowMin: "al mínim", diagAll: "Totes les funcions", diagQuiet: "Sense avisos",
    diagPhaseProtection: "Protecció trifàsica", diagPdState: "Estat PD", diagNetBalance: "Balanç net", diagAlarm: "Alarma",
    limitedByTemp: "Limitat per temperatura",
    diagNonResponsive: "Sense resposta", batRetry: "Reintenta", batReadOnly: "Només lectura", batReadOnlyOn: "L'Omnibattery deixarà d'enviar ordres a aquesta bateria; la controlarà la seva pròpia aplicació. La integració es recarrega durant uns segons. Voleu continuar?", batReadOnlyOff: "L'Omnibattery tornarà a controlar aquesta bateria. La integració es recarrega durant uns segons. Voleu continuar?",
    diagDischargeWindow: "Finestra de descàrrega", diagPredictive: "Càrrega predictiva", diagCurtailment: "Predescàrrega intel·ligent", diagSurplusHold: "Retenció d'excedent per preu", highPriceSale: "Venda a preu alt", diagHighPriceDischarge: "Estat de venda a preu alt", diagDischargeReserve: "Reserva de descàrrega",
    diagPeak: "Reserva per a reducció de pics", diagWeeklyCharge: "Càrrega setmanal", diagChargeDelay: "Retard de càrrega",
    nResponsive: "{n} sense resposta", none: "Cap", forceNone: "Cap", disabled: "Desactivat",
    noBatteriesTitle: "Sense bateries",
    noBatteriesMsg: "No s'han detectat dispositius de bateria en aquesta integració.",
    healthCells: "Salut i cel·les",
    mTemp: "Temperatura", mVoltage: "Voltatge", mSoh: "Estat de salut (SoH)", mCellMax: "Cel·la màx", mCellMin: "Cel·la mín",
    mCellDelta: "Δ cel·la @100%", mCycles: "Cicles", mEfficiency: "Eficiència", mHysteresis: "Histèresi",
    solarMppt: "Solar (MPPT)", controls: "Controls", deviceInfo: "Informació del dispositiu",
    acOutput: "Sortida CA", acInput: "Entrada CA", toHomeGrid: "A casa / xarxa", fromAcBus: "Des del bus CA",
    inverterMode: "Inversor · {state}",
    offgrid: "Offgrid", infoComm: "Mòdul com.",
    invBackup: "Reserva", invUpdating: "Actualitzant", invCalibrating: "Calibrant", invStandby: "En espera", invBypass: "Bypass",
    active: "Activa", inactive: "Inactiva",
    ctlEmpty: "Sense controls. Si aquesta bateria en té algun de deshabilitat, activa'l al dispositiu (Configuració → entitats deshabilitades).",
    ctlAdvanced: "Ajustos avançats",
    sysEmptyTitle: "Sense controls disponibles",
    sysEmptyMsg: "Aquesta integració no exposa controls de sistema, o estan deshabilitats. Activa'ls a Configuració → entitats.",
    bcOperatingMode: "Mode d'operació", bcAllowCharge: "Permet la càrrega", bcAllowDischarge: "Permet la descàrrega", bcBatteryManual: "Control manual de la bateria",
    bcSocMax: "SOC màxim", bcSocMin: "SOC mínim", bcTargetSoc: "SOC objectiu", bcForceMode: "Mode forçat",
    bcChargePower: "Potència de càrrega", bcDischargePower: "Potència de descàrrega",
    bcMaxCharge: "Màx. càrrega", bcMaxDischarge: "Màx. descàrrega",
    bcChargeToSoc: "Carregar fins a SOC", bcChargeHysteresis: "Histèresi de càrrega", bcBackup: "Funció de reserva", bcOffgridMode: "Mode fora de xarxa", bcOffgridModeWarn: "Amb el port fora de xarxa actiu (normal o econòmic) i alguna cosa endollada, el firmware no carrega des de la xarxa en el seu mode habitual. Omnibattery envia aleshores les ordres de càrrega en mode manual, que l'equip pot desar a la seva memòria flash a cada canvi de potència. Si no fas servir aquest port, deixa'l en off.", bcEnergyExport: "Exportació d'energia",
    bcVoltageTaper: "Reducció càrrega 100%", bcActiveBalance: "Balanç actiu",
    secManual: "Mode manual", secOffgridMeter: "Mode de mesurador off-grid", secVacation: "Mode vacances", itemEnable: "Activar",
    secTempLimit: "Límit de càrrega per temperatura", itemTempLimitC: "Límit de temperatura", itemTempLimitBand: "Banda de reducció", itemTempLimitFloor: "Potència de càrrega mínima", itemTempApplyDischarge: "Redueix també la descàrrega",
    itemMaxContracted: "Màxim d'importació de xarxa", itemGridImportWindow: "Finestra de 15 min d'Importació de Xarxa", grpPlanning: "Planificació", grpPriceTrade: "Càrrega i descàrrega segons el preu", grpGridSale: "Venda a la xarxa", itemSolarSafety: "Marge de seguretat solar", itemMinSocFloorEnable: "SOC mínim garantit", itemMinSocFloor: "SOC mínim",
    itemSocThreshold: "Llindar de SOC",
    itemArbitrageMargin: "Marge mínim d'arbitratge", itemRoundTripEfficiency: "Eficiència de cicle complet", tagMeasured: "mesurat", tagDefault: "per defecte", actUseMeasured: "Fer servir la mesurada", itemMaxPrice: "Sostre de preu de càrrega", itemDischargePrice: "Terra de preu de descàrrega", itemMaxPriceManual: "Sostre de preu de càrrega manual", valAutoCharge: "Automàtic · hores més barates", valAutoDischarge: "Automàtic · sostre de càrrega o mitjana d'avui", itemDischargePriceManual: "Terra de preu de descàrrega manual", itemPriceDischarge: "Descarregar només si preu alt", itemReevaluatePrices: "Reavaluar ara", noNewPlan: "Cap pla nou", itemNegativePriceCharging: "Carregar amb preus negatius", itemNotifyPlanCharge: "Pla amb càrrega", itemNotifyPlanInfo: "Pla informatiu", itemNotifyPlanWarning: "Avisos del pla", itemNotifyExecution: "Càrrega iniciada", itemNotifySlotConfirmed: "Franja confirmada", itemNotifyModes: "Mode manual", itemNotifyPredictiveOff: "Predictiva desactivada", itemNotifyWeekly: "Càrrega completa setmanal", itemNotifyEv: "Pla del cotxe", itemSmartPredischarge: "Predescàrrega intel·ligent", itemSolarOffNegative: "Solar apagada amb preu d'injecció negatiu", itemNegativeThreshold: "Llindar de preu d'injecció negatiu", itemPredischargeReserve: "Predescàrrega: SOC més baix", itemSurplusHoldSaving: "Estalvi mínim per retenir excedent",
    itemDelaySafety: "Marge de seguretat", itemDelaySoc: "SOC objectiu de retard", itemDelaySocEnable: "SOC objectiu de retard actiu", itemDelayDeadband: "Banda morta de balanç",
    secHourly: "Balanç horari", hourlyEsOnly: "Només útil a Espanya (RD 244/2019) · país detectat: {c}", secWeeklyFull: "Càrrega setmanal completa", itemWeeklyDay: "Dia de càrrega completa", itemWeeklyDelay: "Espera el retard per solar", itemHourlyTarget: "Objectiu de balanç net", itemHourlyMaxOffset: "Offset màx. de potència", itemHourlyDeadband: "Banda morta", itemHourlyHysteresis: "Histèresi",
    secSlots: "Franges configurades", itemSlot: "Franja",
    secExcluded: "Dispositius exclosos", itemExcludedDevice: "Dispositiu exclòs", itemDeviceStatus: "Estat", itemSolarSurplus: "Excedent solar", itemDynamicPowerControl: "Control dinàmic de potència", itemCoverHome: "Cobre la llar", itemExclusionPct: "% exclòs",
    secSysLimits: "Límits de potència del sistema", itemSysMaxCharge: "Màx. càrrega del sistema", itemSysMaxDischarge: "Màx. descàrrega del sistema",
    secCommon: "Control comú",
    secPd: "Controlador PD (avançat)",
    secPrimary: "Prioritat entre bateries", itemPrimaryBattery: "Bateria principal", itemDischargeLast: "Descarregar l'última", itemPrimaryFeedforward: "Anticipar la demanda real", itemChargePriority: "Prioritat de càrrega", itemObservedChargePriority: "Prioritat amb bateries no controlades",
    secNotifications: "Notificacions",
    secNoPd: "Seguiment directe sense PD", itemNoPdDelay: "Retard d'ordre",
    itemPdProfile: "Perfil d'ajust", itemPdQuality: "Qualitat de control",
    itemPdKp: "Guany proporcional (Kp)", itemPdKd: "Guany derivatiu (Kd)", itemPdDeadband: "Banda morta",
    itemPdMaxChange: "Canvi màx. de potència", itemPdDirHyst: "Histèresi de direcció",
    itemPdMinCharge: "Potència mín. de càrrega", itemPdMinDischarge: "Potència mín. de descàrrega", itemPdRelayCooldown: "Temps mín. de relé", itemPdMinCycle: "Interval mín. de cicle", itemPdTargetGrid: "Potència objectiu de xarxa",
    slotSchedule: "Horari", slotDays: "Dies", slotAll: "Totes", slotMode: "Mode", slotManual: "Manual", slotPd: "PD",
    slotAllows: "Permet", slotChargeWord: "càrrega", slotDischargeWord: "descàrrega", slotNothing: "res",
    slotSocOverride: "SOC override", slotYes: "sí", slotPowerOverride: "Potència override",
    slotStateLabel: "Estat", slotActiveWord: "activa", slotInactiveWord: "inactiva",
  },
  de: {
    subtitle: "Bedienfeld", statusSurplusHold: "Status Preisbremse Solarüberschuss", statusDischargeReserve: "Status Entladereserve", statusPredischarge: "Status intelligente Vorentladung", statusPredictive: "Status prädiktives Laden", statusWeekly: "Status wöchentliche Vollladung", typeExcluded: "ausgeschlossen", typeAdditional: "zusätzlich", statusTempLimit: "Status temperaturbasierte Ladebegrenzung",
    ctlLock: "Steuerelemente sperren", ctlUnlock: "Steuerelemente entsperren",
    ctlArrange: "Anordnen", ctlArrangeHint: "Karte ziehen, um sie zu verschieben (auf einem Touchscreen am Griff) · Ecke ziehen, um die Größe zu ändern · Steuerelemente gesperrt",
    ctlResize: "Ziehen, um die Größe zu ändern · Doppelklick für die Standardgröße",
    ctlHide: "Karte ausblenden", ctlShow: "Karte einblenden", ctlHidden: "Ausgeblendete Karten",
    live: "Live",
    evCharger: "E-Auto-Lader",
    flowToggle: "Diagramm wechseln",
    secAppearance: "Darstellung", accentColor: "Akzentfarbe", accentCustom: "Eigene Farbe",
    accentGreen: "Grün", accentTurquoise: "Türkis", accentBlue: "Blau", accentPurple: "Violett", accentPink: "Rosa", accentOrange: "Orange",
    evControlled: "Gesteuert", evMonitorOnly: "Nur Überwachung", evOffline: "Offline", evCarUnknown: "Auto nicht erkannt", evUnplugged: "Nicht angeschlossen", tabCoche: "Auto", evPlan: "Ladeplan", evPlanEmpty: "Kein Plan", evUncovered: "nicht gedeckt", evCost: "gesch. Kosten", evProvisional: "vorläufig (Preise für morgen fehlen)",
    evSlots: "Zeitfenster", evSlotsEmpty: "Keine Zeitfenster konfiguriert. Außerhalb ist das Ladegerät aus.", evSlotAdd: "Zeitfenster hinzufügen", evSlotSave: "Speichern", evSlotCancel: "Abbrechen", evSlotEdit: "Zeitfenster bearbeiten", evSlotDelete: "Zeitfenster löschen", evSlotActive: "Aktiv", evSlotDays: "Tage", evSlotStart: "Beginn", evSlotEnd: "Ende", evSlotMode: "Modus", evSlotLimit: "Stromgrenze (optional)", evSlotLimitNone: "Kein Limit", evSlotEnabled: "Aktiviert",
    evSlotModeOff: "Aus", evSlotModeFast: "Schnell", evSlotModeSolar: "Solar", evSlotModeSolarMin: "Solar + Minimum", evSlotModeCheap: "Günstigste Stunden",
    evDayMon: "Mo", evDayTue: "Di", evDayWed: "Mi", evDayThu: "Do", evDayFri: "Fr", evDaySat: "Sa", evDaySun: "So",
    evSlotErrDays: "Mindestens einen Tag auswählen.", evSlotErrTime: "Start- und Endzeit müssen unterschiedlich sein.", evSlotErrOverlap: "Dieses Zeitfenster überschneidet sich mit einem bestehenden.", evSlotErrMax: "Maximal {max} Zeitfenster erlaubt.", evSlotErrLimit: "Die Stromgrenze muss zwischen {min} und {max} A liegen.", evSlotErrMode: "Einen gültigen Lademodus auswählen.", evSlotErrSave: "Zeitfenster konnten nicht gespeichert werden.",
    tabResumen: "Übersicht", tabBaterias: "Batterien", tabControl: "Steuerung",
    moreInfo: "Verlauf anzeigen",
    zoomReset: "Alles",
    infoModel: "Modell", infoSoftware: "Software", infoSerial: "Seriennr.", infoInverter: "Wechselrichter", infoPowerModule: "Leistungsmodul",
    placeholderMsg: "Diese Ansicht kommt in einer späteren Phase. Nutze vorerst die Übersicht.",
    cardSavings: "Ersparnis heute", savCost: "Kosten heute", savPaid: "Bezahlt", savDayPaid: "Du hast bezahlt", savDayEarned: "Du hast verdient", savWithoutPaid: "Ohne Batterie hättest du bezahlt", savWithoutEarned: "Ohne Batterie hättest du verdient", savBarePaid: "Ohne Solar und Batterie hättest du bezahlt", savBareEarned: "Ohne Solar und Batterie hättest du verdient", savBattery: "Ersparnis der Batterie", savSolar: "Ersparnis der Solaranlage", savHomeCover: "Haus aus der Batterie versorgt", savGridSale: "Aus der Batterie ins Netz verkauft", savSolarSelf: "Im Haus verbrauchte Sonne", savSolarExport: "Überschuss (Verkauf ohne Batterie)", savDayTotal: "Gesamt heute", savSince: "Seit {date}: {value} durch die Batterie gespart", savSinceBoth: "Seit {date}: Batterie {battery} · Solar {solar} · gesamt {total}", savSellBuy: "Einspeisung zum Bezugspreis bewertet (kein Einspeisepreis gesetzt).", savNoData: "{hours} h ohne Daten heute.", savHistory: "Nach Monaten", savMonth: "Monat", savColBattery: "Batterie", savColSolar: "Solar", savColTotal: "Gesamt", savNetBalance: "Stundenweise abgerechnet (stündliche Saldierung).", savDetails: "Details", savTiming: "Die Ersparnis zählt, wenn die gespeicherte Energie genutzt wird, ihre Kosten am Tag des Ladens. Sie ist daher nicht die Differenz dieser Kosten.",
    cardFlow: "Energiefluss", cardSoc: "Systemstatus", cardDaily: "Energie heute",
    cardWeekly: "Wochenenergie", cardPower: "Leistung", cardSocToday: "SOC · heute",
    dailyOperationTitle: "Tagesbetrieb", dailyOperationInterval: "15 Min.",
    dailyOperationReal: "Ist", dailyOperationCurrent: "Aktuell", dailyOperationForecast: "Prognose",
    dailyOperationStale: "Daten möglicherweise veraltet", dailyOperationNoData: "Keine Tagesbetriebsdaten",
    dailyOperationSolarWindow: "Solarfenster", dailyOperationSolarCharge: "Solarladung", dailyOperationGridCharge: "Netzladung", dailyOperationDischarge: "Batterieentladung", dailyOperationEnergyToBattery: "Energie zur Batterie", dailyOperationEnergyFromBattery: "Energie aus der Batterie", dailyOperationCause: "Ursache", dailyOperationHourlyBalance: "Stündlicher Netzausgleich", dailyOperationHold: "Batterie in Reserve",
    dailyOperationNotNeeded: "Keine Netzladung erforderlich", dailyOperationGridStandby: "Netzladung, falls die Sonne nicht reicht", dailyOperationNoAction: "Keine Aktion", dailyOperationSetpoint: "Bis zum Sollwert",
    dailyOperationDelay: "Laden verzögert", dailyOperationUnlock: "Voraussichtliche Freigabe: {time}", dailyOperationAxis: "kWh/15 Min.",
    dailyOperationSolar: "Solar", dailyOperationConsumption: "Verbrauch", dailyOperationEv: "Auto", dailyOperationPlannedLoad: "Geplante Last", dailyOperationPlannedEstimated: "geschätzt",dailyOperationSoc: "Gesamt-SOC", dailyOperationSocMargin: "SOC mit Solarmarge", dailyOperationSolarMargin: "Solar mit Marge", dailyOperationPrice: "Netzpreis", dailyOperationExportPrice: "Einspeisepreis", dailyOperationLearned: "Gelerntes Profil",
    dailyOperationSinusoidal: "Sinusförmige Ersatzkurve", dailyOperationGenericFallback: "Ersatzprognose", dailyOperationZeroFallback: "Solarprognose ohne Ertrag", dailyOperationFallback: "Ersatzprognose: {reason}", dailyOperationPlan: "Plan", dailyOperationPlanChecked: "Plan geprüft um {time}",
    dailyOperationObserved: "Beobachtet", dailyOperationProjected: "Prognostiziert", dailyOperationPrevious: "Zurück",
    dailyOperationNext: "Weiter", dailyOperationBackToNow: "Zurück zur aktuellen Zeit", dailyOperationNow: "Jetzt", dailyOperationCoverage: "Abdeckung", dailyOperationMode: "Modus",
    dailyOperationSource: "Quelle", dailyOperationCommanded: "Angesteuert", dailyOperationRuntimeCommand: "Vorgegebener Sollwert, nicht gemessen", dailyOperationRuntimeMeasured: "Gemessen",
    dailyOperationDSTSkipped: "DST-Intervall übersprungen", dailyOperationDSTRepeated: "Wiederholte Ortszeit",
    dailyOperationProvider: "Anbieterprognose", dailyOperationConsumptionProfile: "Verbrauchsprofil", dailyOperationLegacyDaily: "Tagesschätzung", dailyOperationDynamicSchedule: "Dynamischer Zeitplan", dailyOperationTimeSlot: "Zeitfenster", dailyOperationProfileProjection: "Profilprojektion", dailyOperationUnavailable: "Nicht verfügbar",
    dailyOperationRealtimeNoFuture: "Echtzeitpreis hat keinen Zukunftskalender", dailyOperationUnknown: "Unbekannt",
    forecastToday: "Solarprognose · 00:05", solarRemaining: "Verbleibende Solarenergie", expectedConsumption: "Erwarteter Verbrauch",
    grid: "Netz", solar: "Solar", home: "Haus", battery: "Batterie",
    excludedDevices: "Ausgeschl. Geräte",
    importing: "Bezug", exporting: "Einspeisung",
    charging: "Laden", discharging: "Entladen", idle: "Bereit",
    selfSufficiencySuffix: "% Autarkie", units: "Einh.",
    charge: "Laden", discharge: "Entladen", availOf: "von {value} verfügbar",
    timeToFull: "Voll in {value}", timeToSoc: "{soc}% in {value}", timeToTarget: "Ziel in {value}", hourShort: "h",
    charged: "Geladen", discharged: "Entladen",
    gridImport: "Netzbezug", gridExport: "Netzeinspeisung",
    now: "jetzt", noData: "Keine Daten", imported: "Bezug", exported: "Einspeisung",
    nowNext: "Danach: {action}, {when}", nowFull: "voll", nowMin: "am Minimum", diagAll: "Alle Funktionen", diagQuiet: "Keine Warnungen",
    diagPhaseProtection: "Phasenschutz", diagPdState: "PD-Status", diagNetBalance: "Netto-Balance", diagAlarm: "Alarm",
    limitedByTemp: "Temperaturbedingt gedrosselt",
    diagNonResponsive: "Keine Antwort", batRetry: "Erneut versuchen", batReadOnly: "Nur lesen", batReadOnlyOn: "Omnibattery sendet dieser Batterie keine Befehle mehr; ihre eigene App steuert sie. Die Integration wird für einige Sekunden neu geladen. Fortfahren?", batReadOnlyOff: "Omnibattery steuert diese Batterie wieder. Die Integration wird für einige Sekunden neu geladen. Fortfahren?",
    diagDischargeWindow: "Entladefenster", diagPredictive: "Prädiktives Laden", diagCurtailment: "Intelligente Vorentladung", diagSurplusHold: "Preisbremse Solarüberschuss", highPriceSale: "Verkauf bei Hochpreis", diagHighPriceDischarge: "Status Verkauf bei Hochpreis", diagDischargeReserve: "Entladereserve",
    diagPeak: "Reserve für Spitzenlastkappung", diagWeeklyCharge: "Wöchentliche Ladung", diagChargeDelay: "Ladeverzögerung",
    nResponsive: "{n} ohne Antwort", none: "Keine", forceNone: "Keiner", disabled: "Deaktiviert",
    noBatteriesTitle: "Keine Batterien",
    noBatteriesMsg: "In dieser Integration wurden keine Batteriegeräte erkannt.",
    healthCells: "Zustand & Zellen",
    mTemp: "Temperatur", mVoltage: "Spannung", mSoh: "Gesundheitszustand (SoH)", mCellMax: "Zelle max", mCellMin: "Zelle min",
    mCellDelta: "Δ Zelle @100%", mCycles: "Zyklen", mEfficiency: "Effizienz", mHysteresis: "Hysterese",
    solarMppt: "Solar (MPPT)", controls: "Steuerung", deviceInfo: "Geräteinformationen",
    acOutput: "AC-Ausgang", acInput: "AC-Eingang", toHomeGrid: "Zu Haus / Netz", fromAcBus: "Vom AC-Bus",
    inverterMode: "Wechselrichter · {state}",
    offgrid: "Inselbetrieb", infoComm: "Komm.-Modul",
    invBackup: "Backup", invUpdating: "Aktualisierung", invCalibrating: "Kalibrierung", invStandby: "Standby", invBypass: "Bypass",
    active: "Aktiv", inactive: "Inaktiv",
    ctlEmpty: "Keine Steuerungen. Falls diese Batterie deaktivierte hat, aktiviere sie am Gerät (Einstellungen → deaktivierte Entitäten).",
    ctlAdvanced: "Erweiterte Einstellungen",
    sysEmptyTitle: "Keine Steuerungen verfügbar",
    sysEmptyMsg: "Diese Integration stellt keine Systemsteuerungen bereit oder sie sind deaktiviert. Aktiviere sie in Einstellungen → Entitäten.",
    bcOperatingMode: "Betriebsmodus", bcAllowCharge: "Laden erlauben", bcAllowDischarge: "Entladen erlauben", bcBatteryManual: "Manuelle Batteriesteuerung",
    bcSocMax: "Max. SOC", bcSocMin: "Min. SOC", bcTargetSoc: "Ziel-SOC", bcForceMode: "Betriebsmodus erzwingen",
    bcChargePower: "Ladeleistung", bcDischargePower: "Entladeleistung",
    bcMaxCharge: "Max. Ladeleistung", bcMaxDischarge: "Max. Entladeleistung",
    bcChargeToSoc: "Laden bis SOC", bcChargeHysteresis: "Ladehysterese", bcBackup: "Backup-Funktion", bcOffgridMode: "Inselnetz-Modus", bcOffgridModeWarn: "Bei aktivem Inselnetz-Ausgang (normal oder Sparmodus) mit angeschlossenem Verbraucher lädt die Firmware im üblichen Modus nicht aus dem Netz. Omnibattery sendet Ladebefehle dann im manuellen Modus, den das Gerät bei jeder Leistungsänderung in seinen Flash-Speicher schreiben kann. Wenn du diesen Ausgang nicht nutzt, schalte ihn aus.", bcEnergyExport: "Energieeinspeisung",
    bcVoltageTaper: "100%-Ladungsreduktion", bcActiveBalance: "Aktiver Zellabgleich",
    secManual: "Manueller Modus", secOffgridMeter: "Off-Grid-Zählermodus", secVacation: "Urlaubsmodus", itemEnable: "Aktivieren",
    secTempLimit: "Temperaturbasierte Ladebegrenzung", itemTempLimitC: "Temperaturgrenze", itemTempLimitBand: "Drosselbereich", itemTempLimitFloor: "Minimale Ladeleistung", itemTempApplyDischarge: "Auch Entladung drosseln",
    itemMaxContracted: "Maximaler Netzbezug", itemGridImportWindow: "15-Minuten-Fenster Netzbezug", grpPlanning: "Planung", grpPriceTrade: "Preisbasiertes Laden und Entladen", grpGridSale: "Verkauf ins Netz", itemSolarSafety: "Sicherheitspuffer Solar", itemMinSocFloorEnable: "Garantierter Mindest-SOC", itemMinSocFloor: "Mindest-SOC",
    itemSocThreshold: "SOC-Schwelle",
    itemArbitrageMargin: "Min. Arbitragemarge", itemRoundTripEfficiency: "Round-Trip-Wirkungsgrad", tagMeasured: "gemessen", tagDefault: "Standard", actUseMeasured: "Gemessenen verwenden", itemMaxPrice: "Lade-Preisobergrenze", itemDischargePrice: "Entlade-Preisuntergrenze", itemMaxPriceManual: "Manuelle Lade-Preisobergrenze", valAutoCharge: "Automatisch · günstigste Stunden", valAutoDischarge: "Automatisch · Lade-Obergrenze oder Tagesmittel", itemDischargePriceManual: "Manuelle Entlade-Preisuntergrenze", itemPriceDischarge: "Nur über Preis entladen", itemReevaluatePrices: "Jetzt neu bewerten", noNewPlan: "Kein neuer Plan", itemNegativePriceCharging: "Bei negativen Preisen laden", itemNotifyPlanCharge: "Ladeplan", itemNotifyPlanInfo: "Plan-Info", itemNotifyPlanWarning: "Plan-Warnungen", itemNotifyExecution: "Laden gestartet", itemNotifySlotConfirmed: "Slot bestätigt", itemNotifyModes: "Manueller Modus", itemNotifyPredictiveOff: "Prädiktives Laden aus", itemNotifyWeekly: "Wöchentliche Vollladung", itemNotifyEv: "E-Auto-Ladeplan", itemSmartPredischarge: "Intelligente Vorentladung", itemSolarOffNegative: "Solar aus bei negativem Einspeisepreis", itemNegativeThreshold: "Schwelle negativer Einspeisepreis", itemPredischargeReserve: "Vorentladung: niedrigster SOC", itemSurplusHoldSaving: "Min. Ersparnis für Überschussbremse",
    itemDelaySafety: "Sicherheitspuffer", itemDelaySoc: "Verzögerungs-Ziel-SOC", itemDelaySocEnable: "Verzögerungs-Ziel-SOC aktiv", itemDelayDeadband: "Bilanz-Totband",
    secHourly: "Stündliche Balance", hourlyEsOnly: "Nur in Spanien sinnvoll (RD 244/2019) · erkanntes Land: {c}", secWeeklyFull: "Wöchentliche Vollladung", itemWeeklyDay: "Tag der Vollladung", itemWeeklyDelay: "Auf Solar-Ladeverzögerung warten", itemHourlyTarget: "Ziel-Nettobalance", itemHourlyMaxOffset: "Max. Leistungs-Offset", itemHourlyDeadband: "Totband", itemHourlyHysteresis: "Hysterese",
    secSlots: "Konfigurierte Zeitfenster", itemSlot: "Zeitfenster",
    secExcluded: "Ausgeschlossene Geräte", itemExcludedDevice: "Ausgeschlossenes Gerät", itemDeviceStatus: "Status", itemSolarSurplus: "Solarüberschuss", itemDynamicPowerControl: "Dynamische Leistungsregelung", itemCoverHome: "Haus decken", itemExclusionPct: "Ausschluss %",
    secSysLimits: "System-Leistungsgrenzen", itemSysMaxCharge: "System-Max.-Ladeleistung", itemSysMaxDischarge: "System-Max.-Entladeleistung",
    secCommon: "Gemeinsame Regelung",
    secPd: "PD-Regler (erweitert)",
    secPrimary: "Priorität zwischen Batterien", itemPrimaryBattery: "Primärbatterie", itemDischargeLast: "Zuletzt entladen", itemPrimaryFeedforward: "Tatsächlichen Bedarf vorsteuern", itemChargePriority: "Ladereihenfolge", itemObservedChargePriority: "Priorität mit nicht gesteuerten Batterien",
    secNotifications: "Benachrichtigungen",
    secNoPd: "Direkte Nachführung ohne PD", itemNoPdDelay: "Befehlsverzögerung",
    itemPdProfile: "Tuning-Profil", itemPdQuality: "Regelqualität",
    itemPdKp: "Proportionalverstärkung (Kp)", itemPdKd: "Differenzialverstärkung (Kd)", itemPdDeadband: "Totband",
    itemPdMaxChange: "Max. Leistungsänderung", itemPdDirHyst: "Richtungshysterese",
    itemPdMinCharge: "Min. Ladeleistung", itemPdMinDischarge: "Min. Entladeleistung", itemPdRelayCooldown: "Relais-Mindestlaufzeit", itemPdMinCycle: "Min. Zyklusintervall", itemPdTargetGrid: "Ziel-Netzleistung",
    slotSchedule: "Zeitplan", slotDays: "Tage", slotAll: "Alle", slotMode: "Modus", slotManual: "Manuell", slotPd: "PD",
    slotAllows: "Erlaubt", slotChargeWord: "Laden", slotDischargeWord: "Entladen", slotNothing: "nichts",
    slotSocOverride: "SOC-Override", slotYes: "ja", slotPowerOverride: "Leistungs-Override",
    slotStateLabel: "Status", slotActiveWord: "aktiv", slotInactiveWord: "inaktiv",
  },
  fr: {
    subtitle: "Panneau de contrôle", statusSurplusHold: "État de la retenue de surplus", statusDischargeReserve: "État de la réserve de décharge", statusPredischarge: "État de la pré-décharge intelligente", statusPredictive: "État de la charge prédictive", statusWeekly: "État de la charge complète hebdomadaire", typeExcluded: "exclu", typeAdditional: "supplémentaire", statusTempLimit: "État de la limite de charge par température",
    ctlLock: "Verrouiller les commandes", ctlUnlock: "Déverrouiller les commandes",
    ctlArrange: "Réorganiser", ctlArrangeHint: "Faites glisser une carte pour la déplacer (sur un écran tactile, par sa poignée) · faites glisser son coin pour la redimensionner · commandes verrouillées",
    ctlResize: "Faites glisser pour redimensionner · double-clic pour la taille par défaut",
    ctlHide: "Masquer la carte", ctlShow: "Afficher la carte", ctlHidden: "Cartes masquées",
    live: "En direct",
    evCharger: "Chargeur VE",
    flowToggle: "Changer de diagramme",
    secAppearance: "Apparence", accentColor: "Couleur d'accent", accentCustom: "Couleur personnalisée",
    accentGreen: "Vert", accentTurquoise: "Turquoise", accentBlue: "Bleu", accentPurple: "Violet", accentPink: "Rose", accentOrange: "Orange",
    evControlled: "Piloté", evMonitorOnly: "Surveillance seule", evOffline: "Hors ligne", evCarUnknown: "Voiture non identifiée", evUnplugged: "Débranchée", tabCoche: "Voiture", evPlan: "Plan de charge", evPlanEmpty: "Aucun plan", evUncovered: "non couvert", evCost: "coût est.", evProvisional: "provisoire (prix de demain manquants)",
    evSlots: "Plages programmées", evSlotsEmpty: "Aucune plage programmée. Hors plage, la borne est arrêtée.", evSlotAdd: "Ajouter une plage", evSlotSave: "Enregistrer", evSlotCancel: "Annuler", evSlotEdit: "Modifier la plage", evSlotDelete: "Supprimer la plage", evSlotActive: "Active", evSlotDays: "Jours", evSlotStart: "Début", evSlotEnd: "Fin", evSlotMode: "Mode", evSlotLimit: "Limite de courant (optionnel)", evSlotLimitNone: "Aucune limite", evSlotEnabled: "Activée",
    evSlotModeOff: "Arrêt", evSlotModeFast: "Rapide", evSlotModeSolar: "Solaire", evSlotModeSolarMin: "Solaire + minimum", evSlotModeCheap: "Heures les moins chères",
    evDayMon: "Lun", evDayTue: "Mar", evDayWed: "Mer", evDayThu: "Jeu", evDayFri: "Ven", evDaySat: "Sam", evDaySun: "Dim",
    evSlotErrDays: "Sélectionnez au moins un jour.", evSlotErrTime: "L'heure de début et de fin doivent être différentes.", evSlotErrOverlap: "Ce créneau chevauche une plage existante.", evSlotErrMax: "Maximum {max} plages autorisées.", evSlotErrLimit: "La limite de courant doit être comprise entre {min} et {max} A.", evSlotErrMode: "Sélectionnez un mode de charge valide.", evSlotErrSave: "Impossible d'enregistrer les plages programmées.",
    tabResumen: "Résumé", tabBaterias: "Batteries", tabControl: "Contrôle",
    moreInfo: "Voir l'historique",
    zoomReset: "Tout",
    infoModel: "Modèle", infoSoftware: "Logiciel", infoSerial: "N° série", infoInverter: "Onduleur", infoPowerModule: "Module de puissance",
    placeholderMsg: "Cette vue arrivera dans une phase ultérieure. Pour l'instant, utilisez la vue Résumé.",
    cardSavings: "Économies du jour", savCost: "Coût du jour", savPaid: "Payé", savDayPaid: "Vous avez payé", savDayEarned: "Vous avez gagné", savWithoutPaid: "Sans batterie, vous auriez payé", savWithoutEarned: "Sans batterie, vous auriez gagné", savBarePaid: "Sans panneaux ni batterie, vous auriez payé", savBareEarned: "Sans panneaux ni batterie, vous auriez gagné", savBattery: "Économie de la batterie", savSolar: "Économie des panneaux", savHomeCover: "Maison couverte par la batterie", savGridSale: "Vente au réseau depuis la batterie", savSolarSelf: "Soleil consommé par la maison", savSolarExport: "Surplus (ce qui se vendrait sans batterie)", savDayTotal: "Total du jour", savSince: "Depuis le {date} : {value} économisés par la batterie", savSinceBoth: "Depuis le {date} : batterie {battery} · panneaux {solar} · total {total}", savSellBuy: "Export valorisé au prix d'achat (aucun prix de vente défini).", savNoData: "{hours} h sans données aujourd'hui.", savHistory: "Par mois", savMonth: "Mois", savColBattery: "Batterie", savColSolar: "Panneaux", savColTotal: "Total", savNetBalance: "Réglé par heure (bilan net horaire).", savDetails: "Détails", savTiming: "L'économie est comptée quand l'énergie stockée est utilisée, et son coût le jour de la charge : ce n'est donc pas la différence entre ces coûts.",
    cardFlow: "Flux d'énergie", cardSoc: "État du système", cardDaily: "Énergie aujourd'hui",
    cardWeekly: "Énergie hebdomadaire", cardPower: "Puissances", cardSocToday: "SOC · aujourd'hui",
    dailyOperationTitle: "Opération quotidienne", dailyOperationInterval: "15 min",
    dailyOperationReal: "Réel", dailyOperationCurrent: "Actuel", dailyOperationForecast: "Prévision",
    dailyOperationStale: "Données potentiellement obsolètes", dailyOperationNoData: "Aucune donnée d'opération quotidienne",
    dailyOperationSolarWindow: "Fenêtre solaire", dailyOperationSolarCharge: "Charge solaire", dailyOperationGridCharge: "Charge réseau", dailyOperationDischarge: "Décharge batterie", dailyOperationEnergyToBattery: "Énergie vers la batterie", dailyOperationEnergyFromBattery: "Énergie depuis la batterie", dailyOperationCause: "Cause", dailyOperationHourlyBalance: "Bilan net horaire", dailyOperationHold: "Batterie en réserve",
    dailyOperationNotNeeded: "Charge réseau non nécessaire", dailyOperationGridStandby: "Charge réseau si le soleil manque", dailyOperationNoAction: "Aucune action", dailyOperationSetpoint: "Jusqu'au point de consigne",
    dailyOperationDelay: "Charge retardée", dailyOperationUnlock: "Déblocage estimé : {time}", dailyOperationAxis: "kWh/15 min",
    dailyOperationSolar: "Solaire", dailyOperationConsumption: "Consommation", dailyOperationEv: "Voiture", dailyOperationPlannedLoad: "Charge prévue", dailyOperationPlannedEstimated: "estimé",dailyOperationSoc: "SOC total", dailyOperationSocMargin: "SOC avec marge solaire", dailyOperationSolarMargin: "Solaire avec marge", dailyOperationPrice: "Prix du réseau", dailyOperationExportPrice: "Prix d'injection", dailyOperationLearned: "Profil appris",
    dailyOperationSinusoidal: "Courbe sinusoïdale de secours", dailyOperationGenericFallback: "Estimation de secours", dailyOperationZeroFallback: "Prévision solaire nulle", dailyOperationFallback: "Estimation de secours : {reason}", dailyOperationPlan: "Plan", dailyOperationPlanChecked: "Plan vérifié à {time}",
    dailyOperationObserved: "Observé", dailyOperationProjected: "Prévu", dailyOperationPrevious: "Précédent",
    dailyOperationNext: "Suivant", dailyOperationBackToNow: "Revenir à l'heure actuelle", dailyOperationNow: "Maintenant", dailyOperationCoverage: "Couverture", dailyOperationMode: "Mode",
    dailyOperationSource: "Source", dailyOperationCommanded: "Commandé", dailyOperationRuntimeCommand: "Consigne envoyée, non mesurée", dailyOperationRuntimeMeasured: "Mesuré",
    dailyOperationDSTSkipped: "Intervalle DST ignoré", dailyOperationDSTRepeated: "Heure locale répétée",
    dailyOperationProvider: "Prévision du fournisseur", dailyOperationConsumptionProfile: "Profil de consommation", dailyOperationLegacyDaily: "Estimation quotidienne", dailyOperationDynamicSchedule: "Plan dynamique", dailyOperationTimeSlot: "Créneau horaire", dailyOperationProfileProjection: "Projection du profil", dailyOperationUnavailable: "Indisponible",
    dailyOperationRealtimeNoFuture: "Le prix en temps réel n'a pas de calendrier futur", dailyOperationUnknown: "Inconnu",
    forecastToday: "Prévision solaire · 00:05", solarRemaining: "Solaire restant", expectedConsumption: "Consommation prévue",
    grid: "Réseau", solar: "Solaire", home: "Maison", battery: "Batterie",
    excludedDevices: "Appareils exclus",
    importing: "Importation", exporting: "Exportation",
    charging: "Charge", discharging: "Décharge", idle: "Repos",
    selfSufficiencySuffix: "% autosuffisance", units: "unités",
    charge: "Charge", discharge: "Décharge", availOf: "sur {value} disponibles",
    timeToFull: "Pleine dans {value}", timeToSoc: "{soc}% dans {value}", timeToTarget: "Objectif dans {value}", hourShort: "h",
    charged: "Chargée", discharged: "Déchargée",
    gridImport: "Réseau importé", gridExport: "Réseau exporté",
    now: "maintenant", noData: "Aucune donnée", imported: "Importée", exported: "Exportée",
    nowNext: "Ensuite : {action}, {when}", nowFull: "pleine", nowMin: "au minimum", diagAll: "Toutes les fonctions", diagQuiet: "Aucune alerte",
    diagPhaseProtection: "Protection de phase", diagPdState: "État PD", diagNetBalance: "Bilan net", diagAlarm: "Alarme",
    limitedByTemp: "Limitation thermique",
    diagNonResponsive: "Sans réponse", batRetry: "Réessayer", batReadOnly: "Lecture seule", batReadOnlyOn: "Omnibattery n'enverra plus d'ordres à cette batterie ; sa propre application la pilotera. L'intégration se recharge pendant quelques secondes. Continuer ?", batReadOnlyOff: "Omnibattery pilotera de nouveau cette batterie. L'intégration se recharge pendant quelques secondes. Continuer ?",
    diagDischargeWindow: "Fenêtre de décharge", diagPredictive: "Charge prédictive", diagCurtailment: "Pré-décharge intelligente", diagSurplusHold: "Retenue de surplus selon le prix", highPriceSale: "Vente à prix élevé", diagHighPriceDischarge: "État de la vente à prix élevé", diagDischargeReserve: "Réserve de décharge",
    diagPeak: "Réserve pour écrêtement de pointe", diagWeeklyCharge: "Charge hebdomadaire", diagChargeDelay: "Délai de charge",
    nResponsive: "{n} sans réponse", none: "Aucune", forceNone: "Aucun", disabled: "Désactivé",
    noBatteriesTitle: "Aucune batterie",
    noBatteriesMsg: "Aucun appareil de batterie n'a été détecté dans cette intégration.",
    healthCells: "Santé et cellules",
    mTemp: "Température", mVoltage: "Tension", mSoh: "État de santé (SoH)", mCellMax: "Cellule max", mCellMin: "Cellule min",
    mCellDelta: "Δ cellule @100%", mCycles: "Cycles", mEfficiency: "Efficacité", mHysteresis: "Hystérésis",
    solarMppt: "Solaire (MPPT)", controls: "Contrôles", deviceInfo: "Informations sur l'appareil",
    acOutput: "Sortie CA", acInput: "Entrée CA", toHomeGrid: "Vers maison / réseau", fromAcBus: "Depuis bus CA",
    inverterMode: "Onduleur · {state}",
    offgrid: "Hors réseau", infoComm: "Module comm.",
    invBackup: "Secours", invUpdating: "Mise à jour", invCalibrating: "Calibrage", invStandby: "En attente", invBypass: "Bypass",
    active: "Active", inactive: "Inactive",
    ctlEmpty: "Aucun contrôle. Si cette batterie en a de désactivés, activez-les sur l'appareil (Paramètres → entités désactivées).",
    ctlAdvanced: "Paramètres avancés",
    sysEmptyTitle: "Aucun contrôle disponible",
    sysEmptyMsg: "Cette intégration n'expose aucun contrôle système, ou ils sont désactivés. Activez-les dans Paramètres → entités.",
    bcOperatingMode: "Mode de fonctionnement", bcAllowCharge: "Autoriser la charge", bcAllowDischarge: "Autoriser la décharge", bcBatteryManual: "Contrôle manuel de la batterie",
    bcSocMax: "SOC max.", bcSocMin: "SOC min.", bcTargetSoc: "SOC cible", bcForceMode: "Mode forcé",
    bcChargePower: "Puissance de charge", bcDischargePower: "Puissance de décharge",
    bcMaxCharge: "Charge max.", bcMaxDischarge: "Décharge max.",
    bcChargeToSoc: "Charger jusqu'à SOC", bcChargeHysteresis: "Hystérésis de charge", bcBackup: "Fonction de secours", bcOffgridMode: "Mode hors-réseau", bcOffgridModeWarn: "Avec le port hors-réseau actif (normal ou économie) et un appareil branché, le firmware ne charge pas depuis le réseau dans son mode habituel. Omnibattery envoie alors les commandes de charge en mode manuel, que l'appareil peut enregistrer dans sa mémoire flash à chaque changement de puissance. Si vous n'utilisez pas ce port, mettez-le sur off.", bcEnergyExport: "Export d'énergie",
    bcVoltageTaper: "Réduction charge 100%", bcActiveBalance: "Équilibrage actif",
    secManual: "Mode manuel", secOffgridMeter: "Mode compteur hors réseau", secVacation: "Mode vacances", itemEnable: "Activer",
    secTempLimit: "Limite de charge par température", itemTempLimitC: "Limite de température", itemTempLimitBand: "Plage de réduction", itemTempLimitFloor: "Puissance de charge minimale", itemTempApplyDischarge: "Réduire aussi la décharge",
    itemMaxContracted: "Import réseau maximal", itemGridImportWindow: "Fenêtre de 15 min d'Import Réseau", grpPlanning: "Planification", grpPriceTrade: "Charge et décharge selon le prix", grpGridSale: "Vente au réseau", itemSolarSafety: "Marge de sécurité solaire", itemMinSocFloorEnable: "SOC minimum garanti", itemMinSocFloor: "SOC minimum",
    itemSocThreshold: "Seuil SOC",
    itemArbitrageMargin: "Marge d'arbitrage min.", itemRoundTripEfficiency: "Rendement aller-retour", tagMeasured: "mesuré", tagDefault: "par défaut", actUseMeasured: "Utiliser la mesure", itemMaxPrice: "Plafond de prix de charge", itemDischargePrice: "Plancher de prix de décharge", itemMaxPriceManual: "Plafond de prix de charge manuel", valAutoCharge: "Automatique · heures les moins chères", valAutoDischarge: "Automatique · plafond de charge ou moyenne du jour", itemDischargePriceManual: "Plancher de prix de décharge manuel", itemPriceDischarge: "Décharger si prix élevé", itemReevaluatePrices: "Réévaluer maintenant", noNewPlan: "Pas de nouveau plan", itemNegativePriceCharging: "Charger aux prix négatifs", itemNotifyPlanCharge: "Plan avec charge", itemNotifyPlanInfo: "Plan informatif", itemNotifyPlanWarning: "Alertes du plan", itemNotifyExecution: "Charge démarrée", itemNotifySlotConfirmed: "Créneau confirmé", itemNotifyModes: "Mode manuel", itemNotifyPredictiveOff: "Charge prédictive désactivée", itemNotifyWeekly: "Charge complète hebdomadaire", itemNotifyEv: "Plan de la voiture", itemSmartPredischarge: "Pré-décharge intelligente", itemSolarOffNegative: "Solaire coupé à prix d'injection négatif", itemNegativeThreshold: "Seuil de prix d'injection négatif", itemPredischargeReserve: "Pré-décharge : SOC le plus bas", itemSurplusHoldSaving: "Économie min. pour retenir le surplus",
    itemDelaySafety: "Marge de sécurité", itemDelaySoc: "SOC cible du délai", itemDelaySocEnable: "SOC cible du délai actif", itemDelayDeadband: "Bande morte de bilan",
    secHourly: "Bilan horaire", hourlyEsOnly: "Utile uniquement en Espagne (RD 244/2019) · pays détecté : {c}", secWeeklyFull: "Charge complète hebdomadaire", itemWeeklyDay: "Jour de charge complète", itemWeeklyDelay: "Attendre le délai de charge solaire", itemHourlyTarget: "Cible bilan net", itemHourlyMaxOffset: "Décalage max. puissance", itemHourlyDeadband: "Bande morte", itemHourlyHysteresis: "Hystérésis",
    secSlots: "Créneaux configurés", itemSlot: "Créneau",
    secExcluded: "Appareils exclus", itemExcludedDevice: "Appareil exclu", itemDeviceStatus: "État", itemSolarSurplus: "Surplus solaire", itemDynamicPowerControl: "Contrôle dynamique de puissance", itemCoverHome: "Couvrir maison", itemExclusionPct: "% exclu",
    secSysLimits: "Limites de puissance du système", itemSysMaxCharge: "Charge max. système", itemSysMaxDischarge: "Décharge max. système",
    secCommon: "Contrôle commun",
    secPd: "Régulateur PD (avancé)",
    secPrimary: "Priorité entre batteries", itemPrimaryBattery: "Batterie principale", itemDischargeLast: "Décharger en dernier", itemPrimaryFeedforward: "Anticiper la demande réelle", itemChargePriority: "Priorité de charge", itemObservedChargePriority: "Priorité avec les batteries non pilotées",
    secNotifications: "Notifications",
    secNoPd: "Suivi direct sans PD", itemNoPdDelay: "Délai de commande",
    itemPdProfile: "Profil de réglage", itemPdQuality: "Qualité de contrôle",
    itemPdKp: "Gain proportionnel (Kp)", itemPdKd: "Gain dérivé (Kd)", itemPdDeadband: "Bande morte",
    itemPdMaxChange: "Changement de puissance max.", itemPdDirHyst: "Hystérésis de direction",
    itemPdMinCharge: "Puissance min. de charge", itemPdMinDischarge: "Puissance min. de décharge", itemPdRelayCooldown: "Temporisation relais", itemPdMinCycle: "Intervalle min. de cycle", itemPdTargetGrid: "Puissance cible réseau",
    slotSchedule: "Horaire", slotDays: "Jours", slotAll: "Toutes", slotMode: "Mode", slotManual: "Manuel", slotPd: "PD",
    slotAllows: "Autorise", slotChargeWord: "charge", slotDischargeWord: "décharge", slotNothing: "rien",
    slotSocOverride: "Surcharge SOC", slotYes: "oui", slotPowerOverride: "Surcharge puissance",
    slotStateLabel: "État", slotActiveWord: "actif", slotInactiveWord: "inactif",
  },
  nl: {
    subtitle: "Bedieningspaneel", statusSurplusHold: "Status prijsrem zonne-overschot", statusDischargeReserve: "Status ontlaadreserve", statusPredischarge: "Status slim voorontladen", statusPredictive: "Status voorspellend laden", statusWeekly: "Status wekelijkse volledige lading", typeExcluded: "uitgesloten", typeAdditional: "extra", statusTempLimit: "Status temperatuurbegrenzing laden",
    ctlLock: "Bediening vergrendelen", ctlUnlock: "Bediening ontgrendelen",
    ctlArrange: "Herschikken", ctlArrangeHint: "Sleep een kaart om hem te verplaatsen (op een touchscreen aan de greep) · sleep de hoek om het formaat te wijzigen · bediening vergrendeld",
    ctlResize: "Sleep om het formaat te wijzigen · dubbelklik voor de standaardgrootte",
    ctlHide: "Kaart verbergen", ctlShow: "Kaart tonen", ctlHidden: "Verborgen kaarten",
    live: "Live",
    evCharger: "EV-lader",
    flowToggle: "Diagram wisselen",
    secAppearance: "Weergave", accentColor: "Accentkleur", accentCustom: "Eigen kleur",
    accentGreen: "Groen", accentTurquoise: "Turquoise", accentBlue: "Blauw", accentPurple: "Paars", accentPink: "Roze", accentOrange: "Oranje",
    evControlled: "Aangestuurd", evMonitorOnly: "Alleen monitoren", evOffline: "Offline", evCarUnknown: "Auto niet herkend", evUnplugged: "Niet aangesloten", tabCoche: "Auto", evPlan: "Laadplan", evPlanEmpty: "Geen plan", evUncovered: "niet gedekt", evCost: "geschatte kosten", evProvisional: "voorlopig (prijzen van morgen ontbreken)",
    evSlots: "Geplande tijdvakken", evSlotsEmpty: "Geen geplande tijdvakken. Daarbuiten staat de lader uit.", evSlotAdd: "Tijdvak toevoegen", evSlotSave: "Opslaan", evSlotCancel: "Annuleren", evSlotEdit: "Tijdvak bewerken", evSlotDelete: "Tijdvak verwijderen", evSlotActive: "Actief", evSlotDays: "Dagen", evSlotStart: "Begin", evSlotEnd: "Einde", evSlotMode: "Modus", evSlotLimit: "Stroomlimiet (optioneel)", evSlotLimitNone: "Geen limiet", evSlotEnabled: "Ingeschakeld",
    evSlotModeOff: "Uit", evSlotModeFast: "Snel", evSlotModeSolar: "Zon", evSlotModeSolarMin: "Zon + minimum", evSlotModeCheap: "Goedkoopste uren",
    evDayMon: "Ma", evDayTue: "Di", evDayWed: "Wo", evDayThu: "Do", evDayFri: "Vr", evDaySat: "Za", evDaySun: "Zo",
    evSlotErrDays: "Selecteer minstens één dag.", evSlotErrTime: "Begin- en eindtijd moeten verschillend zijn.", evSlotErrOverlap: "Dit tijdvak overlapt met een bestaand tijdvak.", evSlotErrMax: "Maximaal {max} tijdvakken toegestaan.", evSlotErrLimit: "De stroomlimiet moet tussen {min} en {max} A liggen.", evSlotErrMode: "Selecteer een geldige laadmodus.", evSlotErrSave: "Geplande tijdvakken konden niet worden opgeslagen.",
    tabResumen: "Overzicht", tabBaterias: "Batterijen", tabControl: "Bediening",
    moreInfo: "Geschiedenis tonen",
    zoomReset: "Alles",
    infoModel: "Model", infoSoftware: "Software", infoSerial: "Serienr.", infoInverter: "Omvormer", infoPowerModule: "Vermogensmodule",
    placeholderMsg: "Deze weergave komt in een latere fase. Gebruik voorlopig het Overzicht.",
    cardSavings: "Besparing vandaag", savCost: "Kosten vandaag", savPaid: "Betaald", savDayPaid: "Je hebt betaald", savDayEarned: "Je hebt verdiend", savWithoutPaid: "Zonder batterij had je betaald", savWithoutEarned: "Zonder batterij had je verdiend", savBarePaid: "Zonder zonnepanelen of batterij had je betaald", savBareEarned: "Zonder zonnepanelen of batterij had je verdiend", savBattery: "Besparing batterij", savSolar: "Besparing zonnepanelen", savHomeCover: "Huis gedekt door de batterij", savGridSale: "Vanuit de batterij aan het net verkocht", savSolarSelf: "Zon in huis verbruikt", savSolarExport: "Overschot (verkoop zonder batterij)", savDayTotal: "Totaal vandaag", savSince: "Sinds {date}: {value} bespaard door de batterij", savSinceBoth: "Sinds {date}: batterij {battery} · zonnepanelen {solar} · totaal {total}", savSellBuy: "Teruglevering gewaardeerd tegen de inkoopprijs (geen terugleverprijs ingesteld).", savNoData: "{hours} u zonder gegevens vandaag.", savHistory: "Per maand", savMonth: "Maand", savColBattery: "Batterij", savColSolar: "Zonnepanelen", savColTotal: "Totaal", savNetBalance: "Per uur verrekend (saldering per uur).", savDetails: "Details", savTiming: "De besparing telt wanneer de opgeslagen energie wordt gebruikt, de kosten ervan op de dag van het laden. Ze is dus niet het verschil tussen deze kosten.",
    cardFlow: "Energiestroom", cardSoc: "Systeemstatus", cardDaily: "Energie vandaag",
    cardWeekly: "Energie per week", cardPower: "Vermogen", cardSocToday: "SOC · vandaag",
    dailyOperationTitle: "Dagelijkse werking", dailyOperationInterval: "15 min",
    dailyOperationReal: "Werkelijk", dailyOperationCurrent: "Huidig", dailyOperationForecast: "Verwachting",
    dailyOperationStale: "Gegevens zijn mogelijk verouderd", dailyOperationNoData: "Geen gegevens voor dagelijkse werking",
    dailyOperationSolarWindow: "Zonnevenster", dailyOperationSolarCharge: "Laden met zonne-energie", dailyOperationGridCharge: "Laden vanaf net", dailyOperationDischarge: "Batterij ontladen", dailyOperationEnergyToBattery: "Energie naar batterij", dailyOperationEnergyFromBattery: "Energie uit batterij", dailyOperationCause: "Oorzaak", dailyOperationHourlyBalance: "Uurbalans", dailyOperationHold: "Batterij in reserve",
    dailyOperationNotNeeded: "Laden vanaf net niet nodig", dailyOperationGridStandby: "Laden vanaf net als de zon tekortschiet", dailyOperationNoAction: "Geen actie", dailyOperationSetpoint: "Tot setpoint",
    dailyOperationDelay: "Laden vertraagd", dailyOperationUnlock: "Geschatte vrijgave: {time}", dailyOperationAxis: "kWh/15 min",
    dailyOperationSolar: "Zon", dailyOperationConsumption: "Verbruik", dailyOperationEv: "Auto", dailyOperationPlannedLoad: "Geplande belasting", dailyOperationPlannedEstimated: "geschat",dailyOperationSoc: "Totale SOC", dailyOperationSocMargin: "SOC met zonnemarge", dailyOperationSolarMargin: "Zon met marge", dailyOperationPrice: "Netprijs", dailyOperationExportPrice: "Terugleverprijs", dailyOperationLearned: "Geleerd profiel",
    dailyOperationSinusoidal: "Alternatieve sinuscurve", dailyOperationGenericFallback: "Alternatieve prognose", dailyOperationZeroFallback: "Zonneprognose zonder opbrengst", dailyOperationFallback: "Alternatieve prognose: {reason}", dailyOperationPlan: "Plan", dailyOperationPlanChecked: "Plan gecontroleerd om {time}",
    dailyOperationObserved: "Geobserveerd", dailyOperationProjected: "Verwacht", dailyOperationPrevious: "Vorige",
    dailyOperationNext: "Volgende", dailyOperationBackToNow: "Terug naar nu", dailyOperationNow: "Nu", dailyOperationCoverage: "Dekking", dailyOperationMode: "Modus",
    dailyOperationSource: "Bron", dailyOperationCommanded: "Aangestuurd", dailyOperationRuntimeCommand: "Aangestuurd setpoint, niet gemeten", dailyOperationRuntimeMeasured: "Gemeten",
    dailyOperationDSTSkipped: "DST-interval overgeslagen", dailyOperationDSTRepeated: "Herhaalde lokale tijd",
    dailyOperationProvider: "Prognose van aanbieder", dailyOperationConsumptionProfile: "Verbruiksprofiel", dailyOperationLegacyDaily: "Dagelijkse schatting", dailyOperationDynamicSchedule: "Dynamische planning", dailyOperationTimeSlot: "Tijdvak", dailyOperationProfileProjection: "Profielprojectie", dailyOperationUnavailable: "Niet beschikbaar",
    dailyOperationRealtimeNoFuture: "Realtimeprijs heeft geen toekomstige kalender", dailyOperationUnknown: "Onbekend",
    forecastToday: "Zonneverwachting · 00:05", solarRemaining: "Resterende zonne-energie", expectedConsumption: "Verwacht verbruik",
    grid: "Net", solar: "Zon", home: "Huis", battery: "Batterij",
    excludedDevices: "Uitgesloten app.",
    importing: "Invoer", exporting: "Teruglevering",
    charging: "Laden", discharging: "Ontladen", idle: "Rust",
    selfSufficiencySuffix: "% zelfvoorzienend", units: "stuks",
    charge: "Laden", discharge: "Ontladen", availOf: "van {value} beschikbaar",
    timeToFull: "Vol over {value}", timeToSoc: "{soc}% over {value}", timeToTarget: "Doel over {value}", hourShort: "u",
    charged: "Geladen", discharged: "Ontladen",
    gridImport: "Net ingevoerd", gridExport: "Net teruggeleverd",
    now: "nu", noData: "Geen gegevens", imported: "Ingevoerd", exported: "Teruggeleverd",
    nowNext: "Daarna: {action}, {when}", nowFull: "vol", nowMin: "op minimum", diagAll: "Alle functies", diagQuiet: "Geen waarschuwingen",
    diagPhaseProtection: "Fasebeveiliging", diagPdState: "PD-status", diagNetBalance: "Nettosaldo", diagAlarm: "Alarm",
    limitedByTemp: "Begrensd door temperatuur",
    diagNonResponsive: "Geen reactie", batRetry: "Opnieuw proberen", batReadOnly: "Alleen-lezen", batReadOnlyOn: "Omnibattery stuurt geen opdrachten meer naar deze batterij; de eigen app stuurt de batterij aan. De integratie wordt enkele seconden opnieuw geladen. Doorgaan?", batReadOnlyOff: "Omnibattery stuurt deze batterij weer aan. De integratie wordt enkele seconden opnieuw geladen. Doorgaan?",
    diagDischargeWindow: "Ontlaadvenster", diagPredictive: "Voorspellend laden", diagCurtailment: "Slim voorontladen", diagSurplusHold: "Prijsrem zonne-overschot", highPriceSale: "Verkoop bij hoge prijs", diagHighPriceDischarge: "Status verkoop bij hoge prijs", diagDischargeReserve: "Ontlaadreserve",
    diagPeak: "Reserve voor piekbegrenzing", diagWeeklyCharge: "Wekelijkse lading", diagChargeDelay: "Laadvertraging",
    nResponsive: "{n} geen reactie", none: "Geen", forceNone: "Geen", disabled: "Uitgeschakeld",
    noBatteriesTitle: "Geen batterijen",
    noBatteriesMsg: "Er zijn geen batterijapparaten gedetecteerd in deze integratie.",
    healthCells: "Gezondheid & cellen",
    mTemp: "Temperatuur", mVoltage: "Spanning", mSoh: "Gezondheidsstatus (SoH)", mCellMax: "Cel max", mCellMin: "Cel min",
    mCellDelta: "Δ cel @100%", mCycles: "Cycli", mEfficiency: "Efficiëntie", mHysteresis: "Hysterese",
    solarMppt: "Solar (MPPT)", controls: "Bediening", deviceInfo: "Apparaatinformatie",
    acOutput: "AC-uitgang", acInput: "AC-ingang", toHomeGrid: "Naar huis / net", fromAcBus: "Vanaf AC-bus",
    inverterMode: "Omvormer · {state}",
    offgrid: "Eilandbedrijf", infoComm: "Comm.-module",
    invBackup: "Back-up", invUpdating: "Bijwerken", invCalibrating: "Kalibreren", invStandby: "Stand-by", invBypass: "Bypass",
    active: "Actief", inactive: "Inactief",
    ctlEmpty: "Geen bedieningen. Heeft deze batterij uitgeschakelde, schakel ze dan in op het apparaat (Instellingen → uitgeschakelde entiteiten).",
    ctlAdvanced: "Geavanceerde instellingen",
    sysEmptyTitle: "Geen bedieningen beschikbaar",
    sysEmptyMsg: "Deze integratie biedt geen systeembedieningen, of ze zijn uitgeschakeld. Schakel ze in via Instellingen → entiteiten.",
    bcOperatingMode: "Bedrijfsmodus", bcAllowCharge: "Laden toestaan", bcAllowDischarge: "Ontladen toestaan", bcBatteryManual: "Handmatige batterijregeling",
    bcSocMax: "Max. SOC", bcSocMin: "Min. SOC", bcTargetSoc: "Doel-SOC", bcForceMode: "Geforceerde modus",
    bcChargePower: "Laadvermogen", bcDischargePower: "Ontlaadvermogen",
    bcMaxCharge: "Max. laden", bcMaxDischarge: "Max. ontladen",
    bcChargeToSoc: "Laden tot SOC", bcChargeHysteresis: "Laadhysterese", bcBackup: "Back-upfunctie", bcOffgridMode: "Off-grid-modus", bcOffgridModeWarn: "Met de off-grid-poort aan (normaal of eco) en iets aangesloten, laadt de firmware in zijn gewone modus niet uit het net. Omnibattery stuurt laadopdrachten dan in handmatige modus, die het apparaat bij elke vermogenswijziging in zijn flashgeheugen kan opslaan. Gebruik je deze poort niet, zet hem dan uit.", bcEnergyExport: "Energie-export",
    bcVoltageTaper: "100%-laadbegrenzing", bcActiveBalance: "Actieve celbalans",
    secManual: "Handmatige modus", secOffgridMeter: "Off-grid metermodus", secVacation: "Vakantiemodus", itemEnable: "Inschakelen",
    secTempLimit: "Temperatuurbegrenzing laden", itemTempLimitC: "Temperatuurlimiet", itemTempLimitBand: "Afbouwband", itemTempLimitFloor: "Minimaal laadvermogen", itemTempApplyDischarge: "Ook ontladen terugregelen",
    itemMaxContracted: "Maximale netafname", itemGridImportWindow: "15-minutenvenster Netafname", grpPlanning: "Planning", grpPriceTrade: "Laden en ontladen op prijs", grpGridSale: "Verkoop aan het net", itemSolarSafety: "Veiligheidsmarge zon", itemMinSocFloorEnable: "Gegarandeerde min. SOC", itemMinSocFloor: "Min. SOC",
    itemSocThreshold: "SOC-drempel",
    itemArbitrageMargin: "Min. arbitragemarge", itemRoundTripEfficiency: "Retourrendement", tagMeasured: "gemeten", tagDefault: "standaard", actUseMeasured: "Gemeten waarde gebruiken", itemMaxPrice: "Laadprijsplafond", itemDischargePrice: "Ontlaadprijsondergrens", itemMaxPriceManual: "Handmatig laadprijsplafond", valAutoCharge: "Automatisch · goedkoopste uren", valAutoDischarge: "Automatisch · laadplafond of daggemiddelde", itemDischargePriceManual: "Handmatige ontlaadprijsondergrens", itemPriceDischarge: "Alleen ontladen bij hoge prijs", itemReevaluatePrices: "Nu herberekenen", noNewPlan: "Geen nieuw plan", itemNegativePriceCharging: "Laden bij negatieve prijzen", itemNotifyPlanCharge: "Laadplan", itemNotifyPlanInfo: "Plan-info", itemNotifyPlanWarning: "Planwaarschuwingen", itemNotifyExecution: "Laden gestart", itemNotifySlotConfirmed: "Slot bevestigd", itemNotifyModes: "Handmatige modus", itemNotifyPredictiveOff: "Voorspellend laden uit", itemNotifyWeekly: "Wekelijkse volledige lading", itemNotifyEv: "Laadplan auto", itemSmartPredischarge: "Slim voorontladen", itemSolarOffNegative: "Zonnepanelen uit bij negatieve terugleverprijs", itemNegativeThreshold: "Drempel negatieve terugleverprijs", itemPredischargeReserve: "Voorontladen: laagste SOC", itemSurplusHoldSaving: "Min. besparing voor prijsrem",
    itemDelaySafety: "Veiligheidsmarge", itemDelaySoc: "Doel-SOC vertraging", itemDelaySocEnable: "Doel-SOC vertraging actief", itemDelayDeadband: "Balans dode band",
    secHourly: "Uurbalans", hourlyEsOnly: "Alleen nuttig in Spanje (RD 244/2019) · gedetecteerd land: {c}", secWeeklyFull: "Wekelijkse volledige lading", itemWeeklyDay: "Dag volledige lading", itemWeeklyDelay: "Wachten op zonne-laadvertraging", itemHourlyTarget: "Doel nettosaldo", itemHourlyMaxOffset: "Max. vermogensoffset", itemHourlyDeadband: "Dodeband", itemHourlyHysteresis: "Hysterese",
    secSlots: "Geconfigureerde tijdvakken", itemSlot: "Tijdvak",
    secExcluded: "Uitgesloten apparaten", itemExcludedDevice: "Uitgesloten apparaat", itemDeviceStatus: "Status", itemSolarSurplus: "Zonne-overschot", itemDynamicPowerControl: "Dynamische vermogensregeling", itemCoverHome: "Huis dekken", itemExclusionPct: "Uitsluiting %",
    secSysLimits: "Systeemvermogenslimieten", itemSysMaxCharge: "Max. systeemladen", itemSysMaxDischarge: "Max. systeemontladen",
    secCommon: "Gemeenschappelijke regeling",
    secPd: "PD-regelaar (geavanceerd)",
    secPrimary: "Prioriteit tussen batterijen", itemPrimaryBattery: "Primaire batterij", itemDischargeLast: "Als laatste ontladen", itemPrimaryFeedforward: "Werkelijke vraag vooruitsturen", itemChargePriority: "Laadvolgorde", itemObservedChargePriority: "Prioriteit met niet-aangestuurde batterijen",
    secNotifications: "Meldingen",
    secNoPd: "Directe tracking zonder PD", itemNoPdDelay: "Commandovertraging",
    itemPdProfile: "Afstemprofiel", itemPdQuality: "Regelkwaliteit",
    itemPdKp: "Proportionele versterking (Kp)", itemPdKd: "Differentiële versterking (Kd)", itemPdDeadband: "Dode zone",
    itemPdMaxChange: "Max. vermogenswijziging", itemPdDirHyst: "Richtingshysterese",
    itemPdMinCharge: "Min. laadvermogen", itemPdMinDischarge: "Min. ontlaadvermogen", itemPdRelayCooldown: "Relais-wachttijd", itemPdMinCycle: "Min. cyclusinterval", itemPdTargetGrid: "Doelnetvermogen",
    slotSchedule: "Schema", slotDays: "Dagen", slotAll: "Alle", slotMode: "Modus", slotManual: "Handmatig", slotPd: "PD",
    slotAllows: "Staat toe", slotChargeWord: "laden", slotDischargeWord: "ontladen", slotNothing: "niets",
    slotSocOverride: "SOC-overschrijving", slotYes: "ja", slotPowerOverride: "Vermogensoverschrijving",
    slotStateLabel: "Status", slotActiveWord: "actief", slotInactiveWord: "inactief",
  },
};

// Backend diagnostics stay stable and machine-readable. Translate them only at
// the presentation boundary so entities and downloaded diagnostics keep their
// existing contract while the panel never exposes internal reason codes.
const DAILY_OPERATION_REASON_KEYS = {
  no_profile_data: "profileNoData",
  insufficient_days: "profileInsufficientDays",
  insufficient_weekday_samples: "profileInsufficientWeekday",
  insufficient_coverage: "profileInsufficientCoverage",
  stale_profile: "profileStale",
  profile_not_mature: "profileLearning",
  empty_range: "emptyRange",
  empty_horizon: "emptyRange",
  provider_period_invalid: "providerInvalid",
  provider_invalid: "providerInvalid",
  provider_timestamp_naive: "providerNoTimezone",
  provider_periods_missing: "providerMissing",
  provider_period_overlap: "providerOverlap",
  provider_coverage: "providerCoverage",
  provider_gap: "providerGap",
  provider_zero_energy: "providerNoEnergy",
  legacy_shape_missing: "legacyMissing",
  legacy_shape_length: "legacyInvalid",
  legacy_shape_invalid: "legacyInvalid",
  legacy_shape_zero: "legacyInvalid",
  solar_window_missing: "solarWindowMissing",
  solar_window_invalid: "solarWindowInvalid",
  learned_shape_length: "learnedInvalid",
  learned_shape_invalid: "learnedInvalid",
  learned_invalid: "learnedInvalid",
  learned_shape_no_future_energy: "learnedNoFuture",
  invalid_mode: "invalidMode",
  sinusoidal_invalid: "sinusoidalInvalid",
  forecast_invalid: "forecastInvalid",
  zero_budget: "zeroBudget",
  unsafe_temporal_shape: "temporalInvalid",
};

const DAILY_OPERATION_REASON_I18N = {
  en: {
    profileNoData: "No data for the learned profile",
    profileInsufficientDays: "Not enough learned days",
    profileInsufficientWeekday: "Not enough samples for this weekday",
    profileInsufficientCoverage: "Insufficient profile coverage",
    profileStale: "The learned profile is outdated",
    profileLearning: "The profile is still learning",
    emptyRange: "No future intervals are available for the forecast",
    providerInvalid: "The provider forecast is invalid",
    providerNoTimezone: "The provider forecast has no time zone",
    providerMissing: "No provider forecast intervals are available",
    providerOverlap: "The provider forecast intervals overlap",
    providerCoverage: "The provider forecast coverage is insufficient",
    providerGap: "The provider forecast contains a data gap",
    providerNoEnergy: "The provider forecast contains no solar energy",
    legacyMissing: "The previous solar curve is unavailable",
    legacyInvalid: "The previous solar curve is invalid",
    solarWindowMissing: "The solar window is unavailable",
    solarWindowInvalid: "The solar window is invalid",
    learnedInvalid: "The learned solar profile is invalid",
    learnedNoFuture: "The learned profile contains no future solar energy",
    invalidMode: "The solar profile mode is invalid",
    sinusoidalInvalid: "The sinusoidal solar curve could not be generated",
    forecastInvalid: "The solar forecast is invalid",
    zeroBudget: "No solar energy is forecast for the rest of the day",
    temporalInvalid: "The solar time distribution could not be validated",
    normalizationFailed: "The solar forecast could not be distributed",
    loadFailed: "The profile data could not be loaded",
    saveFailed: "The profile data could not be saved",
    historyUnavailable: "The profile history could not be imported",
    profileReset: "The profile was reset after a configuration change",
    fallbackUnavailable: "The fallback estimate is unavailable",
    projectionUnavailable: "The projection is unavailable",
    projectionFailed: "The projection could not be calculated",
    runtimeFailed: "The live data could not be updated",
    updateFailed: "The chart could not be updated",
  },
  es: {
    profileNoData: "Sin datos para el perfil aprendido",
    profileInsufficientDays: "No hay suficientes días de aprendizaje",
    profileInsufficientWeekday: "No hay suficientes muestras para este día de la semana",
    profileInsufficientCoverage: "Cobertura insuficiente del perfil",
    profileStale: "El perfil aprendido está desactualizado",
    profileLearning: "El perfil todavía está aprendiendo",
    emptyRange: "No hay intervalos futuros para la previsión",
    providerInvalid: "La previsión del proveedor no es válida",
    providerNoTimezone: "La previsión del proveedor no incluye zona horaria",
    providerMissing: "No hay intervalos de previsión del proveedor",
    providerOverlap: "Los intervalos de previsión del proveedor se solapan",
    providerCoverage: "La cobertura de la previsión del proveedor es insuficiente",
    providerGap: "La previsión del proveedor contiene un intervalo sin datos",
    providerNoEnergy: "La previsión del proveedor no contiene energía solar",
    legacyMissing: "La curva solar anterior no está disponible",
    legacyInvalid: "La curva solar anterior no es válida",
    solarWindowMissing: "La ventana solar no está disponible",
    solarWindowInvalid: "La ventana solar no es válida",
    learnedInvalid: "El perfil solar aprendido no es válido",
    learnedNoFuture: "El perfil aprendido no contiene energía solar futura",
    invalidMode: "El modo del perfil solar no es válido",
    sinusoidalInvalid: "No se pudo generar la curva solar sinusoidal",
    forecastInvalid: "La previsión solar no es válida",
    zeroBudget: "No queda previsión solar para el resto del día",
    temporalInvalid: "No se pudo validar la distribución temporal solar",
    normalizationFailed: "No se pudo distribuir la previsión solar",
    loadFailed: "No se pudieron cargar los datos del perfil",
    saveFailed: "No se pudieron guardar los datos del perfil",
    historyUnavailable: "No se pudo importar el histórico del perfil",
    profileReset: "El perfil se reinició tras un cambio de configuración",
    fallbackUnavailable: "La estimación alternativa no está disponible",
    projectionUnavailable: "La proyección no está disponible",
    projectionFailed: "No se pudo calcular la proyección",
    runtimeFailed: "No se pudieron actualizar los datos en tiempo real",
    updateFailed: "No se pudo actualizar la gráfica",
  },
  ca: {
    profileNoData: "Sense dades per al perfil après",
    profileInsufficientDays: "No hi ha prou dies d'aprenentatge",
    profileInsufficientWeekday: "No hi ha prou mostres per a aquest dia de la setmana",
    profileInsufficientCoverage: "Cobertura insuficient del perfil",
    profileStale: "El perfil après està desactualitzat",
    profileLearning: "El perfil encara està aprenent",
    emptyRange: "No hi ha intervals futurs per a la previsió",
    providerInvalid: "La previsió del proveïdor no és vàlida",
    providerNoTimezone: "La previsió del proveïdor no inclou zona horària",
    providerMissing: "No hi ha intervals de previsió del proveïdor",
    providerOverlap: "Els intervals de previsió del proveïdor se superposen",
    providerCoverage: "La cobertura de la previsió del proveïdor és insuficient",
    providerGap: "La previsió del proveïdor conté un interval sense dades",
    providerNoEnergy: "La previsió del proveïdor no conté energia solar",
    legacyMissing: "La corba solar anterior no està disponible",
    legacyInvalid: "La corba solar anterior no és vàlida",
    solarWindowMissing: "La finestra solar no està disponible",
    solarWindowInvalid: "La finestra solar no és vàlida",
    learnedInvalid: "El perfil solar après no és vàlid",
    learnedNoFuture: "El perfil après no conté energia solar futura",
    invalidMode: "El mode del perfil solar no és vàlid",
    sinusoidalInvalid: "No s'ha pogut generar la corba solar sinusoidal",
    forecastInvalid: "La previsió solar no és vàlida",
    zeroBudget: "No queda previsió solar per a la resta del dia",
    temporalInvalid: "No s'ha pogut validar la distribució temporal solar",
    normalizationFailed: "No s'ha pogut distribuir la previsió solar",
    loadFailed: "No s'han pogut carregar les dades del perfil",
    saveFailed: "No s'han pogut desar les dades del perfil",
    historyUnavailable: "No s'ha pogut importar l'històric del perfil",
    profileReset: "El perfil s'ha reiniciat després d'un canvi de configuració",
    fallbackUnavailable: "L'estimació alternativa no està disponible",
    projectionUnavailable: "La projecció no està disponible",
    projectionFailed: "No s'ha pogut calcular la projecció",
    runtimeFailed: "No s'han pogut actualitzar les dades en temps real",
    updateFailed: "No s'ha pogut actualitzar la gràfica",
  },
  de: {
    profileNoData: "Keine Daten für das gelernte Profil",
    profileInsufficientDays: "Nicht genügend Lerntage",
    profileInsufficientWeekday: "Nicht genügend Messwerte für diesen Wochentag",
    profileInsufficientCoverage: "Unzureichende Profilabdeckung",
    profileStale: "Das gelernte Profil ist veraltet",
    profileLearning: "Das Profil wird noch angelernt",
    emptyRange: "Für die Prognose sind keine zukünftigen Intervalle verfügbar",
    providerInvalid: "Die Anbieterprognose ist ungültig",
    providerNoTimezone: "Die Anbieterprognose enthält keine Zeitzone",
    providerMissing: "Es sind keine Prognoseintervalle des Anbieters verfügbar",
    providerOverlap: "Die Prognoseintervalle des Anbieters überschneiden sich",
    providerCoverage: "Die Abdeckung der Anbieterprognose ist unzureichend",
    providerGap: "Die Anbieterprognose weist eine Datenlücke auf",
    providerNoEnergy: "Die Anbieterprognose enthält keine Solarenergie",
    legacyMissing: "Die bisherige Solarkurve ist nicht verfügbar",
    legacyInvalid: "Die bisherige Solarkurve ist ungültig",
    solarWindowMissing: "Das Solarzeitfenster ist nicht verfügbar",
    solarWindowInvalid: "Das Solarzeitfenster ist ungültig",
    learnedInvalid: "Das gelernte Solarprofil ist ungültig",
    learnedNoFuture: "Das gelernte Profil enthält keine zukünftige Solarenergie",
    invalidMode: "Der Solarprofilmodus ist ungültig",
    sinusoidalInvalid: "Die sinusförmige Solarkurve konnte nicht erstellt werden",
    forecastInvalid: "Die Solarprognose ist ungültig",
    zeroBudget: "Für den Rest des Tages wird kein Solarertrag erwartet",
    temporalInvalid: "Die zeitliche Solarverteilung konnte nicht validiert werden",
    normalizationFailed: "Die Solarprognose konnte nicht verteilt werden",
    loadFailed: "Die Profildaten konnten nicht geladen werden",
    saveFailed: "Die Profildaten konnten nicht gespeichert werden",
    historyUnavailable: "Der Profilverlauf konnte nicht importiert werden",
    profileReset: "Das Profil wurde nach einer Konfigurationsänderung zurückgesetzt",
    fallbackUnavailable: "Die Ersatzprognose ist nicht verfügbar",
    projectionUnavailable: "Die Projektion ist nicht verfügbar",
    projectionFailed: "Die Projektion konnte nicht berechnet werden",
    runtimeFailed: "Die Live-Daten konnten nicht aktualisiert werden",
    updateFailed: "Das Diagramm konnte nicht aktualisiert werden",
  },
  fr: {
    profileNoData: "Aucune donnée pour le profil appris",
    profileInsufficientDays: "Pas assez de jours d'apprentissage",
    profileInsufficientWeekday: "Pas assez d'échantillons pour ce jour de la semaine",
    profileInsufficientCoverage: "Couverture du profil insuffisante",
    profileStale: "Le profil appris est obsolète",
    profileLearning: "Le profil est encore en cours d'apprentissage",
    emptyRange: "Aucun intervalle futur n'est disponible pour la prévision",
    providerInvalid: "La prévision du fournisseur n'est pas valide",
    providerNoTimezone: "La prévision du fournisseur ne contient pas de fuseau horaire",
    providerMissing: "Aucun intervalle de prévision du fournisseur n'est disponible",
    providerOverlap: "Les intervalles de prévision du fournisseur se chevauchent",
    providerCoverage: "La couverture de la prévision du fournisseur est insuffisante",
    providerGap: "La prévision du fournisseur contient un intervalle sans données",
    providerNoEnergy: "La prévision du fournisseur ne contient aucune énergie solaire",
    legacyMissing: "La courbe solaire précédente n'est pas disponible",
    legacyInvalid: "La courbe solaire précédente n'est pas valide",
    solarWindowMissing: "La fenêtre solaire n'est pas disponible",
    solarWindowInvalid: "La fenêtre solaire n'est pas valide",
    learnedInvalid: "Le profil solaire appris n'est pas valide",
    learnedNoFuture: "Le profil appris ne contient aucune énergie solaire future",
    invalidMode: "Le mode du profil solaire n'est pas valide",
    sinusoidalInvalid: "La courbe solaire sinusoïdale n'a pas pu être générée",
    forecastInvalid: "La prévision solaire n'est pas valide",
    zeroBudget: "Aucune production solaire n'est prévue pour le reste de la journée",
    temporalInvalid: "La répartition temporelle solaire n'a pas pu être validée",
    normalizationFailed: "La prévision solaire n'a pas pu être répartie",
    loadFailed: "Les données du profil n'ont pas pu être chargées",
    saveFailed: "Les données du profil n'ont pas pu être enregistrées",
    historyUnavailable: "L'historique du profil n'a pas pu être importé",
    profileReset: "Le profil a été réinitialisé après un changement de configuration",
    fallbackUnavailable: "L'estimation de secours n'est pas disponible",
    projectionUnavailable: "La projection n'est pas disponible",
    projectionFailed: "La projection n'a pas pu être calculée",
    runtimeFailed: "Les données en temps réel n'ont pas pu être actualisées",
    updateFailed: "Le graphique n'a pas pu être actualisé",
  },
  nl: {
    profileNoData: "Geen gegevens voor het geleerde profiel",
    profileInsufficientDays: "Onvoldoende leerdagen",
    profileInsufficientWeekday: "Onvoldoende metingen voor deze weekdag",
    profileInsufficientCoverage: "Onvoldoende profieldekking",
    profileStale: "Het geleerde profiel is verouderd",
    profileLearning: "Het profiel is nog aan het leren",
    emptyRange: "Er zijn geen toekomstige intervallen beschikbaar voor de prognose",
    providerInvalid: "De prognose van de aanbieder is ongeldig",
    providerNoTimezone: "De prognose van de aanbieder bevat geen tijdzone",
    providerMissing: "Er zijn geen prognose-intervallen van de aanbieder beschikbaar",
    providerOverlap: "De prognose-intervallen van de aanbieder overlappen",
    providerCoverage: "De dekking van de prognose van de aanbieder is onvoldoende",
    providerGap: "De prognose van de aanbieder bevat een gegevenshiaat",
    providerNoEnergy: "De prognose van de aanbieder bevat geen zonne-energie",
    legacyMissing: "De vorige zonnecurve is niet beschikbaar",
    legacyInvalid: "De vorige zonnecurve is ongeldig",
    solarWindowMissing: "Het zonnevenster is niet beschikbaar",
    solarWindowInvalid: "Het zonnevenster is ongeldig",
    learnedInvalid: "Het geleerde zonneprofiel is ongeldig",
    learnedNoFuture: "Het geleerde profiel bevat geen toekomstige zonne-energie",
    invalidMode: "De zonneprofielmodus is ongeldig",
    sinusoidalInvalid: "De sinusvormige zonnecurve kon niet worden gegenereerd",
    forecastInvalid: "De zonneprognose is ongeldig",
    zeroBudget: "Er wordt vandaag geen zonne-opbrengst meer verwacht",
    temporalInvalid: "De verdeling van zonne-energie over de tijd kon niet worden gevalideerd",
    normalizationFailed: "De zonneprognose kon niet worden verdeeld",
    loadFailed: "De profielgegevens konden niet worden geladen",
    saveFailed: "De profielgegevens konden niet worden opgeslagen",
    historyUnavailable: "De profielgeschiedenis kon niet worden geïmporteerd",
    profileReset: "Het profiel is opnieuw ingesteld na een configuratiewijziging",
    fallbackUnavailable: "De alternatieve prognose is niet beschikbaar",
    projectionUnavailable: "De projectie is niet beschikbaar",
    projectionFailed: "De projectie kon niet worden berekend",
    runtimeFailed: "De livegegevens konden niet worden bijgewerkt",
    updateFailed: "De grafiek kon niet worden bijgewerkt",
  },
};

// translation_key -> role. These are stable identifiers set by the integration
// (see const.py / *_sensors.py), independent of the user's language or renames.
const K = {
  // per battery
  batterySoc: "battery_soc",
  batterySoh: "battery_soh",
  acPower: "ac_power", // AC-side power. HA sign: - charge / + discharge (W)
  batteryPower: "battery_power", // synthesised cell power (Zendure). + charge / - discharge (W)
  batteryCellPower: "battery_cell_power", // Venus A/D net cell power. + charge / - discharge (W)
  solarPower: "solar_power", // aggregate DC PV power (W)
  acOffgridPower: "ac_offgrid_power", // off-grid/backup AC output. HA sign: + discharge (W)
  storedEnergy: "stored_energy", // kWh
  batteryTotalEnergy: "battery_total_energy", // capacity kWh
  inverterState: "inverter_state",
  controlStatus: "control_status", // Indevolt: whether Omnibattery is steering it
  dailyCharge: "total_daily_charging_energy",
  dailyDischarge: "total_daily_discharging_energy",
  maxChargePower: "max_charge_power",
  maxDischargePower: "max_discharge_power",
  inverseMaxPower: "inverse_max_power", // Zendure discharge cap (shares the bcMaxDischarge label)
  batteryVoltage: "battery_voltage",
  internalTemp: "internal_temperature",
  cellMax: "max_cell_voltage",
  cellMin: "min_cell_voltage",
  cellDelta: "cell_delta", // measured imbalance (mV) from the balance monitor
  cycles: "battery_cycle_count",
  cyclesCalc: "battery_cycle_count_calc",
  rte: "round_trip_efficiency_total",
  softwareVersion: "software_version",
  powerModuleSerial: "power_module_serial_number",
  powerModuleFirmware: "power_module_firmware_version",
  inverterSerial: "inverter_serial_number",
  inverterFirmware: "inverter_software_version",
  pack1Firmware: "pack1_firmware_version",
  pack2Firmware: "pack2_firmware_version",
  pack3Firmware: "pack3_firmware_version",
  pack1Serial: "pack1_serial_number",
  pack2Serial: "pack2_serial_number",
  pack3Serial: "pack3_serial_number",
  bmsVersion: "bms_version",
  vmsVersion: "vms_version",
  emsVersion: "ems_version",
  commFw: "comm_module_firmware",
  wifiSignal: "wifi_signal_strength",
  wifiStatus: "wifi_status",
  mac: "mac_address",
  deviceName: "device_name",
  // backup / offgrid + charge hysteresis (per battery)
  acOffgridPower: "ac_offgrid_power", // power delivered to off-grid/backup loads (W)
  backupFunction: "backup_function", // backup/off-grid switch
  chargeHysteresisActive: "charge_hysteresis", // binary: hysteresis blocking charge
  // system aggregates
  sysSoc: "system_soc",
  sysStored: "system_stored_energy",
  sysCapacity: "system_total_energy",
  sysChargePower: "system_charge_power",
  sysDischargePower: "system_discharge_power",
  sysBattCellPower: "system_battery_cell_power", // signed net battery power (+charge/-discharge); always present

  sysHomePower: "system_home_consumption", // derived instantaneous home consumption (W)
  sysDailyCharge: "system_daily_charging_energy",
  sysDailyDischarge: "system_daily_discharging_energy",
  sysDailySolar: "system_daily_solar_energy", // exact daily PV production (kWh)
  sysDailyHome: "system_daily_home_energy", // exact daily home consumption (kWh)
  sysDailyEv: "system_daily_ev_charger_energy", // EV chargers' energy today (kWh)
  sysDailyGridImport: "system_daily_grid_import_energy", // exact daily grid import (kWh)
  sysDailyGridExport: "system_daily_grid_export_energy", // exact daily grid export (kWh)
  sysDailyCost: "system_daily_cost", // paid today (currency)
  sysDailyCostWithout: "system_daily_cost_without_battery", // same day with no battery
  sysDailySavings: "system_daily_savings", // the difference, with its four lines as attributes
  sysTotalSavings: "system_total_savings", // since the count began
  sysDailyCostBare: "system_daily_cost_without_solar", // with neither panels nor battery
  sysDailySolarSavings: "system_daily_solar_savings", // the panels' share, two lines as attributes
  sysTotalSolarSavings: "system_total_solar_savings",
  sysSavingsHistory: "system_savings_history", // calendar months as the "months" attribute
  consumptionProfile: "expected_home_consumption_profile",
  sysAlarm: "system_alarm_status",
  pdQuality: "system_pd_control_quality", // PD control-quality verdict
  // diagnostics / flags
  netBalance: "balance_neto",
  activeBatteries: "active_batteries",
  nonResponsive: "non_responsive_batteries",
  integration: "integration_status",
  plannedAction: "planned_action", // what the plan does now; its next change as attributes
  phaseProtection: "three_phase_protection_status",
  dischargeWindow: "discharge_window",
  predictiveSwitch: "predictive_charging",
  offgridMode: "offgrid_mode", // switch: no grid, the backup ports carry the island
  vacationMode: "vacation_mode", // switch: consumption learning paused
  peakSwitch: "capacity_protection",
  smartPredischargeSwitch: "smart_predischarge",
  surplusHoldSwitch: "surplus_price_hold",
  hourlyBalanceSwitch: "hourly_balance",
  // diagnostic-category entities of the "Marstek Venus System" device
  predictiveActive: "predictive_charging_active",
  curtailmentActive: "curtailment_status",
  surplusHold: "surplus_price_hold_status",
  highPriceDischarge: "high_price_discharge_status",
  dischargeReserve: "discharge_reserve_status",
  capacityActive: "capacity_protection_active",
  weeklyFullCharge: "weekly_full_charge",
  chargeDelay: "charge_delay_status",
};

const MPPT_KEYS = ["mppt1_power", "mppt2_power", "mppt3_power", "mppt4_power"];

// translation_keys that change which health-metric rows a battery card renders.
const BAT_CARD_LAYOUT_KEYS = [
  K.batterySoh, K.batteryVoltage, K.cellMax, K.cellMin, K.cellDelta,
  K.cycles, K.cyclesCalc, K.rte, K.chargeHysteresisActive,
];

// Diagnostic rows shown in the SOC card's second section (2-column grid).
// One per diagnostic-category entity on the system device, except balance_neto
// (own dedicated card).
// Values are localized at render time via hass.formatEntityState.
// `fold` keeps a row out of the short list on top: "good" while it is green (a
// healthy or finished state is no news), "always" for a figure, for the PD
// verdict, which changes for a minute many times a day, and for the batteries
// that do not respond, which have their own row there.
const DIAG_ROWS = [
  // Modes that are easy to forget on: a row only while they are on.
  { key: K.vacationMode, lk: "secVacation", onlyOn: true },
  { key: K.offgridMode, lk: "secOffgridMeter", onlyOn: true },
  { key: K.phaseProtection, lk: "diagPhaseProtection", fold: "good" },
  { key: K.sysAlarm, lk: "diagAlarm", fold: "good" },
  { key: K.nonResponsive, lk: "diagNonResponsive", fold: "always" },
  { key: K.dischargeWindow, lk: "diagDischargeWindow" },
  { key: K.predictiveActive, lk: "diagPredictive" },
  { key: K.curtailmentActive, lk: "diagCurtailment" },
  { key: K.surplusHold, lk: "diagSurplusHold" },
  { key: K.highPriceDischarge, lk: "diagHighPriceDischarge" },
  { key: K.dischargeReserve, lk: "diagDischargeReserve" },
  { key: K.chargeDelay, lk: "diagChargeDelay", fold: "good" },
  { key: K.weeklyFullCharge, lk: "diagWeeklyCharge", fold: "good" },
  { key: K.capacityActive, lk: "diagPeak" },
  { key: K.netBalance, lk: "diagNetBalance", fold: "always" },
  { key: K.pdQuality, lk: "diagPdState", fold: "always" },
];

// Status rows whose entity only says "acting now or not" (on/off). Off is also
// what a switched-off feature reports, so the feature's own switch tells the
// row which of the two it shows.
const DIAG_ROW_SWITCH = {
  [K.predictiveActive]: K.predictiveSwitch,
  [K.curtailmentActive]: K.smartPredischargeSwitch,
  [K.surplusHold]: K.surplusHoldSwitch,
  [K.capacityActive]: K.peakSwitch,
};

// Cell-imbalance color thresholds (raw delta, mV). Mirror const.py
// BALANCE_THRESHOLD_YELLOW/ORANGE/RED so the panel tier matches the integration.
const DELTA_MV_YELLOW = 200;
const DELTA_MV_ORANGE = 230;
const DELTA_MV_RED = 250;

// Managed EV charger controls (Coche tab), matched by translation_key and
// labelled with the entity's own name. The departure is a datetime: shown
// read-only, a click opens HA's picker.
const EV_CONTROLS = [
  { key: "charger_control_enabled", domain: "switch", icon: "mdi:steering" },
  { key: "charger_mode", domain: "select", icon: "mdi:ev-station" },
  { key: "charger_vehicle", domain: "select", icon: "mdi:car-select" },
  { key: "charger_limit_a", domain: "number", icon: "mdi:current-ac" },
  { key: "charger_priority", domain: "select", icon: "mdi:solar-power-variant-outline" },
  { key: "charger_battery_until_pct", domain: "number", icon: "mdi:battery-arrow-up-outline" },
  { key: "charger_target_kwh", domain: "number", icon: "mdi:lightning-bolt-outline" },
  { key: "charger_target_soc", domain: "number", icon: "mdi:car-battery" },
  { key: "charger_target_soc_2", domain: "number", icon: "mdi:car-battery" },
  { key: "charger_target_soc_3", domain: "number", icon: "mdi:car-battery" },
  { key: "charger_next_departure", domain: "sensor", icon: "mdi:clock-end" },
  { key: "charger_guarantee_departure", domain: "switch", icon: "mdi:calendar-check-outline" },
  { key: "charger_keep_on_after_target", domain: "switch", icon: "mdi:car-seat-heater" },
  { key: "charger_battery_supply", domain: "switch", icon: "mdi:home-battery-outline" },
  { key: "charger_home_reserve_soc", domain: "number", icon: "mdi:home-percent-outline" },
];

const EV_WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
const EV_SLOT_MODES = ["off", "fast", "solar", "solar_min", "cheap"];
const EV_MAX_SLOTS = 8;
const EV_DAY_I18N = {
  mon: "evDayMon", tue: "evDayTue", wed: "evDayWed", thu: "evDayThu",
  fri: "evDayFri", sat: "evDaySat", sun: "evDaySun",
};
const EV_SLOT_MODE_I18N = {
  off: "evSlotModeOff", fast: "evSlotModeFast", solar: "evSlotModeSolar",
  solar_min: "evSlotModeSolarMin", cheap: "evSlotModeCheap",
};

// Per-battery control entities, matched by translation_key. A control is only
// rendered when its entity is enabled (has a live state); most default to
// disabled in the integration. `domain` selects the widget + service.
const BAT_CONTROLS = [
  // Only on a battery that regulates on its own: what it was asked for, and
  // below it what is holding NOM off (the select's `status` attribute).
  { key: "autonomous_operating_mode", domain: "select", lk: "bcOperatingMode", icon: "mdi:home-lightning-bolt-outline", status: true },
  { key: "battery_allow_charge", domain: "switch", lk: "bcAllowCharge", icon: "mdi:battery-arrow-up" },
  { key: "battery_allow_discharge", domain: "switch", lk: "bcAllowDischarge", icon: "mdi:battery-arrow-down" },
  { key: "battery_manual_mode", domain: "switch", lk: "bcBatteryManual", icon: "mdi:hand-back-right-outline" },
  // SOC limits: the Marstek register and its Zendure equivalent share each label;
  // only one of each pair exists on a given device, so both layouts read
  // "SOC máximo" then "SOC mínimo" in this order.
  { key: "charging_cutoff_capacity", domain: "number", lk: "bcSocMax", icon: "mdi:battery-high" },
  { key: "soc_set", domain: "number", lk: "bcSocMax", icon: "mdi:battery-high" },
  { key: "discharging_cutoff_capacity", domain: "number", lk: "bcSocMin", icon: "mdi:battery-low" },
  { key: "min_soc", domain: "number", lk: "bcSocMin", icon: "mdi:battery-low" },
  // Battery read through HA entities: its own regulator's target, when it has one.
  { key: "target_soc", domain: "number", lk: "bcTargetSoc", icon: "mdi:battery-lock" },
  { key: "force_mode", domain: "select", lk: "bcForceMode", icon: "mdi:gesture-tap-button" },
  { key: "set_charge_power", domain: "number", lk: "bcChargePower", icon: "mdi:battery-arrow-up-outline" },
  { key: "set_discharge_power", domain: "number", lk: "bcDischargePower", icon: "mdi:battery-arrow-down-outline" },
  { key: "max_charge_power", domain: "number", lk: "bcMaxCharge", icon: "mdi:battery-arrow-up-outline" },
  // Max discharge: Marstek register + Zendure inverter-output cap share the label.
  { key: "max_discharge_power", domain: "number", lk: "bcMaxDischarge", icon: "mdi:battery-arrow-down-outline" },
  { key: "inverse_max_power", domain: "number", lk: "bcMaxDischarge", icon: "mdi:battery-arrow-down-outline" },
  { key: "charge_to_soc", domain: "number", lk: "bcChargeToSoc", icon: "mdi:battery-sync-outline" },
  { key: "charge_hysteresis_percent", domain: "number", lk: "bcChargeHysteresis", icon: "mdi:battery-sync" },
  { key: "backup_function", domain: "switch", lk: "bcBackup", icon: "mdi:home-battery-outline" },
  { key: "battery_phase", domain: "select", lk: "bcBatteryPhase", icon: "mdi:transmission-tower" },
  // Zendure off-grid output port mode (select: normal/economy/off). Distinct from
  // the Marstek backup_function switch; only one exists per device.
  { key: "grid_off_mode", domain: "select", lk: "bcOffgridMode", icon: "mdi:transmission-tower-off", warnLk: "bcOffgridModeWarn" },
  // Zendure grid feed-in (gridReverse): only "allowed" lets PV bypass at target SOC (#631).
  { key: "grid_reverse", domain: "select", lk: "bcEnergyExport", icon: "mdi:transmission-tower-export" },
  // Cell-maintenance switch (Marstek only): 100% charge voltage taper.
  { key: "full_charge_voltage_taper", domain: "switch", lk: "bcVoltageTaper", icon: "mdi:battery-clock" },
  // Hands the battery to its own app, or takes it back. Last, and asked twice:
  // it reloads the integration. The only row of a read-only battery.
  { key: "battery_read_only", domain: "switch", lk: "batReadOnly", icon: "mdi:eye-outline", confirmOn: "batReadOnlyOn", confirmOff: "batReadOnlyOff" },
];

// Unified Control tab: system-level entities grouped BY FEATURE — each section
// is one capability with its on/off switch first, then its related config
// params (CONFIG number sliders / selects). Entities are matched by
// translation_key on the system device (switch.py/select.py/number.py with
// identifier "marstek_venus_system"). domain defaults to "number". Only entities
// with a live state render; conditional params only exist when their feature is
// configured, so a section collapses to just what's present (and hides if empty).
// `tk`/`lk` are i18n keys resolved at render time (see _t). labelFn/titleFn
// receive the live state and a translator `t` so dynamic text is localized too.
// Per-store list of the dependency refreshers its cards registered; a Symbol,
// so Object.entries over the store (the widget patch loop) never sees it.
const DEP_REFRESH = Symbol("depRefresh");

const SYS_SECTIONS = [
  {
    tk: "secPhaseProtection",
    icon: "mdi:shield-check-outline",
    items: [
      { key: "three_phase_protection", domain: "switch", lk: "threePhaseProtection", icon: "mdi:shield-check-outline" },
    ],
  },
  {
    tk: "secManual",
    icon: "mdi:hand-back-right-outline",
    items: [
      { key: "manual_mode", domain: "switch", lk: "secManual", icon: "mdi:hand-back-right-outline" },
    ],
  },
  {
    tk: "secVacation",
    icon: "mdi:palm-tree",
    items: [
      { key: "vacation_mode", domain: "switch", lk: "secVacation", icon: "mdi:palm-tree" },
    ],
  },
  {
    tk: "secOffgridMeter",
    icon: "mdi:transmission-tower-off",
    items: [
      { key: "offgrid_mode", domain: "switch", lk: "secOffgridMeter", icon: "mdi:transmission-tower-off" },
    ],
  },
  {
    tk: "secWeeklyFull",
    icon: "mdi:calendar-check",
    items: [
      { key: "weekly_full_charge_enabled", domain: "switch", lk: "itemEnable", icon: "mdi:calendar-check", gate: true },
      { key: "weekly_full_charge_day", domain: "select", lk: "itemWeeklyDay", icon: "mdi:calendar-week" },
      // acts only inside Charge Delay, so it shows only while that is on (another card)
      { key: "weekly_full_charge_delay", domain: "switch", lk: "itemWeeklyDelay", icon: "mdi:timer-sand", dep: "charge_delay" },
      { key: "weekly_full_charge", domain: "sensor", lk: "statusWeekly", icon: "mdi:battery-clock" },
    ],
  },
  {
    tk: "secSlots",
    icon: "mdi:calendar-clock",
    // time_slot is indexed (one per slot). Label is the short "Slot N"; the
    // slot's details (schedule/days/apply-to-charge/state) go in a hover tooltip.
    items: [
      {
        key: "time_slot",
        domain: "switch",
        lk: "itemSlot",
        icon: "mdi:calendar-clock",
        labelFn: (st, t) => {
          const a = (st && st.attributes) || {};
          const m = String(a.friendly_name || "").match(/(\d+)\s*$/);
          return m ? `${t("itemSlot")} ${m[1]}` : null;
        },
        titleFn: (st, t) => {
          const a = (st && st.attributes) || {};
          const names = a.battery_names || {};
          const lim = a.battery_limits || {};
          const L = [];
          if (a.schedule && a.schedule !== "??-??") L.push(`${t("slotSchedule")}: ${a.schedule}`);
          if (a.days && a.days !== "None") L.push(`${t("slotDays")}: ${a.days}`);
          L.push(`${t("tabBaterias")}: ${a.battery_scope === "all" || !a.battery_scope_name ? t("slotAll") : a.battery_scope_name}`);
          if (a.mode) L.push(`${t("slotMode")}: ${a.mode === "manual" ? t("slotManual") : t("slotPd")}`);
          const allow = [];
          if (a.allow_charge) allow.push(t("slotChargeWord"));
          if (a.allow_discharge) allow.push(t("slotDischargeWord"));
          L.push(`${t("slotAllows")}: ${allow.length ? allow.join(" + ") : t("slotNothing")}`);
          if (a.soc_override_enabled) {
            const p = Object.entries(lim)
              .filter(([, v]) => v && (v.soc_min != null || v.soc_max != null))
              .map(([k, v]) => `${names[k] || k} ${v.soc_min ?? "—"}–${v.soc_max ?? "—"}%`);
            L.push(`${t("slotSocOverride")}: ${p.length ? p.join(", ") : t("slotYes")}`);
          }
          if (a.power_override_enabled) {
            const p = Object.entries(lim)
              .filter(([, v]) => v && (v.max_charge_power_w != null || v.max_discharge_power_w != null))
              .map(([k, v]) => `${names[k] || k} ↑${v.max_charge_power_w ?? "—"}W ↓${v.max_discharge_power_w ?? "—"}W`);
            L.push(`${t("slotPowerOverride")}: ${p.length ? p.join(", ") : t("slotYes")}`);
          }
          L.push(`${t("slotStateLabel")}: ${st && st.state === "on" ? t("slotActiveWord") : t("slotInactiveWord")}`);
          return L.join("\n");
        },
      },
    ],
  },
  {
    tk: "secExcluded",
    icon: "mdi:power-plug-off-outline",
    // Each control is indexed per excluded device; the entity name embeds the
    // device ("{device} – Enabled" / "– Solar Surplus"), so always use it —
    // otherwise a single excluded device would show a generic, unidentifiable row.
    items: [
      // Rows are grouped per device (excluded_device_index), in this order,
      // with a divider between devices; `dep` resolves within the same device.
      { key: "excluded_device_enabled", domain: "switch", lk: "itemExcludedDevice", icon: "mdi:power-plug-off", useName: true, typeTag: true, lead: true },
      { key: "excluded_device_solar_surplus", domain: "switch", lk: "itemSolarSurplus", icon: "mdi:solar-power", useName: true, dep: "excluded_device_enabled" },
      { key: "excluded_device_dynamic_power_control", domain: "switch", lk: "itemDynamicPowerControl", icon: "mdi:ev-station", useName: true, dep: "excluded_device_solar_surplus" },
      { key: "excluded_device_cover_home", domain: "switch", lk: "itemCoverHome", icon: "mdi:home-lightning-bolt", useName: true, dep: "excluded_device_solar_surplus" },
      { key: "excluded_device_exclusion_pct", domain: "number", lk: "itemExclusionPct", icon: "mdi:battery-charging-50", useName: true, dep: "excluded_device_enabled" },
      { key: "excluded_device_status", domain: "sensor", lk: "itemDeviceStatus", icon: "mdi:information-outline", useName: true },
    ],
  },
  {
    // Knobs shared by both PD and No-PD direct tracking (kept out of the PD
    // section so it's clear they apply regardless of the active control mode).
    tk: "secCommon",
    icon: "mdi:tune-vertical",
    items: [
      { key: "pd_controller_deadband", lk: "itemPdDeadband", icon: "mdi:arrow-collapse-horizontal" },
      { key: "pd_min_charge_power", lk: "itemPdMinCharge", icon: "mdi:battery-charging-low" },
      { key: "pd_min_discharge_power", lk: "itemPdMinDischarge", icon: "mdi:battery-low" },
      { key: "pd_relay_cooldown", lk: "itemPdRelayCooldown", icon: "mdi:timer-cog-outline" },
      { key: "pd_target_grid_power", lk: "itemPdTargetGrid", icon: "mdi:transmission-tower-export" },
      { key: "max_contracted_power", lk: "itemMaxContracted", icon: "mdi:transmission-tower" },
      { key: "grid_import_window_15min", domain: "switch", lk: "itemGridImportWindow", icon: "mdi:clock-time-four-outline" },
    ],
  },
  {
    tk: "secPd",
    icon: "mdi:tune",
    items: [
      // Inverted gate: ON = PD active (no_pd_mode OFF). Toggling it flips the same
      // no_pd_mode switch, so PD and No-PD are mutually exclusive — enabling one
      // collapses the other's params.
      { key: "no_pd_mode", domain: "switch", lk: "itemPdEnable", icon: "mdi:tune", gate: true, gateInvert: true },
      { key: "pd_tuning_profile", domain: "select", lk: "itemPdProfile", icon: "mdi:tune-variant" },
      { key: "system_pd_control_quality", domain: "sensor", lk: "itemPdQuality", icon: "mdi:gauge" },
      { key: "pd_controller_kp", lk: "itemPdKp", icon: "mdi:tune" },
      { key: "pd_controller_kd", lk: "itemPdKd", icon: "mdi:tune" },
      { key: "pd_controller_max_power_change", lk: "itemPdMaxChange", icon: "mdi:delta" },
      { key: "pd_controller_direction_hysteresis", lk: "itemPdDirHyst", icon: "mdi:swap-horizontal" },
      { key: "pd_min_cycle_interval", lk: "itemPdMinCycle", icon: "mdi:timer-pause-outline" },
    ],
  },
  {
    tk: "secPrimary",
    icon: "mdi:numeric-1-box-outline",
    items: [
      { key: "charge_priority", domain: "select", lk: "itemChargePriority", icon: "mdi:battery-arrow-up" },
      { key: "observed_charge_priority", domain: "select", lk: "itemObservedChargePriority", icon: "mdi:battery-sync-outline" },
      { key: "primary_battery", domain: "select", lk: "itemPrimaryBattery", icon: "mdi:numeric-1-box-outline" },
      { key: "discharge_last_battery", domain: "select", lk: "itemDischargeLast", icon: "mdi:battery-lock" },
      { key: "primary_feedforward", domain: "switch", lk: "itemPrimaryFeedforward", icon: "mdi:arrow-right-bold-outline" },
    ],
  },
  {
    tk: "secNoPd",
    icon: "mdi:vector-line",
    items: [
      { key: "no_pd_mode", domain: "switch", lk: "secNoPd", icon: "mdi:vector-line", gate: true },
      { key: "no_pd_command_delay", lk: "itemNoPdDelay", icon: "mdi:timer-sand" },
    ],
  },
  {
    tk: "diagPredictive",
    icon: "mdi:brain",
    // Three headings by intent. Every group names its heading, which is drawn
    // once, above the first of its groups that has a row; so it still shows on
    // an install without that group's entities (High-price sale is optional).
    // A group's own switch is marked `lead` (bold label).
    grpTitles: {
      solar: "grpPlanning", floor: "grpPlanning",
      chargePrice: "grpPriceTrade", negativePrice: "grpPriceTrade", dischargePrice: "grpPriceTrade",
      highPrice: "grpGridSale", surplus: "grpGridSale", predischarge: "grpGridSale",
    },
    items: [
      // One `grp` per feature (its switch, its settings, its status row); a
      // divider is drawn whenever it changes between two live rows. A feature's
      // settings carry `dep` on its switch and show only while it is on. Buying
      // first (solar margin, SOC floor, charge price), then using, selling and
      // the solar-surplus features, then the action button.
      { key: "predictive_charging", domain: "switch", lk: "itemEnable", icon: "mdi:brain", gate: true, grp: "base", lead: true },
      { key: "predictive_charging_active", domain: "binary_sensor", lk: "statusPredictive", icon: "mdi:brain", grp: "base" },
      // The plan's hold (#888) is always on and has no switch: plan status.
      { key: "discharge_reserve_status", domain: "binary_sensor", lk: "statusDischargeReserve", icon: "mdi:battery-lock", grp: "base" },
      { key: "predictive_safety_margin_pct", lk: "itemSolarSafety", icon: "mdi:solar-power-variant", adv: true, grp: "solar", reset: { service: "use_measured_solar_safety_margin", lk: "actUseMeasured" } },
      { key: "min_soc_floor_enabled", domain: "switch", lk: "itemMinSocFloorEnable", icon: "mdi:battery-arrow-up", adv: true, grp: "floor", lead: true },
      { key: "predictive_min_soc_floor", lk: "itemMinSocFloor", icon: "mdi:battery-arrow-up", adv: true, grp: "floor", dep: "min_soc_floor_enabled" },
      // Pricing controls: their entities only exist when the predictive mode is
      // price-based (price_discharge_control switch; thresholds are dynamic-pricing
      // only), so on time-slot installs these rows simply don't render.
      { key: "max_price_threshold_enabled", domain: "switch", lk: "itemMaxPriceManual", icon: "mdi:cash-plus", adv: true, grp: "chargePrice" },
      { key: "max_price_threshold", lk: "itemMaxPrice", icon: "mdi:cash-plus", adv: true, grp: "chargePrice", dep: "max_price_threshold_enabled", auto: "valAutoCharge", range: [-0.5, 1.0, 0.01] },
      { key: "min_arbitrage_margin", lk: "itemArbitrageMargin", icon: "mdi:scale-balance", adv: true, grp: "chargePrice", range: [0, 0.3, 0.01] },
      // `reset`: the value follows something until one is set (the measured
      // efficiency); the value editor offers the way back to it.
      { key: "round_trip_efficiency", lk: "itemRoundTripEfficiency", icon: "mdi:battery-sync", adv: true, grp: "chargePrice", reset: { service: "use_measured_round_trip_efficiency", lk: "actUseMeasured" } },
      { key: "negative_price_charging", domain: "switch", lk: "itemNegativePriceCharging", icon: "mdi:battery-charging-100", grp: "negativePrice", lead: true },
      // The discharge floor is read only by "Discharge only above price"; it and
      // its manual switch show only while that feature is on (a `dep` chain).
      { key: "price_discharge_control", domain: "switch", lk: "itemPriceDischarge", icon: "mdi:cash-clock", grp: "dischargePrice", lead: true },
      { key: "discharge_price_threshold_enabled", domain: "switch", lk: "itemDischargePriceManual", icon: "mdi:cash-minus", adv: true, grp: "dischargePrice", dep: "price_discharge_control" },
      { key: "discharge_price_threshold", lk: "itemDischargePrice", icon: "mdi:cash-minus", adv: true, grp: "dischargePrice", dep: "discharge_price_threshold_enabled", auto: "valAutoDischarge", range: [-0.5, 1.0, 0.01] },
      { key: "high_price_sale", domain: "select", lk: "highPriceSale", icon: "mdi:transmission-tower-export", grp: "highPrice", lead: true },
      { key: "high_price_discharge_status", domain: "sensor", lk: "diagHighPriceDischarge", icon: "mdi:transmission-tower-export", grp: "highPrice" },
      { key: "surplus_price_hold", domain: "switch", lk: "diagSurplusHold", icon: "mdi:transmission-tower-export", grp: "surplus", lead: true },
      { key: "surplus_hold_min_saving", lk: "itemSurplusHoldSaving", icon: "mdi:cash-minus", adv: true, grp: "surplus", dep: "surplus_price_hold", range: [0, 0.2, 0.01] },
      { key: "surplus_price_hold_status", domain: "binary_sensor", lk: "statusSurplusHold", icon: "mdi:transmission-tower-export", grp: "surplus" },
      { key: "smart_predischarge", domain: "switch", lk: "itemSmartPredischarge", icon: "mdi:battery-arrow-down-outline", grp: "predischarge", lead: true },
      { key: "solar_off_negative_price", domain: "switch", lk: "itemSolarOffNegative", icon: "mdi:solar-power-variant-outline", adv: true, grp: "predischarge" },
      { key: "negative_injection_threshold", lk: "itemNegativeThreshold", icon: "mdi:cash-minus", adv: true, grp: "predischarge", dep: "smart_predischarge", orDep: "solar_off_negative_price", range: [-0.5, 0.5, 0.01] },
      { key: "predischarge_reserve_soc", lk: "itemPredischargeReserve", icon: "mdi:battery-lock", adv: true, grp: "predischarge", dep: "smart_predischarge" },
      { key: "curtailment_status", domain: "binary_sensor", lk: "statusPredischarge", icon: "mdi:solar-power-variant", grp: "predischarge" },
      // Dynamic pricing and time slot only; the system button does not exist on
      // real-time installs, so there this row simply doesn't render.
      { key: "reevaluate_dynamic_pricing", domain: "button", lk: "itemReevaluatePrices", icon: "mdi:calendar-refresh", grp: "action" },
    ],
  },
  {
    tk: "diagChargeDelay",
    icon: "mdi:timer-sand",
    items: [
      { key: "charge_delay", domain: "switch", lk: "itemEnable", icon: "mdi:timer-sand", gate: true },
      { key: "delay_safety_margin_min", lk: "itemDelaySafety", icon: "mdi:timer-sand-complete" },
      { key: "charge_delay_balance_deadband_kwh", lk: "itemDelayDeadband", icon: "mdi:arrow-collapse-horizontal" },
      { key: "delay_soc_setpoint_enabled", domain: "switch", lk: "itemDelaySocEnable", icon: "mdi:battery-charging-50" },
      { key: "delay_soc_setpoint", lk: "itemDelaySoc", icon: "mdi:battery-charging-50", dep: "delay_soc_setpoint_enabled" },
    ],
  },
  {
    tk: "secHourly",
    icon: "mdi:scale-balance",
    items: [
      { key: "hourly_balance", domain: "switch", lk: "itemEnable", icon: "mdi:scale-balance", gate: true },
      { key: "hourly_balance_target_net_wh", lk: "itemHourlyTarget", icon: "mdi:scale-balance" },
      { key: "hourly_balance_max_offset_w", lk: "itemHourlyMaxOffset", icon: "mdi:arrow-expand-vertical" },
      { key: "hourly_balance_deadband_wh", lk: "itemHourlyDeadband", icon: "mdi:arrow-collapse-horizontal" },
      { key: "hourly_balance_hysteresis_w", lk: "itemHourlyHysteresis", icon: "mdi:swap-horizontal" },
    ],
  },
  {
    tk: "secSysLimits",
    icon: "mdi:speedometer",
    items: [
      { key: "system_power_limits", domain: "switch", lk: "itemEnable", icon: "mdi:speedometer", gate: true },
      { key: "system_max_charge_power", lk: "itemSysMaxCharge", icon: "mdi:battery-arrow-up-outline" },
      { key: "system_max_discharge_power", lk: "itemSysMaxDischarge", icon: "mdi:battery-arrow-down-outline" },
    ],
  },
  {
    tk: "diagPeak",
    icon: "mdi:flash-alert",
    items: [
      { key: "capacity_protection", domain: "switch", lk: "itemEnable", icon: "mdi:flash-alert", gate: true },
      { key: "capacity_protection_soc_threshold", lk: "itemSocThreshold", icon: "mdi:battery-alert-variant-outline" },
    ],
  },
  {
    tk: "secTempLimit",
    icon: "mdi:thermometer-alert",
    items: [
      { key: "temp_charge_limit", domain: "switch", lk: "itemEnable", icon: "mdi:thermometer-alert", gate: true },
      { key: "temp_charge_limit_c", lk: "itemTempLimitC", icon: "mdi:thermometer-high" },
      { key: "temp_charge_limit_band_c", lk: "itemTempLimitBand", icon: "mdi:thermometer-lines" },
      { key: "temp_charge_limit_floor_pct", lk: "itemTempLimitFloor", icon: "mdi:battery-charging-low" },
      { key: "temp_charge_limit_discharge", domain: "switch", lk: "itemTempApplyDischarge", icon: "mdi:battery-arrow-down" },
      { key: "temperature_charge_limit_status", domain: "binary_sensor", lk: "statusTempLimit", icon: "mdi:thermometer-alert" },
    ],
  },
  {
    tk: "secNotifications",
    icon: "mdi:bell-outline",
    items: [
      { key: "predictive_charging_notifications", domain: "switch", lk: "itemNotifyPlanCharge", icon: "mdi:bell-ring-outline" },
      { key: "notify_plan_info", domain: "switch", lk: "itemNotifyPlanInfo", icon: "mdi:information-outline" },
      { key: "notify_plan_warning", domain: "switch", lk: "itemNotifyPlanWarning", icon: "mdi:alert-circle-outline" },
      { key: "notify_execution", domain: "switch", lk: "itemNotifyExecution", icon: "mdi:play-circle-outline" },
      { key: "notify_slot_confirmed", domain: "switch", lk: "itemNotifySlotConfirmed", icon: "mdi:check-circle-outline" },
      { key: "notify_modes", domain: "switch", lk: "itemNotifyModes", icon: "mdi:bell-cog-outline" },
      { key: "notify_predictive_off", domain: "switch", lk: "itemNotifyPredictiveOff", icon: "mdi:power-plug-off-outline" },
      { key: "notify_weekly_charge", domain: "switch", lk: "itemNotifyWeekly", icon: "mdi:calendar-week" },
      { key: "notify_ev_plan", domain: "switch", lk: "itemNotifyEv", icon: "mdi:car-electric" },
    ],
  },
];

// Default card order of the Control tab, by section `tk`: what is used day to day
// first, the regulator and what few homes have last. Sections absent from the live
// registry are skipped. Moving a card saves the user's own order (_loadCtlOrder).
const DEFAULT_SYS_ORDER = [
  "secManual", "secVacation",
  "diagPredictive", "diagChargeDelay", "secWeeklyFull", "diagPeak",
  "secSlots", "secExcluded", "secPrimary",
  "secHourly", "secSysLimits", "secTempLimit", "secNotifications",
  "secCommon", "secPd", "secNoPd",
  "secPhaseProtection", "secOffgridMeter", "secAppearance",
];

// Control canvas grid (see _gridBox). A column step and a row step each include
// the gap between cards. Default card: 4 columns (662 px), so four sit side by
// side on a 4K screen at 125 % (3072 px) with HA's sidebar open (16 columns).
// Rows of 40 px: a card with one switch is 3 rows; rounding a card up to whole
// rows leaves at most ~37 px spare at its foot.
const CTL_COL = 170;
const CTL_ROW = 40;
const CTL_GAP = 18; // = --gap
const CTL_CARD_COLS = 4;
const CTL_MIN_COLS = 2;
const CTL_MIN_ROWS = 3;
const CTL_SCROLL_EDGE = 90; // px from the page's edge where a card moved with a finger scrolls it
// Overview: ten equal columns whatever the width, so its cards always reach both
// edges. Where each card sits until it is moved; `half`: two of them share a row
// on a tablet, where every other card takes the whole width.
const OVERVIEW_COLS = 10;
const OVERVIEW_MIN_W = 290; // px every card needs (the status card's ring, mostly)
const OVERVIEW_GEO = {
  soc: { c: 0, w: 10 },
  dailyOperation: { c: 0, w: 10 },
  flow: { c: 0, w: 4 },
  savings: { c: 0, w: 4 },
  daily: { c: 4, w: 3, half: true },
  weekly: { c: 7, w: 3, half: true },
  socToday: { c: 7, w: 3, half: true }, // see _overviewPlace
  power: { c: 4, w: 6 },
};

// Control-tab help text, sourced verbatim from the options-flow data_description
// (strings.json / translations). Keyed by section tk or entity translation_key.
// Shown as a hover title + tap popover. English is the fallback (see _help).
const SYS_HELP = {
  en: {
    weekly_full_charge: "State of this week's full charge: idle, charging to 100 %, complete, skipped (every battery reached 100 % in the last 3 days) or disabled. Attributes show the day, the reason it finished and each battery's state.",
    predictive_charging_active: "On while a predictive charging slot is charging. Attributes show the plan: the energy balance, the selected slots and their prices, deadlines and the reason for the decision.",
    temp_charge_limit: "On: “Temperature charge limit” applies and its settings below are shown. Default: off.",
    capacity_protection: "On: “Peak shaving reserve” applies and its settings below are shown. Default: off.",
    system_power_limits: "On: “System power limits” applies and its settings below are shown. Default: off.",
    hourly_balance: "On: “Hourly balance” applies and its settings below are shown. Default: off.",
    charge_delay: "On: “Charge delay” applies and its settings below are shown. Default: off.",
    no_pd_mode: "On: “No-PD direct tracking” applies and its settings below are shown. The PD settings are hidden meanwhile. Default: off.",
    offgrid_mode: "On: no grid. Control reads the off-grid meter, no grid import or export is counted and Predictive Charging pauses; off: the main grid meter. Default: off.",
    manual_mode: "On: “Manual mode” applies. Default: off.",
    weekly_full_charge_delay: "Only with Charge Delay on (shown only then). On: the weekly full charge waits, like any other charge, until Charge Delay unlocks. Off: it skips the delay and charges right away. Default: off.",
    predictive_charging: "Plans grid charging ahead from the solar forecast, the consumption profile and, with dynamic pricing, the prices: it charges in the cheapest slots that cover what the sun leaves short. Off: no predictive grid charging; the battery follows the house and the sun only. Default: off.",
    secPhaseProtection: "Master switch for three-phase current protection. When OFF, phase limits are ignored and battery phase selectors are unavailable. When ON, a battery without a phase remains outside the envelope and continues normal automatic operation.",
    three_phase_protection: "Enable or disable the three-phase current protection envelope. Default: off.",
    battery_phase: "Select the physical AC phase for this battery, or Three-phase (L1 + L2 + L3) for a balanced three-phase battery. Choose Unassigned when it is not connected to a protected phase; it then remains outside the three-phase envelope and continues normal automatic operation.",
    secAppearance: "The color of buttons, tabs, highlights and the SOC chart on this dashboard. Pick one of the six, or any color with the last button. Omnibattery keeps its own brightness, so text stays readable in dark and light. Energy colors such as battery, solar and grid do not change, and the charge ring stays green, amber or red. Saved in this browser only.",
    secManual: "When ON, automatic control (PD, predictive charging, time slots, peak shaving…) is paused and every battery is set to 0 W (idle). Turn it OFF to resume automatic control.",
    secOffgridMeter: "For installs with a separate meter on a backup circuit. Turn it on when that circuit is what the batteries should cover, for example while the house runs off the grid: control and the grid and consumption statistics then read that meter instead of the main one. Turn it off to go back to the main meter. It only changes which meter is read: it does not switch on any battery's backup (EPS) output, and a battery feeding its own backup output stays out of control.",
    vacation_mode: "When on, household-consumption learning and the legacy daily average are paused. Physical consumption meters, the daily-operation graph and battery control continue normally. Forecasts use a constant baseline calculated from 01:00–05:00: a night is valid after 3 hours of coverage, using the median of up to the last three valid nights. Turn it off to resume learning; vacation data remains excluded from Recorder backfill. Default: off.",
    battery_manual_mode: "When ON, this battery is idled once and removed from automatic control. Its manual force mode and setpoints can then be selected while other batteries continue automatically. Omnibattery software limits do not constrain it, but the battery's own BMS/driver protections still apply. Global Manual Mode is separate.",
    secWeeklyFull: "Select the day of the week when batteries should charge to 100% for cell balancing. After reaching 100%, the system reverts to your configured maximum charge limit.",
    secSlots: "Define when and how the batteries are allowed to operate. The ticks control each direction, SOC and power. Manual mode forces an exact power, bypassing the PD algorithm.",
    secExcluded: "Configure devices with special management: you can EXCLUDE devices that should NOT be powered by battery, or ADD devices that SHOULD be powered by battery even if they're not in the home consumption sensor.",
    secVacation: "Vacation Mode pauses household-consumption learning without stopping physical metering or battery control.",
    secCommon: "Settings shared by both the PD controller and No-PD direct tracking; changing them affects whichever control mode is active.",
    secPrimary: "For installations whose batteries differ: another brand, model or power, or one that Omnibattery only reads. Choose here which battery charges first, which serves the house first and which discharges last. The card only appears when the batteries differ or one of these settings is no longer on its default.",
    secPd: "Configure advanced PD controller parameters for expert tuning of battery charge/discharge behavior. Only modify these if you understand PID control theory. Default values work well for most installations.",
    charge_priority: "Which battery charges first. The one you name always goes first, and the others take what is left inside their efficient range; on low-sun days they may not charge at all. Left automatic, the emptiest goes first and they take turns: it hands over once it is 10 points ahead of another one. Default: automatic.",
    observed_charge_priority: "Who charges first when a battery Omnibattery only reads sits next to the ones it controls. With no priority the surplus goes to whichever reacts first. Observed first: the controlled batteries hand their charge over and take only what the other one leaves. Controlled first: they take the surplus and the other one gets the rest. Lowest state of charge first: the emptier side leads, with 5 points of margin. Charging only; a battery that does not follow the meter cannot be made to give way. Default: no priority.",
    primary_battery: "Which battery serves the house first while one is enough. Discharge normally goes to the fullest battery; a primary sorts ahead of that. Charging follows the charge priority above, so the two level out again afterwards. With two batteries, choosing the other one under Discharge last does the same, and also holds it back until this one is near its limit. Default: automatic.",
    discharge_last_battery: "Which battery discharges after all the others, such as a backup battery you want as full as possible when the grid fails; with the charge priority on the same one it also charges first. An order, not a reserve: it joins when the demand passes 95 % of what the others can give, then takes its share, and discharges alone when the others are at their minimum. Named primary battery as well, the primary wins. Default: automatic.",
    primary_feedforward: "Commands the primary battery to what actually needs doing instead of waiting for the grid to deviate: the load the batteries have to cover — house consumption less whatever PV is supplying, and less every battery's own output — or the surplus that wants storing. Useful when a second regulator shares the meter: a hybrid inverter on self-consumption removes the deviation before this controller sees one, so the other battery never runs. It is a floor, not a target — the loop may always ask for more, and every blocker still has the last word. With none nominated it addresses the battery the ordinary ordering would have picked anyway, the fullest. Check the switch attributes against your meter before turning it on: they show the figures either way. Default: off.",
    secNoPd: "When ON, the PD controller is bypassed and each battery tracks the grid setpoint 1:1 (raw, kp=1, no integral/derivative/smoothing/rate-limit). It still reuses the deadband, min charge/discharge power, relay cooldown and target-grid-power knobs above. Use only if PD tuning can't tame your meter; PD is the safer default.",
    no_pd_command_delay: "Collapse-debounce window for No-PD mode. Grid-sensor updates arriving within this window collapse into a single command issued on the latest value, so a fast meter can't flood the bus. 0 = act on every event (paced only by PD min cycle interval). Range: 0–3 s, step 0.1. Default: 0 s.",
    diagPredictive: "Charges batteries from the grid during off-peak hours when today's solar forecast is insufficient.",
    smart_predischarge: "Anti-curtailment with dynamic pricing: it creates headroom before forecast PV reaches a negative-price window, while preserving SOC floors, user ownership and battery safety limits. Default: off.",
    solar_off_negative_price: "Turn it on only if your inverter switches off completely while the export price is at or below the Negative Feed-in Price Threshold. Omnibattery then expects no solar production in those hours and plans the battery without it. Leave it off if your inverter only stops exporting: it still powers your home. It needs a solar forecast with hours. Default: off.",
    predictive_charging_notifications: "On: the charge plan's results are posted as Home Assistant notifications: grid charging scheduled, charging at negative prices, SOC floor. Off: none of these, and any currently showing are dismissed; plans and diagnostics keep running and stay visible here. Battery alarms and faults cannot be muted. Default: on.",
    notify_plan_info: "On: informational plan results are posted: no charge needed, cheapest hours, cheaper to import. Off: none of these, and any currently showing are dismissed. Default: same as Charge plan.",
    notify_plan_warning: "On: plan warnings are posted: waiting for prices, no slots, safe mode, postponed. Off: none of these, and any currently showing are dismissed. Default: same as Plan info.",
    notify_execution: "On: a notice is posted when predictive charging starts. Off: none, and any currently showing are dismissed. Default: same as Charge plan.",
    notify_slot_confirmed: "On: a notice is posted when the check before a price slot confirms it is still needed. Off: none, and any currently showing are dismissed. Default: same as Charging started.",
    notify_modes: "On: a notice is posted when manual mode is turned on. Off: none, and any currently showing are dismissed. Default: on.",
    notify_predictive_off: "On: a notice is posted when predictive charging is turned off. Off: none, and any currently showing are dismissed. Default: same as Manual mode.",
    notify_weekly_charge: "On: a notice is posted when the weekly full charge will not have enough sun. Off: none, and any currently showing are dismissed. Default: same as Manual mode.",
    notify_ev_plan: "On: the car's grid charging plan is posted when it changes: hours, prices, energy and cost. Off: none, and any currently showing are dismissed. Default: same as Charge plan.",
    negative_price_charging: "Charges from the grid with dynamic pricing while the normalized import price is negative, even when the forecast has no energy deficit. Charging stops at each battery's configured maximum SOC. Default: off.",
    negative_injection_threshold: "Feed-in price at or below which a future slot is protected when forecast PV exceeds estimated household consumption. The comparison is inclusive (<=). Solar off at negative export prices uses it too. Default: 0.00 {unit}.",
    predischarge_reserve_soc: "Lowest SOC pre-discharge may go down to, on top of each battery's own minimum and guaranteed SOC floors. 0 uses only those floors. Default: 20 %.",
    high_price_sale: "Sells stored energy in the best-paid export slots. Surplus only: sells just what would still be in the battery at sunrise, when tomorrow's solar refills it and the price beats that refill (needs a solar forecast feeding HA's Energy dashboard, e.g. Solcast or Forecast.Solar). Surplus + arbitrage: also sells energy the home needs later, only when it can be bought back cheaper from the grid. If your export prices are known, it may also buy cheap energy from the grid just to sell it later. Requires dynamic pricing. Lowering it stops any export in progress on the next control cycle. Default: off.",
    surplus_price_hold: "Lets PV surplus export instead of charging while a materially cheaper feed-in window is still ahead, then absorbs the day's target in those cheap hours. Requires dynamic pricing. SOC floors, charge delay, cheap grid slots, negative-price charging, smart pre-discharge, weekly full charge and manual control all take precedence. Default: off.",
    surplus_hold_min_saving: "How much cheaper per kWh the best remaining slot must be before surplus is held back. A price gap per kWh, the same for any battery size: it is never multiplied by the stored kWh. Stops the hold toggling on negligible price differences. Default: 0.02 {unit}.",
    curtailment_status: "Live plan diagnostics: risk windows, current/required headroom, selected expensive slots, targets and any shortfall or fail-safe reason.",
    surplus_price_hold_status: "On while PV surplus is deliberately exported instead of stored, because a cheaper feed-in window is still ahead. Attributes show the day's absorption target, the selected cheap slots and the release reason.",
    high_price_discharge_status: "Active while stored energy is deliberately exported during a high export-price window, sized 1:1 to a later home deficit that can be repurchased cheaper. Attributes show the reason, the target power, the plan status, protected demand, usable energy, total allocated energy and the per-slot allocations.",
    discharge_reserve_status: "On while the Dynamic Pricing plan holds the battery in this slot to use it later, at a more expensive hour: the grid carries the house meanwhile. Attributes show the held slot, when the run of held slots ends and the reason a hold was released (manual control, pre-discharge, peak shaving).",
    diagChargeDelay: "Delays battery charging until the solar energy balance indicates it's needed, exporting excess solar to grid in the meantime.",
    secHourly: "Tracks grid import/export per hour and automatically adjusts the battery setpoint to achieve a target net energy balance.\n\n⚠️ Only useful in Spain, under the hourly surplus-compensation scheme (RD 244/2019), where grid surplus is settled hour by hour. In feed-in-tariff or annual-net-metering markets it provides no benefit and may cause lost export revenue and unnecessary battery cycling.",
    diagPeak: "When enabled, if battery SOC drops below a threshold, the battery keeps its remaining charge for peaks: it stops covering ordinary consumption and only covers the load above the Maximum grid import.",
    secSysLimits: "When enabled, the two sliders below cap the combined charge/discharge power of all active batteries.",
    excluded_device_enabled: "On: Omnibattery handles this device as configured, as excluded (the home sensor includes it and the battery does not power it) or additional (the home sensor misses it and the battery covers it); the tag next to the name says which. Off: its handling is paused and it counts as ordinary home load. Default: on.",
    excluded_device_solar_surplus: "On: the device may run on solar surplus directly, without the battery trying to compensate. Recommended for large loads such as EV chargers. Its two options below show while this is on. Default: off.",
    excluded_device_status: "What Omnibattery does with this device right now: excluded from the battery, on solar surplus, covered by the battery (additional devices), priority (the battery yields to it), idle, paused or without a power reading. Attributes show its power, the adjustment applied and any charge or discharge block.",
    excluded_device_dynamic_power_control: "For devices that adjust their own demand from a grid meter. Needs Solar surplus on and an activity / EV charging sensor, which asks for priority before power appears. Genuine leftover export may still charge the battery. Default: off.",
    excluded_device_cover_home: "On (needs Solar surplus on and a solar sensor): the battery covers the home's own load while this device runs, and the grid supplies only the device. Off: the battery stays idle whenever the device is active. Default: off.",
    excluded_device_exclusion_pct: "How much of this device's demand stays excluded from the battery. 100 % = fully excluded (the battery never powers it); lower values let the battery cover the rest (e.g. 60 % → the battery may cover 40 %). Only for excluded devices with a power sensor, so additional devices do not show it. Default: 100 %.",
    weekly_full_charge_enabled: "On: the batteries charge to 100 % one day a week (chosen below) for cell balancing, then return to your configured max SOC. Default: off.",
    price_discharge_control: "On: the battery only discharges while the current price is above the discharge price floor; without a manual floor it uses the charge price ceiling, else today's average price. If time slots restrict discharge, both conditions must be met. Default: off.",
    reevaluate_dynamic_pricing: "Rebuilds today's predictive charge plan right now with the latest prices and solar forecast. Not needed after changing a setting here: that re-plans on its own. Use it after a change outside Omnibattery (solar forecast, price source, loads). In time slot mode it re-runs the balance on the next cycle inside a charging window.",
    hourly_balance_target_net_wh: "Target net grid energy per hour. 0 = neutral (no net import/export). Positive = aim to import this much; negative = aim to export. Range -2 to 2 kWh. Default: 0 kWh.",
    hourly_balance_max_offset_w: "Maximum power adjustment the hourly balancer may apply to the battery setpoint. Higher = corrects faster but more aggressively. Range 100–5000 W. Default: 1000 W.",
    hourly_balance_deadband_wh: "Net-energy deadband. If the hour's deviation from target stays within this band, no correction is applied. Range 0–0.5 kWh. Default: 0 kWh.",
    hourly_balance_hysteresis_w: "Minimum change in the computed offset before the setpoint is updated, to avoid jitter. Range 0–200 W. Default: 15 W.",
    weekly_full_charge_day: "Day on which the batteries charge to 100 % regardless of the configured max SOC; a run that the sun leaves short finishes in the night after it. Changing the day re-plans at once. Default: Sunday.",
    pd_tuning_profile: "One-click PD presets, smoothest → fastest. Sets Kp, Kd and max power change together (deadband stays separate). Moving any of those sliders switches to Custom. Smoother = calmer but slower; more aggressive = faster but can overshoot. Default: Balanced.",
    system_pd_control_quality: "How well the PD holds the grid target. Stable = good; Oscillating = hunting (try a smoother profile or a wider deadband); Sluggish = too slow (try a more aggressive profile); Battery limited = battery full/empty, not a tuning problem. Allow 1-2 min after a change.",
    pd_controller_kp: "Responsiveness to grid imbalance. Higher values = faster response but risk of overshoot. Range: 0.1-2.0. Default: 0.35.",
    pd_controller_kd: "Damping to prevent oscillation. Higher values = smoother transitions but slower settling. Range: 0.0-2.0. Default: 0.3.",
    pd_controller_deadband: "Grid power tolerance around zero. Prevents micro-adjustments to minor fluctuations. Higher values reduce sensitivity. Range: 0-200W. Default: 40 W.",
    pd_controller_max_power_change: "Maximum battery power change per control cycle (2.5s). Prevents abrupt commands. Lower values = smoother but slower. Range: 100-2000W. Default: 800 W.",
    pd_controller_direction_hysteresis: "Power threshold required to switch between charging and discharging. Prevents rapid direction changes. Range: 0-200W. Default: 60 W.",
    pd_min_charge_power: "Minimum power for charging. Below this threshold, the controller stays idle instead of charging at low power. 0 = disabled. Default: 0 W (off).",
    pd_min_discharge_power: "Minimum power for discharging. Below this threshold, the controller stays idle instead of discharging at low power. 0 = disabled. Default: 0 W (off).",
    pd_relay_cooldown: "Anti-chatter: once the battery engages, it stays on at least this long before returning to idle, so the relay doesn't toggle when the grid hovers at the deadband edge during solar ramp-up/down. While held it runs at the PD min charge/discharge power (or 100 W if that is 0). Large imbalances bypass it. 0 = disabled. Default: 0 s (off).",
    pd_min_cycle_interval: "Minimum spacing between event-driven control cycles. Grid-sensor updates arriving sooner than this are dropped, so a fast meter can't flood slow Modbus bridges (e.g. Elfin EW11) with write bursts. The 2 s safety timer also keeps the last command inside this window (safety checks still act at once). 0 = disabled. Default: 1 s.",
    pd_target_grid_power: "Grid power setpoint the controller regulates to. Positive = import from grid (battery charges), negative = export to grid (battery discharges), 0 = net zero. A positive value charges from the grid at any price: the Charge price ceiling doesn't limit it. The export range follows your total configured battery power, narrowed by the system power limits when enabled; the import range reaches your contracted power when it is set, since the house draws from the same meter. Default: 0 W.",
    system_max_charge_power: "Optional cap for combined charge power across all active batteries. 0 = disabled; per-battery limits still apply. Default: 0 W (off).",
    system_max_discharge_power: "Optional cap for combined discharge power across all active batteries. 0 = disabled; per-battery limits still apply. Default: 0 W (off).",
    max_contracted_power: "Most power you want to draw from the grid, in watts: your contracted power (ICP) or, with a capacity tariff, your monthly peak. Grid charging stays under it, and the battery covers the house above it. Default: 7000 W.",
    grid_import_window_15min: "On: the Maximum grid import limits the average import of each 15-minute quarter, as capacity tariffs bill it (Belgium). A short spike is let through when the quarter has budget left, and import is pulled down for the rest of the quarter after a spike the battery could not cover. Off: it limits every instant, as a breaker needs. Grid charging never goes above the Maximum grid import either way. Your grid sensor must be the billing meter. Default: off (on in Belgium).",
    predictive_safety_margin_pct: "Share of the forecast sun the plan does not count on. It is taken off the sun used to decide whether to charge, kept as extra room before negative-price hours (as far as the battery can charge it) and added to the surplus hold target. 0 turns it off. The room before negative-price hours uses 10 % while no value is set. Until you set a value, the margin follows the one learned from your last 7 days (how far the day's first forecast fell short of the real sun, 80th percentile, up to 50 %), tagged “measured”. To go back to it, tap the value and choose “Use measured”. Default: learned (10 % until there are 7 days).",
    min_soc_floor_enabled: "Master switch for the guaranteed minimum SOC. On: grid charging honours the minimum SOC set below. Off: the floor is ignored and charging follows the solar forecast alone. Default: off.",
    predictive_min_soc_floor: "A floor on the current SOC, with a hysteresis band against re-triggering: if any battery drops below it, a grid charge brings the fleet back up, even when the energy balance shows no deficit. A safety net against forecast errors. With Dynamic Pricing the plan has the batteries at it by the next sun, within that band: it buys what is missing in the cheapest hours before then, and discharges below it only in hours more expensive than buying that energy back (with a manual charge price ceiling, at the ceiling). Only applies while Guaranteed minimum SOC is on. Default: 20 %.",
    delay_safety_margin_min: "Hours before sunset by which charging must be complete. Higher values unlock charging earlier. Default: 1 h.",
    charge_delay_balance_deadband_kwh: "Tolerance on the energy-balance check. The delay only unlocks when usable battery + solar forecast falls short of expected consumption by more than this. Higher values hold the delay longer on balanced days; 0 = unlock on any shortfall. Default: 0.5 kWh.",
    delay_soc_setpoint_enabled: "When on, the battery first charges to the delay target SOC before the solar charge delay holds off further charging. Default: off.",
    delay_soc_setpoint: "The SOC the battery must reach before the solar delay kicks in. Minimum: 5 points above the highest minimum SOC set on your batteries. Default: 50 %.",
    capacity_protection_soc_threshold: "When average battery SOC drops below this value, the battery stops covering ordinary consumption and only covers the load above the Maximum grid import. Default: 30 %.",
    secTempLimit: "When enabled, charge power is reduced when a battery gets hot: full power at or below the temperature limit, ramping down to the minimum over the band, and back up as it cools.",
    temp_charge_limit_c: "Charging runs at full power at or below this temperature; above it the derate begins. Default: 40 °C.",
    temp_charge_limit_band_c: "Temperature range above the limit over which charge power ramps down to the minimum. Default: 10 °C.",
    temp_charge_limit_floor_pct: "Charge power at the limit plus the band, as a percentage of the normal charge ceiling. 0% stops charging entirely when very hot. Default: 40 %.",
    temp_charge_limit_discharge: "Apply the same temperature derate to discharge power. Discharge tolerates heat better, so this shares the charge threshold as a compromise; mainly it keeps discharge under the BMS hard cutoff. Default: off.",
    temperature_charge_limit_status: "On while a battery is hot enough for its charge power to be throttled. Attributes show per battery the power it may take as a percentage of normal, its temperature, plus the hottest battery and the limit and band.",
    max_price_threshold_enabled: "On: grid charging uses the charge price ceiling below. Off (automatic): no fixed ceiling; the cheapest slots are picked (still subject to the arbitrage margin, if set). The value is kept. Default: off (automatic).",
    discharge_price_threshold_enabled: "On: Discharge only above price uses the floor below. Off (automatic): it falls back to the charge price ceiling, else today's average price. The value is kept. Default: off (automatic).",
    max_price_threshold: "Charge ceiling for dynamic pricing: the battery only grid-charges when the price is at or below this. Only applies while its manual switch is on; turning that on without a value starts from today's average price. Must stay ≤ the discharge price floor. Default: not set (automatic).",
    discharge_price_threshold: "Discharge floor for dynamic pricing: with Discharge only above price on, the battery only discharges when the price is above this. Only applies while its manual switch is on; turning that on without a value starts from today's average price. Must stay ≥ the charge price ceiling. Default: not set (automatic).",
    min_arbitrage_margin: "Minimum profit per kWh required on top of the round-trip losses before grid charging. At 0 or empty only the losses count: energy is not charged when importing it at the time it is used costs less. When set, the ceiling follows the day's spread: charging is skipped when the expensive hours are not far enough above the cheap ones to repay conversion losses. The same margin works the other way round: with High-Price Sale on, a sale must beat the later buy-back price by at least this much. Default: 0 (losses only).",
    round_trip_efficiency: "Battery round-trip efficiency (kWh out / kWh in), used to value stored energy for the arbitrage margin and High-Price Sale. Lower values make the check stricter. Until you set a value, the slider shows the one measured on your batteries, tagged “measured”. To go back to it, tap the value and choose “Use measured”. Default: measured (0.85 until a battery has 50 cycles).",
    // Car tab (EV_CONTROLS)
    charger_mode: "How the car charges. Off: it does not charge. Fast: at the highest current the limits allow. Solar: only with solar surplus. Solar + minimum: always at least the charger's minimum current, more with surplus. Cheapest hours: in the cheapest hours before the next departure, as many as the target needs. Scheduled: follows the scheduled slots; outside them it is off. Default: Off.",
    charger_control_enabled: "On: Omnibattery sends the charging current to the charger. Off: monitor only; the card shows the current it would apply and no orders are sent. Default: off.",
    charger_vehicle: "The car on the charger. It follows the cars' “connected” sensors on its own; pick one here if the detection gets it wrong. A pick by hand lasts until the car is unplugged. Default: the detected car.",
    charger_limit_a: "A ceiling for the charging current that can be moved while the car charges. A lower value applies at once and the Cheapest hours plan is recalculated with it. At the charger's maximum it limits nothing. It only acts with Omnibattery control on. Default: the charger's maximum (no limit).",
    charger_priority: "Who gets the solar surplus first in the solar modes. Car first: the car takes it and the battery gets what is left. Battery first: the battery charges before the car. Battery up to X %: battery first below that SOC, car first above it. The weekly full charge day forces Battery first; a departure at risk forces Car first. Default: Battery first.",
    charger_battery_until_pct: "Used with the priority “Battery up to X %”: the battery SOC at which the surplus goes to the car instead of the battery (2 % hysteresis). Default: 80 %.",
    charger_target_kwh: "Energy to add, counted from plugging in until unplugging. Charging stops when it is reached, in every mode. 0 = no target: the car charges until it is full, and Cheapest hours books nothing and does not charge. With the car's SOC sensor and capacity configured, the SOC target is used instead. Default: 0 kWh (no target).",
    charger_target_soc: "This car's SOC at which charging stops, in every mode. It counts only while this car is the one identified on the charger. Default: 80 %.",
    charger_target_soc_2: "This car's SOC at which charging stops, in every mode. It counts only while this car is the one identified on the charger. Default: 80 %.",
    charger_target_soc_3: "This car's SOC at which charging stops, in every mode. It counts only while this car is the one identified on the charger. Default: 80 %.",
    charger_next_departure: "When the car has to be ready. It overrides the weekly departure time once; click the value to change it. Cheapest hours and Guarantee departure plan up to this time. With no departure at all, Cheapest hours plans up to the next 08:00. Default: not set (the weekly departure times apply).",
    charger_guarantee_departure: "In the solar modes, books the cheapest grid hours still needed to reach the target before the departure when the sun is not enough. It needs a target and a departure. Default: off.",
    charger_keep_on_after_target: "On: once the target is reached, the charger stays on, in every mode, with the highest current the limits allow, so the car can warm up or cool down, or finish charging. With a target SOC of 100 %, until the car is unplugged. With any other target, only in the 60 minutes before the next departure: set the same charge limit in the car, or it keeps charging during that hour. Default: off.",
    charger_battery_supply: "On: the home battery may feed the car while its SOC is above the house reserve below. Off: the battery never discharges into the car. Default: off.",
    charger_home_reserve_soc: "Battery SOC kept for the house: the battery feeds the car only above it (2 % hysteresis). It only applies with “Battery can feed the car” on. Default: 50 %.",
  },
  es: {
    weekly_full_charge: "Estado de la carga completa de esta semana: inactiva, cargando al 100 %, completada, omitida (todas las baterías llegaron al 100 % en los últimos 3 días) o desactivada. Los atributos muestran el día, el motivo de finalización y el estado de cada batería.",
    predictive_charging_active: "Activo mientras una franja de carga predictiva está cargando. Los atributos muestran el plan: el balance energético, las franjas elegidas y sus precios, los plazos y el motivo de la decisión.",
    temp_charge_limit: "Activado: se aplica «Límite de carga por temperatura» y se muestran sus ajustes de abajo. Por defecto: desactivado.",
    capacity_protection: "Activado: se aplica «Reserva para reducción de picos» y se muestran sus ajustes de abajo. Por defecto: desactivado.",
    system_power_limits: "Activado: se aplica «Límites de potencia del sistema» y se muestran sus ajustes de abajo. Por defecto: desactivado.",
    hourly_balance: "Activado: se aplica «Balance horario» y se muestran sus ajustes de abajo. Por defecto: desactivado.",
    charge_delay: "Activado: se aplica «Retardo de carga» y se muestran sus ajustes de abajo. Por defecto: desactivado.",
    no_pd_mode: "Activado: se aplica «Seguimiento directo sin PD» y se muestran sus ajustes de abajo. Mientras tanto, los ajustes del PD se ocultan. Por defecto: desactivado.",
    offgrid_mode: "Activado: sin red. El control lee el medidor off-grid, no se cuenta importación ni exportación y la Carga Predictiva se pausa; desactivado: el medidor de red principal. Por defecto: desactivado.",
    manual_mode: "Activado: se aplica «Modo manual». Por defecto: desactivado.",
    weekly_full_charge_delay: "Solo con el retardo de carga activado (solo se muestra entonces). Activado: la carga semanal completa espera, como cualquier otra carga, a que el retardo de carga se desbloquee. Desactivado: se salta el retardo y carga enseguida. Por defecto: desactivado.",
    predictive_charging: "Planifica la carga de red por adelantado a partir de la previsión solar, el perfil de consumo y, con precios dinámicos, los precios: carga en las franjas más baratas que cubren lo que no aporta el sol. Desactivado: sin carga predictiva de red; la batería solo sigue a la casa y al sol. Por defecto: desactivado.",
    secPhaseProtection: "Interruptor general de la protección de corriente trifásica. Al desactivarlo se ignoran los límites de fase y los selectores de fase de las baterías no están disponibles. Al activarlo, una batería sin fase queda fuera de la envolvente y sigue funcionando normalmente en automático.",
    three_phase_protection: "Activa o desactiva la envolvente de protección de corriente trifásica. Por defecto: desactivado.",
    battery_phase: "Selecciona la fase física de CA de esta batería, o Trifásica (L1 + L2 + L3) si es una batería trifásica equilibrada. Elige Sin asignar si no está conectada a una fase protegida; quedará fuera de la envolvente trifásica y seguirá funcionando normalmente en automático.",
    secAppearance: "El color de los botones, las pestañas, los elementos destacados y el gráfico de SOC de este panel. Elige uno de los seis o cualquier color con el último botón. Omnibattery mantiene su propio brillo, para que el texto se lea bien en modo oscuro y claro. Los colores de la energía, como batería, solar y red, no cambian, y el anillo de carga sigue siendo verde, ámbar o rojo. Se guarda solo en este navegador.",
    secManual: "Cuando está ACTIVADO, el control automático (PD, carga predictiva, franjas horarias, reducción de picos…) se pausa y todas las baterías se ponen a 0 W (en reposo). DESACTÍVALO para reanudar el control automático.",
    secOffgridMeter: "Para instalaciones con un medidor aparte en un circuito de respaldo. Actívalo cuando lo que deben cubrir las baterías es ese circuito, por ejemplo mientras la casa funciona sin red: el control y las estadísticas de red y consumo pasan a leer ese medidor en vez del principal. Desactívalo para volver al medidor principal. Solo cambia el medidor que se lee: no enciende la salida de respaldo (EPS) de ninguna batería, y una batería que alimenta su propia salida de respaldo sigue fuera del control.",
    vacation_mode: "Al activarlo se pausan el aprendizaje del consumo doméstico y la media diaria heredada. Los contadores físicos, el gráfico de operación diaria y el control de las baterías siguen funcionando normalmente. Las previsiones usan un baseline constante calculado entre las 01:00 y las 05:00: una noche es válida con 3 horas de cobertura y se usa la mediana de hasta las tres últimas noches válidas. Desactívalo para reanudar el aprendizaje; los datos vacacionales seguirán excluidos del backfill de Recorder. Por defecto: desactivado.",
    battery_manual_mode: "Al ACTIVARLO, esta batería pasa una vez a 0 W y sale del control automático. Sus modos y consignas manuales se pueden elegir entonces; las demás baterías continúan en automático. Los límites de software de Omnibattery no la restringen, pero sí las protecciones propias del BMS/driver. El Modo manual global es independiente.",
    secWeeklyFull: "Selecciona el día de la semana en el que las baterías deben cargarse al 100% para el balanceo de celdas. Una vez alcanzado el 100%, el sistema revertirá al límite de carga máximo configurado.",
    secSlots: "Define cuándo y cómo se permite operar a las baterías. Los ticks permiten controlar cada dirección, el SOC y la potencia. El modo manual fuerza una potencia exacta ignorando el algoritmo PD.",
    secExcluded: "Configura dispositivos con gestión especial: puedes EXCLUIR dispositivos que NO deben alimentarse por batería, o AÑADIR dispositivos que SÍ debe alimentar la batería aunque no estén en el sensor de consumo del hogar.",
    secVacation: "Modo vacaciones pausa el aprendizaje del consumo doméstico sin detener la medición física ni el control de las baterías.",
    secCommon: "Parámetros que se comparten entre el controlador PD y el seguimiento directo sin PD; cambiarlos afecta al modo que esté activo.",
    secPrimary: "Para instalaciones con baterías distintas: otra marca, otro modelo u otra potencia, o una que Omnibattery solo lee. Aquí eliges cuál carga primero, cuál atiende primero a la casa y cuál descarga la última. La tarjeta solo aparece si las baterías son distintas o si alguno de estos ajustes ya no está en su valor por defecto.",
    secPd: "Configura parámetros avanzados del controlador PD para ajustar el comportamiento de carga/descarga de las baterías. Solo modifica estos valores si comprendes la teoría de control PID. Los valores predeterminados funcionan bien para la mayoría de instalaciones.",
    charge_priority: "Qué batería carga primero. La que elijas va siempre primero, y las demás toman lo que queda dentro de su tramo eficiente; en días de poco sol pueden no cargar nada. En automático va primero la más vacía y se turnan: cede el turno cuando le saca 10 puntos a otra. Por defecto: automático.",
    observed_charge_priority: "Quién carga primero cuando una batería que Omnibattery solo lee convive con las que controla. Sin prioridad, el excedente es de la que reaccione antes. Primero la no controlada: las controladas le ceden su carga y toman solo lo que deja. Primero las controladas: toman el excedente y la otra se queda con el resto. Primero la de menor carga: lidera el lado más vacío, con 5 puntos de margen. Solo afecta a la carga; a una batería que no sigue el contador no se la puede hacer ceder. Por defecto: sin prioridad.",
    primary_battery: "Qué batería atiende primero la casa mientras basta con una. La descarga va normalmente a la más cargada; una principal se antepone. La carga sigue la prioridad de carga de arriba, de modo que ambas se igualan después. Con dos baterías, elegir la otra en Descargar la última hace lo mismo, y además la retiene hasta que esta se acerca a su límite. Por defecto: automático.",
    discharge_last_battery: "Qué batería descarga después de todas las demás, por ejemplo una de respaldo que quieres lo más llena posible cuando se va la red; con la prioridad de carga en la misma, además carga la primera. Es un orden, no una reserva: entra cuando la demanda pasa del 95 % de lo que dan las demás, toma su parte y descarga sola cuando las demás están en su mínimo. Si también es la batería principal, manda la principal. Por defecto: automático.",
    primary_feedforward: "Ordena a la batería principal la magnitud real en lugar de esperar a que la red se desvíe: la carga que las baterías deben cubrir —consumo de la casa menos lo que aporta la fotovoltaica y menos la salida de cada batería— o el excedente que quiere almacenarse. Útil cuando otro regulador comparte el contador: un inversor híbrido en autoconsumo elimina la desviación antes de que este controlador la vea, y la otra batería nunca entra. Es un suelo, no un objetivo: el lazo siempre puede pedir más y todo bloqueo posterior tiene la última palabra. Sin ninguna nominada se dirige a la que el orden normal habría elegido igualmente, la más cargada. Compara antes los atributos del interruptor con tu contador: muestran las cifras esté activado o no. Por defecto: desactivado.",
    secNoPd: "Cuando está ACTIVADO, se omite el controlador PD y cada batería sigue la consigna de red 1:1 (en bruto, kp=1, sin integral/derivativo/suavizado/límite de variación). Sigue reutilizando la banda muerta, las potencias mín. de carga/descarga, el tiempo de relé y la potencia objetivo de red de arriba. Úsalo solo si el ajuste PD no puede domar tu medidor; PD es el valor por defecto más seguro.",
    no_pd_command_delay: "Ventana de agrupación (debounce) para el modo sin PD. Las actualizaciones del sensor de red que llegan dentro de esta ventana se agrupan en una sola orden emitida con el último valor, para que un medidor rápido no sature el bus. 0 = actuar en cada evento (acotado solo por el intervalo mín. de ciclo PD). Rango: 0–3 s, paso 0,1. Por defecto: 0 s.",
    diagPredictive: "Carga las baterías desde red durante horas valle cuando la predicción solar del día de hoy es insuficiente.",
    smart_predischarge: "Anticurtailment con precios dinámicos: crea margen de SOC antes de que la producción solar prevista llegue a una ventana de precio negativo, respetando los suelos de SOC, el control del usuario y los límites de seguridad de la batería. Por defecto: desactivado.",
    solar_off_negative_price: "Actívalo solo si tu inversor se apaga del todo cuando el precio de inyección es igual o inferior al umbral de precio de inyección negativo. Omnibattery no espera entonces producción solar en esas horas y planifica la batería sin ella. Déjalo apagado si tu inversor solo deja de verter: sigue alimentando la casa. Necesita una previsión solar con horas. Por defecto: desactivado.",
    predictive_charging_notifications: "Activado: los resultados del plan con carga se publican como notificaciones de Home Assistant: carga de red programada, carga a precio negativo, suelo de SOC. Desactivado: ninguna de ellas, y se descartan las que estén a la vista; los planes y los diagnósticos siguen funcionando y visibles aquí. Las alarmas y fallos de batería no se pueden silenciar. Por defecto: activado.",
    notify_plan_info: "Activado: se publican los resultados informativos del plan: no hace falta cargar, horas más baratas, más barato importar. Desactivado: ninguna de ellas, y se descartan las que estén a la vista. Por defecto: igual que Plan con carga.",
    notify_plan_warning: "Activado: se publican los avisos del plan: esperando precios, sin slots, modo seguro, aplazado. Desactivado: ninguno de ellos, y se descartan los que estén a la vista. Por defecto: igual que Plan informativo.",
    notify_execution: "Activado: se publica un aviso cuando empieza la carga predictiva. Desactivado: ninguno, y se descartan los que estén a la vista. Por defecto: igual que Plan con carga.",
    notify_slot_confirmed: "Activado: se publica un aviso cuando la comprobación previa a un tramo de precio confirma que sigue haciendo falta. Desactivado: ninguno, y se descartan los que estén a la vista. Por defecto: igual que Carga iniciada.",
    notify_modes: "Activado: se publica un aviso al activar el modo manual. Desactivado: ninguno, y se descartan los que estén a la vista. Por defecto: activado.",
    notify_predictive_off: "Activado: se publica un aviso al desactivar la carga predictiva. Desactivado: ninguno, y se descartan los que estén a la vista. Por defecto: igual que Modo manual.",
    notify_weekly_charge: "Activado: se publica un aviso cuando la carga completa semanal no tendrá sol suficiente. Desactivado: ninguno, y se descartan los que estén a la vista. Por defecto: igual que Modo manual.",
    notify_ev_plan: "Activado: se publica el plan de carga de red del coche cuando cambia: horas, precios, energía y coste. Desactivado: ninguno, y se descartan los que estén a la vista. Por defecto: igual que Plan con carga.",
    negative_price_charging: "Carga de red con precios dinámicos mientras el precio normalizado de importación es negativo, aunque no exista déficit previsto. Se detiene en el SOC máximo configurado de cada batería. Por defecto: desactivado.",
    negative_injection_threshold: "Precio de inyección igual o inferior al cual una franja futura se protege cuando la producción solar prevista supera el consumo estimado del hogar. La comparación es inclusiva (<=). También lo usa Solar apagada con precio de inyección negativo. Por defecto: 0,00 {unit}.",
    predischarge_reserve_soc: "SOC más bajo hasta el que puede llegar la predescarga, además de los suelos de SOC mínimo y garantizado de cada batería. 0 usa solo esos suelos. Por defecto: 20 %.",
    high_price_sale: "Vende energía almacenada en las franjas de exportación mejor pagadas. Solo excedente: vende solo lo que seguiría en la batería al amanecer, si la solar de mañana la vuelve a llenar y el precio supera el valor de esa recarga (requiere una previsión solar que alimente el panel de Energía de HA, p. ej. Solcast o Forecast.Solar). Excedente + arbitraje: vende también energía que la casa necesitará después, solo si se puede recomprar más barata a la red. Si se conocen tus precios de exportación, también puede comprar energía barata de la red solo para venderla después. Requiere precio dinámico. Al bajarla, cualquier exportación en curso se detiene en el siguiente ciclo. Por defecto: desactivada.",
    surplus_price_hold: "Deja que el excedente solar se exporte en vez de cargar mientras siga por delante una ventana de inyección claramente más barata, y absorbe el objetivo del día en esas horas baratas. Requiere precios dinámicos. Los suelos de SOC, el retardo de carga, las franjas de red baratas, la carga con precio negativo, la predescarga inteligente, la carga completa semanal y el modo manual tienen prioridad. Por defecto: desactivado.",
    surplus_hold_min_saving: "Cuánto más barata por kWh debe ser la mejor franja restante antes de retener el excedente. Es una diferencia de precio por kWh, igual para cualquier tamaño de batería: nunca se multiplica por los kWh almacenados. Evita conmutar por diferencias de precio insignificantes. Por defecto: 0,02 {unit}.",
    curtailment_status: "Diagnóstico del plan en vivo: ventanas de riesgo, margen actual y necesario, franjas caras seleccionadas, objetivos y cualquier déficit o motivo de seguridad.",
    surplus_price_hold_status: "Activo mientras el excedente solar se exporta deliberadamente en vez de almacenarse, porque queda por delante una ventana de inyección más barata. Los atributos muestran el objetivo de absorción del día, las franjas baratas seleccionadas y el motivo de liberación.",
    high_price_discharge_status: "Activo mientras se exporta deliberadamente energía almacenada en una ventana de precio de exportación alto, dimensionada 1:1 según un déficit doméstico posterior que se pueda recomprar más barato. Los atributos muestran el motivo, la potencia objetivo, el estado del plan, la demanda protegida, la energía utilizable, la energía total asignada y las asignaciones por franja.",
    discharge_reserve_status: "Activo mientras el plan de Precio dinámico retiene la batería en esta franja para usarla más tarde, a una hora más cara: mientras tanto la red alimenta la casa. Los atributos muestran la franja retenida, cuándo acaba el tramo retenido y el motivo si se soltó la retención (control manual, predescarga, protección de picos).",
    diagChargeDelay: "Retrasa la carga de las baterías hasta que el balance energético solar indique que es necesario, exportando el excedente a red mientras tanto.",
    secHourly: "Registra la importación/exportación de red por hora y ajusta automáticamente el setpoint de la batería para alcanzar un balance de energía objetivo.\n\n⚠️ Solo tiene utilidad en España, bajo el esquema de compensación de excedentes horaria (RD 244/2019), donde el excedente vertido a la red se liquida hora a hora. En mercados con tarifa de inyección (feed-in) o balance neto anual no aporta beneficio y puede causar pérdida de ingresos por exportación y ciclado innecesario de la batería.",
    diagPeak: "Si se activa, cuando el SOC de la batería baje de un umbral, la batería reserva la carga restante para los picos: deja de cubrir el consumo normal y solo cubre la carga que supere el máximo de importación de red.",
    secSysLimits: "Al activarlo, los dos sliders inferiores limitan la potencia combinada de carga/descarga de todas las baterias activas.",
    excluded_device_enabled: "Activado: Omnibattery gestiona este aparato como está configurado, como excluido (el sensor del hogar lo incluye y la batería no lo alimenta) o adicional (el sensor del hogar no lo ve y la batería lo cubre); la etiqueta junto al nombre indica cuál. Desactivado: su gestión se pausa y cuenta como consumo normal del hogar. Por defecto: activado.",
    excluded_device_solar_surplus: "Activado: el aparato puede consumir directamente el excedente solar, sin que la batería intente compensarlo. Recomendado para cargas grandes como cargadores de VE. Sus dos opciones de abajo se muestran mientras está activado. Por defecto: desactivado.",
    excluded_device_status: "Qué hace Omnibattery con este aparato ahora: excluido de la batería, con excedente solar, cubierto por la batería (aparatos adicionales), prioridad (la batería le cede), inactivo, en pausa o sin lectura de potencia. Los atributos muestran su potencia, el ajuste aplicado y cualquier bloqueo de carga o descarga.",
    excluded_device_dynamic_power_control: "Para aparatos que ajustan su demanda a partir de un contador de red. Requiere Excedente solar activado y un sensor de actividad / carga del VE, que pide prioridad antes de que aparezca potencia. El excedente residual real todavía puede cargar la batería. Por defecto: desactivado.",
    excluded_device_cover_home: "Activado (requiere Excedente solar activado y un sensor solar): la batería cubre el consumo propio del hogar mientras el aparato funciona, y la red solo abastece al aparato. Desactivado: la batería permanece inactiva mientras el aparato esté activo. Por defecto: desactivado.",
    excluded_device_exclusion_pct: "Qué parte de la demanda de este aparato se mantiene excluida de la batería. 100 % = totalmente excluido (la batería nunca lo alimenta); valores menores dejan que la batería cubra el resto (ej. 60 % → la batería puede cubrir el 40 %). Solo para aparatos excluidos con sensor de potencia, por eso los adicionales no lo muestran. Por defecto: 100 %.",
    weekly_full_charge_enabled: "Activado: las baterías se cargan al 100 % un día a la semana (elegido abajo) para equilibrar las celdas y después vuelven al SOC máximo configurado. Por defecto: desactivado.",
    price_discharge_control: "Activado: la batería solo descarga mientras el precio actual está por encima del suelo de precio de descarga; sin suelo manual usa el techo de precio de carga y, si no hay, el precio medio de hoy. Si las franjas horarias restringen la descarga, deben cumplirse ambas condiciones. Por defecto: desactivado.",
    reevaluate_dynamic_pricing: "Recalcula ahora mismo la planificación de carga predictiva de hoy con los precios y la previsión solar más recientes. No hace falta tras cambiar un ajuste aquí: eso replanifica por sí solo. Úsalo tras un cambio fuera de Omnibattery (previsión solar, fuente de precios, cargas). En modo franja horaria vuelve a evaluar el balance en el siguiente ciclo dentro de una ventana de carga.",
    hourly_balance_target_net_wh: "Energía neta de red objetivo por hora. 0 = neutro (sin importación/exportación neta). Positivo = importar esa cantidad; negativo = exportar. Rango -2 a 2 kWh. Por defecto: 0 kWh.",
    hourly_balance_max_offset_w: "Ajuste máximo de potencia que el balance horario puede aplicar al setpoint de la batería. Mayor = corrige más rápido pero más agresivo. Rango 100–5000 W. Por defecto: 1000 W.",
    hourly_balance_deadband_wh: "Banda muerta de energía neta. Si la desviación de la hora respecto al objetivo se mantiene dentro de esta banda, no se aplica corrección. Rango 0–0,5 kWh. Por defecto: 0 kWh.",
    hourly_balance_hysteresis_w: "Cambio mínimo en el offset calculado antes de actualizar el setpoint, para evitar oscilaciones. Rango 0–200 W. Por defecto: 15 W.",
    weekly_full_charge_day: "Día en el que las baterías se cargan al 100 % independientemente del SOC máximo configurado; si el sol no basta, la carga termina en la noche siguiente. Cambiar el día replanifica al momento. Por defecto: domingo.",
    pd_tuning_profile: "Presets de PD en un clic, de más suave a más rápido. Ajusta Kp, Kd y el cambio máx. de potencia a la vez (el deadband va aparte). Mover cualquiera de esos sliders pasa a Personalizado. Más suave = más calmado pero lento; más agresivo = más rápido pero puede sobreoscilar. Por defecto: Equilibrado.",
    system_pd_control_quality: "Cómo de bien mantiene el PD el objetivo de red. Estable = bien; Oscilando = cabeceo (usa un perfil más suave o sube el deadband); Lento = demasiado lento (usa un perfil más agresivo); Limitado por batería = batería llena/vacía, no es problema de ajuste. Espera 1-2 min tras un cambio.",
    pd_controller_kp: "Capacidad de respuesta al desequilibrio de red. Valores más altos = respuesta más rápida pero riesgo de sobreoscilación. Rango: 0.1-2.0. Por defecto: 0,35.",
    pd_controller_kd: "Amortiguación para prevenir oscilaciones. Valores más altos = transiciones más suaves pero asentamiento más lento. Rango: 0.0-2.0. Por defecto: 0,3.",
    pd_controller_deadband: "Tolerancia de potencia de red alrededor de cero. Previene microajustes ante fluctuaciones menores. Valores más altos reducen la sensibilidad. Rango: 0-200W. Por defecto: 40 W.",
    pd_controller_max_power_change: "Cambio máximo de potencia de batería por ciclo de control (2.5s). Previene comandos abruptos. Valores más bajos = más suave pero más lento. Rango: 100-2000W. Por defecto: 800 W.",
    pd_controller_direction_hysteresis: "Umbral de potencia requerido para cambiar entre carga y descarga. Previene cambios rápidos de dirección. Rango: 0-200W. Por defecto: 60 W.",
    pd_min_charge_power: "Potencia mínima para cargar. Por debajo de este umbral, el controlador queda en reposo en vez de cargar a baja potencia. 0 = desactivado. Por defecto: 0 W (desactivado).",
    pd_min_discharge_power: "Potencia mínima para descargar. Por debajo de este umbral, el controlador queda en reposo en vez de descargar a baja potencia. 0 = desactivado. Por defecto: 0 W (desactivado).",
    pd_relay_cooldown: "Anti-chasquido: una vez la batería engancha, sigue activa al menos este tiempo antes de volver a reposo, para que el relé no conmute cuando la red ronda el borde de la banda muerta durante la rampa solar (amanecer/anochecer). Mientras se mantiene, funciona a la potencia mín. de carga/descarga PD (o 100 W si es 0). Desequilibrios grandes lo saltan. 0 = desactivado. Por defecto: 0 s (desactivado).",
    pd_min_cycle_interval: "Separación mínima entre ciclos de control disparados por evento. Las actualizaciones del sensor de red que llegan antes de este tiempo se descartan, para que un medidor rápido no sature puentes Modbus lentos (p. ej. Elfin EW11) con ráfagas de escritura. El temporizador de seguridad de 2 s también mantiene la última orden dentro de esta ventana (las protecciones actúan igualmente al momento). 0 = desactivado. Por defecto: 1 s.",
    pd_target_grid_power: "Consigna de potencia de red que regula el controlador. Positivo = importar de red (la batería carga), negativo = exportar a red (la batería descarga), 0 = balance neto cero. Un valor positivo carga de la red a cualquier precio: el Techo de precio de carga no lo limita. El rango de exportación sigue la potencia total configurada de tus baterías, limitado por los límites de potencia del sistema cuando están activos; el de importación llega hasta tu potencia contratada si está configurada, porque la casa consume del mismo contador. Por defecto: 0 W.",
    system_max_charge_power: "Limite opcional para la potencia de carga combinada de todas las baterias activas. 0 = desactivado; los limites por bateria siguen aplicandose. Por defecto: 0 W (desactivado).",
    system_max_discharge_power: "Limite opcional para la potencia de descarga combinada de todas las baterias activas. 0 = desactivado; los limites por bateria siguen aplicandose. Por defecto: 0 W (desactivado).",
    max_contracted_power: "Máxima potencia que quieres tomar de la red, en vatios: tu potencia contratada (ICP) o, con tarifa por capacidad, tu pico mensual. La carga desde la red se mantiene por debajo y la batería cubre la casa por encima. Por defecto: 7000 W.",
    grid_import_window_15min: "Activado: el máximo de importación de red limita la media de cada cuarto de hora, como lo facturan las tarifas por capacidad (Bélgica). Se deja pasar un pico corto si al cuarto de hora le queda margen, y tras un pico que la batería no pudo cubrir se baja la importación el resto del cuarto de hora. Desactivado: limita cada instante, como exige un magnetotérmico. La carga desde la red nunca supera el máximo en ningún caso. Tu sensor de red debe ser el contador de facturación. Por defecto: desactivado (activado en Bélgica).",
    predictive_safety_margin_pct: "Parte del sol previsto con la que el plan no cuenta. Se resta del sol usado para decidir si cargar, se guarda como hueco extra antes de las horas de precio negativo (hasta lo que la batería puede cargar) y se suma al objetivo de la retención de excedente. 0 lo desactiva. El hueco antes de precio negativo usa el 10 % mientras no fijes un valor. Hasta que fijes uno, el margen sigue el aprendido de tus últimos 7 días (cuánto se quedó corta la primera previsión del día frente al sol real, percentil 80, hasta 50 %), con la etiqueta «medido». Para volver a él, toca el valor y elige «Usar la medida». Por defecto: aprendido (10 % hasta tener 7 días).",
    min_soc_floor_enabled: "Interruptor principal del SOC mínimo garantizado. Activado: la carga de red respeta el SOC mínimo fijado abajo. Desactivado: se ignora el suelo y la carga sigue solo la previsión solar. Por defecto: desactivado.",
    predictive_min_soc_floor: "Un suelo sobre el SOC actual, con banda de histéresis frente a nuevos disparos: si alguna batería cae por debajo, una carga de red sube todo el parque, aunque el balance energético no muestre déficit. Una red de seguridad ante errores de previsión. Con Precio dinámico el plan tiene las baterías en él al siguiente amanecer, dentro de esa banda: compra lo que falte en las horas más baratas de antes y solo descarga por debajo en horas más caras que recomprar esa energía (con techo manual de precio de carga, al techo). Solo se aplica con SOC mínimo garantizado activado. Por defecto: 20 %.",
    delay_safety_margin_min: "Horas antes de la puesta de sol en las que se garantiza que la carga habrá terminado. Valores más altos desbloquean la carga antes. Por defecto: 1 h.",
    charge_delay_balance_deadband_kwh: "Tolerancia en el cálculo de balance energético. El retardo solo se desbloquea cuando batería utilizable + previsión solar queda por debajo del consumo esperado en más de este valor. Valores más altos mantienen el retardo más tiempo en días equilibrados; 0 = desbloquear ante cualquier déficit. Por defecto: 0,5 kWh.",
    delay_soc_setpoint_enabled: "Al activarlo, la batería carga primero hasta el SOC objetivo antes de que el retraso de carga solar detenga la carga. Por defecto: desactivado.",
    delay_soc_setpoint: "SOC mínimo que debe alcanzar la batería antes de que el retraso solar entre en funcionamiento. Mínimo: 5 puntos por encima del SOC mínimo más alto configurado en tus baterías. Por defecto: 50 %.",
    capacity_protection_soc_threshold: "Cuando el SOC medio de las baterías baje de este valor, la batería dejará de cubrir el consumo normal y solo cubrirá la carga por encima del máximo de importación de red. Por defecto: 30 %.",
    secTempLimit: "Cuando está activado, la potencia de carga se reduce cuando una batería se calienta: plena potencia al límite de temperatura o por debajo, bajando hasta el mínimo a lo largo de la banda y subiendo de nuevo al enfriarse.",
    temp_charge_limit_c: "La carga funciona a plena potencia a esta temperatura o por debajo; por encima empieza la reducción. Por defecto: 40 °C.",
    temp_charge_limit_band_c: "Rango de temperatura por encima del límite a lo largo del cual la potencia de carga baja hasta el mínimo. Por defecto: 10 °C.",
    temp_charge_limit_floor_pct: "Potencia de carga en el límite más la banda, como porcentaje del techo de carga normal. 0 % detiene la carga por completo cuando hace mucho calor. Por defecto: 40 %.",
    temp_charge_limit_discharge: "Aplica la misma reducción por temperatura a la potencia de descarga. La descarga tolera mejor el calor, así que comparte el umbral de carga como compromiso; sobre todo mantiene la descarga por debajo del corte duro del BMS. Por defecto: desactivado.",
    temperature_charge_limit_status: "Activo mientras una batería está lo bastante caliente como para reducir su potencia de carga. Los atributos muestran por batería la potencia que puede tomar como porcentaje de la normal y su temperatura, además de la batería más caliente, el límite y la banda.",
    max_price_threshold_enabled: "Activado: la carga de red usa el techo de precio de carga de abajo. Desactivado (automático): sin techo fijo; se eligen las horas más baratas (con el margen de arbitraje, si está fijado). El valor se conserva. Por defecto: desactivado (automático).",
    discharge_price_threshold_enabled: "Activado: Descargar solo si precio alto usa el suelo de abajo. Desactivado (automático): usa el techo de precio de carga o, si no hay, el precio medio de hoy. El valor se conserva. Por defecto: desactivado (automático).",
    max_price_threshold: "Techo de carga para precios dinámicos: la batería solo carga de red cuando el precio está en o por debajo de este valor. Solo se aplica con su interruptor manual activado; al activarlo sin valor parte del precio medio de hoy. Debe mantenerse ≤ el suelo de precio de descarga. Por defecto: sin definir (automático).",
    discharge_price_threshold: "Suelo de descarga para precios dinámicos: con Descargar solo si precio alto activado, la batería solo descarga cuando el precio está por encima de este valor. Solo se aplica con su interruptor manual activado; al activarlo sin valor parte del precio medio de hoy. Debe mantenerse ≥ el techo de precio de carga. Por defecto: sin definir (automático).",
    min_arbitrage_margin: "Beneficio mínimo por kWh exigido, además de las pérdidas de ida y vuelta, antes de cargar de red. Con 0 o vacío solo cuentan las pérdidas: no se carga energía que cueste menos importar en el momento de usarla. Si se define, el techo sigue el diferencial del día: no se carga cuando las horas caras no superan lo suficiente a las baratas para compensar las pérdidas de conversión. El mismo margen actúa en sentido contrario: con la venta a precio alto activa, una venta debe superar el precio de recompra posterior al menos en esta cantidad. Por defecto: 0 (solo las pérdidas).",
    round_trip_efficiency: "Eficiencia de ciclo completo de la batería (kWh de salida / kWh de entrada), usada para valorar la energía almacenada en el margen de arbitraje y la venta a precio alto. Valores más bajos endurecen el filtro. Hasta que fijes un valor, el control muestra el medido en tus baterías, con la etiqueta «medido». Para volver a él, toca el valor y elige «Usar la medida». Por defecto: medida (0,85 hasta que una batería tenga 50 ciclos).",
    // Car tab (EV_CONTROLS)
    charger_mode: "Cómo carga el coche. Apagado: no carga. Rápido: a la corriente más alta que permiten los límites. Solar: solo con excedente solar. Solar + mínimo: siempre al menos la corriente mínima del cargador, y más si hay excedente. Horas baratas: en las horas más baratas antes de la próxima salida, las que hagan falta para el objetivo. Programado: sigue las franjas programadas; fuera de ellas está apagado. Por defecto: Apagado.",
    charger_control_enabled: "Activado: Omnibattery envía la corriente de carga al cargador. Desactivado: solo monitor; la tarjeta muestra la corriente que aplicaría y no se envían órdenes. Por defecto: desactivado.",
    charger_vehicle: "El coche que está en el cargador. Cambia solo, según los sensores «conectado» de los coches; elige uno aquí si la detección falla. La elección manual dura hasta que se desenchufa el coche. Por defecto: el coche detectado.",
    charger_limit_a: "Un tope para la corriente de carga que se puede mover mientras el coche carga. Una bajada se aplica al momento y el plan de Horas baratas se recalcula con ella. En el máximo del cargador no limita nada. Solo actúa con Control Omnibattery activado. Por defecto: el máximo del cargador (sin límite).",
    charger_priority: "Quién recibe primero el excedente solar en los modos solares. Coche primero: lo toma el coche y la batería se queda con lo que sobra. Batería primero: la batería carga antes que el coche. Batería hasta X %: batería primero por debajo de ese SOC y coche primero por encima. El día de la carga completa semanal fuerza Batería primero; una salida en riesgo fuerza Coche primero. Por defecto: Batería primero.",
    charger_battery_until_pct: "Se usa con la prioridad «Batería hasta X %»: el SOC de la batería a partir del cual el excedente va al coche en vez de a la batería (histéresis del 2 %). Por defecto: 80 %.",
    charger_target_kwh: "Energía a añadir, contada desde que se enchufa hasta que se desenchufa. La carga se detiene al alcanzarla, en todos los modos. 0 = sin objetivo: el coche carga hasta llenarse, y Horas baratas no reserva nada y no carga. Con el sensor de SOC y la capacidad del coche configurados se usa el SOC objetivo en su lugar. Por defecto: 0 kWh (sin objetivo).",
    charger_target_soc: "SOC de este coche al que se detiene la carga, en todos los modos. Solo cuenta mientras este coche es el identificado en el cargador. Por defecto: 80 %.",
    charger_target_soc_2: "SOC de este coche al que se detiene la carga, en todos los modos. Solo cuenta mientras este coche es el identificado en el cargador. Por defecto: 80 %.",
    charger_target_soc_3: "SOC de este coche al que se detiene la carga, en todos los modos. Solo cuenta mientras este coche es el identificado en el cargador. Por defecto: 80 %.",
    charger_next_departure: "Cuándo tiene que estar listo el coche. Sustituye una vez a la hora de salida semanal; pulsa el valor para cambiarla. Horas baratas y Garantizar salida planifican hasta esa hora. Sin ninguna salida, Horas baratas planifica hasta las próximas 08:00. Por defecto: sin fijar (valen las horas de salida semanales).",
    charger_guarantee_departure: "En los modos solares, reserva las horas de red más baratas que falten para llegar al objetivo antes de la salida cuando el sol no alcanza. Necesita un objetivo y una salida. Por defecto: desactivado.",
    charger_keep_on_after_target: "Activado: al alcanzar el objetivo, el cargador sigue encendido, en todos los modos, con la corriente más alta que permitan los límites, para que el coche pueda climatizarse o terminar de cargar. Con un SOC objetivo del 100 %, hasta que se desenchufa. Con cualquier otro objetivo, solo en los 60 minutos antes de la próxima salida: pon el mismo límite de carga en el coche, o seguirá cargando durante esa hora. Por defecto: desactivado.",
    charger_battery_supply: "Activado: la batería de casa puede alimentar al coche mientras su SOC esté por encima de la reserva para la casa de abajo. Desactivado: la batería nunca se descarga en el coche. Por defecto: desactivado.",
    charger_home_reserve_soc: "SOC de la batería que se guarda para la casa: la batería solo alimenta al coche por encima de él (histéresis del 2 %). Solo se aplica con «La batería puede alimentar al coche» activado. Por defecto: 50 %.",
  },
  ca: {
    weekly_full_charge: "Estat de la càrrega completa d'aquesta setmana: inactiva, carregant al 100 %, completada, omesa (totes les bateries han arribat al 100 % en els darrers 3 dies) o desactivada. Els atributs mostren el dia, el motiu de finalització i l'estat de cada bateria.",
    predictive_charging_active: "Actiu mentre una franja de càrrega predictiva està carregant. Els atributs mostren el pla: el balanç energètic, les franges triades i els seus preus, els terminis i el motiu de la decisió.",
    temp_charge_limit: "Activat: s'aplica «Límit de càrrega per temperatura» i es mostren els seus ajustos de sota. Per defecte: desactivat.",
    capacity_protection: "Activat: s'aplica «Reserva per a reducció de pics» i es mostren els seus ajustos de sota. Per defecte: desactivat.",
    system_power_limits: "Activat: s'aplica «Límits de potència del sistema» i es mostren els seus ajustos de sota. Per defecte: desactivat.",
    hourly_balance: "Activat: s'aplica «Balanç horari» i es mostren els seus ajustos de sota. Per defecte: desactivat.",
    charge_delay: "Activat: s'aplica «Retard de càrrega» i es mostren els seus ajustos de sota. Per defecte: desactivat.",
    no_pd_mode: "Activat: s'aplica «Seguiment directe sense PD» i es mostren els seus ajustos de sota. Mentrestant, els ajustos del PD s'amaguen. Per defecte: desactivat.",
    offgrid_mode: "Activat: sense xarxa. El control llegeix el mesurador off-grid, no es compta importació ni exportació i la Càrrega Predictiva es pausa; desactivat: el mesurador de xarxa principal. Per defecte: desactivat.",
    manual_mode: "Activat: s'aplica «Mode manual». Per defecte: desactivat.",
    weekly_full_charge_delay: "Només amb el retard de càrrega activat (només es mostra aleshores). Activat: la càrrega setmanal completa espera, com qualsevol altra càrrega, que el retard de càrrega es desbloquegi. Desactivat: se salta el retard i carrega de seguida. Per defecte: desactivat.",
    predictive_charging: "Planifica la càrrega de xarxa per avançat a partir de la previsió solar, el perfil de consum i, amb preus dinàmics, els preus: carrega a les franges més barates que cobreixen el que no aporta el sol. Desactivat: sense càrrega predictiva de xarxa; la bateria només segueix la casa i el sol. Per defecte: desactivat.",
    secPhaseProtection: "Interruptor general de la protecció de corrent trifàsica. Si es desactiva, s'ignoren els límits de fase i els selectors de fase de les bateries no estan disponibles. Si s'activa, una bateria sense fase queda fora de l'envolupant i continua funcionant normalment en automàtic.",
    three_phase_protection: "Activa o desactiva l'envolupant de protecció de corrent trifàsica. Per defecte: desactivat.",
    battery_phase: "Fase AC física (L1/L2/L3) on està cablejada aquesta bateria, Trifàsica (L1 + L2 + L3) si és una bateria trifàsica equilibrada, o Sense assignar si queda fora de l'esquema de fases protegides. Una bateria sense fase queda fora de l'envolupant trifàsica i continua funcionant normalment en automàtic.",
    secAppearance: "El color dels botons, les pestanyes, els elements destacats i el gràfic de SOC d'aquest panell. Tria'n un dels sis o qualsevol color amb l'últim botó. Omnibattery manté la seva pròpia brillantor, perquè el text es llegeixi bé en mode fosc i clar. Els colors de l'energia, com bateria, solar i xarxa, no canvien, i l'anell de càrrega continua sent verd, ambre o vermell. Es desa només en aquest navegador.",
    secManual: "Quan està ACTIVAT, el control automàtic (PD, càrrega predictiva, franges horàries, reducció de pics…) es pausa i totes les bateries es posen a 0 W (en repòs). DESACTIVA'L per reprendre el control automàtic.",
    secOffgridMeter: "Per a instal·lacions amb un mesurador a part en un circuit de reserva. Activa'l quan el que han de cobrir les bateries és aquest circuit, per exemple mentre la casa funciona sense xarxa: el control i les estadístiques de xarxa i consum passen a llegir aquest mesurador en lloc del principal. Desactiva'l per tornar al mesurador principal. Només canvia el mesurador que es llegeix: no encén la sortida de reserva (EPS) de cap bateria, i una bateria que alimenta la seva pròpia sortida de reserva continua fora del control.",
    vacation_mode: "Quan està activat, es pausen l'aprenentatge del consum domèstic i la mitjana diària heretada. Els comptadors físics, el gràfic d'operació diària i el control de les bateries continuen funcionant normalment. Les previsions utilitzen un baseline constant calculat entre la 01:00 i les 05:00: una nit és vàlida amb 3 hores de cobertura i s'utilitza la mediana de fins a les tres últimes nits vàlides. Desactiva'l per reprendre l'aprenentatge; les dades de vacances continuaran excloses del backfill de Recorder. Per defecte: desactivat.",
    battery_manual_mode: "Quan s'ACTIVA, aquesta bateria passa una vegada a 0 W i surt del control automàtic. Els seus modes i consignes manuals es poden triar aleshores; les altres bateries segueixen en automàtic. Els límits de programari d'Omnibattery no la restringeixen, però sí les proteccions pròpies del BMS/driver. El mode manual global és independent.",
    secWeeklyFull: "Selecciona el dia de la setmana en què les bateries s'han de carregar al 100% per a l'equilibratge de cel·les. Un cop assolit el 100%, el sistema tornarà al límit de càrrega màxim configurat.",
    secSlots: "Defineix quan i com es permet operar a les bateries. Els ticks permeten controlar cada direcció, el SOC i la potència. El mode manual força una potència exacta ignorant l'algorisme PD.",
    secExcluded: "Configura dispositius amb gestió especial: pots EXCLOURE dispositius que NO s'han d'alimentar per bateria, o AFEGIR dispositius que SÍ ha d'alimentar la bateria encara que no estiguin al sensor de consum de la llar.",
    secVacation: "El Mode vacances pausa l'aprenentatge del consum domèstic sense aturar la mesura física ni el control de les bateries.",
    secCommon: "Paràmetres que es comparteixen entre el controlador PD i el seguiment directe sense PD; canviar-los afecta el mode actiu.",
    secPrimary: "Per a instal·lacions amb bateries diferents: una altra marca, un altre model o una altra potència, o una que Omnibattery només llegeix. Aquí tries quina carrega primer, quina atén primer la casa i quina descarrega l’última. La targeta només apareix si les bateries són diferents o si algun d'aquests ajustos ja no és al valor per defecte.",
    secPd: "Configura paràmetres avançats del controlador PD per ajustar el comportament de càrrega/descàrrega de les bateries. Només modifica aquests valors si comprens la teoria de control PID. Els valors per defecte funcionen bé per a la majoria d'instal·lacions.",
    charge_priority: "Quina bateria carrega primer. La que triïs va sempre primer, i les altres prenen el que queda dins del seu tram eficient; en dies de poc sol pot ser que no carreguin gens. En automàtic va primer la més buida i fan torns: cedeix el torn quan treu 10 punts a una altra. Per defecte: automàtic.",
    observed_charge_priority: "Qui carrega primer quan una bateria que Omnibattery només llegeix conviu amb les que controla. Sense prioritat, l’excedent és de la que reaccioni abans. Primer la no controlada: les controlades li cedeixen la càrrega i només prenen el que deixa. Primer les controlades: prenen l’excedent i l’altra es queda amb la resta. Primer la de menys càrrega: lidera el costat més buit, amb 5 punts de marge. Només afecta la càrrega; a una bateria que no segueix el comptador no se la pot fer cedir. Per defecte: sense prioritat.",
    primary_battery: "Quina bateria atén primer la casa mentre una és suficient. La descàrrega va normalment a la més carregada; una principal s’avança. La càrrega segueix la prioritat de càrrega de dalt, de manera que totes dues s’igualen després. Amb dues bateries, triar l’altra a Descarregar l’última fa el mateix, i a més la reté fins que aquesta s’acosta al seu límit. Per defecte: automàtic.",
    discharge_last_battery: "Quina bateria descarrega després de totes les altres, per exemple una de reserva que vols tan plena com sigui possible quan marxa la xarxa; amb la prioritat de càrrega a la mateixa, a més carrega la primera. És un ordre, no una reserva: entra quan la demanda supera el 95 % del que donen les altres, pren la seva part i descarrega sola quan les altres són al mínim. Si també és la bateria principal, mana la principal. Per defecte: automàtic.",
    primary_feedforward: "Ordena a la bateria principal la magnitud real en lloc d’esperar que la xarxa es desviï: la càrrega que les bateries han de cobrir —consum de la casa menys el que aporta la fotovoltaica i menys la sortida de cada bateria— o l’excedent que vol emmagatzemar-se. Útil quan un altre regulador comparteix el comptador: un inversor híbrid en autoconsum elimina la desviació abans que aquest controlador la vegi, i l’altra bateria no entra mai. És un terra, no un objectiu: el llaç sempre pot demanar més i qualsevol bloqueig posterior té l’última paraula. Sense cap nominada s’adreça a la que l’ordre normal hauria triat igualment, la més carregada. Compara abans els atributs de l’interruptor amb el teu comptador: mostren les xifres tant si està activat com si no. Per defecte: desactivat.",
    secNoPd: "Quan està ACTIVAT, s'omet el controlador PD i cada bateria segueix la consigna de xarxa 1:1 (en brut, kp=1, sense integral/derivatiu/suavitzat/límit de variació). Continua reutilitzant la banda morta, les potències mín. de càrrega/descàrrega, el temps de relé i la potència objectiu de xarxa de dalt. Usa'l només si l'ajust PD no pot domar el teu mesurador; PD és el valor per defecte més segur.",
    no_pd_command_delay: "Finestra d'agrupació (debounce) per al mode sense PD. Les actualitzacions del sensor de xarxa que arriben dins d'aquesta finestra s'agrupen en una sola ordre emesa amb l'últim valor, perquè un mesurador ràpid no saturi el bus. 0 = actuar en cada esdeveniment (acotat només per l'interval mín. de cicle PD). Rang: 0–3 s, pas 0,1. Per defecte: 0 s.",
    diagPredictive: "Carrega les bateries des de la xarxa durant hores vall quan la previsió solar d'avui és insuficient.",
    smart_predischarge: "Anticurtailment amb preus dinàmics: crea marge de SOC abans que la producció solar prevista arribi a una finestra de preu negatiu, respectant els límits mínims de SOC, el control de l'usuari i els límits de seguretat de la bateria. Per defecte: desactivat.",
    solar_off_negative_price: "Activa-ho només si el teu inversor s'apaga del tot quan el preu d'injecció és igual o inferior al llindar de preu d'injecció negatiu. Aleshores Omnibattery no espera producció solar en aquelles hores i planifica la bateria sense ella. Deixa-ho apagat si l'inversor només deixa d'abocar: continua alimentant la casa. Necessita una previsió solar amb hores. Per defecte: desactivat.",
    predictive_charging_notifications: "Activat: els resultats del pla amb càrrega es publiquen com a notificacions de Home Assistant: càrrega de xarxa programada, càrrega a preu negatiu, terra de SOC. Desactivat: cap d'elles, i es descarten les que estiguin a la vista; els plans i els diagnòstics continuen funcionant i visibles aquí. Les alarmes i fallades de bateria no es poden silenciar. Per defecte: activat.",
    notify_plan_info: "Activat: es publiquen els resultats informatius del pla: no cal carregar, hores més barates, més barat importar. Desactivat: cap d'elles, i es descarten les que estiguin a la vista. Per defecte: igual que Pla amb càrrega.",
    notify_plan_warning: "Activat: es publiquen els avisos del pla: esperant preus, sense slots, mode segur, ajornat. Desactivat: cap d'ells, i es descarten els que estiguin a la vista. Per defecte: igual que Pla informatiu.",
    notify_execution: "Activat: es publica un avís quan comença la càrrega predictiva. Desactivat: cap, i es descarten els que estiguin a la vista. Per defecte: igual que Pla amb càrrega.",
    notify_slot_confirmed: "Activat: es publica un avís quan la comprovació prèvia a una franja de preu confirma que encara cal. Desactivat: cap, i es descarten els que estiguin a la vista. Per defecte: igual que Càrrega iniciada.",
    notify_modes: "Activat: es publica un avís en activar el mode manual. Desactivat: cap, i es descarten els que estiguin a la vista. Per defecte: activat.",
    notify_predictive_off: "Activat: es publica un avís en desactivar la càrrega predictiva. Desactivat: cap, i es descarten els que estiguin a la vista. Per defecte: igual que Mode manual.",
    notify_weekly_charge: "Activat: es publica un avís quan la càrrega completa setmanal no tindrà prou sol. Desactivat: cap, i es descarten els que estiguin a la vista. Per defecte: igual que Mode manual.",
    notify_ev_plan: "Activat: es publica el pla de càrrega de xarxa del cotxe quan canvia: hores, preus, energia i cost. Desactivat: cap, i es descarten els que estiguin a la vista. Per defecte: igual que Pla amb càrrega.",
    negative_price_charging: "Càrrega de xarxa amb preus dinàmics mentre el preu normalitzat d'importació és negatiu, encara que no hi hagi dèficit previst. S'atura al SOC màxim configurat de cada bateria. Per defecte: desactivat.",
    negative_injection_threshold: "Preu d'injecció igual o inferior al qual una franja futura es protegeix quan la producció solar prevista supera el consum estimat de la llar. La comparació és inclusiva (<=). També el fa servir Solar apagada amb preu d'injecció negatiu. Per defecte: 0,00 {unit}.",
    predischarge_reserve_soc: "SOC més baix fins al qual pot arribar la predescàrrega, a més dels límits de SOC mínim i garantit de cada bateria. 0 fa servir només aquests límits. Per defecte: 20 %.",
    high_price_sale: "Ven energia emmagatzemada a les franges d'exportació més ben pagades. Només excedent: ven només el que encara seria a la bateria a la sortida del sol, si la solar de demà la torna a omplir i el preu supera el valor d'aquesta recàrrega (cal una previsió solar que alimenti el tauler d'Energia de HA, p. ex. Solcast o Forecast.Solar). Excedent + arbitratge: ven també energia que la casa necessitarà després, només si es pot recomprar més barata a la xarxa. Si es coneixen els teus preus d'exportació, també pot comprar energia barata de la xarxa només per vendre-la després. Requereix preu dinàmic. En baixar-la, qualsevol exportació en curs s'atura al cicle següent. Per defecte: desactivada.",
    surplus_price_hold: "Deixa que l'excedent solar s'exporti en lloc de carregar mentre encara quedi al davant una finestra d'injecció clarament més barata, i absorbeix l'objectiu del dia en aquelles hores barates. Requereix preus dinàmics. Els límits mínims de SOC, el retard de càrrega, les franges de xarxa barates, la càrrega amb preu negatiu, la predescàrrega intel·ligent, la càrrega completa setmanal i el mode manual tenen prioritat. Per defecte: desactivat.",
    surplus_hold_min_saving: "Quant més barata per kWh ha de ser la millor franja restant abans de retenir l'excedent. És una diferència de preu per kWh, igual per a qualsevol mida de bateria: mai es multiplica pels kWh emmagatzemats. Evita commutar per diferències de preu insignificants. Per defecte: 0,02 {unit}.",
    curtailment_status: "Diagnòstic del pla en directe: finestres de risc, marge actual i necessari, franges cares seleccionades, objectius i qualsevol dèficit o motiu de seguretat.",
    surplus_price_hold_status: "Actiu mentre l'excedent solar s'exporta deliberadament en lloc d'emmagatzemar-se, perquè encara queda al davant una finestra d'injecció més barata. Els atributs mostren l'objectiu d'absorció del dia, les franges barates seleccionades i el motiu d'alliberament.",
    high_price_discharge_status: "Actiu mentre s'exporta deliberadament energia emmagatzemada en una finestra de preu d'exportació alt, dimensionada 1:1 segons un dèficit domèstic posterior que es pugui recomprar més barat. Els atributs mostren el motiu, la potència objectiu, l'estat del pla, la demanda protegida, l'energia utilitzable, l'energia total assignada i les assignacions per franja.",
    discharge_reserve_status: "Actiu mentre el pla de Preu dinàmic reté la bateria en aquesta franja per fer-la servir més tard, a una hora més cara: mentrestant la xarxa alimenta la casa. Els atributs mostren la franja retinguda, quan acaba el tram retingut i el motiu si s'ha deixat anar la retenció (control manual, predescàrrega, protecció de puntes).",
    diagChargeDelay: "Retarda la càrrega de les bateries fins que el balanç energètic solar indiqui que cal, exportant l'excedent a la xarxa mentrestant.",
    secHourly: "Registra la importació/exportació de xarxa per hora i ajusta automàticament el setpoint de la bateria per assolir un balanç d'energia objectiu.\n\n⚠️ Només té utilitat a Espanya, sota l'esquema de compensació d'excedents horària (RD 244/2019), on l'excedent abocat a la xarxa es liquida hora a hora. En mercats amb tarifa d'injecció (feed-in) o balanç net anual no aporta cap benefici i pot causar pèrdua d'ingressos per exportació i cicles innecessaris de la bateria.",
    diagPeak: "Si s'activa, quan el SOC de la bateria baixi d'un llindar, la bateria reserva la càrrega restant per als pics: deixa de cobrir el consum normal i només cobreix la càrrega que superi el màxim d'importació de xarxa.",
    secSysLimits: "En activar-lo, els dos sliders inferiors limiten la potència combinada de càrrega/descàrrega de totes les bateries actives.",
    excluded_device_enabled: "Activat: Omnibattery gestiona aquest aparell tal com està configurat, com a exclòs (el sensor de la llar l'inclou i la bateria no l'alimenta) o addicional (el sensor de la llar no el veu i la bateria el cobreix); l'etiqueta al costat del nom indica quin. Desactivat: la seva gestió es pausa i compta com a consum normal de la llar. Per defecte: activat.",
    excluded_device_solar_surplus: "Activat: l'aparell pot consumir directament l'excedent solar, sense que la bateria intenti compensar-ho. Recomanat per a càrregues grans com carregadors de VE. Les seves dues opcions de sota es mostren mentre està activat. Per defecte: desactivat.",
    excluded_device_status: "Què fa Omnibattery amb aquest aparell ara: exclòs de la bateria, amb excedent solar, cobert per la bateria (aparells addicionals), prioritat (la bateria li cedeix), inactiu, en pausa o sense lectura de potència. Els atributs mostren la seva potència, l'ajust aplicat i qualsevol bloqueig de càrrega o descàrrega.",
    excluded_device_dynamic_power_control: "Per a aparells que ajusten la demanda a partir d'un comptador de xarxa. Requereix Excedent solar activat i un sensor d'activitat / càrrega del VE, que demana prioritat abans que aparegui potència. L'excedent residual real encara pot carregar la bateria. Per defecte: desactivat.",
    excluded_device_cover_home: "Activat (requereix Excedent solar activat i un sensor solar): la bateria cobreix el consum propi de la llar mentre l'aparell funciona, i la xarxa només abasteix l'aparell. Desactivat: la bateria roman inactiva mentre l'aparell estigui actiu. Per defecte: desactivat.",
    excluded_device_exclusion_pct: "Quina part de la demanda d'aquest aparell es manté exclosa de la bateria. 100 % = totalment exclòs (la bateria mai no l'alimenta); valors menors deixen que la bateria cobreixi la resta (p. ex. 60 % → la bateria pot cobrir el 40 %). Només per a aparells exclosos amb sensor de potència, per això els addicionals no el mostren. Per defecte: 100 %.",
    weekly_full_charge_enabled: "Activat: les bateries es carreguen al 100 % un dia a la setmana (triat a sota) per equilibrar les cel·les i després tornen al SOC màxim configurat. Per defecte: desactivat.",
    price_discharge_control: "Activat: la bateria només descarrega mentre el preu actual està per sobre del terra de preu de descàrrega; sense terra manual fa servir el sostre de preu de càrrega i, si no n'hi ha, el preu mitjà d'avui. Si les franges horàries restringeixen la descàrrega, s'han de complir totes dues condicions. Per defecte: desactivat.",
    reevaluate_dynamic_pricing: "Recalcula ara mateix la planificació de càrrega predictiva d'avui amb els preus i la previsió solar més recents. No cal després de canviar un ajust aquí: això replanifica tot sol. Fes-lo servir després d'un canvi fora d'Omnibattery (previsió solar, font de preus, càrregues). En mode franja horària torna a avaluar el balanç en el cicle següent dins d'una finestra de càrrega.",
    hourly_balance_target_net_wh: "Energia neta de xarxa objectiu per hora. 0 = neutre (sense importació/exportació neta). Positiu = importar aquesta quantitat; negatiu = exportar. Rang -2 a 2 kWh. Per defecte: 0 kWh.",
    hourly_balance_max_offset_w: "Ajust màxim de potència que el balanç horari pot aplicar al setpoint de la bateria. Major = corregeix més ràpid però més agressiu. Rang 100–5000 W. Per defecte: 1000 W.",
    hourly_balance_deadband_wh: "Banda morta d'energia neta. Si la desviació de l'hora respecte a l'objectiu es manté dins d'aquesta banda, no s'aplica correcció. Rang 0–0,5 kWh. Per defecte: 0 kWh.",
    hourly_balance_hysteresis_w: "Canvi mínim en l'offset calculat abans d'actualitzar el setpoint, per evitar oscil·lacions. Rang 0–200 W. Per defecte: 15 W.",
    weekly_full_charge_day: "Dia en què les bateries es carreguen al 100 % independentment del SOC màxim configurat; si el sol no n'hi ha prou, la càrrega acaba la nit següent. Canviar el dia replanifica al moment. Per defecte: diumenge.",
    pd_tuning_profile: "Presets de PD en un clic, de més suau a més ràpid. Ajusta Kp, Kd i el canvi màx. de potència alhora (el deadband va a part). Moure qualsevol d'aquests sliders passa a Personalitzat. Més suau = més calmat però lent; més agressiu = més ràpid però pot sobreoscil·lar. Per defecte: Equilibrat.",
    system_pd_control_quality: "Com de bé manté el PD l'objectiu de xarxa. Estable = bé; Oscil·lant = cabeceig (fes servir un perfil més suau o apuja el deadband); Lent = massa lent (fes servir un perfil més agressiu); Limitat per bateria = bateria plena/buida, no és problema d'ajust. Espera 1-2 min després d'un canvi.",
    pd_controller_kp: "Capacitat de resposta al desequilibri de xarxa. Valors més alts = resposta més ràpida però risc de sobreoscil·lació. Rang: 0.1-2.0. Per defecte: 0,35.",
    pd_controller_kd: "Esmorteïment per prevenir oscil·lacions. Valors més alts = transicions més suaus però assentament més lent. Rang: 0.0-2.0. Per defecte: 0,3.",
    pd_controller_deadband: "Tolerància de potència de xarxa al voltant de zero. Evita microajustos davant fluctuacions menors. Valors més alts redueixen la sensibilitat. Rang: 0-200W. Per defecte: 40 W.",
    pd_controller_max_power_change: "Canvi màxim de potència de bateria per cicle de control (2.5s). Evita comandes brusques. Valors més baixos = més suau però més lent. Rang: 100-2000W. Per defecte: 800 W.",
    pd_controller_direction_hysteresis: "Llindar de potència requerit per canviar entre càrrega i descàrrega. Evita canvis ràpids de direcció. Rang: 0-200W. Per defecte: 60 W.",
    pd_min_charge_power: "Potència mínima per carregar. Per sota d'aquest llindar, el controlador queda en repòs en lloc de carregar a baixa potència. 0 = desactivat. Per defecte: 0 W (desactivat).",
    pd_min_discharge_power: "Potència mínima per descarregar. Per sota d'aquest llindar, el controlador queda en repòs en lloc de descarregar a baixa potència. 0 = desactivat. Per defecte: 0 W (desactivat).",
    pd_relay_cooldown: "Anti-espetec: un cop la bateria s'enganxa, segueix activa almenys aquest temps abans de tornar al repòs, perquè el relé no commuti quan la xarxa ronda la vora de la banda morta durant la rampa solar (alba/capvespre). Mentre es manté, funciona a la potència mín. de càrrega/descàrrega PD (o 100 W si és 0). Desequilibris grans l'ometen. 0 = desactivat. Per defecte: 0 s (desactivat).",
    pd_min_cycle_interval: "Separació mínima entre cicles de control disparats per esdeveniment. Les actualitzacions del sensor de xarxa que arriben abans d'aquest temps es descarten, perquè un mesurador ràpid no saturi ponts Modbus lents (p. ex. Elfin EW11) amb ràfegues d'escriptura. El temporitzador de seguretat de 2 s també manté l'última ordre dins d'aquesta finestra (les proteccions actuen igualment a l'instant). 0 = desactivat. Per defecte: 1 s.",
    pd_target_grid_power: "Consigna de potència de xarxa que regula el controlador. Positiu = importar de la xarxa (la bateria carrega), negatiu = exportar a la xarxa (la bateria descarrega), 0 = balanç net zero. Un valor positiu carrega de la xarxa a qualsevol preu: el Sostre de preu de càrrega no el limita. El rang d'exportació segueix la potència total configurada de les teves bateries, limitat pels límits de potència del sistema quan estan actius; el d'importació arriba fins a la teva potència contractada si està configurada, perquè la casa consumeix del mateix comptador. Per defecte: 0 W.",
    system_max_charge_power: "Límit opcional per a la potència de càrrega combinada de totes les bateries actives. 0 = desactivat; els límits per bateria segueixen aplicant-se. Per defecte: 0 W (desactivat).",
    system_max_discharge_power: "Límit opcional per a la potència de descàrrega combinada de totes les bateries actives. 0 = desactivat; els límits per bateria segueixen aplicant-se. Per defecte: 0 W (desactivat).",
    max_contracted_power: "Màxima potència que vols prendre de la xarxa, en watts: la teva potència contractada (ICP) o, amb tarifa per capacitat, el teu pic mensual. La càrrega des de la xarxa es manté per sota i la bateria cobreix la casa per sobre. Per defecte: 7000 W.",
    grid_import_window_15min: "Activat: el màxim d'importació de xarxa limita la mitjana de cada quart d'hora, tal com el facturen les tarifes per capacitat (Bèlgica). Es deixa passar un pic curt si al quart d'hora li queda marge, i després d'un pic que la bateria no ha pogut cobrir es baixa la importació la resta del quart d'hora. Desactivat: limita cada instant, com exigeix un magnetotèrmic. La càrrega des de la xarxa mai supera el màxim en cap cas. El teu sensor de xarxa ha de ser el comptador de facturació. Per defecte: desactivat (activat a Bèlgica).",
    predictive_safety_margin_pct: "Part del sol previst amb què el pla no compta. Es resta del sol usat per decidir si carregar, es guarda com a espai extra abans de les hores de preu negatiu (fins al que la bateria pot carregar) i se suma a l'objectiu de la retenció d'excedent. 0 el desactiva. L'espai abans de preu negatiu fa servir el 10 % mentre no fixis un valor. Fins que en fixis un, el marge segueix l'après dels teus últims 7 dies (quant es va quedar curta la primera previsió del dia respecte al sol real, percentil 80, fins al 50 %), amb l'etiqueta «mesurat». Per tornar-hi, toca el valor i tria «Fer servir la mesurada». Per defecte: après (10 % fins a tenir 7 dies).",
    min_soc_floor_enabled: "Interruptor principal del SOC mínim garantit. Activat: la càrrega de xarxa respecta el SOC mínim fixat a sota. Desactivat: s'ignora el sòl i la càrrega segueix només la previsió solar. Per defecte: desactivat.",
    predictive_min_soc_floor: "Un sòl sobre el SOC actual, amb banda d'histèresi contra nous disparaments: si alguna bateria hi cau per sota, una càrrega de xarxa puja tot el parc, encara que el balanç energètic no mostri dèficit. Una xarxa de seguretat davant errors de previsió. Amb Preu dinàmic el pla té les bateries en aquest nivell a la següent sortida del sol, dins d'aquesta banda: compra el que falti en les hores més barates d'abans i només descarrega per sota en hores més cares que recomprar aquesta energia (amb sostre manual de preu de càrrega, al sostre). Només s'aplica amb SOC mínim garantit activat. Per defecte: 20 %.",
    delay_safety_margin_min: "Hores abans de la posta de sol en què es garanteix que la càrrega haurà acabat. Valors més alts desbloquegen la càrrega abans. Per defecte: 1 h.",
    charge_delay_balance_deadband_kwh: "Tolerància en el càlcul de balanç energètic. El retard només es desbloqueja quan bateria utilitzable + previsió solar queda per sota del consum esperat en més d'aquest valor. Valors més alts mantenen el retard més temps en dies equilibrats; 0 = desbloquejar davant de qualsevol dèficit. Per defecte: 0,5 kWh.",
    delay_soc_setpoint_enabled: "En activar-lo, la bateria carrega primer fins al SOC objectiu abans que el retard de càrrega solar aturi la càrrega. Per defecte: desactivat.",
    delay_soc_setpoint: "SOC mínim que ha d'assolir la bateria abans que el retard solar entri en funcionament. Mínim: 5 punts per sobre del SOC mínim més alt configurat a les teves bateries. Per defecte: 50 %.",
    capacity_protection_soc_threshold: "Quan el SOC mitjà de les bateries baixi d'aquest valor, la bateria deixarà de cobrir el consum normal i només cobrirà la càrrega per sobre del màxim d'importació de xarxa. Per defecte: 30 %.",
    secTempLimit: "Quan està activat, la potència de càrrega es redueix quan una bateria s'escalfa: plena potència al límit de temperatura o per sota, baixant fins al mínim al llarg de la banda i pujant de nou en refredar-se.",
    temp_charge_limit_c: "La càrrega funciona a plena potència a aquesta temperatura o per sota; per sobre comença la reducció. Per defecte: 40 °C.",
    temp_charge_limit_band_c: "Rang de temperatura per sobre del límit al llarg del qual la potència de càrrega baixa fins al mínim. Per defecte: 10 °C.",
    temp_charge_limit_floor_pct: "Potència de càrrega al límit més la banda, com a percentatge del sostre de càrrega normal. 0 % atura la càrrega del tot quan fa molta calor. Per defecte: 40 %.",
    temp_charge_limit_discharge: "Aplica la mateixa reducció per temperatura a la potència de descàrrega. La descàrrega tolera millor la calor, així que comparteix el llindar de càrrega com a compromís; sobretot manté la descàrrega per sota del tall dur del BMS. Per defecte: desactivat.",
    temperature_charge_limit_status: "Actiu mentre una bateria és prou calenta perquè es redueixi la seva potència de càrrega. Els atributs mostren per bateria la potència que pot prendre com a percentatge de la normal i la seva temperatura, a més de la bateria més calenta, el límit i la banda.",
    max_price_threshold_enabled: "Activat: la càrrega de xarxa fa servir el sostre de preu de càrrega de sota. Desactivat (automàtic): sense sostre fix; es trien les hores més barates (amb el marge d'arbitratge, si està fixat). El valor es conserva. Per defecte: desactivat (automàtic).",
    discharge_price_threshold_enabled: "Activat: Descarregar només si preu alt fa servir el terra de sota. Desactivat (automàtic): fa servir el sostre de preu de càrrega o, si no n'hi ha, el preu mitjà d'avui. El valor es conserva. Per defecte: desactivat (automàtic).",
    max_price_threshold: "Sostre de càrrega per a preus dinàmics: la bateria només carrega de xarxa quan el preu està en o per sota d'aquest valor. Només s'aplica amb el seu interruptor manual activat; en activar-lo sense valor parteix del preu mitjà d'avui. S'ha de mantenir ≤ el terra de preu de descàrrega. Per defecte: sense definir (automàtic).",
    discharge_price_threshold: "Terra de descàrrega per a preus dinàmics: amb Descarregar només si preu alt activat, la bateria només descarrega quan el preu està per sobre d'aquest valor. Només s'aplica amb el seu interruptor manual activat; en activar-lo sense valor parteix del preu mitjà d'avui. S'ha de mantenir ≥ el sostre de preu de càrrega. Per defecte: sense definir (automàtic).",
    min_arbitrage_margin: "Benefici mínim per kWh exigit, a més de les pèrdues d'anada i tornada, abans de carregar de xarxa. Amb 0 o buit només compten les pèrdues: no es carrega energia que costi menys importar en el moment d'usar-la. Si es defineix, el sostre segueix el diferencial del dia: no es carrega quan les hores cares no superen prou les barates per compensar les pèrdues de conversió. El mateix marge actua en sentit contrari: amb la venda a preu alt activa, una venda ha de superar el preu de recompra posterior com a mínim en aquesta quantitat. Per defecte: 0 (només les pèrdues).",
    round_trip_efficiency: "Eficiència de cicle complet de la bateria (kWh de sortida / kWh d'entrada), usada per valorar l'energia emmagatzemada al marge d'arbitratge i a la venda a preu alt. Valors més baixos endureixen el filtre. Fins que fixis un valor, el control mostra el mesurat a les teves bateries, amb l'etiqueta «mesurat». Per tornar-hi, toca el valor i tria «Fer servir la mesurada». Per defecte: mesurada (0,85 fins que una bateria tingui 50 cicles).",
    // Car tab (EV_CONTROLS)
    charger_mode: "Com carrega el cotxe. Apagat: no carrega. Ràpid: al corrent més alt que permeten els límits. Solar: només amb excedent solar. Solar + mínim: sempre almenys el corrent mínim del carregador, i més si hi ha excedent. Hores barates: a les hores més barates abans de la propera sortida, les que calguin per a l'objectiu. Programat: segueix les franges programades; fora d'elles està apagat. Per defecte: Apagat.",
    charger_control_enabled: "Activat: Omnibattery envia el corrent de càrrega al carregador. Desactivat: només monitor; la targeta mostra el corrent que aplicaria i no s'envien ordres. Per defecte: desactivat.",
    charger_vehicle: "El cotxe que hi ha al carregador. Canvia sol, segons els sensors «connectat» dels cotxes; tria'n un aquí si la detecció falla. La tria manual dura fins que es desendolla el cotxe. Per defecte: el cotxe detectat.",
    charger_limit_a: "Un topall per al corrent de càrrega que es pot moure mentre el cotxe carrega. Una baixada s'aplica a l'instant i el pla d'Hores barates es recalcula amb ella. Al màxim del carregador no limita res. Només actua amb Control Omnibattery activat. Per defecte: el màxim del carregador (sense límit).",
    charger_priority: "Qui rep primer l'excedent solar en els modes solars. Cotxe primer: el pren el cotxe i la bateria es queda amb el que sobra. Bateria primer: la bateria carrega abans que el cotxe. Bateria fins a X %: bateria primer per sota d'aquest SOC i cotxe primer per sobre. El dia de la càrrega completa setmanal força Bateria primer; una sortida en risc força Cotxe primer. Per defecte: Bateria primer.",
    charger_battery_until_pct: "S'usa amb la prioritat «Bateria fins a X %»: el SOC de la bateria a partir del qual l'excedent va al cotxe en lloc de la bateria (histèresi del 2 %). Per defecte: 80 %.",
    charger_target_kwh: "Energia a afegir, comptada des que s'endolla fins que es desendolla. La càrrega s'atura en assolir-la, en tots els modes. 0 = sense objectiu: el cotxe carrega fins a omplir-se, i Hores barates no reserva res i no carrega. Amb el sensor de SOC i la capacitat del cotxe configurats s'usa el SOC objectiu en el seu lloc. Per defecte: 0 kWh (sense objectiu).",
    charger_target_soc: "SOC d'aquest cotxe en què s'atura la càrrega, en tots els modes. Només compta mentre aquest cotxe és l'identificat al carregador. Per defecte: 80 %.",
    charger_target_soc_2: "SOC d'aquest cotxe en què s'atura la càrrega, en tots els modes. Només compta mentre aquest cotxe és l'identificat al carregador. Per defecte: 80 %.",
    charger_target_soc_3: "SOC d'aquest cotxe en què s'atura la càrrega, en tots els modes. Només compta mentre aquest cotxe és l'identificat al carregador. Per defecte: 80 %.",
    charger_next_departure: "Quan ha d'estar a punt el cotxe. Substitueix una vegada l'hora de sortida setmanal; prem el valor per canviar-la. Hores barates i Garanteix la sortida planifiquen fins a aquesta hora. Sense cap sortida, Hores barates planifica fins a les properes 08:00. Per defecte: sense fixar (valen les hores de sortida setmanals).",
    charger_guarantee_departure: "En els modes solars, reserva les hores de xarxa més barates que faltin per arribar a l'objectiu abans de la sortida quan el sol no és suficient. Necessita un objectiu i una sortida. Per defecte: desactivat.",
    charger_keep_on_after_target: "Activat: en assolir l'objectiu, el carregador continua encès, en tots els modes, amb el corrent més alt que permetin els límits, perquè el cotxe es pugui climatitzar o acabar de carregar. Amb un SOC objectiu del 100 %, fins que es desendolla. Amb qualsevol altre objectiu, només en els 60 minuts abans de la propera sortida: posa el mateix límit de càrrega al cotxe, o continuarà carregant durant aquesta hora. Per defecte: desactivat.",
    charger_battery_supply: "Activat: la bateria de casa pot alimentar el cotxe mentre el seu SOC estigui per sobre de la reserva per a la casa de sota. Desactivat: la bateria no es descarrega mai en el cotxe. Per defecte: desactivat.",
    charger_home_reserve_soc: "SOC de la bateria que es guarda per a la casa: la bateria només alimenta el cotxe per sobre d'ell (histèresi del 2 %). Només s'aplica amb «La bateria pot alimentar el cotxe» activat. Per defecte: 50 %.",
  },
  de: {
    weekly_full_charge: "Zustand der Vollladung dieser Woche: inaktiv, lädt auf 100 %, abgeschlossen, übersprungen (jede Batterie hat in den letzten 3 Tagen 100 % erreicht) oder deaktiviert. Die Attribute zeigen den Tag, den Abschlussgrund und den Zustand jeder Batterie.",
    predictive_charging_active: "Ein, solange ein prädiktiver Ladeslot lädt. Die Attribute zeigen den Plan: die Energiebilanz, die gewählten Zeitfenster mit ihren Preisen, die Fristen und den Grund der Entscheidung.",
    temp_charge_limit: "Ein: „Temperaturbasierte Ladebegrenzung“ gilt und die Einstellungen darunter werden angezeigt. Standard: aus.",
    capacity_protection: "Ein: „Reserve für Spitzenlastkappung“ gilt und die Einstellungen darunter werden angezeigt. Standard: aus.",
    system_power_limits: "Ein: „System-Leistungsgrenzen“ gilt und die Einstellungen darunter werden angezeigt. Standard: aus.",
    hourly_balance: "Ein: „Stündliche Balance“ gilt und die Einstellungen darunter werden angezeigt. Standard: aus.",
    charge_delay: "Ein: „Ladeverzögerung“ gilt und die Einstellungen darunter werden angezeigt. Standard: aus.",
    no_pd_mode: "Ein: „Direkte Nachführung ohne PD“ gilt und die Einstellungen darunter werden angezeigt. Die PD-Einstellungen sind solange ausgeblendet. Standard: aus.",
    offgrid_mode: "Ein: kein Netz. Die Regelung liest den Off-Grid-Zähler, Netzbezug und Einspeisung werden nicht gezählt und Prädiktives Laden pausiert; aus: der Hauptnetzzähler. Standard: aus.",
    manual_mode: "Ein: „Manueller Modus“ gilt. Standard: aus.",
    weekly_full_charge_delay: "Nur bei eingeschalteter Ladeverzögerung (nur dann sichtbar). Ein: die wöchentliche Vollladung wartet wie jede andere Ladung, bis die Ladeverzögerung freigibt. Aus: sie überspringt die Verzögerung und lädt sofort. Standard: aus.",
    predictive_charging: "Plant das Netzladen im Voraus aus Solarprognose, Verbrauchsprofil und, bei dynamischen Preisen, den Preisen: es lädt in den günstigsten Zeitfenstern, die abdecken, was die Sonne nicht liefert. Aus: kein prädiktives Netzladen; die Batterie folgt nur dem Haus und der Sonne. Standard: aus.",
    secPhaseProtection: "Hauptschalter für den Dreiphasen-Stromschutz. Im AUS-Zustand werden Phasengrenzen ignoriert und die Phasenauswahl der Batterien ist nicht verfügbar. Im EIN-Zustand bleibt eine Batterie ohne Phase außerhalb der Schutzhülle und arbeitet im Automatikbetrieb normal weiter.",
    three_phase_protection: "Aktiviert oder deaktiviert die Dreiphasen-Stromschutzhülle. Standard: aus.",
    battery_phase: "Physische AC-Phase (L1/L2/L3), an die diese Batterie angeschlossen ist, Dreiphasig (L1 + L2 + L3) für eine symmetrische dreiphasige Batterie oder Nicht zugewiesen außerhalb des geschützten Phasenschemas. Eine Batterie ohne Phase liegt außerhalb der Dreiphasen-Schutzhülle und arbeitet im Automatikbetrieb normal weiter.",
    secAppearance: "Die Farbe von Schaltflächen, Tabs, Hervorhebungen und dem SOC-Diagramm in diesem Dashboard. Wähle eine der sechs oder mit der letzten Schaltfläche eine beliebige Farbe. Omnibattery behält seine eigene Helligkeit, damit Text im dunklen und hellen Modus lesbar bleibt. Energiefarben wie Batterie, Solar und Netz ändern sich nicht, und der Ladering bleibt grün, gelb oder rot. Wird nur in diesem Browser gespeichert.",
    secManual: "Wenn EIN, wird die automatische Regelung (PD, prädiktives Laden, Zeitfenster, Lastspitzenkappung…) pausiert und jede Batterie auf 0 W (Leerlauf) gesetzt. Schalte AUS, um die automatische Regelung fortzusetzen.",
    secOffgridMeter: "Für Anlagen mit einem eigenen Zähler an einem Notstromkreis. Einschalten, wenn die Batterien diesen Kreis decken sollen, etwa solange das Haus ohne Netz läuft: Regelung sowie Netz- und Verbrauchsstatistiken lesen dann diesen Zähler statt des Hauptzählers. Ausschalten, um zum Hauptzähler zurückzukehren. Es wechselt nur den gelesenen Zähler: Es schaltet keinen Notstromausgang (EPS) einer Batterie ein, und eine Batterie, die ihren eigenen Notstromausgang versorgt, bleibt außerhalb der Regelung.",
    vacation_mode: "Wenn ein, werden das Lernen des Haushaltsverbrauchs und der bisherige Tagesmittelwert pausiert. Physische Verbrauchszähler, das Tagesbetriebsdiagramm und die Batteriesteuerung laufen normal weiter. Prognosen verwenden eine konstante Grundlast aus 01:00–05:00 Uhr: Eine Nacht gilt ab 3 Stunden Abdeckung; verwendet wird der Median der bis zu drei letzten gültigen Nächte. Schalte aus, um das Lernen fortzusetzen; Urlaubsdaten bleiben vom Recorder-Backfill ausgeschlossen. Standard: aus.",
    battery_manual_mode: "Wenn EIN, wird diese Batterie einmal auf 0 W gesetzt und aus der automatischen Regelung genommen. Ihr manueller Modus und ihre Sollwerte können danach gewählt werden; andere Batterien laufen automatisch weiter. Omnibattery-Softwaregrenzen wirken nicht, die eigenen BMS-/Treiber-Schutzfunktionen jedoch schon. Der globale manuelle Modus ist unabhängig.",
    secWeeklyFull: "Wähle den Wochentag, an dem die Batterien zum Zellausgleich auf 100% geladen werden. Nach Erreichen von 100% kehrt das System zum konfigurierten maximalen Ladelimit zurück.",
    secSlots: "Lege fest, wann und wie die Batterien arbeiten dürfen. Die Häkchen steuern jede Richtung, SOC und Leistung. Der manuelle Modus erzwingt eine exakte Leistung und umgeht den PD-Algorithmus.",
    secExcluded: "Geräte mit spezieller Verwaltung konfigurieren: Du kannst Geräte AUSSCHLIESSEN, die NICHT von der Batterie versorgt werden sollen, oder Geräte HINZUFÜGEN, die von der Batterie versorgt werden SOLLEN, auch wenn sie nicht im Hausverbrauchssensor erfasst sind.",
    secVacation: "Der Urlaubsmodus pausiert das Lernen des Haushaltsverbrauchs, ohne Messung oder Batteriesteuerung anzuhalten.",
    secCommon: "Diese Parameter werden vom PD-Regler und der direkten Nachführung ohne PD gemeinsam genutzt; Änderungen wirken auf den aktiven Modus.",
    secPrimary: "Für Anlagen mit unterschiedlichen Batterien: andere Marke, anderes Modell oder andere Leistung, oder eine, die Omnibattery nur ausliest. Hier wird festgelegt, welche Batterie zuerst lädt, welche das Haus zuerst versorgt und welche zuletzt entlädt. Die Karte erscheint nur, wenn sich die Batterien unterscheiden oder eine dieser Einstellungen nicht mehr auf dem Standardwert steht.",
    secPd: "Erweiterte PD-Reglerparameter für die Experten-Abstimmung des Lade-/Entladeverhaltens konfigurieren. Ändere diese nur, wenn du die PID-Regelungstheorie verstehst. Die Standardwerte funktionieren für die meisten Installationen gut.",
    charge_priority: "Welche Batterie zuerst lädt. Die gewählte kommt immer zuerst, die anderen nehmen innerhalb ihres effizienten Bereichs, was übrig bleibt; an Tagen mit wenig Sonne laden sie unter Umständen gar nicht. Auf Automatisch kommt die leerste zuerst, und sie wechseln sich ab: Sie gibt ab, sobald sie einer anderen 10 Punkte voraus ist. Standard: automatisch.",
    observed_charge_priority: "Wer zuerst lädt, wenn eine Batterie, die Omnibattery nur ausliest, neben den gesteuerten steht. Ohne Priorität bekommt den Überschuss, wer zuerst reagiert. Nicht gesteuerte zuerst: Die gesteuerten Batterien geben ihre Ladung ab und nehmen nur, was die andere übrig lässt. Gesteuerte zuerst: Sie nehmen den Überschuss, die andere bekommt den Rest. Niedrigster Ladestand zuerst: Die leerere Seite führt, mit 5 Punkten Abstand. Betrifft nur das Laden; eine Batterie, die dem Zähler nicht folgt, lässt sich nicht zum Nachgeben bringen. Standard: keine Priorität.",
    primary_battery: "Welche Batterie das Haus zuerst versorgt, solange eine reicht. Entladen wird sonst die vollste; eine Primärbatterie rückt davor. Geladen wird nach der Ladereihenfolge oben, damit sich die Ladestände danach wieder angleichen. Bei zwei Batterien bewirkt die Wahl der anderen unter Zuletzt entladen dasselbe und hält sie außerdem zurück, bis diese nahe an ihrer Grenze ist. Standard: automatisch.",
    discharge_last_battery: "Welche Batterie nach allen anderen entlädt, etwa eine Notstrombatterie, die bei einem Netzausfall möglichst voll sein soll; mit der Ladereihenfolge auf derselben lädt sie außerdem zuerst. Eine Reihenfolge, keine Reserve: Sie kommt hinzu, wenn der Bedarf 95 % dessen übersteigt, was die anderen liefern können, übernimmt dann ihren Anteil und entlädt allein, wenn die anderen auf ihrem Minimum sind. Ist sie auch die Primärbatterie, gilt die Primärbatterie. Standard: automatisch.",
    primary_feedforward: "Gibt der Primärbatterie direkt vor, was tatsächlich zu tun ist, statt auf eine Abweichung am Zähler zu warten: die Last, die die Batterien decken müssen — Hausverbrauch abzüglich PV-Ertrag und abzüglich der eigenen Abgabe jeder Batterie — beziehungsweise den Überschuss, der einzulagern wäre. Sinnvoll, wenn ein zweiter Regler am selben Zähler hängt: Ein Hybridwechselrichter im Eigenverbrauch beseitigt die Abweichung, bevor dieser Regler sie sieht — die andere Batterie kommt dann nie zum Zug. Es ist eine Untergrenze, kein Sollwert: Der Regler darf immer mehr anfordern, und jede Sperre behält das letzte Wort. Ohne Auswahl wird die Batterie angesprochen, die auch sonst an der Reihe wäre, also die vollste. Vor dem Einschalten die Attribute des Schalters mit dem Zähler vergleichen: sie zeigen die Zahlen in beiden Zuständen. Standard: aus.",
    secNoPd: "Wenn EIN, wird der PD-Regler umgangen und jede Batterie folgt dem Netz-Sollwert 1:1 (roh, kp=1, ohne Integral/Differential/Glättung/Änderungsbegrenzung). Totzone, min. Lade-/Entladeleistung, Relais-Mindestlaufzeit und Ziel-Netzleistung von oben werden weiterhin genutzt. Nur verwenden, wenn die PD-Abstimmung deinen Zähler nicht bändigen kann; PD ist der sicherere Standard.",
    no_pd_command_delay: "Debounce-Fenster für den No-PD-Modus. Netz-Sensor-Updates innerhalb dieses Fensters werden zu einem einzigen Befehl mit dem neuesten Wert zusammengefasst, damit ein schneller Zähler den Bus nicht überflutet. 0 = bei jedem Ereignis handeln (nur durch das PD-Min.-Zyklusintervall begrenzt). Bereich: 0–3 s, Schritt 0,1. Standard: 0 s.",
    diagPredictive: "Lädt die Batterien während der Nebenzeiten aus dem Netz, wenn die heutige Solarprognose nicht ausreicht.",
    smart_predischarge: "Abregelungsschutz bei dynamischen Preisen: schafft Ladereserve, bevor die prognostizierte PV-Leistung ein Fenster mit negativem Preis erreicht, und respektiert dabei SOC-Untergrenzen, die Kontrolle des Nutzers und die Sicherheitsgrenzen der Batterie. Standard: aus.",
    solar_off_negative_price: "Nur einschalten, wenn sich dein Wechselrichter ganz abschaltet, solange der Einspeisepreis auf oder unter der Schwelle negativer Einspeisepreis liegt. Omnibattery erwartet dann in diesen Stunden keinen Solarertrag und plant die Batterie ohne ihn. Ausgeschaltet lassen, wenn dein Wechselrichter nur nicht mehr einspeist: Er versorgt das Haus weiter. Benötigt eine Solarprognose mit Stunden. Standard: aus.",
    predictive_charging_notifications: "Ein: Ergebnisse des Ladeplans werden als Home-Assistant-Benachrichtigungen veröffentlicht: geplantes Laden aus dem Netz, Laden bei negativen Preisen, SOC-Untergrenze. Aus: keine davon, und aktuell angezeigte werden verworfen; Pläne und Diagnosen laufen weiter und bleiben hier sichtbar. Batteriealarme und Störungen lassen sich nicht stummschalten. Standard: ein.",
    notify_plan_info: "Ein: informative Planergebnisse werden veröffentlicht: kein Laden nötig, günstigste Stunden, Import günstiger. Aus: keine davon, und aktuell angezeigte werden verworfen. Standard: wie Ladeplan.",
    notify_plan_warning: "Ein: Planwarnungen werden veröffentlicht: Warten auf Preise, keine Slots, sicherer Modus, verschoben. Aus: keine davon, und aktuell angezeigte werden verworfen. Standard: wie Plan-Info.",
    notify_execution: "Ein: ein Hinweis wird veröffentlicht, wenn das prädiktive Laden startet. Aus: keiner, und aktuell angezeigte werden verworfen. Standard: wie Ladeplan.",
    notify_slot_confirmed: "Ein: ein Hinweis wird veröffentlicht, wenn die Prüfung vor einem Preisslot bestätigt, dass er noch nötig ist. Aus: keiner, und aktuell angezeigte werden verworfen. Standard: wie Laden gestartet.",
    notify_modes: "Ein: ein Hinweis wird veröffentlicht, wenn der manuelle Modus eingeschaltet wird. Aus: keiner, und aktuell angezeigte werden verworfen. Standard: ein.",
    notify_predictive_off: "Ein: ein Hinweis wird veröffentlicht, wenn das prädiktive Laden ausgeschaltet wird. Aus: keiner, und aktuell angezeigte werden verworfen. Standard: wie Manueller Modus.",
    notify_weekly_charge: "Ein: ein Hinweis wird veröffentlicht, wenn die wöchentliche Vollladung nicht genug Sonne haben wird. Aus: keiner, und aktuell angezeigte werden verworfen. Standard: wie Manueller Modus.",
    notify_ev_plan: "Ein: der Netzladeplan des Autos wird veröffentlicht, wenn er sich ändert: Stunden, Preise, Energie und Kosten. Aus: keiner, und aktuell angezeigte werden verworfen. Standard: wie Ladeplan.",
    negative_price_charging: "Lädt bei dynamischen Preisen aus dem Netz, solange der normalisierte Netzbezugspreis negativ ist, auch ohne prognostiziertes Energiedefizit. Das Laden endet beim konfigurierten maximalen SOC jeder Batterie. Standard: aus.",
    negative_injection_threshold: "Einspeisepreis, bei oder unter dem ein künftiges Zeitfenster geschützt wird, wenn die prognostizierte PV-Leistung den geschätzten Hausverbrauch übersteigt. Der Vergleich ist einschließlich (<=). Solar aus bei negativem Einspeisepreis nutzt ihn ebenfalls. Standard: 0,00 {unit}.",
    predischarge_reserve_soc: "Niedrigster SOC, bis zu dem die Vorentladung gehen darf, zusätzlich zu den eigenen Mindest- und garantierten SOC-Untergrenzen jeder Batterie. 0 verwendet nur diese Untergrenzen. Standard: 20 %.",
    high_price_sale: "Verkauft gespeicherte Energie in den bestbezahlten Einspeisezeiten. Nur Überschuss: verkauft nur, was bei Sonnenaufgang noch im Akku wäre, wenn die Solarleistung von morgen ihn wieder füllt und der Preis den Wert dieser Nachladung übertrifft (benötigt eine Solarprognose im HA-Energie-Dashboard, z. B. Solcast oder Forecast.Solar). Überschuss + Arbitrage: verkauft auch Energie, die das Haus später braucht, nur wenn sie günstiger aus dem Netz zurückgekauft werden kann. Sind die Einspeisepreise bekannt, kann auch günstige Energie aus dem Netz gekauft werden, nur um sie später zu verkaufen. Erfordert dynamische Preise. Beim Herabsetzen stoppt eine laufende Einspeisung im nächsten Regelzyklus. Standard: aus.",
    surplus_price_hold: "Lässt PV-Überschuss einspeisen statt zu laden, solange noch ein deutlich günstigeres Einspeisefenster bevorsteht, und holt das Tagesziel dann in diesen günstigen Stunden nach. Erfordert dynamische Preise. SOC-Untergrenzen, Ladeverzögerung, günstige Netzfenster, Laden bei negativen Preisen, intelligentes Vorentladen, wöchentliche Volladung und Handbetrieb haben Vorrang. Standard: aus.",
    surplus_hold_min_saving: "Wie viel günstiger pro kWh das beste verbleibende Zeitfenster sein muss, bevor Überschuss zurückgehalten wird. Ein Preisabstand pro kWh, gleich für jede Batteriegröße: er wird nie mit den gespeicherten kWh multipliziert. Verhindert Umschalten bei vernachlässigbaren Preisunterschieden. Standard: 0,02 {unit}.",
    curtailment_status: "Live-Diagnose des Plans: Risikofenster, aktuelle und erforderliche Ladereserve, ausgewählte teure Zeitfenster, Ziele sowie jede Unterdeckung oder Sicherheitsabschaltung.",
    surplus_price_hold_status: "Ein, solange PV-Überschuss bewusst eingespeist statt gespeichert wird, weil noch ein günstigeres Einspeisefenster bevorsteht. Die Attribute zeigen das Absorptionsziel des Tages, die ausgewählten günstigen Zeitfenster und den Freigabegrund.",
    high_price_discharge_status: "Aktiv, solange gespeicherte Energie in einem Fenster mit hohem Einspeisepreis bewusst eingespeist wird, bemessen 1:1 nach einem späteren Hausdefizit, das günstiger zurückgekauft werden kann. Die Attribute zeigen Grund, Zielleistung, Planstatus, geschützten Bedarf, nutzbare Energie, gesamt zugeteilte Energie und die Zuteilungen je Zeitfenster.",
    discharge_reserve_status: "Ein, solange der Plan für dynamische Preise die Batterie in diesem Zeitfenster zurückhält, um sie später zu einer teureren Stunde zu nutzen: Das Netz versorgt das Haus so lange. Die Attribute zeigen das zurückgehaltene Zeitfenster, wann die Folge zurückgehaltener Zeitfenster endet und den Grund, falls die Zurückhaltung aufgehoben wurde (Handbetrieb, Vorentladung, Lastspitzenkappung).",
    diagChargeDelay: "Verzögert das Laden der Batterien, bis die solare Energiebilanz es erfordert, und exportiert den Solarüberschuss in der Zwischenzeit ins Netz.",
    secHourly: "Erfasst Netzimport/-export pro Stunde und passt den Batterie-Sollwert automatisch an, um eine Ziel-Nettoenergiebilanz zu erreichen.\n\n⚠️ Nur in Spanien sinnvoll, im Rahmen der stündlichen Überschussvergütung (RD 244/2019), bei der Netzüberschuss stundenweise abgerechnet wird. In Märkten mit Einspeisevergütung oder jährlichem Netzausgleich bietet sie keinen Nutzen und kann zu Einnahmeverlusten bei der Einspeisung und unnötigen Batteriezyklen führen.",
    diagPeak: "Wenn aktiviert, hält die Batterie bei Unterschreiten eines SOC-Schwellenwerts ihre Restladung für Spitzen zurück: Sie deckt den normalen Verbrauch nicht mehr und nur die Last über dem maximalen Netzbezug.",
    secSysLimits: "Wenn aktiviert, begrenzen die beiden Schieberegler unten die kombinierte Lade-/Entladeleistung aller aktiven Batterien.",
    excluded_device_enabled: "Ein: Omnibattery behandelt dieses Gerät wie eingerichtet, als ausgeschlossen (der Haussensor erfasst es, die Batterie versorgt es nicht) oder zusätzlich (der Haussensor erfasst es nicht, die Batterie deckt es); das Etikett neben dem Namen zeigt, welches. Aus: die Behandlung pausiert und es zählt als gewöhnlicher Hausverbrauch. Standard: ein.",
    excluded_device_solar_surplus: "Ein: das Gerät darf direkt Solarüberschuss nutzen, ohne dass die Batterie auszugleichen versucht. Empfohlen für große Lasten wie EV-Ladegeräte. Seine zwei Optionen darunter erscheinen, solange dies an ist. Standard: aus.",
    excluded_device_status: "Was Omnibattery gerade mit diesem Gerät macht: von der Batterie ausgeschlossen, mit Solarüberschuss, von der Batterie gedeckt (zusätzliche Geräte), Vorrang (die Batterie weicht), inaktiv, pausiert oder ohne Leistungsmessung. Die Attribute zeigen seine Leistung, die angewandte Korrektur und Lade- oder Entladesperren.",
    excluded_device_dynamic_power_control: "Für Geräte, die ihren Bedarf über einen Netzzähler selbst regeln. Benötigt Solarüberschuss an und einen Aktivitäts-/EV-Ladestatussensor, der Vorrang anfordert, bevor Leistung erscheint. Echter Restüberschuss kann weiterhin die Batterie laden. Standard: aus.",
    excluded_device_cover_home: "Ein (benötigt Solarüberschuss an und einen Solarsensor): die Batterie deckt den Eigenverbrauch des Hauses, während dieses Gerät läuft, und das Netz versorgt nur das Gerät. Aus: die Batterie bleibt inaktiv, solange das Gerät aktiv ist. Standard: aus.",
    excluded_device_exclusion_pct: "Wie viel des Bedarfs dieses Geräts von der Batterie ausgeschlossen bleibt. 100 % = vollständig ausgeschlossen (die Batterie versorgt es nie); niedrigere Werte lassen die Batterie den Rest abdecken (z. B. 60 % → die Batterie darf 40 % abdecken). Nur für ausgeschlossene Geräte mit Leistungssensor, zusätzliche Geräte zeigen es daher nicht. Standard: 100 %.",
    weekly_full_charge_enabled: "Ein: die Batterien laden einmal pro Woche (unten gewählter Tag) zum Zellausgleich auf 100 % und kehren dann zum konfigurierten max. SOC zurück. Standard: aus.",
    price_discharge_control: "Ein: die Batterie entlädt nur, solange der aktuelle Preis über der Entlade-Preisuntergrenze liegt; ohne manuelle Untergrenze gilt die Lade-Preisobergrenze, sonst der heutige Durchschnittspreis. Wenn Zeitfenster die Entladung einschränken, müssen beide Bedingungen erfüllt sein. Standard: aus.",
    reevaluate_dynamic_pricing: "Erstellt den heutigen prädiktiven Ladeplan sofort neu, mit den aktuellsten Preisen und der Solarprognose. Nach einer Einstellungsänderung hier nicht nötig: die plant von selbst neu. Nutze ihn nach einer Änderung außerhalb von Omnibattery (Solarprognose, Preisquelle, Lasten). Im Zeitfenster-Modus wird die Bilanz im nächsten Zyklus innerhalb eines Ladefensters neu berechnet.",
    hourly_balance_target_net_wh: "Ziel-Netto-Netzenergie pro Stunde. 0 = neutral (kein Netto-Import/Export). Positiv = so viel importieren; negativ = exportieren. Bereich -2 bis 2 kWh. Standard: 0 kWh.",
    hourly_balance_max_offset_w: "Maximale Leistungsanpassung, die der Stundenausgleich auf den Batterie-Sollwert anwenden darf. Höher = schnellere, aber aggressivere Korrektur. Bereich 100–5000 W. Standard: 1000 W.",
    hourly_balance_deadband_wh: "Netto-Energie-Totband. Bleibt die Abweichung der Stunde vom Ziel innerhalb dieses Bandes, erfolgt keine Korrektur. Bereich 0–0,5 kWh. Standard: 0 kWh.",
    hourly_balance_hysteresis_w: "Minimale Änderung des berechneten Offsets, bevor der Sollwert aktualisiert wird, um Jitter zu vermeiden. Bereich 0–200 W. Standard: 15 W.",
    weekly_full_charge_day: "Tag, an dem die Batterien unabhängig vom konfigurierten max. SOC auf 100 % laden; reicht die Sonne nicht, endet der Lauf in der Nacht danach. Ein geänderter Tag plant sofort neu. Standard: Sonntag.",
    pd_tuning_profile: "PD-Presets per Klick, von sanft bis schnell. Setzt Kp, Kd und max. Leistungsänderung zusammen (Totband bleibt separat). Das Bewegen eines dieser Regler wechselt zu Benutzerdefiniert. Sanfter = ruhiger aber langsamer; aggressiver = schneller, kann aber überschwingen. Standard: Ausgewogen.",
    system_pd_control_quality: "Wie gut der PD das Netzziel hält. Stabil = gut; Schwingend = Pendeln (sanfteres Profil oder größeres Totband); Träge = zu langsam (aggressiveres Profil); Batteriebegrenzt = Batterie voll/leer, kein Abstimmungsproblem. Nach einer Änderung 1-2 Min warten.",
    pd_controller_kp: "Reaktionsfähigkeit auf Netzungleichgewicht. Höhere Werte = schnellere Reaktion, aber Überschwinggefahr. Bereich: 0.1-2.0. Standard: 0,35.",
    pd_controller_kd: "Dämpfung zur Vermeidung von Schwingungen. Höhere Werte = sanftere Übergänge, aber langsameres Einschwingen. Bereich: 0.0-2.0. Standard: 0,3.",
    pd_controller_deadband: "Netzleistungstoleranz um Null. Verhindert Mikroanpassungen bei kleinen Schwankungen. Höhere Werte verringern die Empfindlichkeit. Bereich: 0-200W. Standard: 40 W.",
    pd_controller_max_power_change: "Maximale Batterieleistungsänderung pro Regelzyklus (2,5s). Verhindert abrupte Befehle. Niedrigere Werte = sanfter, aber langsamer. Bereich: 100-2000W. Standard: 800 W.",
    pd_controller_direction_hysteresis: "Leistungsschwelle, um zwischen Laden und Entladen zu wechseln. Verhindert schnelle Richtungswechsel. Bereich: 0-200W. Standard: 60 W.",
    pd_min_charge_power: "Mindestleistung zum Laden. Unter diesem Schwellenwert bleibt der Regler im Leerlauf, statt mit niedriger Leistung zu laden. 0 = deaktiviert. Standard: 0 W (aus).",
    pd_min_discharge_power: "Mindestleistung zum Entladen. Unter diesem Schwellenwert bleibt der Regler im Leerlauf, statt mit niedriger Leistung zu entladen. 0 = deaktiviert. Standard: 0 W (aus).",
    pd_relay_cooldown: "Anti-Klappern: Sobald die Batterie einschaltet, bleibt sie mindestens diese Zeit aktiv, bevor sie in den Leerlauf zurückkehrt, damit das Relais nicht schaltet, wenn das Netz während der Solar-Rampe (Sonnenauf-/-untergang) am Totband-Rand pendelt. Während des Haltens läuft sie mit der PD-Min.-Lade-/Entladeleistung (oder 100 W bei 0). Große Ungleichgewichte umgehen sie. 0 = deaktiviert. Standard: 0 s (aus).",
    pd_min_cycle_interval: "Mindestabstand zwischen ereignisgesteuerten Regelzyklen. Netz-Sensor-Updates, die früher eintreffen, werden verworfen, damit ein schneller Zähler langsame Modbus-Bridges (z. B. Elfin EW11) nicht mit Schreib-Bursts überflutet. Auch der 2-s-Sicherheitstimer behält innerhalb dieses Fensters den letzten Befehl bei (Schutzfunktionen greifen weiterhin sofort). 0 = deaktiviert. Standard: 1 s.",
    pd_target_grid_power: "Netzleistungs-Sollwert, auf den der Regler regelt. Positiv = Bezug aus dem Netz (Batterie lädt), negativ = Einspeisung ins Netz (Batterie entlädt), 0 = Nettonull. Ein positiver Wert lädt zu jedem Preis aus dem Netz: die Lade-Preisobergrenze begrenzt ihn nicht. Der Einspeisebereich richtet sich nach der insgesamt konfigurierten Batterieleistung, begrenzt durch die System-Leistungsgrenzen, wenn diese aktiv sind; der Bezugsbereich reicht bis zur vertraglichen Anschlussleistung, wenn diese gesetzt ist, da das Haus am selben Zähler hängt. Standard: 0 W.",
    system_max_charge_power: "Optionale Begrenzung der kombinierten Ladeleistung aller aktiven Batterien. 0 = deaktiviert; Limits pro Batterie gelten weiterhin. Standard: 0 W (aus).",
    system_max_discharge_power: "Optionale Begrenzung der kombinierten Entladeleistung aller aktiven Batterien. 0 = deaktiviert; Limits pro Batterie gelten weiterhin. Standard: 0 W (aus).",
    max_contracted_power: "Maximale Leistung, die Sie aus dem Netz beziehen möchten, in Watt: Ihre Anschlussleistung (ICP) oder, bei Leistungstarif, Ihre monatliche Spitze. Das Netzladen bleibt darunter, und die Batterie deckt den Hausverbrauch darüber. Standard: 7000 W.",
    grid_import_window_15min: "An: Der maximale Netzbezug begrenzt den Durchschnitt jeder Viertelstunde, so wie Leistungstarife abrechnen (Belgien). Eine kurze Spitze wird durchgelassen, solange die Viertelstunde noch Spielraum hat; nach einer Spitze, die die Batterie nicht abdecken konnte, wird der Bezug für den Rest der Viertelstunde gesenkt. Aus: Er begrenzt jeden Augenblick, wie es ein Sicherungsautomat verlangt. Netzladen überschreitet den maximalen Netzbezug in beiden Fällen nie. Ihr Netzsensor muss der Abrechnungszähler sein. Standard: aus (an in Belgien).",
    predictive_safety_margin_pct: "Anteil der Solarprognose, mit dem der Plan nicht rechnet. Er wird von der Sonne für die Ladeentscheidung abgezogen, vor Stunden mit negativem Preis als zusätzlicher Platz freigehalten (soweit die Batterie ihn laden kann) und zum Ziel der Überschussbremse addiert. 0 schaltet ihn ab. Der Platz vor Negativpreis-Stunden nutzt 10 %, solange kein Wert gesetzt ist. Bis du einen Wert setzt, folgt die Marge der aus deinen letzten 7 Tagen gelernten (wie weit die erste Tagesprognose hinter der echten Sonne zurückblieb, 80. Perzentil, bis 50 %), markiert mit „gemessen“. Zurück dorthin: auf den Wert tippen und „Gemessenen verwenden“ wählen. Standard: gelernt (10 %, bis 7 Tage vorliegen).",
    min_soc_floor_enabled: "Hauptschalter für den garantierten Mindest-SOC. Ein: die Netzladung hält den unten eingestellten Mindest-SOC ein. Aus: die Untergrenze wird ignoriert und die Ladung folgt allein der Solarprognose. Standard: aus.",
    predictive_min_soc_floor: "Eine Untergrenze für den aktuellen SOC mit Hysterese-Band gegen erneutes Auslösen: Fällt eine Batterie darunter, hebt eine Netzladung den ganzen Batteriepark an, auch wenn die Energiebilanz kein Defizit zeigt. Ein Sicherheitsnetz gegen Prognosefehler. Mit Dynamischen Preisen hat der Plan die Batterien beim nächsten Sonnenaufgang darauf, innerhalb dieses Bands: Er kauft, was fehlt, in den günstigsten Stunden davor und entlädt nur in Stunden darunter, die teurer sind als der Rückkauf dieser Energie (mit manueller Ladepreis-Obergrenze: zur Obergrenze). Gilt nur, solange Garantierter Mindest-SOC an ist. Standard: 20 %.",
    delay_safety_margin_min: "Stunden vor Sonnenuntergang, bis zu denen das Laden abgeschlossen sein muss. Höhere Werte schalten das Laden früher frei. Standard: 1 h.",
    charge_delay_balance_deadband_kwh: "Toleranz bei der Energiebilanzprüfung. Die Verzögerung wird nur aufgehoben, wenn nutzbare Batterie + Solarprognose den erwarteten Verbrauch um mehr als diesen Wert unterschreiten. Höhere Werte halten die Verzögerung an ausgeglichenen Tagen länger; 0 = bei jedem Defizit freischalten. Standard: 0,5 kWh.",
    delay_soc_setpoint_enabled: "Wenn aktiv, lädt die Batterie zuerst bis zum Ziel-SOC, bevor die Solarverzögerung weiteres Laden zurückhält. Standard: aus.",
    delay_soc_setpoint: "Der SOC, den die Batterie erreichen muss, bevor die Solarverzögerung greift. Minimum: 5 Punkte über dem höchsten Mindest-SOC, der an deinen Batterien eingestellt ist. Standard: 50 %.",
    capacity_protection_soc_threshold: "Wenn der durchschnittliche Batterie-SOC unter diesen Wert fällt, deckt die Batterie den normalen Verbrauch nicht mehr und nur die Last über dem maximalen Netzbezug. Standard: 30 %.",
    secTempLimit: "Wenn aktiviert, wird die Ladeleistung reduziert, wenn eine Batterie heiß wird: volle Leistung an oder unter der Temperaturgrenze, absinkend bis zum Minimum über den Bereich und wieder ansteigend beim Abkühlen.",
    temp_charge_limit_c: "Die Ladung läuft mit voller Leistung an oder unter dieser Temperatur; darüber beginnt die Drosselung. Standard: 40 °C.",
    temp_charge_limit_band_c: "Temperaturbereich oberhalb der Grenze, über den die Ladeleistung bis zum Minimum absinkt. Standard: 10 °C.",
    temp_charge_limit_floor_pct: "Ladeleistung an der Grenze plus Bereich, als Prozentsatz der normalen Ladeobergrenze. 0 % stoppt die Ladung bei großer Hitze vollständig. Standard: 40 %.",
    temp_charge_limit_discharge: "Wendet dieselbe temperaturabhängige Drosselung auf die Entladeleistung an. Die Entladung verträgt Hitze besser, daher teilt sie sich als Kompromiss die Ladeschwelle; vor allem hält sie die Entladung unter der harten BMS-Abschaltung. Standard: aus.",
    temperature_charge_limit_status: "Ein, solange eine Batterie so warm ist, dass ihre Ladeleistung gedrosselt wird. Die Attribute zeigen je Batterie die erlaubte Leistung in Prozent der normalen und ihre Temperatur, dazu die wärmste Batterie, die Grenze und den Bereich.",
    max_price_threshold_enabled: "Ein: die Netzladung nutzt die Lade-Preisobergrenze darunter. Aus (automatisch): keine feste Obergrenze; die günstigsten Stunden werden gewählt (mit Arbitragemarge, falls gesetzt). Der Wert bleibt erhalten. Standard: aus (automatisch).",
    discharge_price_threshold_enabled: "Ein: Nur über Preis entladen nutzt die Untergrenze darunter. Aus (automatisch): es gilt die Lade-Preisobergrenze, sonst der heutige Durchschnittspreis. Der Wert bleibt erhalten. Standard: aus (automatisch).",
    max_price_threshold: "Lade-Obergrenze für dynamische Preise: die Batterie lädt nur aus dem Netz, wenn der Preis auf oder unter diesem Wert liegt. Gilt nur, solange der manuelle Schalter an ist; wird er ohne Wert eingeschaltet, startet er beim heutigen Durchschnittspreis. Muss ≤ der Entlade-Preisuntergrenze bleiben. Standard: nicht gesetzt (automatisch).",
    discharge_price_threshold: "Entlade-Untergrenze für dynamische Preise: mit Nur über Preis entladen an entlädt die Batterie nur, wenn der Preis über diesem Wert liegt. Gilt nur, solange der manuelle Schalter an ist; wird er ohne Wert eingeschaltet, startet er beim heutigen Durchschnittspreis. Muss ≥ der Lade-Preisobergrenze bleiben. Standard: nicht gesetzt (automatisch).",
    min_arbitrage_margin: "Mindestgewinn pro kWh, der zusätzlich zu den Round-Trip-Verlusten vor dem Netzladen erforderlich ist. Bei 0 oder leer zählen nur die Verluste: Es wird keine Energie geladen, die zum Zeitpunkt der Nutzung günstiger zu importieren ist. Wenn gesetzt, folgt die Obergrenze der Tagesspreizung: es wird nicht geladen, wenn die teuren Stunden nicht weit genug über den günstigen liegen, um die Umwandlungsverluste zu decken. Dieselbe Marge gilt in der Gegenrichtung: Mit Verkauf bei Hochpreis an muss ein Verkauf den späteren Rückkaufpreis um mindestens diesen Betrag übertreffen. Standard: 0 (nur die Verluste).",
    round_trip_efficiency: "Round-Trip-Wirkungsgrad der Batterie (kWh raus / kWh rein), mit dem gespeicherte Energie für die Arbitragemarge und den Verkauf bei Hochpreis bewertet wird. Niedrigere Werte machen die Prüfung strenger. Bis du einen Wert setzt, zeigt der Regler den an deinen Batterien gemessenen, markiert mit „gemessen“. Zurück dorthin: auf den Wert tippen und „Gemessenen verwenden“ wählen. Standard: gemessen (0,85, bis eine Batterie 50 Zyklen hat).",
    // Car tab (EV_CONTROLS)
    charger_mode: "Wie das Auto lädt. Aus: es lädt nicht. Schnell: mit dem höchsten Strom, den die Grenzen erlauben. Solar: nur mit Solarüberschuss. Solar + Minimum: immer mindestens der Mindeststrom der Wallbox, mit Überschuss mehr. Günstigste Stunden: in den günstigsten Stunden vor der nächsten Abfahrt, so viele wie das Ziel braucht. Geplant: folgt den geplanten Zeitfenstern; außerhalb ist es aus. Standard: Aus.",
    charger_control_enabled: "Ein: Omnibattery sendet den Ladestrom an die Wallbox. Aus: nur Beobachtung; die Karte zeigt den Strom, den es setzen würde, und es werden keine Befehle gesendet. Standard: aus.",
    charger_vehicle: "Das Auto an der Wallbox. Folgt von selbst den „Verbunden“-Sensoren der Autos; hier eines wählen, wenn die Erkennung falsch liegt. Eine Auswahl von Hand gilt, bis das Auto ausgesteckt wird. Standard: das erkannte Auto.",
    charger_limit_a: "Eine Obergrenze für den Ladestrom, die sich während des Ladens verschieben lässt. Ein niedrigerer Wert gilt sofort und der Plan der Günstigsten Stunden wird damit neu berechnet. Am Maximum der Wallbox begrenzt sie nichts. Sie wirkt nur mit eingeschalteter Omnibattery-Steuerung. Standard: das Maximum der Wallbox (keine Begrenzung).",
    charger_priority: "Wer den Solarüberschuss in den Solarmodi zuerst bekommt. Auto zuerst: das Auto nimmt ihn und die Batterie den Rest. Batterie zuerst: die Batterie lädt vor dem Auto. Batterie bis X %: unter diesem SOC Batterie zuerst, darüber Auto zuerst. Der Tag der wöchentlichen Vollladung erzwingt Batterie zuerst; eine gefährdete Abfahrt erzwingt Auto zuerst. Standard: Batterie zuerst.",
    charger_battery_until_pct: "Gilt mit der Priorität „Batterie bis X %“: der Batterie-SOC, ab dem der Überschuss ans Auto statt an die Batterie geht (2 % Hysterese). Standard: 80 %.",
    charger_target_kwh: "Zu ladende Energie, gezählt vom Einstecken bis zum Ausstecken. Das Laden stoppt, sobald sie erreicht ist, in jedem Modus. 0 = kein Ziel: das Auto lädt, bis es voll ist, und Günstigste Stunden reserviert nichts und lädt nicht. Sind SOC-Sensor und Kapazität des Autos eingerichtet, gilt stattdessen der Ziel-SOC. Standard: 0 kWh (kein Ziel).",
    charger_target_soc: "SOC dieses Autos, bei dem das Laden stoppt, in jedem Modus. Gilt nur, solange dieses Auto am Ladegerät erkannt ist. Standard: 80 %.",
    charger_target_soc_2: "SOC dieses Autos, bei dem das Laden stoppt, in jedem Modus. Gilt nur, solange dieses Auto am Ladegerät erkannt ist. Standard: 80 %.",
    charger_target_soc_3: "SOC dieses Autos, bei dem das Laden stoppt, in jedem Modus. Gilt nur, solange dieses Auto am Ladegerät erkannt ist. Standard: 80 %.",
    charger_next_departure: "Wann das Auto bereit sein muss. Ersetzt einmalig die wöchentliche Abfahrtszeit; zum Ändern auf den Wert klicken. Günstigste Stunden und Abfahrt garantieren planen bis zu dieser Zeit. Ganz ohne Abfahrt plant Günstigste Stunden bis zum nächsten 08:00. Standard: nicht gesetzt (es gelten die wöchentlichen Abfahrtszeiten).",
    charger_guarantee_departure: "Reserviert in den Solarmodi die günstigsten Netzstunden, die bis zur Abfahrt noch für das Ziel fehlen, wenn die Sonne nicht reicht. Braucht ein Ziel und eine Abfahrt. Standard: aus.",
    charger_keep_on_after_target: "Ein: ist das Ziel erreicht, bleibt das Ladegerät in jedem Modus eingeschaltet, mit dem höchsten Strom, den die Grenzen zulassen, damit das Auto heizen, kühlen oder zu Ende laden kann. Bei einem Ziel-SOC von 100 % bis zum Abstecken. Bei jedem anderen Ziel nur in den 60 Minuten vor der nächsten Abfahrt: Stelle im Auto dieselbe Ladegrenze ein, sonst lädt es in dieser Stunde weiter. Standard: aus.",
    charger_battery_supply: "Ein: die Hausbatterie darf das Auto laden, solange ihr SOC über der Hausreserve darunter liegt. Aus: die Batterie entlädt nie ins Auto. Standard: aus.",
    charger_home_reserve_soc: "Batterie-SOC, der dem Haus vorbehalten bleibt: die Batterie lädt das Auto nur darüber (2 % Hysterese). Gilt nur mit eingeschaltetem „Batterie darf das Auto laden“. Standard: 50 %.",
  },
  fr: {
    weekly_full_charge: "État de la charge complète de la semaine : inactive, en charge jusqu'à 100 %, terminée, ignorée (toutes les batteries ont atteint 100 % ces 3 derniers jours) ou désactivée. Les attributs indiquent le jour, le motif de fin et l'état de chaque batterie.",
    predictive_charging_active: "Actif tant qu'un créneau de charge prédictive charge. Les attributs montrent le plan : le bilan énergétique, les créneaux choisis et leurs prix, les échéances et le motif de la décision.",
    temp_charge_limit: "Activé : « Limite de charge par température » s'applique et ses réglages ci-dessous s'affichent. Par défaut : désactivé.",
    capacity_protection: "Activé : « Réserve pour écrêtement de pointe » s'applique et ses réglages ci-dessous s'affichent. Par défaut : désactivé.",
    system_power_limits: "Activé : « Limites de puissance du système » s'applique et ses réglages ci-dessous s'affichent. Par défaut : désactivé.",
    hourly_balance: "Activé : « Bilan horaire » s'applique et ses réglages ci-dessous s'affichent. Par défaut : désactivé.",
    charge_delay: "Activé : « Délai de charge » s'applique et ses réglages ci-dessous s'affichent. Par défaut : désactivé.",
    no_pd_mode: "Activé : « Suivi direct sans PD » s'applique et ses réglages ci-dessous s'affichent. Pendant ce temps, les réglages du PD sont masqués. Par défaut : désactivé.",
    offgrid_mode: "Activé : pas de réseau. La régulation lit le compteur hors réseau, aucune importation ni exportation n'est comptée et la Charge Prédictive est en pause ; désactivé : le compteur réseau principal. Par défaut : désactivé.",
    manual_mode: "Activé : « Mode manuel » s'applique. Par défaut : désactivé.",
    weekly_full_charge_delay: "Uniquement avec le délai de charge activé (affiché seulement alors). Activé : la charge complète hebdomadaire attend, comme toute autre charge, que le délai de charge se libère. Désactivé : elle ignore le délai et charge tout de suite. Par défaut : désactivé.",
    predictive_charging: "Planifie la charge réseau à l'avance à partir de la prévision solaire, du profil de consommation et, en tarification dynamique, des prix : elle charge dans les créneaux les moins chers qui couvrent ce que le soleil ne fournit pas. Désactivé : pas de charge réseau prédictive ; la batterie suit seulement la maison et le soleil. Par défaut : désactivé.",
    secPhaseProtection: "Interrupteur général de la protection de courant triphasé. Désactivé, les limites de phase sont ignorées et les sélecteurs de phase des batteries ne sont pas disponibles. Activé, une batterie sans phase reste hors de l'enveloppe et continue à fonctionner normalement en automatique.",
    three_phase_protection: "Active ou désactive l'enveloppe de protection de courant triphasé. Par défaut : désactivé.",
    battery_phase: "Phase AC physique (L1/L2/L3) à laquelle cette batterie est raccordée, Triphasé (L1 + L2 + L3) pour une batterie triphasée équilibrée, ou Non assignée hors du schéma de phases protégées. Une batterie sans phase est exclue de l'enveloppe triphasée et continue à fonctionner normalement en automatique.",
    secAppearance: "La couleur des boutons, des onglets, des éléments mis en avant et du graphique SOC de ce tableau de bord. Choisis l'une des six ou n'importe quelle couleur avec le dernier bouton. Omnibattery garde sa propre luminosité, pour que le texte reste lisible en mode sombre et clair. Les couleurs de l'énergie, comme batterie, solaire et réseau, ne changent pas, et l'anneau de charge reste vert, ambre ou rouge. Enregistré dans ce navigateur uniquement.",
    secManual: "Quand ACTIVÉ, le contrôle automatique (PD, charge prédictive, plages horaires, écrêtage des pics…) est mis en pause et chaque batterie est réglée à 0 W (repos). DÉSACTIVE-le pour reprendre le contrôle automatique.",
    secOffgridMeter: "Pour les installations avec un compteur séparé sur un circuit de secours. Activez-le quand c'est ce circuit que les batteries doivent couvrir, par exemple tant que la maison fonctionne sans réseau : la régulation et les statistiques de réseau et de consommation lisent alors ce compteur au lieu du principal. Désactivez-le pour revenir au compteur principal. Seul le compteur lu change : aucune sortie de secours (EPS) de batterie n'est activée, et une batterie qui alimente sa propre sortie de secours reste hors de la régulation.",
    vacation_mode: "Quand il est activé, l'apprentissage de la consommation du foyer et l'ancienne moyenne journalière sont suspendus. Les compteurs physiques, le graphique d'opération quotidienne et le contrôle des batteries continuent normalement. Les prévisions utilisent une charge de base constante calculée de 01:00 à 05:00 : une nuit est valide avec 3 heures de couverture et la médiane des trois dernières nuits valides au maximum est utilisée. Désactive-le pour reprendre l'apprentissage ; les données de vacances restent exclues du backfill Recorder. Par défaut : désactivé.",
    battery_manual_mode: "Lorsque cette option est activée, cette batterie passe une fois à 0 W et sort du contrôle automatique. Son mode et ses consignes manuels peuvent ensuite être choisis ; les autres batteries continuent en automatique. Les limites logicielles d'Omnibattery ne s'appliquent pas, mais les protections du BMS/driver restent actives. Le mode manuel global est indépendant.",
    secWeeklyFull: "Sélectionne le jour de la semaine où les batteries doivent se charger à 100% pour l'équilibrage des cellules. Une fois 100% atteint, le système revient à la limite de charge maximale configurée.",
    secSlots: "Définis quand et comment les batteries sont autorisées à fonctionner. Les cases contrôlent chaque direction, le SOC et la puissance. Le mode manuel force une puissance exacte en contournant l'algorithme PD.",
    secExcluded: "Configure des appareils avec une gestion spéciale : tu peux EXCLURE des appareils qui ne doivent PAS être alimentés par la batterie, ou AJOUTER des appareils qui DOIVENT être alimentés par la batterie même s'ils ne sont pas dans le capteur de consommation domestique.",
    secVacation: "Le Mode vacances suspend l'apprentissage de la consommation sans arrêter les mesures physiques ni le contrôle des batteries.",
    secCommon: "Ces paramètres sont partagés par le régulateur PD et le suivi direct sans PD ; les modifier affecte le mode actif.",
    secPrimary: "Pour les installations dont les batteries diffèrent : autre marque, autre modèle ou autre puissance, ou une batterie qu'Omnibattery ne fait que lire. Sert à choisir laquelle charge en premier, laquelle alimente la maison en premier et laquelle se décharge en dernier. La carte n'apparaît que si les batteries diffèrent ou si l'un de ces réglages n'est plus à sa valeur par défaut.",
    secPd: "Configure les paramètres avancés du contrôleur PD pour un réglage expert du comportement de charge/décharge des batteries. Ne modifie ces valeurs que si tu comprends la théorie du contrôle PID. Les valeurs par défaut conviennent à la plupart des installations.",
    charge_priority: "Quelle batterie se charge en premier. Celle que vous choisissez passe toujours devant, et les autres prennent ce qui reste dans leur plage efficace ; les jours de peu de soleil, elles peuvent ne pas se charger du tout. En automatique, la plus vide passe devant et elles se relaient : elle cède son tour dès qu’elle a 10 points d’avance sur une autre. Par défaut : automatique.",
    observed_charge_priority: "Qui charge en premier quand une batterie qu’Omnibattery ne fait que lire côtoie celles qu’il pilote. Sans priorité, l’excédent va à celle qui réagit la première. Non pilotée d’abord : les batteries pilotées lui cèdent leur charge et ne prennent que ce qu’elle laisse. Pilotées d’abord : elles prennent l’excédent et l’autre reçoit le reste. La moins chargée d’abord : le côté le plus vide passe devant, avec 5 points de marge. Ne concerne que la charge ; une batterie qui ne suit pas le compteur ne peut pas être amenée à céder. Par défaut : aucune priorité.",
    primary_battery: "Quelle batterie sert la maison en premier tant qu’une seule suffit. La décharge va normalement à la plus chargée ; une batterie principale passe devant. La charge suit la priorité de charge ci-dessus, si bien que les deux se rejoignent ensuite. Avec deux batteries, choisir l’autre dans Décharger en dernier revient au même, et la retient en plus jusqu’à ce que celle-ci approche de sa limite. Par défaut : automatique.",
    discharge_last_battery: "Quelle batterie se décharge après toutes les autres, par exemple une batterie de secours que l’on veut la plus pleine possible en cas de coupure ; avec la priorité de charge sur la même, elle charge aussi en premier. Un ordre, pas une réserve : elle entre quand la demande dépasse 95 % de ce que les autres peuvent fournir, prend alors sa part, et se décharge seule quand les autres sont à leur minimum. Si elle est aussi la batterie principale, la principale l’emporte. Par défaut : automatique.",
    primary_feedforward: "Commande à la batterie principale la grandeur réelle au lieu d’attendre un écart au compteur : la charge que les batteries doivent couvrir — consommation du foyer moins l’apport photovoltaïque et moins la sortie de chaque batterie — ou l’excédent qui demande à être stocké. Utile quand un second régulateur partage le compteur : un onduleur hybride en autoconsommation supprime l’écart avant que ce régulateur ne le voie, et l’autre batterie ne sert jamais. C’est un plancher, pas une consigne : la boucle peut toujours demander plus, et tout blocage garde le dernier mot. Sans nomination, c’est la batterie que l’ordre habituel aurait choisie, la plus chargée. Compare d’abord les attributs de l’interrupteur à ton compteur : ils affichent les chiffres dans les deux cas. Par défaut : désactivé.",
    secNoPd: "Quand ACTIVÉ, le régulateur PD est contourné et chaque batterie suit la consigne réseau 1:1 (brut, kp=1, sans intégral/dérivé/lissage/limite de variation). La bande morte, les puissances min. de charge/décharge, la temporisation relais et la puissance cible réseau ci-dessus restent utilisées. À n'utiliser que si le réglage PD ne parvient pas à dompter ton compteur ; PD est la valeur par défaut la plus sûre.",
    no_pd_command_delay: "Fenêtre de regroupement (debounce) pour le mode sans PD. Les mises à jour du capteur réseau arrivant dans cette fenêtre sont regroupées en une seule commande émise avec la dernière valeur, pour qu'un compteur rapide n'inonde pas le bus. 0 = agir à chaque événement (limité uniquement par l'intervalle min. de cycle PD). Plage : 0–3 s, pas 0,1. Par défaut : 0 s.",
    diagPredictive: "Charge les batteries depuis le réseau pendant les heures creuses lorsque la prévision solaire du jour est insuffisante.",
    smart_predischarge: "Protection anti-écrêtage en tarification dynamique : elle libère de la capacité avant que la production solaire prévue n'atteigne une fenêtre à prix négatif, tout en respectant les seuils de SOC, le contrôle de l'utilisateur et les limites de sécurité de la batterie. Par défaut : désactivé.",
    solar_off_negative_price: "À activer seulement si votre onduleur s'éteint complètement quand le prix d'injection est au niveau ou en dessous du seuil de prix d'injection négatif. Omnibattery n'attend alors aucune production solaire pendant ces heures et planifie la batterie sans elle. Laissez l'option désactivée si votre onduleur cesse seulement d'injecter : il alimente toujours la maison. Nécessite une prévision solaire par heures. Par défaut : désactivé.",
    predictive_charging_notifications: "Activé : les résultats du plan avec charge sont publiés comme notifications Home Assistant : charge réseau programmée, charge aux prix négatifs, plancher de SOC. Désactivé : aucune d'elles, et celles affichées sont écartées ; les plans et les diagnostics continuent et restent visibles ici. Les alarmes et défauts de batterie ne peuvent pas être mis en sourdine. Par défaut : activé.",
    notify_plan_info: "Activé : les résultats informatifs du plan sont publiés : pas de charge nécessaire, heures les moins chères, importer coûte moins cher. Désactivé : aucune d'elles, et celles affichées sont écartées. Par défaut : comme Plan avec charge.",
    notify_plan_warning: "Activé : les alertes du plan sont publiées : attente des prix, aucun créneau, mode sûr, reporté. Désactivé : aucune d'elles, et celles affichées sont écartées. Par défaut : comme Plan informatif.",
    notify_execution: "Activé : un avis est publié quand la charge prédictive démarre. Désactivé : aucun, et ceux affichés sont écartés. Par défaut : comme Plan avec charge.",
    notify_slot_confirmed: "Activé : un avis est publié quand la vérification avant un créneau de prix confirme qu'il reste nécessaire. Désactivé : aucun, et ceux affichés sont écartés. Par défaut : comme Charge démarrée.",
    notify_modes: "Activé : un avis est publié quand le mode manuel est activé. Désactivé : aucun, et ceux affichés sont écartés. Par défaut : activé.",
    notify_predictive_off: "Activé : un avis est publié quand la charge prédictive est désactivée. Désactivé : aucun, et ceux affichés sont écartés. Par défaut : comme Mode manuel.",
    notify_weekly_charge: "Activé : un avis est publié quand la charge complète hebdomadaire n'aura pas assez de soleil. Désactivé : aucun, et ceux affichés sont écartés. Par défaut : comme Mode manuel.",
    notify_ev_plan: "Activé : le plan de charge réseau de la voiture est publié quand il change : heures, prix, énergie et coût. Désactivé : aucun, et ceux affichés sont écartés. Par défaut : comme Plan avec charge.",
    negative_price_charging: "Charge depuis le réseau en tarification dynamique tant que le prix d'achat normalisé est négatif, même sans déficit énergétique prévu. La charge s'arrête au SOC maximal configuré de chaque batterie. Par défaut : désactivé.",
    negative_injection_threshold: "Prix d'injection au niveau ou en dessous duquel un créneau futur est protégé lorsque la production solaire prévue dépasse la consommation estimée du foyer. La comparaison est inclusive (<=). Solaire coupé à prix d'injection négatif l'utilise aussi. Par défaut : 0,00 {unit}.",
    predischarge_reserve_soc: "SOC le plus bas jusqu'auquel la pré-décharge peut descendre, en plus des seuils de SOC minimal et garanti de chaque batterie. 0 utilise uniquement ces seuils. Par défaut : 20 %.",
    high_price_sale: "Vend l'énergie stockée pendant les créneaux d'injection les mieux rémunérés. Surplus uniquement : vend seulement ce qui resterait dans la batterie au lever du soleil, si le solaire de demain la remplit et que le prix dépasse la valeur de cette recharge (nécessite une prévision solaire alimentant le tableau Énergie de HA, p. ex. Solcast ou Forecast.Solar). Surplus + arbitrage : vend aussi l'énergie dont la maison aura besoin plus tard, uniquement si elle peut être rachetée moins cher au réseau. Si vos prix d'injection sont connus, elle peut aussi acheter de l'énergie bon marché au réseau uniquement pour la revendre plus tard. Nécessite la tarification dynamique. En la baissant, toute injection en cours s'arrête au cycle suivant. Par défaut : désactivée.",
    surplus_price_hold: "Laisse le surplus solaire partir en injection au lieu de charger tant qu'une fenêtre d'injection nettement plus avantageuse reste à venir, puis absorbe l'objectif du jour pendant ces heures bon marché. Nécessite la tarification dynamique. Les seuils de SOC, le report de charge, les créneaux réseau bon marché, la charge à prix négatif, la pré-décharge intelligente, la charge complète hebdomadaire et le mode manuel sont prioritaires. Par défaut : désactivé.",
    surplus_hold_min_saving: "De combien le meilleur créneau restant doit être moins cher par kWh avant de retenir le surplus. C'est un écart de prix par kWh, le même quelle que soit la taille de la batterie : il n'est jamais multiplié par les kWh stockés. Évite les bascules sur des écarts de prix négligeables. Par défaut : 0,02 {unit}.",
    curtailment_status: "Diagnostic du plan en direct : fenêtres à risque, marge actuelle et requise, créneaux chers sélectionnés, objectifs et tout déficit ou motif de sécurité.",
    surplus_price_hold_status: "Actif tant que le surplus solaire est délibérément injecté au lieu d'être stocké, parce qu'une fenêtre d'injection plus avantageuse reste à venir. Les attributs indiquent l'objectif d'absorption du jour, les créneaux bon marché sélectionnés et le motif de libération.",
    high_price_discharge_status: "Actif tant que l'énergie stockée est délibérément injectée pendant une fenêtre de prix d'injection élevé, dimensionnée 1:1 sur un déficit domestique ultérieur rachetable moins cher. Les attributs indiquent le motif, la puissance cible, l'état du plan, la demande protégée, l'énergie utilisable, l'énergie totale allouée et les allocations par créneau.",
    discharge_reserve_status: "Actif tant que le plan de tarification dynamique retient la batterie dans ce créneau pour l'utiliser plus tard, à une heure plus chère : le réseau alimente la maison pendant ce temps. Les attributs indiquent le créneau retenu, la fin de la suite de créneaux retenus et le motif si la retenue a été levée (mode manuel, pré-décharge, écrêtage des pointes).",
    diagChargeDelay: "Retarde la charge des batteries jusqu'à ce que le bilan énergétique solaire l'indique nécessaire, en exportant l'excédent solaire vers le réseau entre-temps.",
    secHourly: "Suit l'import/export réseau par heure et ajuste automatiquement la consigne de la batterie pour atteindre un bilan énergétique net cible.\n\n⚠️ Utile uniquement en Espagne, dans le cadre du régime de compensation horaire des surplus (RD 244/2019), où le surplus injecté sur le réseau est réglé heure par heure. Sur les marchés avec tarif de rachat (feed-in) ou bilan net annuel, elle n'offre aucun avantage et peut entraîner une perte de revenus d'injection et des cycles de batterie inutiles.",
    diagPeak: "Si activé, lorsque le SOC de la batterie descend sous un seuil, la batterie garde sa charge restante pour les pointes : elle ne couvre plus la consommation ordinaire et ne couvre que la charge au-dessus de l'import réseau maximal.",
    secSysLimits: "Si activé, les deux curseurs ci-dessous plafonnent la puissance combinée de charge/décharge de toutes les batteries actives.",
    excluded_device_enabled: "Activé : Omnibattery traite cet appareil comme configuré, comme exclu (le capteur du foyer l'inclut et la batterie ne l'alimente pas) ou supplémentaire (le capteur du foyer ne le voit pas et la batterie le couvre) ; l'étiquette à côté du nom indique lequel. Désactivé : son traitement est suspendu et il compte comme consommation ordinaire du foyer. Par défaut : activé.",
    excluded_device_solar_surplus: "Activé : l'appareil peut consommer directement le surplus solaire, sans que la batterie tente de compenser. Recommandé pour les grosses charges comme les chargeurs de VE. Ses deux options ci-dessous s'affichent tant que ceci est activé. Par défaut : désactivé.",
    excluded_device_status: "Ce qu'Omnibattery fait de cet appareil en ce moment : exclu de la batterie, sur surplus solaire, couvert par la batterie (appareils supplémentaires), priorité (la batterie lui cède), inactif, en pause ou sans mesure de puissance. Les attributs indiquent sa puissance, l'ajustement appliqué et tout blocage de charge ou de décharge.",
    excluded_device_dynamic_power_control: "Pour les appareils qui ajustent leur demande à partir d'un compteur réseau. Nécessite Surplus solaire activé et un capteur d'activité / charge VE, qui demande la priorité avant l'apparition de puissance. Le surplus réellement restant peut encore charger la batterie. Par défaut : désactivé.",
    excluded_device_cover_home: "Activé (nécessite Surplus solaire activé et un capteur solaire) : la batterie couvre la consommation propre de la maison pendant que cet appareil fonctionne, et le réseau n'alimente que l'appareil. Désactivé : la batterie reste inactive tant que l'appareil est actif. Par défaut : désactivé.",
    excluded_device_exclusion_pct: "Quelle part de la demande de cet appareil reste exclue de la batterie. 100 % = totalement exclu (la batterie ne l'alimente jamais) ; des valeurs plus faibles laissent la batterie couvrir le reste (ex. 60 % → la batterie peut couvrir 40 %). Uniquement pour les appareils exclus dotés d'un capteur de puissance, les appareils supplémentaires ne l'affichent donc pas. Par défaut : 100 %.",
    weekly_full_charge_enabled: "Activé : les batteries se chargent à 100 % un jour par semaine (choisi ci-dessous) pour équilibrer les cellules, puis reviennent au SOC max configuré. Par défaut : désactivé.",
    price_discharge_control: "Activé : la batterie ne se décharge que tant que le prix actuel est au-dessus du plancher de prix de décharge ; sans plancher manuel, elle utilise le plafond de prix de charge, sinon le prix moyen du jour. Si les plages horaires limitent la décharge, les deux conditions doivent être remplies. Par défaut : désactivé.",
    reevaluate_dynamic_pricing: "Recalcule immédiatement le plan de charge prédictive du jour avec les derniers prix et la prévision solaire. Inutile après avoir modifié un réglage ici : cela replanifie de soi-même. Utilise-le après un changement hors d'Omnibattery (prévision solaire, source de prix, charges). En mode plage horaire, le bilan est recalculé au cycle suivant dans une fenêtre de charge.",
    hourly_balance_target_net_wh: "Énergie réseau nette cible par heure. 0 = neutre (pas d'import/export net). Positif = importer cette quantité ; négatif = exporter. Plage -2 à 2 kWh. Par défaut : 0 kWh.",
    hourly_balance_max_offset_w: "Ajustement de puissance maximal que le bilan horaire peut appliquer au point de consigne. Plus élevé = correction plus rapide mais plus agressive. Plage 100–5000 W. Par défaut : 1000 W.",
    hourly_balance_deadband_wh: "Bande morte d'énergie nette. Si l'écart de l'heure par rapport à la cible reste dans cette bande, aucune correction n'est appliquée. Plage 0–0,5 kWh. Par défaut : 0 kWh.",
    hourly_balance_hysteresis_w: "Variation minimale du décalage calculé avant de mettre à jour le point de consigne, pour éviter les oscillations. Plage 0–200 W. Par défaut : 15 W.",
    weekly_full_charge_day: "Jour où les batteries se chargent à 100 % quel que soit le SOC max configuré ; si le soleil ne suffit pas, la charge se termine la nuit suivante. Changer de jour replanifie aussitôt. Par défaut : dimanche.",
    pd_tuning_profile: "Presets PD en un clic, du plus doux au plus rapide. Règle Kp, Kd et le changement de puissance max. ensemble (la bande morte reste séparée). Bouger l'un de ces curseurs passe en Personnalisé. Plus doux = plus calme mais plus lent ; plus agressif = plus rapide mais peut dépasser. Par défaut : Équilibré.",
    system_pd_control_quality: "À quel point le PD tient la cible réseau. Stable = bon ; Oscillant = pompage (essaie un profil plus doux ou une bande morte plus large) ; Lent = trop lent (essaie un profil plus agressif) ; Limité par batterie = batterie pleine/vide, pas un problème de réglage. Attends 1-2 min après un changement.",
    pd_controller_kp: "Réactivité au déséquilibre réseau. Valeurs plus élevées = réponse plus rapide mais risque de dépassement. Plage : 0.1-2.0. Par défaut : 0,35.",
    pd_controller_kd: "Amortissement pour éviter les oscillations. Valeurs plus élevées = transitions plus douces mais stabilisation plus lente. Plage : 0.0-2.0. Par défaut : 0,3.",
    pd_controller_deadband: "Tolérance de puissance réseau autour de zéro. Évite les micro-ajustements face aux fluctuations mineures. Des valeurs plus élevées réduisent la sensibilité. Plage : 0-200W. Par défaut : 40 W.",
    pd_controller_max_power_change: "Changement maximal de puissance de batterie par cycle de contrôle (2,5s). Évite les commandes abruptes. Valeurs plus basses = plus doux mais plus lent. Plage : 100-2000W. Par défaut : 800 W.",
    pd_controller_direction_hysteresis: "Seuil de puissance requis pour basculer entre charge et décharge. Évite les changements de direction rapides. Plage : 0-200W. Par défaut : 60 W.",
    pd_min_charge_power: "Puissance minimale pour charger. En dessous de ce seuil, le contrôleur reste au repos au lieu de charger à faible puissance. 0 = désactivé. Par défaut : 0 W (désactivé).",
    pd_min_discharge_power: "Puissance minimale pour décharger. En dessous de ce seuil, le contrôleur reste au repos au lieu de décharger à faible puissance. 0 = désactivé. Par défaut : 0 W (désactivé).",
    pd_relay_cooldown: "Anti-claquement : une fois la batterie engagée, elle reste active au moins ce temps avant de revenir au repos, pour que le relais ne commute pas quand le réseau oscille au bord de la bande morte pendant la rampe solaire (lever/coucher). Pendant le maintien, elle fonctionne à la puissance min. de charge/décharge PD (ou 100 W si 0). Les grands déséquilibres l'ignorent. 0 = désactivé. Par défaut : 0 s (désactivé).",
    pd_min_cycle_interval: "Espacement minimal entre les cycles de contrôle déclenchés par événement. Les mises à jour du capteur réseau arrivant plus tôt sont ignorées, pour qu'un compteur rapide n'inonde pas les ponts Modbus lents (p. ex. Elfin EW11) de rafales d'écriture. La temporisation de sécurité de 2 s conserve aussi la dernière commande dans cette fenêtre (les protections agissent toujours immédiatement). 0 = désactivé. Par défaut : 1 s.",
    pd_target_grid_power: "Consigne de puissance réseau que le contrôleur régule. Positif = soutirage du réseau (la batterie charge), négatif = injection vers le réseau (la batterie décharge), 0 = net zéro. Une valeur positive charge depuis le réseau à n'importe quel prix : le Plafond de prix de charge ne la limite pas. La plage d'injection suit la puissance totale configurée de vos batteries, limitée par les limites de puissance système lorsqu'elles sont actives ; la plage de soutirage va jusqu'à votre puissance souscrite si elle est définie, car la maison consomme sur le même compteur. Par défaut : 0 W.",
    system_max_charge_power: "Plafond optionnel pour la puissance de charge combinée de toutes les batteries actives. 0 = désactivé ; les limites par batterie s'appliquent toujours. Par défaut : 0 W (désactivé).",
    system_max_discharge_power: "Plafond optionnel pour la puissance de décharge combinée de toutes les batteries actives. 0 = désactivé ; les limites par batterie s'appliquent toujours. Par défaut : 0 W (désactivé).",
    max_contracted_power: "Puissance maximale que vous souhaitez tirer du réseau, en watts : votre puissance souscrite (ICP) ou, avec un tarif à capacité, votre pointe mensuelle. La charge depuis le réseau reste en dessous, et la batterie couvre la maison au-delà. Par défaut : 7000 W.",
    grid_import_window_15min: "Activé : l'import réseau maximal limite la moyenne de chaque quart d'heure, comme le facturent les tarifs à capacité (Belgique). Une courte pointe est tolérée tant qu'il reste de la marge dans le quart d'heure, et après une pointe que la batterie n'a pas pu couvrir, l'import est réduit pour le reste du quart d'heure. Désactivé : il limite chaque instant, comme l'exige un disjoncteur. La charge depuis le réseau ne dépasse jamais l'import réseau maximal dans les deux cas. Votre capteur réseau doit être le compteur de facturation. Par défaut : désactivé (activé en Belgique).",
    predictive_safety_margin_pct: "Part de la prévision solaire sur laquelle le plan ne compte pas. Elle est retirée du solaire utilisé pour décider de charger, gardée comme espace supplémentaire avant les heures à prix négatif (dans la limite de ce que la batterie peut charger) et ajoutée à l'objectif de la rétention du surplus. 0 la désactive. L'espace avant les prix négatifs utilise 10 % tant qu'aucune valeur n'est fixée. Tant que vous n'en fixez pas, la marge suit celle apprise sur vos 7 derniers jours (l'écart entre la première prévision du jour et le soleil réel, 80e centile, jusqu'à 50 %), avec l'étiquette « mesuré ». Pour y revenir, touchez la valeur et choisissez « Utiliser la mesure ». Par défaut : apprise (10 % tant qu'il n'y a pas 7 jours).",
    min_soc_floor_enabled: "Interrupteur principal du SOC minimum garanti. Activé : la charge réseau respecte le SOC minimum réglé ci-dessous. Désactivé : le plancher est ignoré et la charge suit uniquement la prévision solaire. Par défaut : désactivé.",
    predictive_min_soc_floor: "Un plancher sur le SOC actuel, avec une bande d'hystérésis contre les redéclenchements : si une batterie descend en dessous, une charge réseau remonte tout le parc, même si le bilan énergétique n'indique aucun déficit. Un filet de sécurité contre les erreurs de prévision. Avec la Tarification dynamique, le plan amène les batteries à ce niveau au prochain lever du soleil, à cette bande près : il achète ce qui manque aux heures les moins chères d'ici là et ne décharge en dessous qu'aux heures plus chères que le rachat de cette énergie (avec un plafond manuel de prix de charge, au plafond). S'applique uniquement si SOC minimum garanti est activé. Par défaut : 20 %.",
    delay_safety_margin_min: "Heures avant le coucher du soleil auxquelles la charge doit être terminée. Des valeurs plus élevées débloquent la charge plus tôt. Par défaut : 1 h.",
    charge_delay_balance_deadband_kwh: "Tolérance sur le calcul du bilan énergétique. Le délai ne se débloque que lorsque batterie utilisable + prévision solaire est inférieure à la consommation attendue de plus que cette valeur. Des valeurs plus élevées maintiennent le délai plus longtemps les jours équilibrés ; 0 = débloquer au moindre déficit. Par défaut : 0,5 kWh.",
    delay_soc_setpoint_enabled: "Si activé, la batterie charge d'abord jusqu'au SOC cible avant que le délai de charge solaire ne retienne la charge. Par défaut : désactivé.",
    delay_soc_setpoint: "Le SOC que la batterie doit atteindre avant que le délai solaire ne s'active. Minimum : 5 points au-dessus du SOC minimal le plus élevé réglé sur vos batteries. Par défaut : 50 %.",
    capacity_protection_soc_threshold: "Lorsque le SOC moyen des batteries descend en dessous de cette valeur, la batterie ne couvre plus la consommation ordinaire et ne couvre que la charge au-dessus de l'import réseau maximal. Par défaut : 30 %.",
    secTempLimit: "Lorsque activé, la puissance de charge est réduite quand une batterie chauffe : pleine puissance à la limite de température ou en dessous, diminuant jusqu'au minimum sur la plage, puis remontant au refroidissement.",
    temp_charge_limit_c: "La charge fonctionne à pleine puissance à cette température ou en dessous ; au-dessus, la réduction commence. Par défaut : 40 °C.",
    temp_charge_limit_band_c: "Plage de température au-dessus de la limite sur laquelle la puissance de charge diminue jusqu'au minimum. Par défaut : 10 °C.",
    temp_charge_limit_floor_pct: "Puissance de charge à la limite plus la plage, en pourcentage du plafond de charge normal. 0 % arrête complètement la charge en cas de forte chaleur. Par défaut : 40 %.",
    temp_charge_limit_discharge: "Applique la même réduction liée à la température à la puissance de décharge. La décharge tolère mieux la chaleur, elle partage donc le seuil de charge par compromis ; surtout, elle maintient la décharge sous la coupure dure du BMS. Par défaut : désactivé.",
    temperature_charge_limit_status: "Actif tant qu'une batterie est assez chaude pour que sa puissance de charge soit réduite. Les attributs indiquent par batterie la puissance qu'elle peut prendre en pourcentage de la normale et sa température, ainsi que la batterie la plus chaude, la limite et la bande.",
    max_price_threshold_enabled: "Activé : la charge réseau utilise le plafond de prix de charge ci-dessous. Désactivé (automatique) : pas de plafond fixe ; les heures les moins chères sont choisies (avec la marge d'arbitrage, si définie). La valeur est conservée. Par défaut : désactivé (automatique).",
    discharge_price_threshold_enabled: "Activé : Décharger si prix élevé utilise le plancher ci-dessous. Désactivé (automatique) : utilise le plafond de prix de charge, sinon le prix moyen du jour. La valeur est conservée. Par défaut : désactivé (automatique).",
    max_price_threshold: "Plafond de charge pour la tarification dynamique : la batterie ne charge depuis le réseau que si le prix est à ce niveau ou en dessous. S'applique uniquement si son interrupteur manuel est activé ; l'activer sans valeur part du prix moyen du jour. Doit rester ≤ au plancher de prix de décharge. Par défaut : non défini (automatique).",
    discharge_price_threshold: "Plancher de décharge pour la tarification dynamique : avec Décharger si prix élevé activé, la batterie ne décharge que si le prix est au-dessus de ce niveau. S'applique uniquement si son interrupteur manuel est activé ; l'activer sans valeur part du prix moyen du jour. Doit rester ≥ au plafond de prix de charge. Par défaut : non défini (automatique).",
    min_arbitrage_margin: "Profit minimal par kWh exigé, en plus des pertes aller-retour, avant la charge réseau. À 0 ou vide, seules les pertes comptent : on ne charge pas une énergie qui coûte moins cher à importer au moment de l'utiliser. Si défini, le plafond suit l'écart du jour : la charge est ignorée lorsque les heures chères ne dépassent pas assez les heures creuses pour couvrir les pertes de conversion. La même marge joue dans l'autre sens : avec la vente à prix élevé active, une vente doit dépasser le prix de rachat ultérieur d'au moins autant. Par défaut : 0 (seules les pertes).",
    round_trip_efficiency: "Rendement aller-retour de la batterie (kWh sortis / kWh entrés), servant à valoriser l'énergie stockée pour la marge d'arbitrage et la vente à prix élevé. Des valeurs plus basses rendent le contrôle plus strict. Tant que vous ne fixez pas de valeur, le curseur affiche celle mesurée sur vos batteries, avec l'étiquette « mesuré ». Pour y revenir, touchez la valeur et choisissez « Utiliser la mesure ». Par défaut : mesuré (0,85 jusqu'à ce qu'une batterie ait 50 cycles).",
    // Car tab (EV_CONTROLS)
    charger_mode: "Comment la voiture charge. Arrêt : elle ne charge pas. Rapide : au courant le plus élevé que permettent les limites. Solaire : uniquement avec le surplus solaire. Solaire + minimum : toujours au moins le courant minimal de la borne, davantage avec du surplus. Heures les moins chères : pendant les heures les moins chères avant le prochain départ, autant que l'objectif en demande. Programmé : suit les créneaux programmés ; en dehors, elle est à l'arrêt. Par défaut : Arrêt.",
    charger_control_enabled: "Activé : Omnibattery envoie le courant de charge à la borne. Désactivé : surveillance seule ; la carte affiche le courant qu'il appliquerait et aucun ordre n'est envoyé. Par défaut : désactivé.",
    charger_vehicle: "La voiture sur la borne. Elle suit d'elle-même les capteurs « connectée » des voitures ; choisissez-en une ici si la détection se trompe. Un choix manuel dure jusqu'au débranchement de la voiture. Par défaut : la voiture détectée.",
    charger_limit_a: "Un plafond pour le courant de charge, modifiable pendant que la voiture charge. Une baisse s'applique aussitôt et le plan des Heures les moins chères est recalculé avec elle. Au maximum de la borne, il ne limite rien. Il n'agit qu'avec le Contrôle Omnibattery activé. Par défaut : le maximum de la borne (aucune limite).",
    charger_priority: "Qui reçoit d'abord le surplus solaire dans les modes solaires. Voiture d'abord : la voiture le prend et la batterie reçoit le reste. Batterie d'abord : la batterie charge avant la voiture. Batterie jusqu'à X % : batterie d'abord sous ce SOC, voiture d'abord au-dessus. Le jour de la charge complète hebdomadaire impose Batterie d'abord ; un départ menacé impose Voiture d'abord. Par défaut : Batterie d'abord.",
    charger_battery_until_pct: "Utilisé avec la priorité « Batterie jusqu'à X % » : le SOC de la batterie à partir duquel le surplus va à la voiture plutôt qu'à la batterie (hystérésis de 2 %). Par défaut : 80 %.",
    charger_target_kwh: "Énergie à ajouter, comptée du branchement au débranchement. La charge s'arrête quand elle est atteinte, dans tous les modes. 0 = aucun objectif : la voiture charge jusqu'à être pleine, et Heures les moins chères ne réserve rien et ne charge pas. Si le capteur de SOC et la capacité de la voiture sont configurés, le SOC cible est utilisé à la place. Par défaut : 0 kWh (aucun objectif).",
    charger_target_soc: "SOC de cette voiture auquel la charge s'arrête, dans tous les modes. Ne compte que lorsque cette voiture est celle identifiée sur la borne. Par défaut : 80 %.",
    charger_target_soc_2: "SOC de cette voiture auquel la charge s'arrête, dans tous les modes. Ne compte que lorsque cette voiture est celle identifiée sur la borne. Par défaut : 80 %.",
    charger_target_soc_3: "SOC de cette voiture auquel la charge s'arrête, dans tous les modes. Ne compte que lorsque cette voiture est celle identifiée sur la borne. Par défaut : 80 %.",
    charger_next_departure: "Quand la voiture doit être prête. Remplace une fois l'heure de départ hebdomadaire ; cliquez sur la valeur pour la modifier. Heures les moins chères et Garantir le départ planifient jusqu'à cette heure. Sans aucun départ, Heures les moins chères planifie jusqu'au prochain 08:00. Par défaut : non défini (les heures de départ hebdomadaires s'appliquent).",
    charger_guarantee_departure: "Dans les modes solaires, réserve les heures réseau les moins chères encore nécessaires pour atteindre l'objectif avant le départ quand le soleil ne suffit pas. Nécessite un objectif et un départ. Par défaut : désactivé.",
    charger_keep_on_after_target: "Activé : une fois l'objectif atteint, la borne reste active, dans tous les modes, avec le courant le plus élevé que les limites autorisent, pour que la voiture puisse chauffer, refroidir ou finir de charger. Avec un SOC cible de 100 %, jusqu'au débranchement. Avec tout autre objectif, seulement dans les 60 minutes avant le prochain départ : réglez la même limite de charge dans la voiture, sinon elle continue de charger pendant cette heure. Par défaut : désactivé.",
    charger_battery_supply: "Activé : la batterie de la maison peut alimenter la voiture tant que son SOC dépasse la réserve maison ci-dessous. Désactivé : la batterie ne se décharge jamais dans la voiture. Par défaut : désactivé.",
    charger_home_reserve_soc: "SOC de la batterie gardé pour la maison : la batterie n'alimente la voiture qu'au-dessus (hystérésis de 2 %). Ne s'applique qu'avec « La batterie peut alimenter la voiture » activé. Par défaut : 50 %.",
  },
  nl: {
    weekly_full_charge: "Status van de volledige lading van deze week: inactief, ladend tot 100 %, voltooid, overgeslagen (elke batterij bereikte 100 % in de laatste 3 dagen) of uitgeschakeld. De attributen tonen de dag, de reden van afronding en de status van elke batterij.",
    predictive_charging_active: "Aan zolang een voorspellend laadslot laadt. De attributen tonen het plan: de energiebalans, de gekozen slots met hun prijzen, de deadlines en de reden van de beslissing.",
    temp_charge_limit: "Aan: ‘Temperatuurbegrenzing laden’ geldt en de instellingen hieronder worden getoond. Standaard: uit.",
    capacity_protection: "Aan: ‘Reserve voor piekbegrenzing’ geldt en de instellingen hieronder worden getoond. Standaard: uit.",
    system_power_limits: "Aan: ‘Systeemvermogenslimieten’ geldt en de instellingen hieronder worden getoond. Standaard: uit.",
    hourly_balance: "Aan: ‘Uurbalans’ geldt en de instellingen hieronder worden getoond. Standaard: uit.",
    charge_delay: "Aan: ‘Laadvertraging’ geldt en de instellingen hieronder worden getoond. Standaard: uit.",
    no_pd_mode: "Aan: ‘Directe tracking zonder PD’ geldt en de instellingen hieronder worden getoond. De PD-instellingen zijn dan verborgen. Standaard: uit.",
    offgrid_mode: "Aan: geen net. De regeling leest de off-grid-meter, er wordt geen afname of teruglevering geteld en Voorspellend Laden pauzeert; uit: de hoofdnetmeter. Standaard: uit.",
    manual_mode: "Aan: ‘Handmatige modus’ geldt. Standaard: uit.",
    weekly_full_charge_delay: "Alleen met laadvertraging aan (alleen dan zichtbaar). Aan: de wekelijkse volledige lading wacht, zoals elke andere lading, tot de laadvertraging vrijgeeft. Uit: ze slaat de vertraging over en laadt meteen. Standaard: uit.",
    predictive_charging: "Plant het laden van het net vooruit op basis van de zonneprognose, het verbruiksprofiel en, bij dynamische prijzen, de prijzen: het laadt in de goedkoopste slots die dekken wat de zon tekortschiet. Uit: geen voorspellend laden van het net; de batterij volgt alleen het huis en de zon. Standaard: uit.",
    secPhaseProtection: "Hoofdschakelaar voor de driefasen-stroombeveiliging. UIT: fasegrenzen worden genegeerd en de fasekeuze van de batterijen is niet beschikbaar. AAN: een batterij zonder fase blijft buiten de beveiliging en werkt normaal automatisch verder.",
    three_phase_protection: "Schakelt de driefasen-stroombeveiliging in of uit. Standaard: uit.",
    battery_phase: "Fysieke AC-fase (L1/L2/L3) waarop deze batterij is aangesloten, Driefasig (L1 + L2 + L3) voor een gebalanceerde driefasige batterij, of Niet toegewezen buiten het beschermde faseschema. Een batterij zonder fase valt buiten de driefasenbeveiliging en blijft normaal automatisch werken.",
    secAppearance: "De kleur van knoppen, tabbladen, accenten en de SOC-grafiek in dit dashboard. Kies een van de zes, of elke andere kleur met de laatste knop. Omnibattery houdt zijn eigen helderheid aan, zodat tekst leesbaar blijft in donker en licht. Energiekleuren zoals batterij, zon en net veranderen niet, en de laadring blijft groen, oranje of rood. Wordt alleen in deze browser bewaard.",
    secManual: "Wanneer AAN, wordt de automatische regeling (PD, voorspellend laden, tijdvensters, piekafvlakking…) gepauzeerd en wordt elke batterij op 0 W (rust) gezet. Zet UIT om de automatische regeling te hervatten.",
    secOffgridMeter: "Voor installaties met een aparte meter op een noodstroomcircuit. Zet het aan wanneer de batterijen dat circuit moeten dekken, bijvoorbeeld zolang het huis zonder net draait: de regeling en de net- en verbruiksstatistieken lezen dan die meter in plaats van de hoofdmeter. Zet het uit om terug te gaan naar de hoofdmeter. Alleen de gelezen meter verandert: er wordt geen noodstroomuitgang (EPS) van een batterij ingeschakeld, en een batterij die haar eigen noodstroomuitgang voedt, blijft buiten de regeling.",
    vacation_mode: "Wanneer aan, worden het leren van het huishoudverbruik en het oude daggemiddelde gepauzeerd. Fysieke verbruiksmeters, de dagelijkse werkinggrafiek en de batterijregeling blijven normaal werken. Prognoses gebruiken een constante basislast uit 01:00–05:00: een nacht is geldig vanaf 3 uur dekking en de mediaan van maximaal de laatste drie geldige nachten wordt gebruikt. Zet uit om het leren te hervatten; vakantiegegevens blijven uitgesloten van Recorder-backfill. Standaard: uit.",
    battery_manual_mode: "Als deze optie AAN staat, wordt deze batterij eenmalig op 0 W gezet en uit de automatische regeling gehaald. De handmatige modus en setpoints kunnen daarna worden gekozen; andere batterijen blijven automatisch werken. Softwarelimieten van Omnibattery gelden niet, maar de eigen BMS-/driverbeveiliging wel. De globale handmatige modus staat hier los van.",
    secWeeklyFull: "Selecteer de dag van de week waarop de batterijen tot 100% moeten laden voor celbalancering. Na het bereiken van 100% keert het systeem terug naar de geconfigureerde maximale laadlimiet.",
    secSlots: "Bepaal wanneer en hoe de batterijen mogen werken. De vinkjes regelen elke richting, SOC en vermogen. De handmatige modus forceert een exact vermogen en omzeilt het PD-algoritme.",
    secExcluded: "Configureer apparaten met speciaal beheer: je kunt apparaten UITSLUITEN die NIET door de batterij gevoed mogen worden, of apparaten TOEVOEGEN die WEL door de batterij gevoed moeten worden, ook al staan ze niet in de huisverbruikssensor.",
    secVacation: "Vakantiemodus pauzeert het leren van huishoudverbruik zonder fysieke meting of batterijregeling te stoppen.",
    secCommon: "Deze parameters worden gedeeld door de PD-regelaar en directe tracking zonder PD; wijzigingen beïnvloeden de actieve modus.",
    secPrimary: "Voor installaties met verschillende batterijen: een ander merk, model of vermogen, of een batterij die Omnibattery alleen uitleest. Hier kies je welke batterij eerst laadt, welke het huis eerst bedient en welke als laatste ontlaadt. De kaart verschijnt alleen als de batterijen verschillen of als een van deze instellingen niet meer op de standaardwaarde staat.",
    secPd: "Configureer geavanceerde PD-regelaarparameters voor het expert-afstemmen van het laad-/ontlaadgedrag. Wijzig deze alleen als je de PID-regeltheorie begrijpt. De standaardwaarden werken goed voor de meeste installaties.",
    charge_priority: "Welke batterij het eerst laadt. De gekozen batterij gaat altijd voor, en de andere nemen binnen hun efficiënte bereik wat overblijft; op dagen met weinig zon laden ze soms helemaal niet. Op automatisch gaat de leegste voor en wisselen ze elkaar af: ze geeft de beurt door zodra ze 10 punten voorligt op een andere. Standaard: automatisch.",
    observed_charge_priority: "Wie het eerst laadt wanneer een batterij die Omnibattery alleen uitleest naast de aangestuurde staat. Zonder prioriteit gaat het overschot naar wie het eerst reageert. Niet-aangestuurde eerst: de aangestuurde batterijen staan hun lading af en nemen alleen wat de andere overlaat. Aangestuurde eerst: zij nemen het overschot en de andere krijgt de rest. Laagste laadtoestand eerst: de leegste kant gaat voor, met 5 punten marge. Geldt alleen voor laden; een batterij die de meter niet volgt, kan niet tot wijken worden gebracht. Standaard: geen prioriteit.",
    primary_battery: "Welke batterij het huis het eerst bedient zolang er één volstaat. Ontladen gaat normaal naar de volste; een primaire batterij gaat daarvoor. Laden volgt de laadvolgorde hierboven, zodat beide daarna weer gelijk lopen. Bij twee batterijen doet het kiezen van de andere bij Als laatste ontladen hetzelfde, en houdt het die bovendien tegen tot deze bij haar limiet komt. Standaard: automatisch.",
    discharge_last_battery: "Welke batterij na alle andere ontlaadt, bijvoorbeeld een noodstroombatterij die bij een stroomuitval zo vol mogelijk moet zijn; met de laadvolgorde op dezelfde laadt ze bovendien eerst. Een volgorde, geen reserve: ze doet mee als de vraag boven 95 % komt van wat de andere kunnen leveren, neemt dan haar deel en ontlaadt alleen als de andere op hun minimum staan. Is ze ook de primaire batterij, dan gaat de primaire voor. Standaard: automatisch.",
    primary_feedforward: "Geeft de primaire batterij direct de werkelijke grootheid als setpoint, in plaats van te wachten op een afwijking op de meter: de belasting die de batterijen moeten dekken — huisverbruik minus wat de PV levert en minus de eigen afgifte van elke batterij — of het overschot dat opgeslagen wil worden. Nuttig wanneer een tweede regelaar dezelfde meter deelt: een hybride omvormer op zelfverbruik haalt de afwijking weg voordat deze regelaar hem ziet, en de andere batterij komt nooit aan bod. Het is een ondergrens, geen setpoint: de regeling mag altijd meer vragen, en elke blokkade houdt het laatste woord. Zonder keuze wordt de batterij aangesproken die de gewone volgorde toch al zou kiezen, de volste. Vergelijk eerst de attributen van de schakelaar met je meter: die tonen de cijfers hoe dan ook. Standaard: uit.",
    secNoPd: "Wanneer AAN wordt de PD-regelaar omzeild en volgt elke batterij het net-setpoint 1:1 (ruw, kp=1, zonder integraal/afgeleide/afvlakking/snelheidslimiet). De dode band, min. laad-/ontlaadvermogen, relais-wachttijd en doelnetvermogen hierboven blijven in gebruik. Gebruik dit alleen als PD-afstemming je meter niet kan temmen; PD is de veiligere standaard.",
    no_pd_command_delay: "Debounce-venster voor de No-PD-modus. Net-sensorupdates die binnen dit venster binnenkomen worden samengevoegd tot één commando met de laatste waarde, zodat een snelle meter de bus niet overspoelt. 0 = bij elke gebeurtenis handelen (alleen begrensd door het PD-min.-cyclusinterval). Bereik: 0–3 s, stap 0,1. Standaard: 0 s.",
    diagPredictive: "Laadt de batterijen uit het net tijdens daluren wanneer de zonneprognose van vandaag onvoldoende is.",
    smart_predischarge: "Anti-afschakelbescherming bij dynamische prijzen: maakt ruimte vrij voordat de voorspelde PV-opbrengst een venster met negatieve prijs bereikt, met behoud van de SOC-ondergrenzen, de controle van de gebruiker en de veiligheidsgrenzen van de batterij. Standaard: uit.",
    solar_off_negative_price: "Zet dit alleen aan als je omvormer helemaal uitschakelt zolang de terugleverprijs op of onder de drempel negatieve terugleverprijs ligt. Omnibattery verwacht in die uren dan geen zonne-opbrengst en plant de batterij zonder die zon. Laat het uit als je omvormer alleen stopt met terugleveren: hij voedt je huis nog steeds. Vereist een zonneprognose met uren. Standaard: uit.",
    predictive_charging_notifications: "Aan: de resultaten van het laadplan worden als Home Assistant-meldingen geplaatst: netladen gepland, laden bij negatieve prijzen, SOC-ondergrens. Uit: geen van deze, en meldingen die nu zichtbaar zijn worden gewist; plannen en diagnostiek blijven werken en hier zichtbaar. Batterijalarmen en storingen kunnen niet worden gedempt. Standaard: aan.",
    notify_plan_info: "Aan: informatieve planresultaten worden geplaatst: laden niet nodig, goedkoopste uren, importeren is goedkoper. Uit: geen van deze, en meldingen die nu zichtbaar zijn worden gewist. Standaard: zoals Laadplan.",
    notify_plan_warning: "Aan: planwaarschuwingen worden geplaatst: wachten op prijzen, geen slots, veilige modus, uitgesteld. Uit: geen van deze, en meldingen die nu zichtbaar zijn worden gewist. Standaard: zoals Plan-info.",
    notify_execution: "Aan: er wordt een melding geplaatst wanneer het voorspellend laden start. Uit: geen, en meldingen die nu zichtbaar zijn worden gewist. Standaard: zoals Laadplan.",
    notify_slot_confirmed: "Aan: er wordt een melding geplaatst wanneer de controle vóór een prijsslot bevestigt dat het nog nodig is. Uit: geen, en meldingen die nu zichtbaar zijn worden gewist. Standaard: zoals Laden gestart.",
    notify_modes: "Aan: er wordt een melding geplaatst wanneer de handmatige modus wordt ingeschakeld. Uit: geen, en meldingen die nu zichtbaar zijn worden gewist. Standaard: aan.",
    notify_predictive_off: "Aan: er wordt een melding geplaatst wanneer het voorspellend laden wordt uitgeschakeld. Uit: geen, en meldingen die nu zichtbaar zijn worden gewist. Standaard: zoals Handmatige modus.",
    notify_weekly_charge: "Aan: er wordt een melding geplaatst wanneer de wekelijkse volledige lading niet genoeg zon zal hebben. Uit: geen, en meldingen die nu zichtbaar zijn worden gewist. Standaard: zoals Handmatige modus.",
    notify_ev_plan: "Aan: het netlaadplan van de auto wordt geplaatst wanneer het verandert: uren, prijzen, energie en kosten. Uit: geen, en meldingen die nu zichtbaar zijn worden gewist. Standaard: zoals Laadplan.",
    negative_price_charging: "Laadt bij dynamische prijzen van het net zolang de genormaliseerde inkoopprijs negatief is, ook zonder voorspeld energietekort. Het laden stopt bij de ingestelde maximale SOC van elke batterij. Standaard: uit.",
    negative_injection_threshold: "Terugleverprijs op of onder welke een toekomstig slot wordt beschermd wanneer de voorspelde PV-opbrengst het geschatte huishoudverbruik overschrijdt. De vergelijking is inclusief (<=). Zonnepanelen uit bij negatieve terugleverprijs gebruikt hem ook. Standaard: 0,00 {unit}.",
    predischarge_reserve_soc: "Laagste SOC tot waar voorontladen mag gaan, bovenop de eigen minimale en gegarandeerde SOC-ondergrenzen van elke batterij. 0 gebruikt alleen die ondergrenzen. Standaard: 20 %.",
    high_price_sale: "Verkoopt opgeslagen energie in de best betaalde terugleveruren. Alleen overschot: verkoopt alleen wat bij zonsopgang nog in de batterij zou zitten, als de zon van morgen hem weer vult en de prijs hoger is dan de waarde van die herlading (vereist een zonnevoorspelling in het HA Energie-dashboard, bijv. Solcast of Forecast.Solar). Overschot + arbitrage: verkoopt ook energie die het huis later nodig heeft, alleen als die goedkoper van het net kan worden teruggekocht. Als je terugleverprijzen bekend zijn, kan er ook goedkope energie van het net worden gekocht, alleen om die later te verkopen. Vereist dynamische prijzen. Bij verlagen stopt lopende teruglevering in de volgende regelcyclus. Standaard: uit.",
    surplus_price_hold: "Laat PV-overschot terugleveren in plaats van laden zolang er nog een duidelijk gunstigere terugleverperiode in het vooruitzicht is, en absorbeert het dagdoel dan in die goedkope uren. Vereist dynamische prijzen. SOC-ondergrenzen, laaduitstel, goedkope netslots, laden bij negatieve prijzen, slim voorontladen, wekelijkse volledige lading en handbediening hebben voorrang. Standaard: uit.",
    surplus_hold_min_saving: "Hoeveel goedkoper per kWh het beste resterende slot moet zijn voordat overschot wordt vastgehouden. Een prijsverschil per kWh, gelijk voor elke batterijgrootte: het wordt nooit vermenigvuldigd met de opgeslagen kWh. Voorkomt schakelen op verwaarloosbare prijsverschillen. Standaard: 0,02 {unit}.",
    curtailment_status: "Live-diagnose van het plan: risicovensters, huidige en vereiste ruimte, geselecteerde dure slots, doelen en elk tekort of elke veiligheidsreden.",
    surplus_price_hold_status: "Aan zolang PV-overschot bewust wordt teruggeleverd in plaats van opgeslagen, omdat er nog een gunstigere terugleverperiode in het vooruitzicht is. De attributen tonen het absorptiedoel van de dag, de geselecteerde goedkope slots en de reden van vrijgave.",
    high_price_discharge_status: "Actief zolang opgeslagen energie bewust wordt teruggeleverd tijdens een venster met hoge terugleverprijs, gedimensioneerd 1:1 op een later huishoudtekort dat goedkoper kan worden teruggekocht. De attributen tonen de reden, het doelvermogen, de planstatus, de beschermde vraag, de bruikbare energie, de totaal toegewezen energie en de toewijzingen per slot.",
    discharge_reserve_status: "Aan zolang het plan voor dynamische prijzen de batterij in dit slot vasthoudt om ze later, op een duurder uur, te gebruiken: het net voedt het huis zolang. De attributen tonen het vastgehouden slot, wanneer de reeks vastgehouden slots eindigt en de reden als het vasthouden is opgeheven (handbediening, voorontladen, piekbescherming).",
    diagChargeDelay: "Stelt het laden van de batterijen uit totdat de zonne-energiebalans aangeeft dat het nodig is, en exporteert ondertussen het zonneoverschot naar het net.",
    secHourly: "Volgt netimport/-export per uur en past het batterij-setpoint automatisch aan om een gewenste netto-energiebalans te bereiken.\n\n⚠️ Alleen nuttig in Spanje, onder de regeling voor uurlijkse compensatie van overschotten (RD 244/2019), waarbij netoverschot per uur wordt verrekend. In markten met terugleververgoeding (feed-in) of jaarlijkse saldering biedt het geen voordeel en kan het leiden tot gemiste teruglever-inkomsten en onnodige batterijcycli.",
    diagPeak: "Indien ingeschakeld, bewaart de batterij als de SOC onder een drempel daalt haar resterende lading voor pieken: ze dekt het gewone verbruik niet meer en alleen de belasting boven de maximale netafname.",
    secSysLimits: "Indien ingeschakeld begrenzen de twee schuifregelaars hieronder het gecombineerde laad-/ontlaadvermogen van alle actieve batterijen.",
    excluded_device_enabled: "Aan: Omnibattery behandelt dit apparaat zoals ingesteld, als uitgesloten (de huissensor meet het en de batterij voedt het niet) of extra (de huissensor mist het en de batterij dekt het); het label naast de naam zegt welke. Uit: de behandeling is gepauzeerd en het telt als gewoon huisverbruik. Standaard: aan.",
    excluded_device_solar_surplus: "Aan: het apparaat mag direct zonne-overschot gebruiken, zonder dat de batterij probeert te compenseren. Aanbevolen voor grote verbruikers zoals EV-laders. De twee opties hieronder verschijnen zolang dit aan staat. Standaard: uit.",
    excluded_device_status: "Wat Omnibattery nu met dit apparaat doet: uitgesloten van de batterij, op zonne-overschot, gedekt door de batterij (extra apparaten), voorrang (de batterij wijkt), inactief, gepauzeerd of zonder vermogensmeting. De attributen tonen het vermogen, de toegepaste correctie en eventuele laad- of ontlaadblokkades.",
    excluded_device_dynamic_power_control: "Voor apparaten die hun vraag zelf via een netmeter regelen. Vereist Zonne-overschot aan en een activiteit-/EV-laadsensor, die voorrang vraagt voordat vermogen verschijnt. Echt resterend overschot kan de batterij nog steeds laden. Standaard: uit.",
    excluded_device_cover_home: "Aan (vereist Zonne-overschot aan en een zonnesensor): de batterij dekt het eigen huisverbruik terwijl dit apparaat draait, en het net voedt alleen het apparaat. Uit: de batterij blijft inactief zolang het apparaat actief is. Standaard: uit.",
    excluded_device_exclusion_pct: "Hoeveel van de vraag van dit apparaat buiten de batterij blijft. 100 % = volledig uitgesloten (de batterij voedt het nooit); lagere waarden laten de batterij de rest dekken (bv. 60 % → de batterij mag 40 % dekken). Alleen voor uitgesloten apparaten met een vermogenssensor, extra apparaten tonen het dus niet. Standaard: 100 %.",
    weekly_full_charge_enabled: "Aan: de batterijen laden één dag per week (hieronder gekozen) tot 100 % voor celbalancering en keren daarna terug naar de geconfigureerde max. SOC. Standaard: uit.",
    price_discharge_control: "Aan: de batterij ontlaadt alleen zolang de huidige prijs boven de ontlaadprijsondergrens ligt; zonder handmatige ondergrens geldt het laadprijsplafond, anders de gemiddelde prijs van vandaag. Als tijdslots het ontladen beperken, moeten beide voorwaarden gelden. Standaard: uit.",
    reevaluate_dynamic_pricing: "Herberekent nu meteen het voorspellende laadplan van vandaag met de meest recente prijzen en zonneprognose. Niet nodig na het wijzigen van een instelling hier: dat plant vanzelf opnieuw. Gebruik het na een wijziging buiten Omnibattery (zonneprognose, prijsbron, belastingen). In tijdslotmodus wordt de balans in de volgende cyclus binnen een laadvenster opnieuw berekend.",
    hourly_balance_target_net_wh: "Doel netto netenergie per uur. 0 = neutraal (geen netto import/export). Positief = zoveel importeren; negatief = exporteren. Bereik -2 tot 2 kWh. Standaard: 0 kWh.",
    hourly_balance_max_offset_w: "Maximale vermogensaanpassing die de uurbalans op het batterij-setpoint mag toepassen. Hoger = corrigeert sneller maar agressiever. Bereik 100–5000 W. Standaard: 1000 W.",
    hourly_balance_deadband_wh: "Dodeband netto-energie. Blijft de afwijking van het uur t.o.v. het doel binnen deze band, dan wordt geen correctie toegepast. Bereik 0–0,5 kWh. Standaard: 0 kWh.",
    hourly_balance_hysteresis_w: "Minimale wijziging in de berekende offset voordat het setpoint wordt bijgewerkt, om jitter te voorkomen. Bereik 0–200 W. Standaard: 15 W.",
    weekly_full_charge_day: "Dag waarop de batterijen tot 100 % laden, ongeacht de geconfigureerde max. SOC; schiet de zon tekort, dan eindigt de lading in de nacht erna. Een andere dag kiezen plant meteen opnieuw. Standaard: zondag.",
    pd_tuning_profile: "PD-presets met één klik, van zachtst naar snelst. Stelt Kp, Kd en max. vermogensverandering samen in (dode zone blijft apart). Een van die schuifregelaars verplaatsen schakelt naar Aangepast. Zachter = rustiger maar trager; agressiever = sneller maar kan doorschieten. Standaard: Gebalanceerd.",
    system_pd_control_quality: "Hoe goed de PD het netdoel vasthoudt. Stabiel = goed; Oscillerend = pendelen (gebruik een zachter profiel of grotere dode zone); Traag = te langzaam (gebruik een agressiever profiel); Batterijbegrensd = batterij vol/leeg, geen afstemprobleem. Wacht 1-2 min na een wijziging.",
    pd_controller_kp: "Reactievermogen op netonbalans. Hogere waarden = snellere reactie maar risico op doorschieten. Bereik: 0.1-2.0. Standaard: 0,35.",
    pd_controller_kd: "Demping om oscillatie te voorkomen. Hogere waarden = vloeiendere overgangen maar langzamere stabilisatie. Bereik: 0.0-2.0. Standaard: 0,3.",
    pd_controller_deadband: "Netvermogenstolerantie rond nul. Voorkomt micro-aanpassingen bij kleine fluctuaties. Hogere waarden verlagen de gevoeligheid. Bereik: 0-200W. Standaard: 40 W.",
    pd_controller_max_power_change: "Maximale batterijvermogensverandering per regelcyclus (2,5s). Voorkomt abrupte commando's. Lagere waarden = vloeiender maar trager. Bereik: 100-2000W. Standaard: 800 W.",
    pd_controller_direction_hysteresis: "Vermogensdrempel die nodig is om te wisselen tussen laden en ontladen. Voorkomt snelle richtingswisselingen. Bereik: 0-200W. Standaard: 60 W.",
    pd_min_charge_power: "Minimaal vermogen om te laden. Onder deze drempel blijft de regelaar in rust in plaats van met laag vermogen te laden. 0 = uitgeschakeld. Standaard: 0 W (uit).",
    pd_min_discharge_power: "Minimaal vermogen om te ontladen. Onder deze drempel blijft de regelaar in rust in plaats van met laag vermogen te ontladen. 0 = uitgeschakeld. Standaard: 0 W (uit).",
    pd_relay_cooldown: "Anti-klapperen: zodra de batterij inschakelt, blijft hij minstens deze tijd actief voordat hij naar rust terugkeert, zodat het relais niet schakelt wanneer het net tijdens de zonne-ramp (op-/ondergang) op de rand van de dode band schommelt. Tijdens het vasthouden draait hij op het PD min. laad-/ontlaadvermogen (of 100 W bij 0). Grote onbalans omzeilt het. 0 = uitgeschakeld. Standaard: 0 s (uit).",
    pd_min_cycle_interval: "Minimale tussenruimte tussen gebeurtenisgestuurde regelcycli. Net-sensorupdates die eerder binnenkomen worden genegeerd, zodat een snelle meter trage Modbus-bridges (bijv. Elfin EW11) niet overspoelt met schrijfbursts. Ook de 2 s-veiligheidstimer houdt binnen dit venster het laatste commando aan (beveiligingen grijpen nog steeds direct in). 0 = uitgeschakeld. Standaard: 1 s.",
    pd_target_grid_power: "Netvermogen-setpoint waarop de regelaar regelt. Positief = afname van het net (batterij laadt), negatief = teruglevering aan het net (batterij ontlaadt), 0 = netto nul. Een positieve waarde laadt tegen elke prijs van het net: het Laadprijsplafond begrenst dit niet. Het terugleverbereik volgt het totaal geconfigureerde batterijvermogen, begrensd door de systeemvermogenslimieten wanneer die actief zijn; het afnamebereik loopt tot je gecontracteerd vermogen als dat is ingesteld, omdat het huis via dezelfde meter afneemt. Standaard: 0 W.",
    system_max_charge_power: "Optionele begrenzing voor het gecombineerde laadvermogen van alle actieve batterijen. 0 = uitgeschakeld; limieten per batterij blijven gelden. Standaard: 0 W (uit).",
    system_max_discharge_power: "Optionele begrenzing voor het gecombineerde ontlaadvermogen van alle actieve batterijen. 0 = uitgeschakeld; limieten per batterij blijven gelden. Standaard: 0 W (uit).",
    max_contracted_power: "Maximaal vermogen dat u uit het net wilt afnemen, in watt: uw gecontracteerde vermogen (ICP) of, met een capaciteitstarief, uw maandpiek. Laden vanaf het net blijft eronder en de batterij dekt het huis erboven. Standaard: 7000 W.",
    grid_import_window_15min: "Aan: de maximale netafname beperkt het gemiddelde van elk kwartier, zoals capaciteitstarieven factureren (België). Een korte piek wordt doorgelaten zolang het kwartier nog ruimte heeft, en na een piek die de batterij niet kon dekken wordt de afname de rest van het kwartier verlaagd. Uit: het beperkt elk moment, zoals een automaat vereist. Laden vanaf het net komt in beide gevallen nooit boven de maximale netafname. Uw netsensor moet de factuurmeter zijn. Standaard: uit (aan in België).",
    predictive_safety_margin_pct: "Deel van de zonneprognose waar het plan niet op rekent. Het gaat af van de zon voor de laadbeslissing, wordt vóór uren met negatieve prijs als extra ruimte vrijgehouden (voor zover de batterij het kan laden) en telt op bij het doel van de prijsrem. 0 schakelt het uit. De ruimte vóór negatieve prijzen gebruikt 10 % zolang er geen waarde is ingesteld. Zolang je er geen instelt, volgt de marge de waarde die uit je laatste 7 dagen is geleerd (hoeveel de eerste dagprognose achterbleef bij de echte zon, 80e percentiel, tot 50 %), met het label “gemeten”. Om daarnaar terug te gaan: tik op de waarde en kies “Gemeten waarde gebruiken”. Standaard: geleerd (10 % tot er 7 dagen zijn).",
    min_soc_floor_enabled: "Hoofdschakelaar voor de gegarandeerde minimale SOC. Aan: het laden van het net houdt de hieronder ingestelde min. SOC aan. Uit: de ondergrens wordt genegeerd en het laden volgt alleen de zonneprognose. Standaard: uit.",
    predictive_min_soc_floor: "Een ondergrens op de huidige SOC, met een hysteresebandje tegen opnieuw afgaan: zakt een batterij eronder, dan brengt een netlading het hele park weer omhoog, ook als de energiebalans geen tekort toont. Een vangnet tegen prognosefouten. Met Dynamische prijzen heeft het plan de batterijen er bij de volgende zonsopkomst op, binnen dat bandje: het koopt wat ontbreekt in de goedkoopste uren ervoor en ontlaadt er alleen onder in uren die duurder zijn dan die energie terugkopen (met een handmatig laadprijsplafond: tegen het plafond). Geldt alleen zolang Gegarandeerde min. SOC aan staat. Standaard: 20 %.",
    delay_safety_margin_min: "Uren voor zonsondergang waarop het laden voltooid moet zijn. Hogere waarden ontgrendelen het laden eerder. Standaard: 1 h.",
    charge_delay_balance_deadband_kwh: "Tolerantie op de energiebalanscontrole. De vertraging wordt alleen opgeheven wanneer bruikbare batterij + zonneprognose meer dan deze waarde onder het verwachte verbruik blijft. Hogere waarden houden de vertraging langer vast op evenwichtige dagen; 0 = ontgrendel bij elk tekort. Standaard: 0,5 kWh.",
    delay_soc_setpoint_enabled: "Indien aan, laadt de batterij eerst tot de doel-SOC voordat de zonnevertraging verder laden tegenhoudt. Standaard: uit.",
    delay_soc_setpoint: "De SOC die de batterij moet bereiken voordat de zonnevertraging ingaat. Minimum: 5 punten boven de hoogste minimale SOC die op je batterijen is ingesteld. Standaard: 50 %.",
    capacity_protection_soc_threshold: "Wanneer de gemiddelde batterij-SOC onder deze waarde daalt, dekt de batterij het gewone verbruik niet meer en alleen de belasting boven de maximale netafname. Standaard: 30 %.",
    secTempLimit: "Indien ingeschakeld wordt het laadvermogen verlaagd als een batterij warm wordt: vol vermogen op of onder de temperatuurlimiet, aflopend tot het minimum over de band en weer oplopend bij afkoelen.",
    temp_charge_limit_c: "Laden gebeurt op vol vermogen op of onder deze temperatuur; daarboven begint de terugregeling. Standaard: 40 °C.",
    temp_charge_limit_band_c: "Temperatuurbereik boven de limiet waarover het laadvermogen tot het minimum afbouwt. Standaard: 10 °C.",
    temp_charge_limit_floor_pct: "Laadvermogen op de limiet plus de band, als percentage van het normale laadplafond. 0 % stopt het laden volledig bij grote hitte. Standaard: 40 %.",
    temp_charge_limit_discharge: "Past dezelfde temperatuurterugregeling toe op het ontlaadvermogen. Ontladen verdraagt warmte beter, dus deelt het als compromis de laaddrempel; vooral houdt het het ontladen onder de harde BMS-uitschakeling. Standaard: uit.",
    temperature_charge_limit_status: "Aan zolang een batterij zo warm is dat haar laadvermogen wordt beperkt. De attributen tonen per batterij het toegestane vermogen als percentage van normaal en de temperatuur, plus de warmste batterij, de grens en de band.",
    max_price_threshold_enabled: "Aan: het laden van het net gebruikt het laadprijsplafond hieronder. Uit (automatisch): geen vast plafond; de goedkoopste uren worden gekozen (met de arbitragemarge, indien ingesteld). De waarde blijft bewaard. Standaard: uit (automatisch).",
    discharge_price_threshold_enabled: "Aan: Alleen ontladen bij hoge prijs gebruikt de ondergrens hieronder. Uit (automatisch): gebruikt het laadprijsplafond, anders de gemiddelde prijs van vandaag. De waarde blijft bewaard. Standaard: uit (automatisch).",
    max_price_threshold: "Laadplafond voor dynamische prijzen: de batterij laadt alleen van het net wanneer de prijs op of onder deze waarde ligt. Geldt alleen zolang de handmatige schakelaar aan staat; inschakelen zonder waarde begint bij de gemiddelde prijs van vandaag. Moet ≤ de ontlaadprijsondergrens blijven. Standaard: niet ingesteld (automatisch).",
    discharge_price_threshold: "Ontlaadondergrens voor dynamische prijzen: met Alleen ontladen bij hoge prijs aan ontlaadt de batterij alleen wanneer de prijs boven deze waarde ligt. Geldt alleen zolang de handmatige schakelaar aan staat; inschakelen zonder waarde begint bij de gemiddelde prijs van vandaag. Moet ≥ het laadprijsplafond blijven. Standaard: niet ingesteld (automatisch).",
    min_arbitrage_margin: "Minimale winst per kWh, bovenop de heen-en-terug-verliezen, die vereist is voordat er van het net geladen wordt. Bij 0 of leeg tellen alleen de verliezen: er wordt geen energie geladen die goedkoper is om te importeren op het moment van gebruik. Ingesteld laat het plafond de dagspreiding volgen: er wordt niet geladen wanneer de dure uren niet ver genoeg boven de goedkope liggen om de omzettingsverliezen terug te verdienen. Dezelfde marge werkt ook andersom: met verkoop bij hoge prijs aan moet een verkoop de latere terugkoopprijs met minstens dit bedrag overtreffen. Standaard: 0 (alleen de verliezen).",
    round_trip_efficiency: "Retourrendement van de batterij (kWh eruit / kWh erin), waarmee opgeslagen energie wordt gewaardeerd voor de arbitragemarge en de verkoop bij hoge prijs. Lagere waarden maken de controle strenger. Zolang je geen waarde instelt, toont de schuif de op je batterijen gemeten waarde, met het label “gemeten”. Om daarnaar terug te gaan: tik op de waarde en kies “Gemeten waarde gebruiken”. Standaard: gemeten (0,85 tot een batterij 50 cycli heeft).",
    // Car tab (EV_CONTROLS)
    charger_mode: "Hoe de auto laadt. Uit: hij laadt niet. Snel: met de hoogste stroom die de limieten toelaten. Zon: alleen met zonne-overschot. Zon + minimum: altijd minstens de minimumstroom van de lader, meer bij overschot. Goedkoopste uren: in de goedkoopste uren voor het volgende vertrek, zoveel als het doel vraagt. Gepland: volgt de geplande tijdvakken; daarbuiten staat hij uit. Standaard: Uit.",
    charger_control_enabled: "Aan: Omnibattery stuurt de laadstroom naar de lader. Uit: alleen meekijken; de kaart toont de stroom die het zou instellen en er worden geen opdrachten gestuurd. Standaard: uit.",
    charger_vehicle: "De auto aan de lader. Volgt vanzelf de ‘verbonden’-sensoren van de auto's; kies er hier een als de herkenning het mis heeft. Een handmatige keuze geldt tot de auto wordt losgekoppeld. Standaard: de herkende auto.",
    charger_limit_a: "Een bovengrens voor de laadstroom die je kunt verschuiven terwijl de auto laadt. Een lagere waarde geldt meteen en het plan van Goedkoopste uren wordt ermee herberekend. Op het maximum van de lader begrenst hij niets. Hij werkt alleen met Omnibattery-aansturing aan. Standaard: het maximum van de lader (geen limiet).",
    charger_priority: "Wie het zonne-overschot als eerste krijgt in de zonmodi. Auto eerst: de auto neemt het en de batterij krijgt de rest. Batterij eerst: de batterij laadt voor de auto. Batterij tot X %: onder die SOC batterij eerst, erboven auto eerst. De dag van de wekelijkse volledige lading dwingt Batterij eerst af; een vertrek in gevaar dwingt Auto eerst af. Standaard: Batterij eerst.",
    charger_battery_until_pct: "Geldt bij de prioriteit ‘Batterij tot X %’: de batterij-SOC vanaf waar het overschot naar de auto gaat in plaats van naar de batterij (2 % hysterese). Standaard: 80 %.",
    charger_target_kwh: "Toe te voegen energie, geteld van insteken tot uittrekken. Het laden stopt zodra die bereikt is, in elke modus. 0 = geen doel: de auto laadt tot hij vol is, en Goedkoopste uren reserveert niets en laadt niet. Zijn de SOC-sensor en de capaciteit van de auto ingesteld, dan geldt de doel-SOC. Standaard: 0 kWh (geen doel).",
    charger_target_soc: "SOC van deze auto waarbij het laden stopt, in elke modus. Telt alleen zolang deze auto de herkende auto aan de lader is. Standaard: 80 %.",
    charger_target_soc_2: "SOC van deze auto waarbij het laden stopt, in elke modus. Telt alleen zolang deze auto de herkende auto aan de lader is. Standaard: 80 %.",
    charger_target_soc_3: "SOC van deze auto waarbij het laden stopt, in elke modus. Telt alleen zolang deze auto de herkende auto aan de lader is. Standaard: 80 %.",
    charger_next_departure: "Wanneer de auto klaar moet zijn. Vervangt eenmalig de wekelijkse vertrektijd; klik op de waarde om hem te wijzigen. Goedkoopste uren en Vertrek garanderen plannen tot dit tijdstip. Zonder enig vertrek plant Goedkoopste uren tot de eerstvolgende 08:00. Standaard: niet ingesteld (de wekelijkse vertrektijden gelden).",
    charger_guarantee_departure: "Reserveert in de zonmodi de goedkoopste neturen die nog nodig zijn om het doel voor het vertrek te halen als de zon niet volstaat. Heeft een doel en een vertrek nodig. Standaard: uit.",
    charger_keep_on_after_target: "Aan: als het doel is bereikt, blijft de lader in elke modus aan, met de hoogste stroom die de limieten toelaten, zodat de auto kan voorverwarmen, koelen of het laden afmaken. Bij een doel-SOC van 100 % tot de auto wordt losgekoppeld. Bij elk ander doel alleen in de 60 minuten voor het volgende vertrek: stel in de auto dezelfde laadlimiet in, anders laadt hij dat uur door. Standaard: uit.",
    charger_battery_supply: "Aan: de thuisbatterij mag de auto laden zolang haar SOC boven de huisreserve hieronder ligt. Uit: de batterij ontlaadt nooit in de auto. Standaard: uit.",
    charger_home_reserve_soc: "Batterij-SOC die voor het huis bewaard blijft: de batterij laadt de auto alleen daarboven (2 % hysterese). Geldt alleen met ‘Batterij mag de auto laden’ aan. Standaard: 50 %.",
  },
};

class MarstekVenusPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    let accent = null;
    try { accent = localStorage.getItem("omnibattery:accent-hue"); } catch { /* storage blocked */ }
    // A preset's hue, or "#rrggbb" for a color of the user's own.
    this._accent = ACCENT_PRESETS.some(([hue]) => hue === accent) || /^#[0-9a-f]{6}$/i.test(accent || "")
      ? accent : ACCENT_PRESETS[0][0];
    this._hass = null;
    this._panelConfig = {};
    this._built = false;
    this._view = "resumen";
    this._arrangeMode = false; // Control tab: drag-to-reorder cards (sticky)
    this._r = {}; // dynamic node refs for patch-in-place
    this._edgeSig = {}; // per flow edge: last dot signature
    this._socSeries = []; // SOC % samples for the sparkline (history seed + live)
    this._dailyOperationSocHistory = Array(96).fill(null);
    this._dailyOperationSocHistoryDate = null;
    this._socLastPush = 0; // last live-append timestamp (s), to throttle pushes
    this._powerSeries = null; // { t:[...], solar/home/grid/battery:[...] } kW, 24h
    this._weekly = null; // { days:[..7], charge/discharge/import/export:[..7] } kWh
    this._histTimer = null;
    this._historyRefresh = null;
    this._historyStarted = false;
    this._dailyOperationGlobalListenersAttached = false;
    this._dailyOperationVisualViewport = null;
    this._onDailyOperationViewportChange = this._dismissDailyOperationFloatingTooltip.bind(this);
    // A link to another tab while the panel is already open.
    this._onAddressChange = () => {
      const view = this._hashView();
      if (view && view !== this._view) this._setView(view);
    };
  }

  // --- HA-injected properties ------------------------------------------------
  set hass(hass) {
    this._hass = hass;
    this._applyTheme();
    this._update();
    this._ensureHistoryStarted();
  }
  get hass() {
    return this._hass;
  }
  set panel(panel) {
    this._panelConfig = (panel && panel.config) || {};
    // Home Assistant may assign/refresh `panel` after `hass`. Recompute now so
    // payload-backed sources (notably excluded devices) do not remain hidden
    // until an unrelated entity state update happens to arrive.
    this._linkForecastRows();
    if (this._hass) this._update();
  }
  set narrow(v) {
    this._narrow = v;
  }
  set route(_v) { }

  connectedCallback() {
    this._injectFonts();
    this._update();
    this._attachDailyOperationGlobalListeners();
    this._ensureHistoryStarted();
    for (const ev of ["hashchange", "location-changed"]) window.addEventListener(ev, this._onAddressChange);
  }
  disconnectedCallback() {
    for (const ev of ["hashchange", "location-changed"]) window.removeEventListener(ev, this._onAddressChange);
    this._detachDailyOperationGlobalListeners();
    if (this._histTimer) clearInterval(this._histTimer);
    this._histTimer = null;
    this._historyStarted = false;
  }

  // --- config / theme --------------------------------------------------------
  _domain() {
    return this._panelConfig.domain || FALLBACK_DOMAIN;
  }
  _title() {
    return this._panelConfig.title || FALLBACK_TITLE;
  }
  _lang() {
    return (this._hass && this._hass.locale && this._hass.locale.language) || "es-ES";
  }
  /** Time zone selected in the HA user profile. `local` deliberately leaves
   *  Intl on the browser zone; `server` follows Home Assistant's configured
   *  IANA zone even when the browser or host runs in UTC. */
  _timeZone() {
    const locale = this._hass && this._hass.locale;
    if (!locale || locale.time_zone === "local") return undefined;
    return this._hass && this._hass.config && this._hass.config.time_zone;
  }
  /** Whether clocks should use AM/PM, following the HA profile preference. */
  _useAmPm() {
    const locale = this._hass && this._hass.locale;
    const preference = locale && locale.time_format;
    if (preference === "12") return true;
    if (preference === "24") return false;
    // HA's `language` setting follows the selected UI language, while
    // `system` deliberately asks Intl for the browser/OS default.
    const language = preference === "system" ? undefined : this._lang();
    return new Date("January 1, 2023 22:00:00")
      .toLocaleString(language)
      .includes("10");
  }
  _dateTimeOptions(options = {}) {
    let resolved = options;
    if (Object.prototype.hasOwnProperty.call(options, "hour")
        && options.hourCycle == null && options.hour12 == null) {
      resolved = { ...options, hourCycle: this._useAmPm() ? "h12" : "h23" };
    }
    const timeZone = this._timeZone();
    return timeZone ? { ...resolved, timeZone } : resolved;
  }
  /** Calendar fields for an instant in the time zone shown by Home Assistant. */
  _dateParts(epochMs = Date.now()) {
    const formatter = new Intl.DateTimeFormat("en-CA", this._dateTimeOptions({
      year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit",
      hourCycle: "h23",
    }));
    return Object.fromEntries(
      formatter.formatToParts(new Date(epochMs))
        .filter((part) => part.type !== "literal")
        .map((part) => [part.type, Number(part.value)])
    );
  }
  /** Convert a wall-clock midnight in an IANA zone to its real UTC instant. */
  _zonedMidnight(year, month, day) {
    const timeZone = this._timeZone();
    if (!timeZone) return new Date(year, month - 1, day).getTime();
    const targetAsUtc = Date.UTC(year, month - 1, day);
    const offsetAt = (epochMs) => {
      const p = this._dateParts(epochMs);
      return Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second) - epochMs;
    };
    let instant = targetAsUtc - offsetAt(targetAsUtc);
    // Re-evaluate at the candidate so transitions near the target use the
    // offset that actually applies to that local date.
    instant = targetAsUtc - offsetAt(instant);
    return instant;
  }
  /** Start of the selected HA calendar day, optionally shifted by N days. */
  _dayStartEpoch(offsetDays = 0, epochMs = Date.now()) {
    const p = this._dateParts(epochMs);
    const shifted = new Date(Date.UTC(p.year, p.month - 1, p.day + offsetDays));
    return this._zonedMidnight(
      shifted.getUTCFullYear(), shifted.getUTCMonth() + 1, shifted.getUTCDate()
    );
  }
  _localHour(epochMs = Date.now()) {
    return this._dateParts(epochMs).hour;
  }
  /** Two-letter UI language for i18n lookups ("es-ES" -> "es"). */
  _lang2() {
    return String(this._lang()).split("-")[0].toLowerCase();
  }
  /** Localized panel string by key. Falls back es/de/fr/nl -> en -> key.
   *  `vars` fills {name} placeholders. */
  _t(key, vars) {
    const dict = I18N[this._lang2()] || I18N.en;
    let s = dict[key] != null ? dict[key] : I18N.en[key] != null ? I18N.en[key] : key;
    if (vars) for (const k in vars) s = s.replace("{" + k + "}", vars[k]);
    return s;
  }
  /** Options-flow help text for a section tk or entity key. UI language, es/.. ->
   *  en fallback. "" when none. Bold markdown (**) stripped for plain tooltips.
   *  `{unit}` becomes the slider's own unit (€/kWh, CHF/kWh), so the default
   *  sentence reads like the slider. */
  _help(key, unit) {
    const dict = SYS_HELP[this._lang2()] || SYS_HELP.en;
    const s = dict[key] != null ? dict[key] : SYS_HELP.en[key];
    return s != null
      ? String(s).replace(/\*\*/g, "").replace("{unit}", unit || "/kWh")
      : "";
  }
  _applyTheme() {
    const dark = !this._hass || !this._hass.themes || this._hass.themes.darkMode !== false;
    this.setAttribute("data-theme", dark ? "dark" : "light");
    const { hue, chroma } = this._accent.startsWith("#")
      ? hexToHueChroma(this._accent) : { hue: this._accent, chroma: ACCENT_CHROMA };
    this.style.setProperty("--accent-h", String(hue));
    this.style.setProperty("--accent-c", String(chroma));
  }
  /** The fonts come with the integration. They go in the page's head: a shadow
   *  root ignores @font-face. */
  _injectFonts() {
    if (document.getElementById("mvem-fonts")) return;
    const face = (family, weight, file) =>
      `@font-face { font-family: "${family}"; font-weight: ${weight}; font-display: swap; ` +
      `src: url("${new URL(`fonts/${file}`, import.meta.url).href}") format("woff2"); }`;
    const style = document.createElement("style");
    style.id = "mvem-fonts";
    style.textContent =
      face("Manrope", "400 700", "manrope.woff2") +
      face("Space Grotesk", "500 700", "space-grotesk.woff2");
    document.head.appendChild(style);
  }

  // --- entity resolution -----------------------------------------------------
  /** Index this integration's entities by translation_key and by device. */
  _index() {
    const hass = this._hass;
    const domain = this._domain();
    const reg = hass.entities || {};
    const byKey = new Map(); // translation_key -> [entity_id]
    const byDevice = new Map(); // device_id -> [entity_id]

    for (const e of Object.values(reg)) {
      if (e.platform !== domain || e.hidden) continue;
      const tk = e.translation_key;
      if (tk) {
        if (!byKey.has(tk)) byKey.set(tk, []);
        byKey.get(tk).push(e.entity_id);
      }
      const dev = e.device_id || "_";
      if (!byDevice.has(dev)) byDevice.set(dev, []);
      byDevice.get(dev).push(e.entity_id);
    }
    return { byKey, byDevice };
  }

  _statesFor(byKey, key) {
    const ids = byKey.get(key) || [];
    return ids.map((id) => this._hass.states[id]).filter(Boolean);
  }
  _stateFor(byKey, key) {
    return this._statesFor(byKey, key)[0] || null;
  }
  /** First system/aggregate entity_id for a translation_key (for more-info). */
  _sysEntityId(key) {
    const { byKey } = this._index();
    return (byKey.get(key) || [])[0] || null;
  }
  /** Resolve the home consumption entity_id. Uses the panel config entity if it
   *  still exists in hass.states (survives entity renames that happen after the
   *  integration last loaded), otherwise falls back to the stable translation_key. */
  _homeEntityId(hass) {
    const cfgId = this._panelConfig.home_entity;
    if (cfgId && hass && hass.states[cfgId]) return cfgId;
    return this._sysEntityId(K.sysHomePower);
  }
  _num(stateObj) {
    if (!stateObj) return null;
    const n = Number(stateObj.state);
    return Number.isNaN(n) ? null : n;
  }
  _attrNum(attrs, key) {
    const value = attrs && attrs[key];
    if (value == null || value === "") return null;
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  }
  _energyKwh(stateObj) {
    const n = this._num(stateObj);
    if (n == null) return null;
    const unit = String((stateObj.attributes || {}).unit_of_measurement || "kWh").toLowerCase();
    return unit === "wh" ? n / 1000 : n;
  }
  /** Sum numeric states for a key across all batteries: one value per device.
   *  A device can expose two entities with the same translation_key (Anker:
   *  read-only hardware-cap sensor + soft-limit number for max charge /
   *  discharge power, #716). Those are the same limit, not two units; the
   *  effective ceiling is the lower of the two, as the coordinator applies. */
  _sum(byKey, key) {
    const reg = (this._hass && this._hass.entities) || {};
    const perDevice = new Map();
    for (const id of byKey.get(key) || []) {
      const n = this._num(this._hass.states[id]);
      if (n == null) continue;
      const dev = (reg[id] && reg[id].device_id) || id;
      const prev = perDevice.get(dev);
      perDevice.set(dev, prev == null ? n : Math.min(prev, n));
    }
    let total = null;
    for (const n of perDevice.values()) total = (total || 0) + n;
    return total;
  }
  /** Convert a power state to Watts regardless of W/kW unit. */
  _watts(stateObj) {
    const n = this._num(stateObj);
    if (n == null) return null;
    const u = (stateObj.attributes.unit_of_measurement || "").toLowerCase();
    return u === "kw" ? n * 1000 : n;
  }
  /** The backend decides per battery whether its aggregate solar value is a real
   *  PV source (battery_soc attribute `aggregate_solar`). Missing attribute (state
   *  not loaded yet) means do not trust it, so a derived value is never shown as PV. */
  _allowAggregateSolar(socObj) {
    return Boolean(socObj && socObj.attributes && socObj.attributes.aggregate_solar);
  }
  _excludedEnabled(device) {
    const live = device.enabled_entity ? this._hass.states[device.enabled_entity] : null;
    if (live && live.state === "on") return true;
    if (live && live.state === "off") return false;
    return device.enabled !== false;
  }
  /** Sum live power (W) of every enabled excluded device. Configuration comes
   *  from the panel payload so disabling a control entity cannot remove a load
   *  from the diagram. A loaded Enabled switch overrides the persisted value,
   *  preserving live toggles. */
  _excludedPowerW() {
    const hass = this._hass;
    let devices = this._panelConfig.excluded_devices;
    // Compatibility fallback for a cached/older panel registration payload.
    if (!Array.isArray(devices)) {
      const domain = this._domain();
      devices = Object.values(hass.entities || {})
        .filter((e) => e.platform === domain && e.translation_key === "excluded_device_enabled")
        .map((e) => hass.states[e.entity_id])
        .filter(Boolean)
        .map((state) => ({
          enabled: state.state === "on",
          power_sensor: (state.attributes || {}).power_sensor,
          included_in_consumption: (state.attributes || {}).included_in_consumption,
        }));
    }
    if (!devices.length) return null;
    let total = null;
    let included = 0; // portion the home sensor already counts (subtract from Home)
    let outside = 0; // chargers wired before the grid meter (add to Grid)
    // v2 scene splits EV chargers (is_ev_charger) from the other excluded loads
    let ev = null;
    let other = null;
    let hasEv = false;
    let evActive = false; // no-telemetry charger reporting "charging" on its state sensor
    for (const device of devices) {
      if (!this._excludedEnabled(device)) continue;
      const isEv = device.is_ev_charger === true;
      if (isEv) {
        hasEv = true;
        if (device.ev_charger_no_telemetry && this._activityOn(hass.states[device.activity_sensor])) evActive = true;
      }
      const sid = device.power_sensor;
      if (!sid) continue; // EV-no-telemetry has no power sensor
      const w = this._watts(hass.states[sid]);
      if (w == null) continue;
      total = (total || 0) + w;
      if (isEv) ev = (ev || 0) + w;
      else other = (other || 0) + w;
      // Only devices the home sensor already includes (included_in_consumption
      // !== false) may be subtracted from the Home node. "Additional" devices
      // are not in the home sensor, so subtracting them would wrongly drive
      // Home toward 0. Subtract the FULL draw: the excluded-devices node shows
      // the device's full demand, so Home must be total − D for the flow to
      // balance. The exclusion % only changes the supply mix (battery covers
      // more, shown as a larger Battery flow) — not the demand-node magnitudes.
      if (device.included_in_consumption !== false) included += w;
      if (device.outside_grid_meter === true) outside += w;
    }
    if (total == null && !hasEv) return null;
    return { total, included, outside, ev, other, hasEv, evActive };
  }
  /** Mirrors ExternalLoads._state_is_active: on/true/1 or a "charging" word. */
  _activityOn(stateObj) {
    if (!stateObj) return false;
    const v = String(stateObj.state).toLowerCase().trim();
    if (["on", "true", "1"].includes(v)) return true;
    return ["charg", "cargand", "carreg", "laden", "caricand", "carica", "ladd", "lading"].some((w) => v.includes(w));
  }

  // --- model builder ---------------------------------------------------------
  /** Build the single source-of-truth model (mirrors the prototype `s`/`agg`). */
  /** A home set up with no batteries: the backend reads the configured list. */
  _noBatteries() {
    return !!(this._panelConfig && this._panelConfig.no_batteries);
  }

  /** Resumen without batteries: no battery node or cable, column or energy row. */
  _hideBatteryParts(r) {
    const hide = (el) => { if (el) el.style.display = "none"; };
    hide(r.nBatt && r.nBatt.node);
    ((r.leads && r.leads.batt) || []).forEach(hide);
    ((r.flows && r.flows.batt) || []).forEach(hide);
    hide(r.socLeft);
    hide(r.dChRow);
    hide(r.dDisRow);
  }

  _model() {
    const { byKey, byDevice } = this._index();
    const hass = this._hass;

    // Per-battery list (one device per unit, excluding the "system" virtual one).
    const batteries = [];
    const offgridOn = (this._stateFor(byKey, K.offgridMode) || {}).state === "on";
    for (const [dev, ids] of byDevice) {
      const socObj = ids.map((id) => hass.states[id]).find((s) => {
        const e = hass.entities[s && s.entity_id];
        return e && e.translation_key === K.batterySoc;
      });
      if (!socObj) continue; // not a battery device
      const allowAggregateSolar = this._allowAggregateSolar(socObj);
      const get = (key) => {
        const id = ids.find((i) => {
          const e = hass.entities[i];
          return e && e.translation_key === key;
        });
        return id ? hass.states[id] : null;
      };
      const acW = this._watts(get(K.acPower));
      // Off-grid/backup AC output port (+ discharge). Battery can also discharge
      // through it to backup loads that the grid meter never sees.
      const acoW = this._watts(get(K.acOffgridPower));
      // DC-coupled PV: sum this unit's own MPPT inputs (W, >=0) when exposed.
      let mpptW = null;
      for (const mk of MPPT_KEYS) {
        const s = this._watts(get(mk));
        if (s != null) mpptW = (mpptW || 0) + s;
      }
      // Only per-MPPT PV is added to cell power. Anker Solarbank 4's ac_power is
      // the negated pack power, which already includes PV (#738).
      const cellMpptW = mpptW;
      // Some batteries (Anker Solarbank 4) publish only the aggregate DC PV
      // value. It uses the same canonical translation key as the Venus total,
      // so it can fill the per-battery model without inventing MPPT channels.
      if (allowAggregateSolar && mpptW == null) {
        const aggregateSolarW = this._watts(get(K.solarPower));
        if (aggregateSolarW != null) mpptW = Math.max(0, aggregateSolarW);
      }
      // Derive cell power from both AC ports (- charge / + discharge), negated to
      // the panel's + charge / - discharge convention. On DC-coupled-PV units the
      // PV charges the cells without crossing the AC port, so add this unit's DC PV to
      // recover the true cell power. ac_power is used instead of the battery_power
      // sensor, whose reported value is unreliable.
      // Zendure exposes no ac_power; fall back to its synthesised battery_power
      // sensor (already + charge / - discharge, MPPT-inclusive).
      const battPwrW = this._watts(get(K.batteryPower));
      // Off-grid output only draws from the cells in Backup Mode (grid down) or
      // in off-grid mode (a grid former charging from its island reports Charge);
      // with the grid present it's fed by passthrough, not the battery.
      const invBackup = /backup/i.test(this._sval(get(K.inverterState)) || "");
      const cellAcoW = invBackup || offgridOn ? acoW || 0 : 0;
      const powerW =
        acW != null ? -acW - cellAcoW + (cellMpptW || 0) : battPwrW;
      batteries.push({
        dev,
        soc: this._num(socObj),
        powerW,
        mpptW,
        stored: this._num(get(K.storedEnergy)),
        capacity: this._num(get(K.batteryTotalEnergy)),
        inverter: (get(K.inverterState) || {}).state || null,
      });
    }

    const nBat = batteries.length;
    const socList = batteries.map((b) => b.soc).filter((v) => v != null);
    const capList = batteries.map((b) => b.capacity).filter((v) => v != null);

    // ----- aggregates (prefer system sensors, else derive from batteries) -----
    const capacity =
      this._num(this._stateFor(byKey, K.sysCapacity)) ??
      (capList.length ? capList.reduce((a, b) => a + b, 0) : null);
    let soc = this._num(this._stateFor(byKey, K.sysSoc));
    if (soc == null && socList.length) {
      // capacity-weighted average when possible, else plain mean
      const wsum = batteries.reduce(
        (a, b) => (b.soc != null && b.capacity ? a + b.soc * b.capacity : a),
        0
      );
      const csum = batteries.reduce(
        (a, b) => (b.soc != null && b.capacity ? a + b.capacity : a),
        0
      );
      soc = csum ? wsum / csum : socList.reduce((a, b) => a + b, 0) / socList.length;
    }
    let stored = this._num(this._stateFor(byKey, K.sysStored));
    if (stored == null) {
      const s = this._sum(byKey, K.storedEnergy);
      stored = s != null ? s : capacity != null && soc != null ? (capacity * soc) / 100 : null;
    }
    const dailyCharge =
      this._num(this._stateFor(byKey, K.sysDailyCharge)) ?? this._sum(byKey, K.dailyCharge) ?? 0;
    const dailyDischarge =
      this._num(this._stateFor(byKey, K.sysDailyDischarge)) ??
      this._sum(byKey, K.dailyDischarge) ??
      0;

    // active / offline counts
    const activeNum = this._num(this._stateFor(byKey, K.activeBatteries));
    const active = activeNum != null ? activeNum : nBat;
    const nrObj = this._stateFor(byKey, K.nonResponsive);
    let offline = 0;
    if (nrObj) {
      const v = String(nrObj.state).trim().toLowerCase();
      if (v && v !== "none" && v !== "0" && v !== "unknown" && v !== "unavailable") {
        const n = Number(nrObj.state);
        offline = Number.isNaN(n) ? v.split(",").filter(Boolean).length : n;
      }
    }

    // ----- flow (kW) -----
    // battery net: prefer per-battery signed sum (+charge/-discharge), else system.
    let battW = null;
    const battSum = batteries.reduce(
      (a, b) => (b.powerW != null ? (a || 0) + b.powerW : a),
      null
    );
    if (battSum != null) battW = battSum;
    else {
      const c = this._num(this._stateFor(byKey, K.sysChargePower));
      const d = this._num(this._stateFor(byKey, K.sysDischargePower));
      if (c != null || d != null) battW = (c || 0) - (d || 0);
    }
    const battery = battW != null ? battW / 1000 : 0;

    // solar: solar_entity is already the complete production figure — the
    // system_solar_power aggregate (external + independent battery-reported DC PV),
    // or the external-only sensor on AC-derived systems. So use it directly; ΣMPPT is only
    // a fallback for before that aggregate sensor is readable, NOT an addition,
    // otherwise the DC-coupled share is double-counted on vA/vD (#407).
    let solarW = null;
    const solarObj = this._panelConfig.solar_entity
      ? hass.states[this._panelConfig.solar_entity]
      : null;
    const explicitSolarW = this._watts(solarObj);
    const mpptTotalW = batteries.reduce(
      (a, b) => (b.mpptW != null ? (a || 0) + b.mpptW : a),
      null
    );
    if (explicitSolarW != null) solarW = explicitSolarW;
    else if (mpptTotalW != null) solarW = mpptTotalW;
    const solar = solarW != null ? Math.max(0, solarW / 1000) : 0;
    const hasSolar = solarW != null;

    // grid from the configured net meter (+import / -export). Negate when the
    // meter is user-inverted so the panel matches the integration's convention.
    const gridObj = this._panelConfig.grid_entity
      ? hass.states[this._panelConfig.grid_entity]
      : null;
    const gridW = this._watts(gridObj);
    const gridSign = this._panelConfig.grid_inverted ? -1 : 1;
    let grid = gridW != null ? (gridW * gridSign) / 1000 : null;

    // home: explicit sensor (resolved dynamically so entity renames are transparent),
    // else derive  home = grid - battery + solar
    const homeObj = hass.states[this._homeEntityId(hass)] || null;
    const homeW = this._watts(homeObj);
    let home;
    if (homeW != null) home = homeW / 1000;
    else if (grid != null) home = Math.max(0, grid - battery + solar);
    else home = 0;

    // excluded devices: summed power of all enabled excluded loads (kW). null
    // when none expose a power sensor — the flow node is hidden in that case.
    const excludedW = this._excludedPowerW();
    const hasExcluded = excludedW != null && excludedW.total != null;
    const excluded = hasExcluded ? excludedW.total / 1000 : null;
    // v2 scene: EV chargers on their own cable, the rest on the excluded one
    const hasEv = excludedW != null && excludedW.hasEv;
    const ev = hasEv && excludedW.ev != null ? excludedW.ev / 1000 : null;
    const evActive = hasEv && excludedW.evActive;
    const exclOther = excludedW != null && excludedW.other != null ? excludedW.other / 1000 : null;

    // Subtract from the Home node only the excluded devices the home sensor
    // already counts (included_in_consumption). They are drawn as their own
    // node, so subtracting avoids double-counting. "Additional" devices are not
    // in the home sensor — subtracting them would wrongly drive Home to 0.
    if (hasExcluded) home = Math.max(0, home - excludedW.included / 1000);
    // A charger wired before the grid meter: the real grid flow is the meter's
    // reading plus the car. Added after Home, which the reading alone derives.
    if (grid != null && excludedW != null) grid += excludedW.outside / 1000;
    // What the house alone buys: Home leaves the car and the other excluded
    // loads out, so the import they take is not the house's.
    const homeImport = Math.max(
      0, (grid || 0) - (excludedW ? (excludedW.included + excludedW.outside) / 1000 : 0)
    );

    const netBalance = this._num(this._stateFor(byKey, K.netBalance));

    // total available power for the bar (sum of per-unit max limits, else heuristic)
    const maxCh = this._sum(byKey, K.maxChargePower);
    // Marstek exposes max_discharge_power; Zendure exposes inverse_max_power.
    // Each unit has only one of the two, so summing both keys is safe.
    const maxDis =
      (this._sum(byKey, K.maxDischargePower) || 0) +
      (this._sum(byKey, K.inverseMaxPower) || 0) || null;

    // ----- diagnostics -----
    // raw state object per diagnostic row, localized later via formatEntityState
    const diagStates = { [K.integration]: this._stateFor(byKey, K.integration) };
    for (const row of DIAG_ROWS) diagStates[row.key] = this._stateFor(byKey, row.key);
    const alarmObj = diagStates[K.sysAlarm];
    // The net-balance sensor exists whenever the feature was configured, also
    // while its switch is off; the switch tells the row which case it shows.
    const hbSwitch = this._stateFor(byKey, K.hourlyBalanceSwitch);
    const hourlyBalanceOff = hbSwitch != null && hbSwitch.state === "off";
    // Same for the on/off status rows: a row without a switch entity keeps
    // showing the entity's own state.
    const featureOff = {};
    for (const [rowKey, switchKey] of Object.entries(DIAG_ROW_SWITCH)) {
      const sw = this._stateFor(byKey, switchKey);
      featureOff[rowKey] = sw != null && sw.state === "off";
    }

    // exact daily solar/home/grid energy (kWh) from the backend accumulator sensors
    const dailySolar = this._num(this._stateFor(byKey, K.sysDailySolar));
    const dailyEv = this._num(this._stateFor(byKey, K.sysDailyEv));
    // The sensor counts the car; the row shows the house alone, like the energy
    // flow. A charger wired before the grid meter was never in it.
    // shortcut: one charger inside and one outside leaves the car in Home, the
    // sensor adds both up; split it per charger if someone has that wiring.
    const evInHome = (this._panelConfig.excluded_devices || []).every((d) =>
      d.is_ev_charger !== true || d.included_in_consumption !== false || !this._excludedEnabled(d));
    let dailyHome = this._num(this._stateFor(byKey, K.sysDailyHome));
    if (dailyHome != null && evInHome) dailyHome = Math.max(0, dailyHome - (dailyEv || 0));
    const dailyGridImport = this._num(this._stateFor(byKey, K.sysDailyGridImport));
    const dailyGridExport = this._num(this._stateFor(byKey, K.sysDailyGridExport));
    const profileObj = this._stateFor(byKey, K.consumptionProfile);
    const predictiveObj = this._stateFor(byKey, K.predictiveActive);
    const predictiveAttrs = predictiveObj && predictiveObj.attributes ? predictiveObj.attributes : {};
    const forecastInitial = this._attrNum(
      predictiveAttrs, "solar_forecast_initial_kwh"
    );
    const forecastRemaining = this._attrNum(
      predictiveAttrs, "remaining_solar_kwh"
    );
    const remainingEntity = this._panelConfig.solar_forecast_remaining_entity
      ? hass.states[this._panelConfig.solar_forecast_remaining_entity]
      : null;
    const solarRemaining = forecastRemaining ?? this._energyKwh(remainingEntity);
    const expectedConsumption =
      this._num(profileObj) ??
      this._attrNum(predictiveAttrs, "daily_avg_consumption_kwh");

    return {
      nBat,
      hasBattery: !this._noBatteries(),
      solar,
      hasSolar,
      home,
      homeImport,
      grid,
      battery,
      excluded,
      hasExcluded,
      hasEv,
      ev,
      evActive,
      exclOther,
      soc,
      capacity,
      stored,
      dailyCharge,
      dailyDischarge,
      dailySolar,
      dailyHome,
      dailyEv,
      dailyGridImport,
      dailyGridExport,
      forecastInitial,
      solarRemaining,
      expectedConsumption,
      active,
      offline,
      netBalance,
      maxCharge: maxCh,
      maxDischarge: maxDis,
      alarm: alarmObj ? alarmObj.state : null,
      diagStates,
      hourlyBalanceOff,
      featureOff,
    };
  }

  // --- formatting ------------------------------------------------------------
  _nf(n, d = 2) {
    if (n == null || Number.isNaN(n)) return "—";
    return Number(n).toLocaleString(this._lang(), {
      minimumFractionDigits: d,
      maximumFractionDigits: d,
    });
  }
  _fmtPower(w) {
    if (w == null || Number.isNaN(w)) return { v: "—", u: "" };
    const a = Math.abs(w);
    if (a < 1000) return { v: Math.round(w).toLocaleString(this._lang()), u: "W" };
    return { v: this._nf(w / 1000, 2), u: "kW" };
  }
  _clamp(x, a, b) {
    return Math.max(a, Math.min(b, x));
  }

  // --- update / render -------------------------------------------------------
  _update() {
    if (!this._hass || !this.isConnected) return;
    if (!this._built) {
      this._renderShell();
      this._built = true;
    }
    if (this._view === "resumen") this._patch(this._model());
    else if (this._view === "baterias") this._patchBatteries(this._batteryModel());
    else if (this._view === "control") this._patchControl();
    else if (this._view === "coche") this._patchCoche();
  }

  // ===== Coche view (managed EV chargers) ====================================
  /** Device ids of managed chargers, found by their status sensor. */
  _chargerDevices() {
    const reg = (this._hass && this._hass.entities) || {};
    const domain = this._domain();
    return [...new Set(Object.values(reg)
      .filter((e) => e.platform === domain && e.translation_key === "charger_status" && e.device_id)
      .map((e) => e.device_id))];
  }

  /** One entry per charger device: its live entity_ids by translation_key. */
  _chargerModel() {
    const hass = this._hass;
    const reg = hass.entities || {};
    return this._chargerDevices().map((dev) => {
      const ids = {};
      for (const e of Object.values(reg)) {
        if (e.device_id === dev && e.translation_key && hass.states[e.entity_id]) ids[e.translation_key] = e.entity_id;
      }
      const d = hass.devices && hass.devices[dev];
      return { dev, name: (d && (d.name_by_user || d.name)) || this._t("evCharger"), ids };
    });
  }

  /** Resumen hero, car column: the batteries' ring and power block for the
   *  car on the charger (the control status names it, or the last one there).
   *  With no car plugged in the ring stays empty: that SOC is not live. */
  _patchSocCar(r) {
    const hass = this._hass;
    const st = (tk) => r.c.ids[tk] && hass.states[r.c.ids[tk]];
    const num = (s) => Number(this._sval(s) ?? NaN);
    const fmt = (s) => (!this._sval(s) ? "—"
      : typeof hass.formatEntityState === "function" ? hass.formatEntityState(s) : s.state);
    const control = st("charger_control_status");
    const a = (control && control.attributes) || {};
    const plugged = this._sval(st("charger_vehicle_plugged")) === "on";
    const who = plugged ? a.last_vehicle : this._t("evUnplugged");
    r.title.textContent = this._t("tabCoche") + (who ? " · " + who : "");
    r.col.classList.toggle("unplugged", !plugged);

    const socId = (plugged && a.last_vehicle_soc_entity) || null;
    const soc = num(hass.states[socId]);
    const ok = !Number.isNaN(soc);
    r.fg.setAttribute("stroke-dashoffset", (r.circ * (1 - (ok ? this._clamp(soc, 0, 100) : 0) / 100)).toFixed(2));
    // unplugged: a dimmed car in place of a "—%" that reads as a missing value
    r.val.innerHTML = plugged ? (ok ? Math.round(soc) : "—") + "<span>%</span>"
      : `<ha-icon class="ring-nocar" icon="mdi:car-electric"></ha-icon>`;
    const col = this._socColor(ok ? soc : null);
    r.fg.setAttribute("stroke", col);
    r.fg.style.filter = `drop-shadow(0 0 8px ${col})`;
    const cap = Number(a.last_vehicle_capacity_kwh);
    r.sub.textContent = ok && cap > 0 ? `${this._nf((soc / 100) * cap, 1)} / ${this._nf(cap, 1)} kWh` : "";
    this._linkMoreInfo(r.ring, socId);

    const f = this._fmtPower(num(st("charger_power")));
    r.power.innerHTML = `${f.v}<span class="stat-unit"> ${f.u}</span>`;
    r.session.textContent = fmt(st("charger_session_energy"));
    // the bar: the charging current against the charger's maximum
    const limit = st("charger_limit_a");
    const share = num(st("charger_current")) / Number(limit && limit.attributes.max);
    r.bar.style.width = (share > 0 ? this._clamp(share * 100, 0, 100) : 0) + "%";
    r.bar.style.background = "var(--battery)";
    r.status.textContent = fmt(control);
  }

  /** The charging plan's rows (from the control-status sensor's `plan`). */
  _chargerPlanHtml(plan) {
    const esc = (v) => String(v).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
    if (!plan || !plan.quarters || !plan.quarters.length) {
      return `<div class="ev-plan-empty">${esc(this._t("evPlanEmpty"))}</div>`;
    }
    const hhmm = (iso) => new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    return plan.quarters.map((q) =>
      `<div class="ev-row"><span>${hhmm(q.start)}–${hhmm(q.end)}</span><b>${(q.power_w / 1000).toFixed(1)} kW · ${q.price}</b></div>`
    ).join("") + `<div class="ev-row"><span>${plan.energy_kwh} kWh · ${esc(this._t("evCost"))} ${plan.cost}</span>`
      + `<b>${plan.uncovered_kwh > 0 ? `${plan.uncovered_kwh} kWh ${esc(this._t("evUncovered"))}` : ""}</b></div>`
      + (plan.provisional ? `<div class="ev-plan-empty">${esc(this._t("evProvisional"))}</div>` : "");
  }

  _evSlotTimeMinutes(text) {
    const m = /^(\d{1,2}):(\d{2})(?::(\d{2}))?$/.exec(String(text || "").trim());
    if (!m) return null;
    const h = Number(m[1]), min = Number(m[2]), sec = m[3] ? Number(m[3]) : 0;
    if (h < 0 || h > 23 || min < 0 || min > 59 || sec < 0 || sec > 59) return null;
    return h * 60 + min;
  }

  _evSlotsOverlap(a, b) {
    const sa = this._evSlotTimeMinutes(a && a.start);
    const ea = this._evSlotTimeMinutes(a && a.end);
    const sb = this._evSlotTimeMinutes(b && b.start);
    const eb = this._evSlotTimeMinutes(b && b.end);
    if (sa == null || ea == null || sb == null || eb == null) return false;
    const daysA = new Set(Array.isArray(a.days) ? a.days : EV_WEEKDAYS);
    const daysB = new Set(Array.isArray(b.days) ? b.days : EV_WEEKDAYS);
    const inWin = (dayIdx, minOfDay, days, s, e) => {
      const today = EV_WEEKDAYS[dayIdx];
      const yesterday = EV_WEEKDAYS[(dayIdx + 6) % 7];
      return s <= e
        ? (days.has(today) && minOfDay >= s && minOfDay < e)
        : ((days.has(today) && minOfDay >= s) || (days.has(yesterday) && minOfDay < e));
    };
    for (let d = 0; d < 7; d++) {
      for (let m = 0; m < 1440; m++) {
        if (inWin(d, m, daysA, sa, ea) && inWin(d, m, daysB, sb, eb)) return true;
      }
    }
    return false;
  }

  _evSlotErrorText(code, fallback, minA, maxA) {
    if (code === "charger_slot_days_required") return this._t("evSlotErrDays");
    if (code === "incomplete_window") return this._t("evSlotErrTime");
    if (code === "overlapping_slots") return this._t("evSlotErrOverlap");
    if (code === "charger_too_many_slots") return this._t("evSlotErrMax", { max: EV_MAX_SLOTS });
    if (code === "charger_slot_limit_invalid") return this._t("evSlotErrLimit", { min: minA, max: maxA });
    if (code === "charger_slot_mode_invalid") return this._t("evSlotErrMode");
    return fallback || this._t("evSlotErrSave");
  }

  _evValidateSlots(slots, minA, maxA) {
    if (!Array.isArray(slots) || slots.length > EV_MAX_SLOTS) {
      return this._t("evSlotErrMax", { max: EV_MAX_SLOTS });
    }
    for (let i = 0; i < slots.length; i++) {
      const s = slots[i] || {};
      const days = Array.isArray(s.days) ? s.days.filter((d) => EV_WEEKDAYS.includes(d)) : [];
      if (!days.length) return this._t("evSlotErrDays");
      const sm = this._evSlotTimeMinutes(s.start);
      const em = this._evSlotTimeMinutes(s.end);
      if (sm == null || em == null || sm === em) return this._t("evSlotErrTime");
      if (!EV_SLOT_MODES.includes(s.mode)) return this._t("evSlotErrMode");
      if (s.limit_a !== null && s.limit_a !== undefined && s.limit_a !== "") {
        const lim = Number(s.limit_a);
        if (!Number.isFinite(lim) || lim < minA || lim > maxA) {
          return this._t("evSlotErrLimit", { min: minA, max: maxA });
        }
      }
      for (let j = 0; j < i; j++) {
        if (this._evSlotsOverlap(s, slots[j])) return this._t("evSlotErrOverlap");
      }
    }
    return null;
  }

  _evFormatSlotDays(days) {
    const set = new Set(Array.isArray(days) ? days : []);
    return EV_WEEKDAYS.filter((d) => set.has(d)).map((d) => this._t(EV_DAY_I18N[d])).join(" · ");
  }

  _evSlotModeLabel(mode) {
    return EV_SLOT_MODE_I18N[mode] ? this._t(EV_SLOT_MODE_I18N[mode]) : String(mode || "");
  }

  async _evSaveSlots(r, nextSlots) {
    const { chargerKey, minA, maxA } = r.slotsMeta;
    const validationErr = this._evValidateSlots(nextSlots, minA, maxA);
    if (validationErr) {
      r.slotsUi.error = validationErr;
      this._renderChargerSlots(r);
      return false;
    }
    if (!chargerKey || !this._hass || !this._hass.callWS) {
      r.slotsUi.error = this._t("evSlotErrSave");
      this._renderChargerSlots(r);
      return false;
    }
    r.slotsUi.saving = true;
    r.slotsUi.error = null;
    this._renderChargerSlots(r);
    try {
      const res = await this._hass.callWS({
        type: "omnibattery/set_charger_slots",
        charger_key: chargerKey,
        time_slots: nextSlots,
      });
      r.slotsUi.saving = false;
      r.slotsUi.editing = null;
      r.slotsUi.error = null;
      r.slotsMeta.slots = res && Array.isArray(res.time_slots) ? res.time_slots : nextSlots;
      r.slotsUi.lastSig = null;
      this._renderChargerSlotsForm(r);
      this._renderChargerSlots(r);
      return true;
    } catch (err) {
      r.slotsUi.saving = false;
      r.slotsUi.error = this._evSlotErrorText(err && err.code, err && err.message, minA, maxA);
      r.slotsUi.lastSig = null;
      this._renderChargerSlots(r);
      return false;
    }
  }

  _openChargerSlotForm(r, index) {
    const slots = r.slotsMeta.slots || [];
    if (index < 0 && slots.length >= EV_MAX_SLOTS) {
      r.slotsUi.error = this._t("evSlotErrMax", { max: EV_MAX_SLOTS });
      this._renderChargerSlots(r);
      return;
    }
    const existing = index >= 0 ? slots[index] : null;
    r.slotsUi.error = null;
    r.slotsUi.editing = existing
      ? {
          index,
          slot_id: existing.slot_id || null,
          days: Array.isArray(existing.days) ? [...existing.days] : [...EV_WEEKDAYS],
          start: String(existing.start || "00:00").slice(0, 5),
          end: String(existing.end || "06:00").slice(0, 5),
          mode: EV_SLOT_MODES.includes(existing.mode) ? existing.mode : "fast",
          limit_a: existing.limit_a == null ? "" : String(existing.limit_a),
          enabled: existing.enabled !== false,
        }
      : {
          index: -1,
          slot_id: null,
          days: [...EV_WEEKDAYS],
          start: "00:00",
          end: "06:00",
          mode: "fast",
          limit_a: "",
          enabled: true,
        };
    this._renderChargerSlotsForm(r);
    this._renderChargerSlots(r);
  }

  _renderChargerSlotsForm(r) {
    const form = r.slotsForm;
    const ed = r.slotsUi.editing;
    if (!ed) {
      form.hidden = true;
      form.innerHTML = "";
      return;
    }
    const { minA, maxA } = r.slotsMeta;
    const esc = (v) => String(v).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
    form.hidden = false;
    form.innerHTML =
      `<div class="ev-slot-field">` +
        `<span class="ev-slot-lbl">${esc(this._t("evSlotDays"))}</span>` +
        `<div class="ev-day-pills">${EV_WEEKDAYS.map((d) =>
          `<button type="button" class="ev-day-pill${ed.days.includes(d) ? " on" : ""}" data-day="${d}">${esc(this._t(EV_DAY_I18N[d]))}</button>`
        ).join("")}</div>` +
      `</div>` +
      `<div class="ev-slot-grid">` +
        `<label class="ev-slot-field"><span class="ev-slot-lbl">${esc(this._t("evSlotStart"))}</span>` +
          `<input type="time" class="ev-slot-input ev-slot-start" value="${esc(ed.start)}"></label>` +
        `<label class="ev-slot-field"><span class="ev-slot-lbl">${esc(this._t("evSlotEnd"))}</span>` +
          `<input type="time" class="ev-slot-input ev-slot-end" value="${esc(ed.end)}"></label>` +
      `</div>` +
      `<div class="ev-slot-grid">` +
        `<label class="ev-slot-field"><span class="ev-slot-lbl">${esc(this._t("evSlotMode"))}</span>` +
          `<select class="ctl-select ev-slot-mode">${EV_SLOT_MODES.map((m) =>
            `<option value="${m}"${ed.mode === m ? " selected" : ""}>${esc(this._evSlotModeLabel(m))}</option>`
          ).join("")}</select></label>` +
        `<label class="ev-slot-field"><span class="ev-slot-lbl">${esc(this._t("evSlotLimit"))}</span>` +
          `<div class="ev-slot-limit-wrap"><input type="number" class="ev-slot-input ev-slot-limit" min="${minA}" max="${maxA}" step="1" placeholder="${esc(this._t("evSlotLimitNone"))}" value="${esc(ed.limit_a)}"><span class="dim">A</span></div></label>` +
      `</div>` +
      `<div class="ev-slot-form-foot">` +
        `<label class="ev-slot-enable-row"><span>${esc(this._t("evSlotEnabled"))}</span>` +
          `<button type="button" role="switch" aria-checked="${Boolean(ed.enabled)}" aria-label="${esc(this._t("evSlotEnabled"))}" class="ctl-toggle ev-slot-form-enabled${ed.enabled ? " on" : ""}"><span class="ctl-knob"></span></button></label>` +
        `<div class="ev-slot-actions">` +
          `<button type="button" class="ev-slot-btn ev-slot-cancel">${esc(this._t("evSlotCancel"))}</button>` +
          `<button type="button" class="ev-slot-btn ev-slot-btn-primary ev-slot-save">${esc(this._t("evSlotSave"))}</button>` +
        `</div>` +
      `</div>`;

    for (const pill of form.querySelectorAll(".ev-day-pill")) {
      pill.addEventListener("click", () => {
        const day = pill.dataset.day;
        if (ed.days.includes(day)) {
          ed.days = ed.days.filter((d) => d !== day);
          pill.classList.remove("on");
        } else {
          ed.days = EV_WEEKDAYS.filter((d) => d === day || ed.days.includes(d));
          pill.classList.add("on");
        }
      });
    }
    const startEl = form.querySelector(".ev-slot-start");
    const endEl = form.querySelector(".ev-slot-end");
    const modeEl = form.querySelector(".ev-slot-mode");
    const limitEl = form.querySelector(".ev-slot-limit");
    const enabledBtn = form.querySelector(".ev-slot-form-enabled");
    startEl.addEventListener("input", () => { ed.start = startEl.value; });
    endEl.addEventListener("input", () => { ed.end = endEl.value; });
    modeEl.addEventListener("change", () => { ed.mode = modeEl.value; });
    limitEl.addEventListener("input", () => { ed.limit_a = limitEl.value; });
    enabledBtn.addEventListener("click", () => {
      ed.enabled = !ed.enabled;
      this._showSwitch(enabledBtn, ed.enabled);
    });
    form.querySelector(".ev-slot-cancel").addEventListener("click", () => {
      r.slotsUi.editing = null;
      r.slotsUi.error = null;
      this._renderChargerSlotsForm(r);
      this._renderChargerSlots(r);
    });
    form.querySelector(".ev-slot-save").addEventListener("click", () => {
      if (r.slotsUi.saving) return;
      const candidate = {
        ...(ed.slot_id ? { slot_id: ed.slot_id } : {}),
        enabled: ed.enabled,
        days: [...ed.days],
        start: startEl.value,
        end: endEl.value,
        mode: modeEl.value,
        limit_a: limitEl.value === "" ? null : Number(limitEl.value),
      };
      const current = [...(r.slotsMeta.slots || [])];
      if (ed.index >= 0 && ed.index < current.length) current[ed.index] = candidate;
      else current.push(candidate);
      this._evSaveSlots(r, current);
    });
  }

  _renderChargerSlots(r) {
    const { slots, activeSlotId } = r.slotsMeta;
    const saving = Boolean(r.slotsUi.saving);
    r.slotsAddBtn.disabled = saving || slots.length >= EV_MAX_SLOTS;
    if (r.slotsUi.error) {
      r.slotsErr.hidden = false;
      r.slotsErr.textContent = r.slotsUi.error;
    } else {
      r.slotsErr.hidden = true;
      r.slotsErr.textContent = "";
    }
    const saveBtn = r.slotsForm.querySelector && r.slotsForm.querySelector(".ev-slot-save");
    if (saveBtn) saveBtn.disabled = saving;

    const sig = JSON.stringify([slots, activeSlotId, saving]);
    if (sig === r.slotsUi.lastSig) return;
    r.slotsUi.lastSig = sig;

    const esc = (v) => String(v).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
    if (!slots.length) {
      r.slotsList.innerHTML = `<div class="ev-plan-empty">${esc(this._t("evSlotsEmpty"))}</div>`;
      return;
    }
    r.slotsList.innerHTML = slots.map((s, idx) => {
      const enabled = s.enabled !== false;
      const isActive = Boolean(activeSlotId && s.slot_id === activeSlotId && enabled);
      const timeRange = `${String(s.start || "").slice(0, 5)}–${String(s.end || "").slice(0, 5)}`;
      const limitTxt = s.limit_a != null ? ` · ${esc(s.limit_a)} A` : "";
      const activeBadge = isActive ? `<span class="chip chip-good ev-slot-active-chip">${esc(this._t("evSlotActive"))}</span>` : "";
      return (
        `<div class="ev-slot-item${isActive ? " is-active" : ""}${enabled ? "" : " is-disabled"}" data-slot-idx="${idx}">` +
          `<button type="button" role="switch" aria-checked="${Boolean(enabled)}" class="ctl-toggle ev-slot-toggle${enabled ? " on" : ""}" data-slot-idx="${idx}" ${saving ? "disabled" : ""} aria-label="${esc(`${this._t("evSlotEnabled")} ${timeRange}`)}"><span class="ctl-knob"></span></button>` +
          `<div class="ev-slot-main">` +
            `<div class="ev-slot-top"><b>${esc(timeRange)}</b><span>${esc(this._evSlotModeLabel(s.mode))}${limitTxt}</span>${activeBadge}</div>` +
            `<div class="ev-slot-days">${esc(this._evFormatSlotDays(s.days))}</div>` +
          `</div>` +
          `<div class="ev-slot-btns">` +
            `<button type="button" class="ev-slot-icon-btn ev-slot-edit" data-slot-idx="${idx}" ${saving ? "disabled" : ""} title="${esc(this._t("evSlotEdit"))}"><ha-icon icon="mdi:pencil-outline"></ha-icon></button>` +
            `<button type="button" class="ev-slot-icon-btn ev-slot-del" data-slot-idx="${idx}" ${saving ? "disabled" : ""} title="${esc(this._t("evSlotDelete"))}"><ha-icon icon="mdi:delete-outline"></ha-icon></button>` +
          `</div>` +
        `</div>`
      );
    }).join("");

    for (const btn of r.slotsList.querySelectorAll(".ev-slot-toggle")) {
      btn.addEventListener("click", () => {
        const idx = Number(btn.dataset.slotIdx);
        const current = r.slotsMeta.slots || [];
        if (idx < 0 || idx >= current.length) return;
        const next = current.map((slot, i) => (i === idx ? { ...slot, enabled: slot.enabled === false } : slot));
        this._evSaveSlots(r, next);
      });
    }
    for (const btn of r.slotsList.querySelectorAll(".ev-slot-edit")) {
      btn.addEventListener("click", () => this._openChargerSlotForm(r, Number(btn.dataset.slotIdx)));
    }
    for (const btn of r.slotsList.querySelectorAll(".ev-slot-del")) {
      btn.addEventListener("click", () => {
        const idx = Number(btn.dataset.slotIdx);
        const current = r.slotsMeta.slots || [];
        if (idx < 0 || idx >= current.length) return;
        if (r.slotsUi.editing && r.slotsUi.editing.index === idx) {
          r.slotsUi.editing = null;
          this._renderChargerSlotsForm(r);
        }
        const next = current.filter((_, i) => i !== idx);
        this._evSaveSlots(r, next);
      });
    }
  }

  /** Same layout as a battery card: chips, ring + power, metrics, controls, plan.
   *  Built once per entity set; _patchChargerCard only updates values, so an
   *  open select or a dragged slider survives the telemetry ticks. */
  _buildChargerCard(c) {
    const card = document.createElement("div");
    card.className = "card bat-card";
    card.innerHTML =
      `<div class="bat-head"><div class="bat-title"><span class="ic"><ha-icon icon="mdi:car-electric"></ha-icon></span>` +
      `<span class="bat-name"></span></div>` +
      `<div class="bat-chips"><span class="chip ev-car"></span><span class="chip ev-ctl"></span><span class="chip ev-state"></span></div></div>`;
    const body = document.createElement("div");
    body.className = "card-body";
    card.appendChild(body);

    const top = document.createElement("div");
    top.className = "bat-top";
    const ring = this._buildBatRing();
    const pw = document.createElement("div");
    pw.className = "bat-power";
    pw.innerHTML =
      `<div class="bat-pwr"><span class="num ev-pwr-val">—</span><span class="dim ev-pwr-unit"></span></div>` +
      `<div class="muted ev-pwr-lbl">—</div>` +
      `<div class="dim bat-eta"></div>`;
    top.appendChild(ring.ring);
    top.appendChild(pw);
    this._linkMoreInfo(pw.querySelector(".bat-pwr"), c.ids.charger_power);
    this._linkMoreInfo(pw.querySelector(".ev-pwr-lbl"), c.ids.charger_control_status);
    body.appendChild(top);

    const sect = document.createElement("div");
    sect.className = "bat-sect";
    const grid = document.createElement("div");
    grid.className = "bat-metrics";
    const M = {};
    for (const tk of ["charger_current", "charger_effective_limit", "charger_session_energy", "charger_vehicle_plugged"]) {
      const id = c.ids[tk];
      if (!id) continue;
      const m = document.createElement("div");
      m.className = "metric";
      m.innerHTML = `<span class="m-k muted"></span><span class="m-v num">—</span>`;
      m.querySelector(".m-k").textContent = this._entityShortName(this._hass.states[id], id);
      this._linkMoreInfo(m, id);
      grid.appendChild(m);
      M[id] = m.querySelector(".m-v");
    }
    sect.appendChild(grid);
    body.appendChild(sect);

    // open by default: the charging mode is what gets changed day to day
    const controls = document.createElement("details");
    controls.className = "bat-info bat-controls";
    controls.open = true;
    controls.innerHTML =
      `<summary><ha-icon icon="mdi:tune-variant"></ha-icon>${this._t("controls")}</summary>` +
      `<div class="bat-ctl-grid sys-grid"></div>`;
    const ctlGrid = controls.querySelector(".bat-ctl-grid");
    const store = {};
    const rows = {};
    for (const item of EV_CONTROLS) {
      const id = c.ids[item.key];
      if (!id) continue;
      const frag = this._buildSysControl({ ...item, useName: true }, id, store);
      rows[item.key] = [...frag.children];
      ctlGrid.appendChild(frag);
    }
    body.appendChild(controls);

    const slotsSect = document.createElement("div");
    slotsSect.className = "bat-sect ev-slots-sect";
    slotsSect.style.display = "none";
    slotsSect.innerHTML =
      `<div class="ev-slots-head">` +
        `<div class="bat-sect-t">${this._t("evSlots")}</div>` +
        `<button type="button" class="ev-slot-add-btn"><ha-icon icon="mdi:plus"></ha-icon><span>${this._t("evSlotAdd")}</span></button>` +
      `</div>` +
      `<div class="ev-slot-err" hidden></div>` +
      `<div class="ev-slots-list"></div>` +
      `<div class="ev-slot-form" hidden></div>`;
    body.appendChild(slotsSect);

    const plan = document.createElement("div");
    plan.className = "bat-sect";
    plan.innerHTML = `<div class="bat-sect-t">${this._t("evPlan")}</div><div class="ev-plan"></div>`;
    body.appendChild(plan);

    const ref = {
      card,
      name: card.querySelector(".bat-name"),
      car: card.querySelector(".ev-car"),
      ctl: card.querySelector(".ev-ctl"),
      state: card.querySelector(".ev-state"),
      ring,
      pwrVal: pw.querySelector(".ev-pwr-val"),
      pwrUnit: pw.querySelector(".ev-pwr-unit"),
      pwrLbl: pw.querySelector(".ev-pwr-lbl"),
      eta: pw.querySelector(".bat-eta"),
      M,
      store,
      rows,
      slotsSect,
      slotsAddBtn: slotsSect.querySelector(".ev-slot-add-btn"),
      slotsErr: slotsSect.querySelector(".ev-slot-err"),
      slotsList: slotsSect.querySelector(".ev-slots-list"),
      slotsForm: slotsSect.querySelector(".ev-slot-form"),
      slotsMeta: { chargerKey: null, slots: [], minA: 6, maxA: 16, activeSlotId: null },
      slotsUi: { editing: null, saving: false, error: null, lastSig: null },
      plan: plan.querySelector(".ev-plan"),
      planHtml: null,
    };
    ref.slotsAddBtn.addEventListener("click", () => this._openChargerSlotForm(ref, -1));
    return ref;
  }

  _patchChargerCard(r, c) {
    const hass = this._hass;
    const st = (tk) => c.ids[tk] && hass.states[c.ids[tk]];
    const fmt = (s) => (!this._sval(s) ? "—"
      : typeof hass.formatEntityState === "function" ? hass.formatEntityState(s) : s.state);
    r.name.textContent = c.name;

    const controlled = this._sval(st("charger_control_enabled")) === "on";
    this._setChip(r.ctl, this._t(controlled ? "evControlled" : "evMonitorOnly"), controlled ? "good" : "neutral");
    const online = st("charger_online");
    if (online && online.state !== "on") {
      this._setChip(r.state, this._t("evOffline"), "bad");
    } else {
      const status = st("charger_status");
      this._setChip(r.state, fmt(status), this._sval(status) === "charging" ? "good" : "neutral");
    }

    // ring = the car's SOC, only when a real SOC sensor is configured
    const control = st("charger_control_status");
    // the car its "connected" sensor points to; none or several = not identified
    const car = control && control.attributes.vehicle;
    const unknown = control && control.attributes.vehicle_unknown;
    this._setChip(r.car, car || this._t("evCarUnknown"), car ? "neutral" : "warn");
    r.car.style.display = car || unknown ? "" : "none";
    const socId = control && control.attributes.vehicle_soc_entity;
    r.ring.ring.style.display = socId ? "" : "none";
    const socVal = socId && this._sval(hass.states[socId]);
    const soc = socVal == null ? null : Number(socVal);
    const ok = soc != null && !Number.isNaN(soc);
    r.ring.fg.setAttribute("stroke-dashoffset",
      (r.ring.circ * (1 - (ok ? this._clamp(soc, 0, 100) : 0) / 100)).toFixed(2));
    r.ring.val.innerHTML = (ok ? Math.round(soc) : "—") + "<span>%</span>";
    const col = this._socColor(ok ? soc : null);
    r.ring.fg.setAttribute("stroke", col);
    r.ring.fg.style.filter = `drop-shadow(0 0 6px ${col})`;
    this._linkMoreInfo(r.ring.ring, socId || null);

    const pv = this._sval(st("charger_power"));
    const w = pv == null ? null : Number(pv);
    const f = this._fmtPower(w);
    r.pwrVal.textContent = f.v;
    r.pwrUnit.textContent = f.u ? " " + f.u : "";
    r.pwrVal.style.color = w != null && w > 30 ? "var(--battery-text)" : "var(--ink)";
    r.pwrLbl.textContent = fmt(control);
    const need = (control && control.attributes) || {};
    const left = this._timeLeft(r, need.energy_needed_kwh, w);
    // without the car's SOC or capacity the target is an amount of energy, not a level
    r.eta.textContent = !left ? ""
      : ok && need.last_vehicle_capacity_kwh > 0 ? this._t("timeToSoc", { soc: Math.round(need.target_soc), value: left })
        : this._t("timeToTarget", { value: left });

    for (const id in r.M) r.M[id].textContent = fmt(hass.states[id]);
    for (const id in r.store) this._patchSysControl(r.store[id], hass.states[id]);
    // "Battery first up to" only means something under that priority
    const until = this._sval(st("charger_priority")) === "battery_until";
    for (const el of r.rows.charger_battery_until_pct || []) el.style.display = until ? "" : "none";
    // the house reserve only applies while the battery may feed the car
    const supply = this._sval(st("charger_battery_supply")) === "on";
    for (const el of r.rows.charger_home_reserve_soc || []) el.style.display = supply ? "" : "none";
    // a pick by hand lasts one session: with no car plugged in there is none
    const plugged = this._sval(st("charger_vehicle_plugged")) === "on";
    for (const el of r.rows.charger_vehicle || []) el.style.display = plugged ? "" : "none";

    const isScheduled = this._sval(st("charger_mode")) === "scheduled";
    r.slotsSect.style.display = isScheduled ? "" : "none";
    const ctlAttrs = (control && control.attributes) || {};
    const limitAttrs = (st("charger_limit_a") && st("charger_limit_a").attributes) || {};
    r.slotsMeta = {
      chargerKey: ctlAttrs.charger_key || c.chargerKey || null,
      slots: Array.isArray(ctlAttrs.time_slots) ? ctlAttrs.time_slots : [],
      minA: Number(ctlAttrs.min_current_a ?? limitAttrs.min ?? 6),
      maxA: Number(ctlAttrs.max_current_a ?? limitAttrs.max ?? 16),
      activeSlotId: ctlAttrs.slot || null,
    };
    if (isScheduled) this._renderChargerSlots(r);

    const html = this._chargerPlanHtml(control && control.attributes.plan);
    if (html !== r.planHtml) {
      r.planHtml = html;
      r.plan.innerHTML = html;
    }
  }

  _cocheSig(model) {
    return JSON.stringify(model.map((c) => [c.dev, Object.keys(c.ids).sort()]));
  }

  _renderCoche() {
    const model = this._chargerModel();
    this._cocheBuilt = this._cocheSig(model);
    this._cocheCards = {};
    const grid = document.createElement("div");
    grid.className = "bat-grid";
    for (const c of model) {
      const r = this._buildChargerCard(c);
      r.card.dataset.tk = c.dev;
      this._cocheCards[c.dev] = r;
      grid.appendChild(r.card);
    }
    return this._canvasView(grid);
  }

  _patchCoche() {
    if (!this._cocheCards || !this._hass) return;
    const model = this._chargerModel();
    if (this._cocheSig(model) !== this._cocheBuilt && this._main) {
      // charger or entity set changed under us: rebuild the whole view, then patch
      this._main.innerHTML = "";
      this._main.appendChild(this._renderCoche());
      this._main.appendChild(this._kofi());
    }
    for (const c of model) {
      const r = this._cocheCards[c.dev];
      if (r) this._patchChargerCard(r, c);
    }
  }

  _renderShell() {
    this.shadowRoot.innerHTML = "";
    this.shadowRoot.appendChild(this._styleEl());

    const app = document.createElement("div");
    app.className = "app";
    app.appendChild(this._renderAppbar());

    const main = document.createElement("div");
    main.className = "main";
    app.appendChild(main);
    this._main = main;

    this.shadowRoot.appendChild(app);
    this._setView(this._hashView() || this._view); // builds the active view
  }

  /** Tab named in the address (#control), or null when there is no such tab. */
  _hashView() {
    const id = location.hash.slice(1);
    return this._tabEls && this._tabEls[id] ? id : null;
  }

  _tabList() {
    const TABS = [
      ["resumen", "mdi:view-dashboard-outline", this._t("tabResumen")],
      ["baterias", "mdi:battery-high", this._t("tabBaterias")],
      ["control", "mdi:tune-variant", this._t("tabControl")],
    ];
    // Managed EV chargers: the tab exists only when a charger does, between Batteries and Control.
    if (this._chargerDevices().length) {
      TABS.splice(2, 0, ["coche", "mdi:car-electric", this._t("tabCoche")]);
      // A home without batteries: the car takes the place of the empty tab.
      if (this._noBatteries()) TABS.splice(1, 1);
    }
    return TABS;
  }

  _renderAppbar() {
    const bar = document.createElement("div");
    bar.className = "appbar";

    const brand = document.createElement("div");
    brand.className = "brand";
    brand.innerHTML = `
      <img class="logo" src="${new URL("logo.png", import.meta.url).href}" alt="">
      <div class="btext">
        <div class="bt-name">${this._title()}</div>
        <div class="bt-sub">${this._t("subtitle")}</div>
      </div>`;
    brand.querySelector(".logo").addEventListener("click", () =>
      this.dispatchEvent(new Event("hass-toggle-menu", { bubbles: true, composed: true }))
    );

    const tabs = document.createElement("div");
    tabs.className = "tabs";
    const TABS = this._tabList();
    this._tabEls = {};
    for (const [id, icon, label] of TABS) {
      const t = document.createElement("button");
      t.className = "tab";
      t.setAttribute("aria-label", label); // a phone shows only the icon
      t.innerHTML = `<ha-icon icon="${icon}"></ha-icon><span class="tab-label">${label}</span>`;
      t.addEventListener("click", () => {
        this._setView(id);
        // Survives a reload and can be linked: /omnibattery#control
        history.replaceState(history.state, "", `#${id}`);
      });
      this._tabEls[id] = t;
      tabs.appendChild(t);
    }

    bar.appendChild(brand);
    bar.appendChild(tabs);
    this._barSlot = document.createElement("div"); // the tab's padlock and Arrange
    this._barSlot.className = "bar-slot";
    bar.appendChild(this._barSlot);
    bar.appendChild(this._kofi("kofi-top"));
    return bar;
  }

  // Ko-fi cup: top right on a computer, at the end of every view on a phone.
  // The bottom one is a single node, so appending it again only moves it.
  _kofi(where = "kofi-bottom") {
    if (where === "kofi-bottom" && this._kofiEl) return this._kofiEl;
    const a = document.createElement("a");
    a.className = `kofi ${where}`;
    a.href = "https://ko-fi.com/ffunes";
    a.target = "_blank";
    a.rel = "noopener";
    a.title = "Ko-fi";
    a.setAttribute("aria-label", "Ko-fi");
    a.innerHTML = `<ha-icon icon="mdi:coffee"></ha-icon>`;
    if (where === "kofi-bottom") this._kofiEl = a;
    return a;
  }

  _setView(view) {
    this._view = view;
    for (const [id, el] of Object.entries(this._tabEls || {})) {
      el.classList.toggle("active", id === view);
      if (id === view) el.setAttribute("aria-current", "page");
      else el.removeAttribute("aria-current");
    }
    if (!this._main) return;
    this._detachDailyOperationGlobalListeners();
    this._main.innerHTML = "";
    if (this._barSlot) this._barSlot.innerHTML = "";
    if (view === "resumen") {
      this._main.appendChild(this._renderResumen());
      this._layoutCanvas(); // widths first: the plan's timeline centres on "now" once
      this._patch(this._model());
    } else if (view === "baterias") {
      this._main.appendChild(this._renderBaterias());
      this._patchBatteries(this._batteryModel());
    } else if (view === "control") {
      this._main.appendChild(this._renderControl());
      this._patchControl();
    } else if (view === "coche") {
      this._main.appendChild(this._renderCoche());
      this._patchCoche();
    } else {
      this._main.appendChild(this._placeholder(view));
    }
    this._main.appendChild(this._kofi());
  }

  _placeholder(view) {
    const names = { baterias: this._t("tabBaterias"), control: this._t("tabControl") };
    const d = document.createElement("div");
    d.className = "placeholder";
    d.innerHTML = `
      <ha-icon icon="mdi:hammer-wrench"></ha-icon>
      <h3>${names[view] || view}</h3>
      <p>${this._t("placeholderMsg")}</p>`;
    return d;
  }

  // ===== Resumen view ========================================================
  _renderResumen() {
    this._detachDailyOperationGlobalListeners();
    this._r = {};
    this._edgeSig = {};
    this._buildCards();
    const c = this._cards;
    const stack = document.createElement("div");
    stack.className = "res-stack";
    // Default order; OVERVIEW_GEO says where each one goes: status and plan on
    // top, then the flow and the cost on the left and the charts on the right.
    const cards = [
      ["soc", c.soc], ["dailyOperation", c.dailyOperation],
      ["flow", c.flow], ["savings", c.savings],
      ["daily", c.daily], ["weekly", c.weekly], ["socToday", c.mini], ["power", c.power],
    ];
    for (const [tk, card] of cards) stack.appendChild(card).dataset.tk = tk;
    return this._canvasView(stack);
  }

  _card(title, icon) {
    const card = document.createElement("div");
    card.className = "card";
    const head = document.createElement("div");
    head.className = "card-head";
    head.innerHTML = `<span class="ic"><ha-icon icon="${icon}"></ha-icon></span><h2>${title}</h2>`;
    card.appendChild(head);
    return { card, head };
  }

  _buildCards() {
    this._cards = {
      flow: this._buildFlowCard(),
      soc: this._buildSocCard(),
      daily: this._buildDailyCard(),
      weekly: this._buildWeeklyCard(),
      power: this._buildPowerHistoryCard(),
      mini: this._buildMiniHistory(),
      savings: this._buildSavingsCard(),
      dailyOperation: this._buildDailyOperationTimelineCard(),
    };
  }

  // ----- Daily operation timeline ------------------------------------------
  /**
   * Build the timeline shell once. The sensor is deliberately optional: the
   * card is hidden until the versioned timeline entity is available, so an
   * older backend cannot break the rest of Resumen.
   */
  _buildDailyOperationTimelineCard() {
    const { card, head } = this._card(this._t("dailyOperationTitle"), "mdi:chart-timeline-variant");
    card.classList.add("daily-operation-card", "chart-card");
    card.hidden = true;
    this._dailyOpPinnedIndex = null;

    const badge = document.createElement("span");
    badge.className = "daily-op-badge";
    badge.innerHTML = `<span class="daily-op-badge-dot"></span><span></span>`;
    head.appendChild(badge);

    const toolbar = document.createElement("div");
    toolbar.className = "daily-op-toolbar";
    const legend = document.createElement("div");
    legend.className = "daily-op-legend";
    // Areas and lines are two groups: one row when both fit, else the
    // break falls between them, never inside a group.
    legend.innerHTML =
      `<span class="daily-op-legend-group">` +
      `<span class="daily-op-legend-item"><i class="daily-op-swatch daily-op-swatch-solar-window"></i>${this._t("dailyOperationSolarWindow")}</span>` +
      `<span class="daily-op-legend-item"><i class="daily-op-swatch daily-op-swatch-solar"></i>${this._t("dailyOperationSolarCharge")}</span>` +
      `<span class="daily-op-legend-item"><i class="daily-op-swatch daily-op-swatch-grid"></i>${this._t("dailyOperationGridCharge")}</span>` +
      `<span class="daily-op-legend-item daily-op-legend-hourly-balance"><i class="daily-op-swatch daily-op-swatch-hourly-balance"></i>${this._t("dailyOperationHourlyBalance")}</span>` +
      `<span class="daily-op-legend-item"><i class="daily-op-swatch daily-op-swatch-discharge"></i>${this._t("dailyOperationDischarge")}</span>` +
      `<span class="daily-op-legend-item daily-op-legend-sale" hidden><i class="daily-op-swatch daily-op-swatch-sale"></i>${this._t("grpGridSale")}</span>` +
      `<span class="daily-op-legend-item daily-op-legend-hold"><i class="daily-op-swatch daily-op-swatch-hold"></i>${this._t("dailyOperationHold")}</span>` +
      `<span class="daily-op-legend-item daily-op-legend-grid-standby" hidden><i class="daily-op-swatch daily-op-swatch-grid-standby"></i>${this._t("dailyOperationGridStandby")}</span>` +
      `<span class="daily-op-legend-item"><i class="daily-op-swatch daily-op-swatch-not-needed"></i>${this._t("dailyOperationNotNeeded")}</span>` +
      `</span><span class="daily-op-legend-group">` +
      `<span class="daily-op-legend-item"><i class="daily-op-line daily-op-line-solar"></i>${this._t("dailyOperationSolar")}</span>` +
      `<span class="daily-op-legend-item daily-op-legend-solar-margin" hidden><i class="daily-op-line daily-op-line-solar-margin"></i>${this._t("dailyOperationSolarMargin")}</span>` +
      `<span class="daily-op-legend-item"><i class="daily-op-line daily-op-line-consumption"></i>${this._t("dailyOperationConsumption")}</span>` +
      `<span class="daily-op-legend-item daily-op-legend-planned-load" hidden><i class="daily-op-line daily-op-line-planned-load"></i>${this._t("dailyOperationPlannedLoad")}</span>` +
      `<span class="daily-op-legend-item daily-op-legend-ev" hidden><i class="daily-op-line daily-op-line-ev"></i>${this._t("dailyOperationEv")}</span>` +
      `<span class="daily-op-legend-item"><i class="daily-op-line daily-op-line-soc"></i>${this._t("dailyOperationSoc")}</span>` +
      `<span class="daily-op-legend-item daily-op-legend-soc-margin" hidden><i class="daily-op-line daily-op-line-soc-margin"></i>${this._t("dailyOperationSocMargin")}</span>` +
      `<span class="daily-op-legend-item daily-op-legend-price" hidden><i class="daily-op-line daily-op-line-price"></i><span class="daily-op-legend-price-text"></span></span>` +
      `<span class="daily-op-legend-item daily-op-legend-export-price" hidden><i class="daily-op-line daily-op-line-export-price"></i><span class="daily-op-legend-export-price-text"></span></span>` +
      `</span>`;
    toolbar.appendChild(legend);

    const nav = document.createElement("div");
    nav.className = "daily-op-nav";
    const previous = document.createElement("button");
    previous.type = "button";
    previous.className = "daily-op-nav-btn";
    previous.setAttribute("aria-label", this._t("dailyOperationPrevious"));
    previous.title = this._t("dailyOperationPrevious");
    previous.innerHTML = "<ha-icon icon=\"mdi:chevron-left\"></ha-icon>";
    const now = document.createElement("button");
    now.type = "button";
    now.className = "daily-op-nav-btn";
    now.setAttribute("aria-label", this._t("dailyOperationBackToNow"));
    now.title = this._t("dailyOperationBackToNow");
    now.innerHTML = "<ha-icon icon=\"mdi:format-horizontal-align-center\"></ha-icon>";
    const next = document.createElement("button");
    next.type = "button";
    next.className = "daily-op-nav-btn";
    next.setAttribute("aria-label", this._t("dailyOperationNext"));
    next.title = this._t("dailyOperationNext");
    next.innerHTML = "<ha-icon icon=\"mdi:chevron-right\"></ha-icon>";
    previous.addEventListener("click", () => this._scrollDailyOperation(-1));
    next.addEventListener("click", () => this._scrollDailyOperation(1));
    now.addEventListener("click", () => {
      // Forget the user's scroll, so the chart centres as when it opens.
      Object.assign(this._r.dailyOperation.scrollState, { manual: false, initialized: false });
      this._dismissDailyOperationFloatingTooltip();
      this._centerDailyOperationNow(this._dailyOperationSnapshot);
    });
    nav.append(previous, now, next);
    toolbar.appendChild(nav);
    card.appendChild(toolbar);

    const notice = document.createElement("div");
    notice.className = "daily-op-notice";
    notice.setAttribute("role", "status");
    notice.hidden = true;
    card.appendChild(notice);

    const layout = document.createElement("div");
    layout.className = "daily-op-layout";
    const yAxis = document.createElement("div");
    yAxis.className = "daily-op-yaxis";
    yAxis.setAttribute("aria-hidden", "true");
    layout.appendChild(yAxis);

    const viewport = document.createElement("div");
    viewport.className = "daily-op-viewport";
    viewport.tabIndex = 0;
    viewport.setAttribute("role", "region");
    viewport.setAttribute("aria-label", this._t("dailyOperationTitle"));
    const stage = document.createElement("div");
    stage.className = "daily-op-stage";

    const uid = `mv-daily-op-${(this._dailyOpUid = (this._dailyOpUid || 0) + 1)}`;

    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.classList.add("daily-op-svg");
    // y 24–170 of the 190 px stage: the hour labels above and the gap below keep
    // their size when the card is made taller, only the plot stretches.
    svg.setAttribute("viewBox", `0 24 ${DAILY_OPERATION_TOTAL_INTERVALS * 10} 146`);
    svg.setAttribute("preserveAspectRatio", "none");
    svg.setAttribute("aria-hidden", "true");
    svg.innerHTML =
      `<g class="daily-op-grid-lines">` +
      Array.from({ length: 6 }, (_, i) => `<line x1="0" y1="${32 + i * 26.4}" x2="${DAILY_OPERATION_TOTAL_INTERVALS * 10}" y2="${32 + i * 26.4}"/>`).join("") +
      Array.from({ length: DAILY_OPERATION_TOTAL_HOURS + 1 }, (_, i) => `<line class="daily-op-hour-line" x1="${i * 40}" y1="24" x2="${i * 40}" y2="170"/>`).join("") +
      `</g>` +
      `<path class="daily-op-path daily-op-path-solar-actual" fill="none"></path>` +
      `<path class="daily-op-path daily-op-path-solar-forecast" fill="none"></path>` +
      `<path class="daily-op-path daily-op-path-solar-margin" fill="none"></path>` +
      `<path class="daily-op-path daily-op-path-consumption-actual" fill="none"></path>` +
      `<path class="daily-op-path daily-op-path-consumption-forecast" fill="none"></path>` +
      `<path class="daily-op-path daily-op-path-planned-load" fill="none"></path>` +
      `<path class="daily-op-path daily-op-path-ev-actual" fill="none"></path>` +
      `<path class="daily-op-path daily-op-path-ev-forecast" fill="none"></path>` +
      `<path class="daily-op-path daily-op-path-soc-actual" fill="none"></path>` +
      `<path class="daily-op-path daily-op-path-soc-forecast" fill="none"></path>` +
      `<path class="daily-op-path daily-op-path-soc-margin" fill="none"></path>` +
      `<path class="daily-op-path daily-op-path-export-price" fill="none"></path>` +
      `<path class="daily-op-path daily-op-path-price" fill="none"></path>`;
    stage.appendChild(svg);

    // Keep the current-time marker in HTML so its label has a stable pixel
    // size instead of stretching with the SVG viewBox.
    const nowMarker = document.createElement("div");
    nowMarker.className = "daily-op-now-marker";
    const nowText = document.createElement("span");
    nowText.className = "daily-op-now-text";
    nowMarker.appendChild(nowText);
    stage.appendChild(nowMarker);

    const labels = document.createElement("div");
    labels.className = "daily-op-hour-labels";
    const hours = document.createElement("div");
    hours.className = "daily-op-hours";
    const cells = [];
    for (let hour = 0; hour < DAILY_OPERATION_TOTAL_HOURS; hour++) {
      const dayOffset = Math.floor(hour / 24);
      const clockHour = hour % 24;
      const label = document.createElement("span");
      label.className = "daily-op-hour-label";
      label.textContent = dayOffset ? `${String(clockHour).padStart(2, "0")} +${dayOffset}` : String(clockHour).padStart(2, "0");
      labels.appendChild(label);

      const group = document.createElement("div");
      group.className = "daily-op-hour";
      group.dataset.hour = String(hour);
      for (let quarter = 0; quarter < 4; quarter++) {
        const index = hour * 4 + quarter;
        const cell = document.createElement("button");
        cell.type = "button";
        cell.className = "daily-op-cell daily-op-base-neutral";
        cell.dataset.index = String(index);
        cell.tabIndex = -1; // one stop for Tab, the arrows move inside
        cell.setAttribute("aria-label", this._dailyOperationTimeRange(index));
        const delay = document.createElement("span");
        delay.className = "daily-op-delay-mark";
        delay.hidden = true;
        delay.innerHTML = "<ha-icon icon=\"mdi:clock-outline\"></ha-icon>";
        const setpoint = document.createElement("span");
        setpoint.className = "daily-op-setpoint-mark";
        setpoint.hidden = true;
        setpoint.innerHTML = "<ha-icon icon=\"mdi:target\"></ha-icon>";
        cell.append(delay, setpoint);
        cell.addEventListener("mouseenter", () => this._showDailyOperationTooltip(index, cell));
        cell.addEventListener("mouseleave", () => {
          if (this._dailyOpPinnedIndex == null) this._hideDailyOperationTooltip();
        });
        cell.addEventListener("focus", () => {
          this._dailyOperationTabStop(cell);
          this._showDailyOperationTooltip(index, cell);
        });
        cell.addEventListener("blur", () => {
          if (this._dailyOpPinnedIndex == null) this._hideDailyOperationTooltip();
        });
        cell.addEventListener("click", () => {
          if (this._dailyOpPinnedIndex === index) {
            this._dailyOpPinnedIndex = null;
            this._hideDailyOperationTooltip();
          } else {
            this._dailyOpPinnedIndex = index;
            this._showDailyOperationTooltip(index, cell);
          }
        });
        cell.addEventListener("keydown", (event) => {
          if (event.key === "Escape") {
            this._dailyOpPinnedIndex = null;
            this._hideDailyOperationTooltip();
            cell.blur();
            return;
          }
          const delta = event.key === "ArrowRight" || event.key === "ArrowDown" ? 1
            : event.key === "ArrowLeft" || event.key === "ArrowUp" ? -1 : 0;
          if (delta) {
            event.preventDefault();
            const target = this._r.dailyOperation && this._r.dailyOperation.cells[index + delta];
            if (target) target.focus();
          }
          if (event.key === "Home" || event.key === "End") {
            event.preventDefault();
            const target = this._r.dailyOperation && this._r.dailyOperation.cells[event.key === "Home" ? 0 : this._dailyOperationTotalIntervals() - 1];
            if (target) target.focus();
          }
        });
        group.appendChild(cell);
        cells.push(cell);
      }
      hours.appendChild(group);
    }
    const grid = document.createElement("div");
    grid.className = "daily-op-grid";
    grid.append(labels, hours);
    stage.appendChild(grid);

    const tooltip = document.createElement("div");
    tooltip.className = "daily-op-tooltip";
    tooltip.id = `${uid}-tooltip`;
    tooltip.setAttribute("role", "tooltip");
    tooltip.setAttribute("aria-live", "polite");
    tooltip.hidden = true;

    viewport.appendChild(stage);
    layout.appendChild(viewport);
    const socAxis = document.createElement("div");
    socAxis.className = "daily-op-soc-axis";
    socAxis.setAttribute("aria-hidden", "true");
    socAxis.innerHTML = `<small>SOC %</small><div class="daily-op-soc-axis-ticks">` +
      [100, 75, 50, 25, 0].map((value) => `<span>${value}</span>`).join("") + `</div>`;
    layout.appendChild(socAxis);
    // Price high/low labels pinned over the viewport's right edge: the price
    // lines span the full height, so these give them a scale while scrolling.
    const priceScale = document.createElement("div");
    priceScale.className = "daily-op-price-scale";
    priceScale.setAttribute("aria-hidden", "true");
    priceScale.hidden = true;
    priceScale.innerHTML = `<span class="daily-op-price-high"></span><span class="daily-op-price-low"></span>`;
    layout.appendChild(priceScale);
    card.appendChild(layout);
    const planChecked = document.createElement("div");
    planChecked.className = "daily-op-plan-checked";
    planChecked.hidden = true;
    card.appendChild(planChecked);
    // The tooltip is positioned against the card, outside the horizontally
    // clipped viewport, so the first and last intervals remain fully visible.
    card.appendChild(tooltip);

    const scrollState = { manual: false, initialized: false, programmaticUntil: 0 };
    viewport.addEventListener("scroll", () => {
      if (Date.now() > scrollState.programmaticUntil) {
        scrollState.manual = true;
        this._dailyOpPinnedIndex = null;
        this._hideDailyOperationTooltip();
      }
      this._updateDailyOperationNav();
      this._scheduleDailyOperationPathRefresh();
    }, { passive: true });
    const markManualScroll = () => {
      if (Date.now() > scrollState.programmaticUntil) scrollState.manual = true;
    };
    viewport.addEventListener("wheel", markManualScroll, { passive: true });
    viewport.addEventListener("touchstart", markManualScroll, { passive: true });
    viewport.addEventListener("pointerdown", markManualScroll, { passive: true });
    this._r.dailyOperation = {
      card, badge, notice, planChecked, legend,
      hourlyBalanceLegend: legend.querySelector(".daily-op-legend-hourly-balance"),
      saleLegend: legend.querySelector(".daily-op-legend-sale"),
      holdLegend: legend.querySelector(".daily-op-legend-hold"),
      socMarginLegend: legend.querySelector(".daily-op-legend-soc-margin"),
      solarMarginLegend: legend.querySelector(".daily-op-legend-solar-margin"),
      plannedLoadLegend: legend.querySelector(".daily-op-legend-planned-load"),
      gridStandbyLegend: legend.querySelector(".daily-op-legend-grid-standby"),
      evLegend: legend.querySelector(".daily-op-legend-ev"),
      priceLegend: legend.querySelector(".daily-op-legend-price"),
      priceLegendText: legend.querySelector(".daily-op-legend-price-text"),
      exportPriceLegend: legend.querySelector(".daily-op-legend-export-price"),
      exportPriceLegendText: legend.querySelector(".daily-op-legend-export-price-text"),
      priceScale,
      priceHigh: priceScale.querySelector(".daily-op-price-high"),
      priceLow: priceScale.querySelector(".daily-op-price-low"),
      yAxis, socAxis, viewport, stage, svg, tooltip, previous, now, next,
      cells, labels, hours,
      paths: {
        solarActual: svg.querySelector(".daily-op-path-solar-actual"),
        solarForecast: svg.querySelector(".daily-op-path-solar-forecast"),
        solarMargin: svg.querySelector(".daily-op-path-solar-margin"),
        consumptionActual: svg.querySelector(".daily-op-path-consumption-actual"),
        consumptionForecast: svg.querySelector(".daily-op-path-consumption-forecast"),
        plannedLoad: svg.querySelector(".daily-op-path-planned-load"),
        evActual: svg.querySelector(".daily-op-path-ev-actual"),
        evForecast: svg.querySelector(".daily-op-path-ev-forecast"),
        socActual: svg.querySelector(".daily-op-path-soc-actual"),
        socForecast: svg.querySelector(".daily-op-path-soc-forecast"),
        socMargin: svg.querySelector(".daily-op-path-soc-margin"),
        price: svg.querySelector(".daily-op-path-price"),
        exportPrice: svg.querySelector(".daily-op-path-export-price"),
      },
      nowMarker,
      nowText,
      scrollState,
      localDate: null,
    };
    this._applyDailyOperationSpan({
      totalIntervals: DAILY_OPERATION_BASE_INTERVALS + DAILY_OPERATION_DEFAULT_EXTENSION_INTERVALS,
    });
    this._attachDailyOperationGlobalListeners();
    return card;
  }

  _dismissDailyOperationFloatingTooltip() {
    const ref = this._r.dailyOperation;
    // A fixed tooltip is not clipped by the timeline viewport. Dismiss it
    // whenever its anchor can move during page/visual-viewport scrolling.
    if (!ref || ref.tooltip.hidden) return;
    this._dailyOpPinnedIndex = null;
    this._hideDailyOperationTooltip();
  }

  _attachDailyOperationGlobalListeners() {
    if (this._dailyOperationGlobalListenersAttached || !this._r.dailyOperation) return;
    window.addEventListener("scroll", this._onDailyOperationViewportChange, { capture: true, passive: true });
    this._dailyOperationVisualViewport = window.visualViewport || null;
    if (this._dailyOperationVisualViewport) {
      this._dailyOperationVisualViewport.addEventListener("scroll", this._onDailyOperationViewportChange, { passive: true });
      this._dailyOperationVisualViewport.addEventListener("resize", this._onDailyOperationViewportChange, { passive: true });
    }
    this._dailyOperationGlobalListenersAttached = true;
  }

  _detachDailyOperationGlobalListeners() {
    if (!this._dailyOperationGlobalListenersAttached) return;
    window.removeEventListener("scroll", this._onDailyOperationViewportChange, true);
    if (this._dailyOperationVisualViewport) {
      this._dailyOperationVisualViewport.removeEventListener("scroll", this._onDailyOperationViewportChange);
      this._dailyOperationVisualViewport.removeEventListener("resize", this._onDailyOperationViewportChange);
    }
    this._dailyOperationVisualViewport = null;
    this._dailyOperationGlobalListenersAttached = false;
  }

  /**
   * Resolve the timeline through its stable registry identity first.  Entity
   * IDs are user-editable in Home Assistant, while translation_key is not.
   * A config override remains useful on older frontends without registry data.
   */
  _dailyOperationEntityId() {
    const hass = this._hass;
    if (!hass || !hass.states) return null;
    const configured = [
      this._panelConfig.daily_operation_timeline_entity,
      this._panelConfig.daily_operation_entity,
      this._panelConfig.dailyOperationTimelineEntity,
    ].filter(Boolean);
    const domain = this._domain();
    const registered = Object.values(hass.entities || {})
      .filter((entry) => entry && entry.entity_id && entry.entity_id.startsWith("sensor.")
        && (entry.translation_key === "daily_operation_timeline"
          || (entry.platform === domain
            && String(entry.unique_id || "").endsWith("daily_operation_timeline"))))
      .map((entry) => entry.entity_id);
    const candidates = [...configured, ...registered, "sensor.omnibattery_daily_operation_timeline"];
    return candidates.find((id) => hass.states[id]) || null;
  }

  _dailyOperationArray(value) {
    const values = Array.isArray(value) ? value : value && Array.isArray(value.values) ? value.values : null;
    if (!values) return null;
    const count = arguments.length > 1 ? arguments[1] : DAILY_OPERATION_BASE_INTERVALS;
    return Array.from({ length: count }, (_, index) => values[index] == null ? null : values[index]);
  }

  _dailyOperationPick(source, keys) {
    if (!source || typeof source !== "object") return undefined;
    for (const key of keys) {
      if (Object.prototype.hasOwnProperty.call(source, key)) return source[key];
    }
    return undefined;
  }

  _dailyOperationBool(value) {
    if (value === true || value === 1) return true;
    return typeof value === "string" && ["true", "on", "yes", "1"].includes(value.toLowerCase());
  }

  _dailyOperationNumber(value) {
    if (value == null || value === "") return null;
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
  }

  _dailyOperationExtensionItems(data) {
    const raw = data && (
      data.extended_projection
      || data.forecast_extension
      || data.extended_intervals
    );
    return Array.isArray(raw) ? raw.filter((item) => item && typeof item === "object") : [];
  }

  _dailyOperationExtensionIndex(item, fallback) {
    const candidate = this._dailyOperationNumber(
      item && (item.extension_index ?? item.index)
    );
    const index = Math.floor(candidate ?? fallback);
    return Math.max(0, Math.min(DAILY_OPERATION_EXTENSION_INTERVALS - 1, index));
  }

  _dailyOperationExtendedArray(base, extension, keys) {
    const result = Array.from({ length: DAILY_OPERATION_TOTAL_INTERVALS }, (_, index) =>
      Array.isArray(base) && index < DAILY_OPERATION_BASE_INTERVALS ? base[index] : null
    );
    extension.forEach((item, fallback) => {
      const value = this._dailyOperationPick(item, keys);
      if (value === undefined) return;
      const index = DAILY_OPERATION_BASE_INTERVALS + this._dailyOperationExtensionIndex(item, fallback);
      result[index] = value;
    });
    return result;
  }

  _dailyOperationState() {
    const entityId = this._dailyOperationEntityId();
    if (!entityId) return null;
    const stateObj = this._hass.states[entityId];
    const attributes = (stateObj && stateObj.attributes) || {};
    const nested = attributes.timeline || attributes.daily_operation_timeline;
    const data = nested && typeof nested === "object" ? { ...attributes, ...nested } : attributes;
    const unavailable = !stateObj || ["unknown", "unavailable"].includes(String(stateObj.state).toLowerCase());
    const series = data.series && typeof data.series === "object" ? data.series : data;
    const operations = data.operations && typeof data.operations === "object" ? data.operations : data;
    const extension = this._dailyOperationExtensionItems(data);
    const pickSeries = (keys) => this._dailyOperationArray(this._dailyOperationPick(series, keys));
    const pickOperation = (keys) => this._dailyOperationArray(this._dailyOperationPick(operations, keys));
    const actualSolarBase = pickSeries(["solar_actual_kwh", "solar_actual"]);
    const forecastSolarBase = pickSeries(["solar_forecast_kwh", "solar_forecast"]);
    const actualConsumptionBase = pickSeries(["consumption_actual_kwh", "consumption_actual", "home_actual_kwh"]);
    const forecastConsumptionBase = pickSeries(["consumption_forecast_kwh", "consumption_forecast", "home_forecast_kwh"]);
    const storedActualSocBase = pickOperation(["actual_soc_pct"]);
    // Managed EV charger: measured and booked energy per quarter (only sent
    // when a charger exists).
    const actualEv = pickOperation(["actual_ev_kwh"]);
    const plannedEv = pickOperation(["planned_ev_kwh"]);
    const forecastSocBase = pickOperation(["planned_soc_pct", "soc_end_pct", "stored_soc_end_pct"]);
    const actualSolar = this._dailyOperationExtendedArray(actualSolarBase, [], []);
    const forecastSolar = this._dailyOperationExtendedArray(
      forecastSolarBase, extension, ["solar_kwh", "solar_forecast_kwh"]
    );
    const actualConsumption = this._dailyOperationExtendedArray(actualConsumptionBase, [], []);
    const forecastConsumption = this._dailyOperationExtendedArray(
      forecastConsumptionBase, extension, ["consumption_kwh", "consumption_forecast_kwh"]
    );
    const storedActualSoc = this._dailyOperationExtendedArray(storedActualSocBase, [], []);
    const forecastSoc = this._dailyOperationExtendedArray(
      forecastSocBase, extension, ["soc_end_pct", "planned_soc_pct", "stored_soc_end_pct"]
    );
    // The same line on the sun the plan decided with (its safety margin off).
    const marginSoc = this._dailyOperationExtendedArray(
      pickOperation(["soc_margin_end_pct"]), extension, ["soc_margin_end_pct"]
    );
    const currentFallback = this._dateParts();
    const fallbackIndex = currentFallback.hour * 4 + Math.floor(currentFallback.minute / 15);
    const currentIndex = Math.max(0, Math.min(DAILY_OPERATION_BASE_INTERVALS - 1,
      Math.floor(this._dailyOperationNumber(data.current_index) ?? fallbackIndex)));
    const currentProgress = this._clamp(
      this._dailyOperationNumber(data.current_progress) ?? (currentFallback.minute % 15) / 15,
      0, 1
    );
    const recorderSoc = data.local_date && data.local_date === this._dailyOperationSocHistoryDate
      ? this._dailyOperationSocHistory : null;
    const actualSoc = Array.from({ length: DAILY_OPERATION_TOTAL_INTERVALS }, (_, index) => {
      const stored = this._dailyOperationValueAt(storedActualSoc, index);
      if (stored != null) return stored;
      return index <= currentIndex ? this._dailyOperationValueAt(recorderSoc, index) : null;
    });
    const rawDecision = this._dailyOperationPick(operations, ["grid_charge_decision"]);
    const actualDecisionBase = this._dailyOperationArray(this._dailyOperationPick(operations, ["actual_grid_charge_decision"]));
    const plannedDecisionBase = this._dailyOperationArray(this._dailyOperationPick(operations, ["planned_grid_charge_decision"]));
    let gridDecisionBase = null;
    if (Array.isArray(rawDecision)) gridDecisionBase = this._dailyOperationArray(rawDecision);
    else if (rawDecision && typeof rawDecision === "object") {
      gridDecisionBase = this._dailyOperationArray(rawDecision.values || rawDecision.planned || rawDecision.actual);
    }
    const actualDecision = this._dailyOperationExtendedArray(actualDecisionBase, [], []);
    const plannedDecision = this._dailyOperationExtendedArray(
      plannedDecisionBase, extension, ["planned_grid_charge_decision", "grid_charge_decision"]
    );
    const gridDecision = this._dailyOperationExtendedArray(
      gridDecisionBase, extension, ["grid_charge_decision", "planned_grid_charge_decision"]
    );
    const flags = this._dailyOperationPick(data, ["dst_flags", "local_time_flags"]);
    const flagArray = Array.from({ length: DAILY_OPERATION_TOTAL_INTERVALS }, (_, index) =>
      Array.isArray(flags) && index < DAILY_OPERATION_BASE_INTERVALS ? flags[index] : null
    );
    const skippedBase = this._dailyOperationArray(this._dailyOperationPick(data, ["dst_skipped"]));
    const repeatedBase = this._dailyOperationArray(this._dailyOperationPick(data, ["dst_repeated"]));
    const skipped = this._dailyOperationExtendedArray(skippedBase, [], []);
    const repeated = this._dailyOperationExtendedArray(repeatedBase, [], []);
    const extensionHorizon = data.extended_horizon && typeof data.extended_horizon === "object"
      ? data.extended_horizon : {};
    const extensionCount = Math.max(0, Math.min(DAILY_OPERATION_EXTENSION_INTERVALS, Math.floor(
      this._dailyOperationNumber(extensionHorizon.interval_count) ?? DAILY_OPERATION_DEFAULT_EXTENSION_INTERVALS
    )));
    // Whole hours, so the hour grid and its labels stay aligned.
    const totalIntervals = DAILY_OPERATION_BASE_INTERVALS + Math.ceil(extensionCount / 4) * 4;
    const extensionSkipped = Array.isArray(extensionHorizon.dst_skipped)
      ? extensionHorizon.dst_skipped : [];
    const extensionRepeated = Array.isArray(extensionHorizon.dst_repeated)
      ? extensionHorizon.dst_repeated : [];
    for (let index = 0; index < DAILY_OPERATION_EXTENSION_INTERVALS; index++) {
      skipped[DAILY_OPERATION_BASE_INTERVALS + index] = extensionSkipped[index] ?? null;
      repeated[DAILY_OPERATION_BASE_INTERVALS + index] = extensionRepeated[index] ?? null;
    }
    // Prices per interval: today in ``series``, after midnight in the
    // extended horizon. Display only; empty without dynamic pricing. The
    // export price comes only when it differs from the grid price.
    const pickPrices = (key) => {
      const base = pickSeries([key]);
      const extension = Array.isArray(extensionHorizon[key]) ? extensionHorizon[key] : [];
      return Array.from({ length: DAILY_OPERATION_TOTAL_INTERVALS }, (_, index) =>
        this._dailyOperationNumber(index < DAILY_OPERATION_BASE_INTERVALS
          ? base && base[index]
          : extension[index - DAILY_OPERATION_BASE_INTERVALS])
      );
    };
    const price = pickPrices("price_per_kwh");
    const exportPrice = pickPrices("export_price_per_kwh");
    // What the plan keeps free on the grid for a planned load (evcc): per
    // interval one { name, kwh, exact } per device, laid out like the price.
    const plannedLoadBase = pickSeries(["planned_load"]);
    const extensionPlannedLoad = Array.isArray(extensionHorizon.planned_load)
      ? extensionHorizon.planned_load : [];
    const plannedLoad = Array.from({ length: DAILY_OPERATION_TOTAL_INTERVALS }, (_, index) => {
      const loads = index < DAILY_OPERATION_BASE_INTERVALS
        ? plannedLoadBase && plannedLoadBase[index]
        : extensionPlannedLoad[index - DAILY_OPERATION_BASE_INTERVALS];
      return Array.isArray(loads) ? loads.filter((load) => load && typeof load === "object") : [];
    });
    const isSkipped = Array.from({ length: DAILY_OPERATION_TOTAL_INTERVALS }, (_, index) =>
      this._dailyOperationBool(skipped && skipped[index]) || String(flagArray[index] || "").toLowerCase() === "dst_skipped"
    );
    const isRepeated = Array.from({ length: DAILY_OPERATION_TOTAL_INTERVALS }, (_, index) =>
      this._dailyOperationBool(repeated && repeated[index]) || String(flagArray[index] || "").toLowerCase() === "dst_repeated"
    );
    const sourceData = data.sources && typeof data.sources === "object" ? data.sources : {};
    const source = (kind) => {
      const keys = kind === "solar"
        ? ["solar_forecast", "solar", "solar_source"]
        : kind === "consumption"
          ? ["consumption_forecast", "consumption", "consumption_source"]
          : ["operation_plan", "plan", "operation_source"];
      const value = this._dailyOperationPick(sourceData, keys) ?? data[`${kind}_forecast_source`];
      return value == null ? null : String(value);
    };
    const fallbackReason = (kind) => {
      const value = this._dailyOperationPick(sourceData, kind === "solar"
        ? ["solar_fallback_reason", "solar_forecast_fallback_reason"]
        : ["consumption_fallback_reason", "consumption_forecast_fallback_reason"]
      ) ?? data[`${kind}_fallback_reason`];
      return value == null || value === "" ? null : String(value);
    };
    const operationArray = (keys, extensionKeys = keys) =>
      this._dailyOperationExtendedArray(
        pickOperation(keys), extension, extensionKeys
      );
    const actualMask = operationArray(["actual_action_mask"], []);
    const plannedActions = operationArray(
      ["planned_action_mask"], ["planned_action_mask", "action_mask"]
    );
    const actualCoexistence = operationArray(["actual_coexistence_mask"], []);
    const plannedCoexistence = operationArray(
      ["planned_coexistence_mask"], ["planned_coexistence_mask", "coexistence_mask"]
    );
    const actualContext = operationArray(["actual_context_mask"], []);
    const plannedContext = operationArray(
      ["planned_context_mask"], ["planned_context_mask", "context_mask"]
    );
    const actualSource = operationArray(["actual_source", "actual_sources"], []);
    const plannedSource = operationArray(
      ["planned_source", "planned_sources"], ["planned_source", "source"]
    );
    const delayUntil = operationArray(["delay_until", "planned_delay_until"], ["delay_until"]);
    const chargePower = operationArray(
      ["charge_power_w", "actual_charge_power_w", "planned_charge_power_w"],
      ["charge_power_w"]
    );
    const dischargePower = operationArray(
      ["discharge_power_w", "actual_discharge_power_w", "planned_discharge_power_w"],
      ["discharge_power_w"]
    );
    const solarToBattery = operationArray(["solar_to_battery_kwh"], ["solar_to_battery_kwh"]);
    const gridToBattery = operationArray(["grid_to_battery_kwh"], ["grid_to_battery_kwh"]);
    const chargeToBattery = operationArray(
      ["charge_to_battery_kwh"], ["charge_to_battery_kwh"]
    );
    const actualChargeToBattery = operationArray(["actual_charge_to_battery_kwh"], []);
    const plannedChargeToBattery = operationArray(
      ["planned_charge_to_battery_kwh"], ["charge_to_battery_kwh"]
    );
    const dischargeFromBattery = operationArray(
      ["discharge_from_battery_kwh"], ["discharge_from_battery_kwh"]
    );
    const actualDischargeFromBattery = operationArray(["actual_discharge_from_battery_kwh"], []);
    const plannedDischargeFromBattery = operationArray(
      ["planned_discharge_from_battery_kwh", "battery_to_home_kwh"],
      ["discharge_from_battery_kwh", "battery_to_home_kwh"]
    );
    const batteryToHome = operationArray(["battery_to_home_kwh"], ["battery_to_home_kwh"]);
    const storedEnergyEnd = operationArray(
      ["stored_energy_end_kwh"], ["stored_energy_end_kwh"]
    );
    const socEnd = operationArray(
      ["soc_end_pct", "stored_soc_end_pct"], ["soc_end_pct"]
    );
    const realtimeMode = ["real_time", "realtime_price", "realtime"].some((mode) =>
      String(data.mode || "").toLowerCase().replace(/[- ]/g, "_").includes(mode)
    );
    const hasFutureValues = [plannedActions, forecastSolar, forecastConsumption, forecastSoc].some((array) =>
      Array.isArray(array) && array.slice(currentIndex + 1).some((value) =>
        this._dailyOperationNumber(value) != null && this._dailyOperationNumber(value) !== 0
      )
    );
    // Operation masks are structurally emitted as 96 zeroes even if the
    // manager is absent.  A zero-valued energy/SOC sample is still genuine
    // evidence, but zero masks alone must not make an empty DTO look valid.
    const hasSeriesEvidence = [actualSolar, forecastSolar, actualConsumption, forecastConsumption, actualSoc, forecastSoc]
      .some((array) => Array.isArray(array) && array.some((value) => this._dailyOperationNumber(value) != null));
    const hasActionEvidence = [actualMask, plannedActions]
      .some((array) => Array.isArray(array) && array.some((value) => (this._dailyOperationNumber(value) || 0) !== 0));
    const hasValues = data.timeline_available !== false && (hasSeriesEvidence || hasActionEvidence);
    const hourlyBalanceState = this._stateFor(this._index().byKey, "hourly_balance");
    const { byKey } = this._index();
    // The sun the plan decided with: the safety margin is the same share of
    // every interval, taken off only while predictive charging plans.
    // shortcut: the live margin over the drawn curve, so an excluded device's
    // claim (kWh off both curves) reads a little high; publish the plan's own
    // series if that ever shows.
    const predictiveState = this._stateFor(byKey, K.predictiveSwitch);
    const solarMarginFactor = predictiveState && predictiveState.state === "on"
      ? 1 - this._clamp(this._num(this._stateFor(byKey, "predictive_safety_margin_pct")) || 0, 0, 100) / 100
      : 1;
    return {
      entityId, stateObj, data, unavailable, hasValues,
      hourlyBalanceEnabled: Boolean(hourlyBalanceState && hourlyBalanceState.state === "on")
        || actualContext.some((value) => ((this._dailyOperationNumber(value) || 0) & DAILY_OPERATION_CONTEXT_HOURLY_BALANCE) !== 0),
      holdSeen: [actualContext, plannedContext].some((array) => Array.isArray(array)
        && array.some((value) => ((this._dailyOperationNumber(value) || 0) & DAILY_OPERATION_CONTEXT_BATTERY_HOLD) !== 0)),
      localDate: data.local_date || null,
      timezone: data.timezone || null,
      generatedAt: data.generated_at || null,
      planEvaluatedAt: data.plan_evaluated_at || null,
      planCheckedAt: (this._stateFor(byKey, K.predictiveActive) || { attributes: {} }).attributes.evaluation_time,
      setpointInfo: data.setpoint && typeof data.setpoint === "object" ? data.setpoint : null,
      delayInfo: data.delay && typeof data.delay === "object" ? data.delay : null,
      currentIndex, currentProgress, totalIntervals,
      mode: data.mode == null ? null : String(data.mode),
      stale: this._dailyOperationBool(data.stale),
      staleReason: data.stale_reason == null ? null : String(data.stale_reason),
      actualSolar, forecastSolar, actualConsumption, forecastConsumption, actualSoc, forecastSoc,
      marginSoc, solarMarginFactor,
      actualEv, plannedEv,
      price, exportPrice, plannedLoad,
      actualMask,
      plannedMask: plannedActions,
      actualCoexistence,
      plannedCoexistence,
      actualContext,
      plannedContext,
      actualSource,
      plannedSource,
      gridDecision, actualDecision, plannedDecision,
      delayUntil,
      chargePower,
      dischargePower,
      coverage: pickSeries(["actual_coverage_s", "coverage_s"]),
      solarCoverage: pickSeries(["solar_actual_coverage_s", "actual_coverage_s", "coverage_s"]),
      consumptionCoverage: pickSeries(["consumption_actual_coverage_s", "actual_coverage_s", "coverage_s"]),
      solarToBattery,
      gridToBattery,
      chargeToBattery,
      actualChargeToBattery,
      plannedChargeToBattery,
      dischargeFromBattery,
      actualDischargeFromBattery,
      plannedDischargeFromBattery,
      batteryToHome,
      storedEnergyEnd,
      socEnd,
      observedSeconds: this._dailyOperationPick(operations, [
        "observed_seconds_by_action_by_interval",
        "observed_seconds_by_action",
      ]),
      isSkipped, isRepeated, source, fallbackReason,
      realtimeNoFuture: realtimeMode && !hasFutureValues,
    };
  }

  _dailyOperationMaskAt(array, index) {
    if (!Array.isArray(array) || array[index] == null) return null;
    const value = this._dailyOperationNumber(array[index]);
    return value == null ? null : value | 0;
  }

  _dailyOperationValueAt(array, index) {
    return Array.isArray(array) ? this._dailyOperationNumber(array[index]) : null;
  }

  _dailyOperationChoiceAt(array, index) {
    if (!Array.isArray(array) || array[index] == null || array[index] === "") return null;
    return String(array[index]).toLowerCase();
  }

  _dailyOperationActionBits(mask) {
    const value = Number(mask) || 0;
    return [1, 2, 4].filter((bit) => (value & bit) !== 0);
  }

  _dailyOperationActionKey(bit) {
    return bit === 1 ? "solar" : bit === 2 ? "grid" : "discharge";
  }

  _dailyOperationActionLabel(key) {
    return this._t(key === "solar" ? "dailyOperationSolarCharge" : key === "grid" ? "dailyOperationGridCharge"
      : key === "sale" ? "grpGridSale" : "dailyOperationDischarge");
  }

  _dailyOperationStatus(snapshot, index) {
    if (index < snapshot.currentIndex) return "real";
    if (index === snapshot.currentIndex) return "current";
    return "forecast";
  }

  _dailyOperationStatusLabel(status) {
    return this._t(status === "real" ? "dailyOperationReal" : status === "current" ? "dailyOperationCurrent" : "dailyOperationForecast");
  }

  _dailyOperationTimeRange(index) {
    const start = index * 15;
    const end = start + 15;
    const clock = (minutes) => {
      const absoluteHour = Math.floor(minutes / 60);
      const dayOffset = Math.floor(absoluteHour / 24);
      const hour = absoluteHour % 24;
      const suffix = dayOffset ? ` (+${dayOffset})` : "";
      return `${String(hour).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}${suffix}`;
    };
    return `${clock(start)}–${clock(end)}`;
  }

  _dailyOperationSourceLabel(value) {
    if (!value) return null;
    const normalized = String(value).toLowerCase();
    const sourceKeys = {
      provider: "dailyOperationProvider",
      profile: "dailyOperationConsumptionProfile",
      legacy_daily: "dailyOperationLegacyDaily",
      dynamic_schedule: "dailyOperationDynamicSchedule",
      time_slot: "dailyOperationTimeSlot",
      profile_projection: "dailyOperationProfileProjection",
      unavailable: "dailyOperationUnavailable",
      zero_fallback: "dailyOperationZeroFallback",
      fallback: "dailyOperationGenericFallback",
      runtime_command: "dailyOperationRuntimeCommand",
      runtime_measured: "dailyOperationRuntimeMeasured",
    };
    if (sourceKeys[normalized]) return this._t(sourceKeys[normalized]);
    if (normalized.includes("learned")) return this._t("dailyOperationLearned");
    if (normalized.includes("sinus")) return this._t("dailyOperationSinusoidal");
    return String(value).replace(/_/g, " ");
  }

  _dailyOperationSourceIsObserved(value) {
    if (!value) return true; // Preserve the legacy contract when no per-cell source exists.
    return !/(?:^|[_ -])(command|unavailable|unknown|error)(?:$|[_ -])/i.test(String(value));
  }

  _dailyOperationActionKind(item) {
    if (item.status === "forecast") return this._t("dailyOperationPlan");
    return item.observationTrusted ? this._t("dailyOperationObserved") : this._t("dailyOperationCommanded");
  }

  _dailyOperationUntrustedSourceLabel(item) {
    if (item.observationTrusted || !item.operationSource) return null;
    // "Commanded" on the action row already says the quarter was not measured.
    if (/(?:^|[_ -])command(?:$|[_ -])/i.test(String(item.operationSource))) return null;
    return this._dailyOperationSourceLabel(item.operationSource);
  }

  _dailyOperationReasonDict() {
    return DAILY_OPERATION_REASON_I18N[this._lang2()] || DAILY_OPERATION_REASON_I18N.en;
  }

  _dailyOperationFallbackReasonLabel(value, phase = "during") {
    const dictionary = this._dailyOperationReasonDict();
    const labels = String(value || "").split(";").map((part) => part.trim()).filter(Boolean)
      // A day with no sun left legitimately has no budget and no future energy
      // in the learned profile. Both are diagnostics only while PV could still
      // be producing, otherwise every installation warns all night. The phase
      // needs an hour of zero production to settle, so the sun position cuts
      // the empty-budget notice off at sunset instead of an hour later.
      .filter((part) => {
        const reason = part.toLowerCase();
        if (reason === "zero_budget") return phase === "during" && this._isDaytime();
        if (reason === "learned_shape_no_future_energy") return phase !== "after";
        return true;
      })
      .map((part) => {
        const normalized = part.toLowerCase();
        let key = DAILY_OPERATION_REASON_KEYS[normalized];
        if (!key && normalized.endsWith("_normalization")) key = "normalizationFailed";
        else if (!key && normalized.startsWith("load:")) key = "loadFailed";
        else if (!key && normalized.startsWith("save:")) key = "saveFailed";
        else if (!key && normalized.startsWith("backfill:")) key = "historyUnavailable";
        else if (!key && normalized.startsWith("profile invalidated")) key = "profileReset";
        return dictionary[key || "fallbackUnavailable"];
      });
    return [...new Set(labels)].join(" · ");
  }

  _dailyOperationStaleReasonLabel(value) {
    if (!value) return "";
    const normalized = String(value).trim().toLowerCase();
    const dictionary = this._dailyOperationReasonDict();
    if (normalized === "projection_unavailable") return dictionary.projectionUnavailable;
    if (normalized.startsWith("projection:")) return dictionary.projectionFailed;
    if (normalized.startsWith("runtime:")) return dictionary.runtimeFailed;
    return dictionary.updateFailed;
  }

  _dailyOperationItem(snapshot, index) {
    const status = this._dailyOperationStatus(snapshot, index);
    const actualMask = this._dailyOperationMaskAt(snapshot.actualMask, index);
    const plannedMask = this._dailyOperationMaskAt(snapshot.plannedMask, index);
    let mask = status === "forecast" ? plannedMask : actualMask;
    if (status === "current") {
      // The tooltip labels this interval as observed, so never merge actions
      // projected for its remaining minutes into the observed mask.
      mask = actualMask || 0;
    }
    // Below 2.5 Wh (10 W over the quarter) a flow is noise (#853). The quarter in
    // progress is still adding up, so it keeps its colours.
    if (status !== "current") {
      const flows = status === "forecast"
        ? [snapshot.solarToBattery, snapshot.gridToBattery, snapshot.plannedDischargeFromBattery]
        : [snapshot.actualChargeToBattery, snapshot.actualChargeToBattery, snapshot.actualDischargeFromBattery];
      flows.forEach((array, position) => {
        const kwh = this._dailyOperationValueAt(array, index);
        if (kwh == null || kwh >= DAILY_OPERATION_ACTION_MIN_KWH) return;
        // Forecast noise inside a stretch of the same planned action keeps its
        // colour: sun and house in balance is not the battery stopping.
        const bit = 1 << position;
        const bounded = (step) => {
          for (let i = index + step; ((this._dailyOperationMaskAt(snapshot.plannedMask, i) || 0) & bit) !== 0; i += step) {
            const near = this._dailyOperationValueAt(array, i);
            if (near == null || near >= DAILY_OPERATION_ACTION_MIN_KWH) return true;
          }
          return false;
        };
        if (!(status === "forecast" && bounded(-1) && bounded(1))) mask &= ~bit;
      });
    }
    if (snapshot.isSkipped[index]) mask = 0;
    const contextActual = this._dailyOperationMaskAt(snapshot.actualContext, index);
    const contextPlanned = this._dailyOperationMaskAt(snapshot.plannedContext, index);
    let context = status === "forecast" ? contextPlanned : contextActual;
    if (status === "current") context = contextActual || 0;
    const decision = this._dailyOperationChoiceAt(snapshot.gridDecision, index) ||
      (status === "forecast" ? this._dailyOperationChoiceAt(snapshot.plannedDecision, index) : this._dailyOperationChoiceAt(snapshot.actualDecision, index));
    const operationSource = this._dailyOperationChoiceAt(
      status === "forecast" ? snapshot.plannedSource : snapshot.actualSource,
      index
    );
    const actionSeconds = {};
    if (snapshot.observedSeconds && typeof snapshot.observedSeconds === "object") {
      for (const bit of [1, 2, 4]) {
        const key = this._dailyOperationActionKey(bit);
        if (Array.isArray(snapshot.observedSeconds)) {
          const cellDurations = snapshot.observedSeconds[index] || {};
          const canonical = key === "solar" ? "solar_charge" : key === "grid" ? "grid_charge" : "discharge";
          actionSeconds[key] = this._dailyOperationNumber(
            cellDurations[key] ?? cellDurations[canonical] ?? cellDurations[String(bit)]
          );
        } else {
          const source = snapshot.observedSeconds[key]
            || snapshot.observedSeconds[`${key}_charge`]
            || snapshot.observedSeconds[String(bit)];
          actionSeconds[key] = this._dailyOperationValueAt(source, index);
        }
      }
    }
    const coexistence = status === "forecast"
      ? this._dailyOperationMaskAt(snapshot.plannedCoexistence, index)
      : this._dailyOperationMaskAt(snapshot.actualCoexistence, index);
    if (status !== "forecast" && this._dailyOperationActionBits(mask).length > 1
      && this._dailyOperationActionBits((coexistence || 0) & mask).length < 2) {
      // A quarter-hour mask is a union of every transition. If those actions
      // were sequential, render the one observed for longest instead of
      // implying that contradictory flows happened at the same time.
      const dominant = this._dailyOperationActionBits(mask).reduce((best, bit) => {
        const key = this._dailyOperationActionKey(bit);
        const bestKey = this._dailyOperationActionKey(best);
        return (actionSeconds[key] || 0) > (actionSeconds[bestKey] || 0) ? bit : best;
      });
      mask = dominant;
    }
    // The plan (or the order in force) exports battery energy on purpose: an
    // action of its own, also while part of the discharge covers the house.
    const sale = ((context || 0) & DAILY_OPERATION_CONTEXT_BATTERY_SALE) !== 0
      && (status === "forecast" || ((mask || 0) & 4) !== 0);
    const actions = this._dailyOperationActionBits(sale ? mask & ~4 : mask).map((bit) => this._dailyOperationActionKey(bit));
    if (sale) {
      actions.unshift("sale");
      actionSeconds.sale = actionSeconds.discharge;
    }
    const solar = status === "forecast"
      ? this._dailyOperationValueAt(snapshot.forecastSolar, index)
      : this._dailyOperationValueAt(snapshot.actualSolar, index);
    const consumption = status === "forecast"
      ? this._dailyOperationValueAt(snapshot.forecastConsumption, index)
      : this._dailyOperationValueAt(snapshot.actualConsumption, index);
    const projectedSolarChargePending = status === "current"
      && ((plannedMask || 0) & 1) !== 0
      && ((actualMask || 0) & 1) === 0;
    const solarSurplus = solar != null && consumption != null && solar > consumption + 0.000001;
    const solarOpportunity = !snapshot.isSkipped[index] && !sale
      && ((mask || 0) & 1) === 0
      && (projectedSolarChargePending || solarSurplus);
    const delayState = String(snapshot.delayInfo?.state || snapshot.delayInfo?.status || "").toLowerCase();
    // Missing means an older payload, which remains compatible. An explicit
    // false is authoritative and suppresses stale stored boundaries/statuses.
    const delayEnabled = !snapshot.delayInfo || snapshot.delayInfo.enabled == null
      || this._dailyOperationBool(snapshot.delayInfo.enabled);
    const weeklyDelayBypassed = Boolean(snapshot.delayInfo && (
      snapshot.delayInfo.weekly_full_charge_bypasses_delay === true
      || delayState.trim() === "skipped - full charge day"
    ));
    const topLevelDelay = index === snapshot.currentIndex && (
      delayState.startsWith("delayed") || [
        "waiting for solar", "waiting for forecast", "waiting_for_solar", "waiting", "blocked",
      ].includes(delayState)
    );
    const delayUntil = weeklyDelayBypassed
      ? null
      : ((Array.isArray(snapshot.delayUntil) ? snapshot.delayUntil[index] : null) ??
        (topLevelDelay && snapshot.delayInfo ? snapshot.delayInfo.estimated_unlock_time || snapshot.delayInfo.unlock_time : null));
    // Older payloads could stamp the delay context on every cell merely because
    // the feature was enabled. Historical/future clocks need a real boundary;
    // boundary-less waiting states are meaningful only for the current cell.
    const delay = delayEnabled && !weeklyDelayBypassed
      && ((delayUntil != null && delayUntil !== "") || topLevelDelay);
    // Delay blocks energy entering the battery, not the underlying solar
    // surplus. Keep that opportunity yellow and overlay the clock context;
    // the absence of a solar action bit keeps the interval out of green.
    const solarWindow = solarOpportunity;
    const setpointState = snapshot.setpointInfo && String(snapshot.setpointInfo.state || snapshot.setpointInfo.status || "").toLowerCase();
    const topLevelSetpoint = index === snapshot.currentIndex && ["charging_to_setpoint", "to_setpoint", "charging"].includes(setpointState);
    const socForecast = this._dailyOperationValueAt(snapshot.forecastSoc, index);
    const socMargin = index > snapshot.currentIndex ? this._dailyOperationValueAt(snapshot.marginSoc, index) : null;
    return {
      index, status, statusLabel: this._dailyOperationStatusLabel(status),
      timeRange: this._dailyOperationTimeRange(index),
      mask: mask || 0, actions, sale, solarWindow, context: context || 0,
      // The context bit is per-cell evidence recorded while the feature was
      // enabled. Gating it on the live switch erased the history of every
      // past cell as soon as hourly balance was turned off.
      hourlyBalance: ((context || 0) & DAILY_OPERATION_CONTEXT_HOURLY_BALANCE) !== 0,
      // The integration blocks discharge to keep the stored energy for later.
      hold: ((context || 0) & DAILY_OPERATION_CONTEXT_BATTERY_HOLD) !== 0,
      decision,
      // A charge the plan booked on its own sun (the forecast minus the
      // safety margin) that the drawn day does not need: the battery is full
      // by then on the plain forecast.
      gridStandby: status === "forecast" && decision === "scheduled" && !actions.includes("grid"),
      operationSource,
      observationTrusted: status === "forecast" || this._dailyOperationSourceIsObserved(operationSource),
      delay, delayUntil: delayUntil == null ? null : String(delayUntil),
      // The payload stamps the setpoint context on every quarter while the
      // setpoint is not reached; only the ones that charge are on their way.
      setpoint: !weeklyDelayBypassed && (
        (((context || 0) & 1) !== 0 && actions.some((action) => action === "solar" || action === "grid"))
        || topLevelSetpoint
      ),
      skipped: snapshot.isSkipped[index], repeated: snapshot.isRepeated[index],
      solarActual: this._dailyOperationValueAt(snapshot.actualSolar, index),
      solarForecast: this._dailyOperationValueAt(snapshot.forecastSolar, index),
      consumptionActual: this._dailyOperationValueAt(snapshot.actualConsumption, index),
      consumptionForecast: this._dailyOperationValueAt(snapshot.forecastConsumption, index),
      evActual: this._dailyOperationValueAt(snapshot.actualEv, index),
      evForecast: this._dailyOperationValueAt(snapshot.plannedEv, index),
      socActual: this._dailyOperationValueAt(snapshot.actualSoc, index),
      socForecast,
      solarMargin: this._dailyOperationSolarMarginAt(snapshot, snapshot.forecastSolar, index),
      // Only where the margin moves the line by a whole point.
      socMargin: socMargin != null && socForecast != null && Math.abs(socMargin - socForecast) >= 1 ? socMargin : null,
      price: this._dailyOperationValueAt(snapshot.price, index),
      exportPrice: this._dailyOperationValueAt(snapshot.exportPrice, index),
      plannedLoad: (Array.isArray(snapshot.plannedLoad) && snapshot.plannedLoad[index]) || [],
      coverage: this._dailyOperationValueAt(snapshot.coverage, index),
      chargePower: this._dailyOperationValueAt(snapshot.chargePower, index),
      dischargePower: this._dailyOperationValueAt(snapshot.dischargePower, index),
      solarToBattery: this._dailyOperationValueAt(snapshot.solarToBattery, index),
      gridToBattery: this._dailyOperationValueAt(snapshot.gridToBattery, index),
      chargeToBattery: this._dailyOperationValueAt(
        status === "forecast" ? snapshot.plannedChargeToBattery : snapshot.actualChargeToBattery,
        index
      ) ?? this._dailyOperationValueAt(snapshot.chargeToBattery, index),
      dischargeFromBattery: this._dailyOperationValueAt(
        status === "forecast" ? snapshot.plannedDischargeFromBattery : snapshot.actualDischargeFromBattery,
        index
      ) ?? this._dailyOperationValueAt(snapshot.dischargeFromBattery, index),
      batteryToHome: this._dailyOperationValueAt(snapshot.batteryToHome, index),
      storedEnergyEnd: this._dailyOperationValueAt(snapshot.storedEnergyEnd, index),
      socEnd: this._dailyOperationValueAt(snapshot.socEnd, index),
      actionSeconds,
    };
  }

  _dailyOperationEscape(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (character) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;",
    }[character]));
  }

  _dailyOperationFormatKwh(value) {
    return value == null ? "—" : `${this._nf(value, 3)} kWh`;
  }

  /** One planned load (evcc) of an interval, as [label, value]. */
  _dailyOperationPlannedLoadText(load) {
    return [
      `${this._t("dailyOperationPlannedLoad")} · ${load.name || ""}`,
      `${this._dailyOperationFormatKwh(this._dailyOperationNumber(load.kwh))} · ` +
        this._t("dailyOperationPlannedEstimated"),
    ];
  }

  _dailyOperationPriceUnit() {
    const code = this._hass && this._hass.config && this._hass.config.currency;
    let symbol = code || "";
    if (code) {
      try {
        const part = new Intl.NumberFormat(this._lang(), { style: "currency", currency: code })
          .formatToParts(0).find((item) => item.type === "currency");
        if (part) symbol = part.value;
      } catch (_err) { /* unknown currency code: keep it as text */ }
    }
    return `${symbol}/kWh`;
  }

  _dailyOperationFormatPrice(value) {
    return value == null ? "—" : `${this._nf(value, 3)} ${this._dailyOperationPriceUnit()}`;
  }

  _dailyOperationFormatPower(value) {
    return value == null ? "—" : `${this._nf(value, 0)} W`;
  }

  _dailyOperationDecisionLabel(decision) {
    if (!decision) return null;
    if (decision === "not_needed") return this._t("dailyOperationNotNeeded");
    if (decision === "not_applicable") return this._t("dailyOperationNoAction");
    if (decision === "unknown") return this._t("dailyOperationUnknown");
    return decision.replace(/_/g, " ");
  }

  _dailyOperationAriaLabel(snapshot, item) {
    const parts = [item.timeRange, item.statusLabel];
    if (item.skipped) parts.push(this._t("dailyOperationDSTSkipped"));
    if (item.repeated) parts.push(this._t("dailyOperationDSTRepeated"));
    if (item.solarActual != null) parts.push(`${this._t("dailyOperationSolar")} (${this._t("dailyOperationReal")}): ${this._dailyOperationFormatKwh(item.solarActual)}`);
    if (item.solarForecast != null) parts.push(`${this._t("dailyOperationSolar")} (${this._t("dailyOperationForecast")}): ${this._dailyOperationFormatKwh(item.solarForecast)}`);
    if (item.solarMargin > 0) parts.push(`${this._t("dailyOperationSolarMargin")}: ${this._dailyOperationFormatKwh(item.solarMargin)}`);
    if (item.consumptionActual != null) parts.push(`${this._t("dailyOperationConsumption")} (${this._t("dailyOperationReal")}): ${this._dailyOperationFormatKwh(item.consumptionActual)}`);
    if (item.consumptionForecast != null) parts.push(`${this._t("dailyOperationConsumption")} (${this._t("dailyOperationForecast")}): ${this._dailyOperationFormatKwh(item.consumptionForecast)}`);
    if (item.evActual != null) parts.push(`${this._t("dailyOperationEv")} (${this._t("dailyOperationReal")}): ${this._dailyOperationFormatKwh(item.evActual)}`);
    if (item.evForecast != null) parts.push(`${this._t("dailyOperationEv")} (${this._t("dailyOperationForecast")}): ${this._dailyOperationFormatKwh(item.evForecast)}`);
    for (const load of item.plannedLoad) parts.push(this._dailyOperationPlannedLoadText(load).join(": "));
    if (item.socActual != null) parts.push(`${this._t("dailyOperationSoc")} (${this._t("dailyOperationReal")}): ${this._nf(item.socActual, 1)} %`);
    if (item.socForecast != null) parts.push(`${this._t("dailyOperationSoc")} (${this._t("dailyOperationForecast")}): ${this._nf(item.socForecast, 1)} %`);
    if (item.socMargin != null) parts.push(`${this._t("dailyOperationSocMargin")}: ${this._nf(item.socMargin, 1)} %`);
    if (item.price != null) parts.push(`${this._t("dailyOperationPrice")}: ${this._dailyOperationFormatPrice(item.price)}`);
    if (item.exportPrice != null) parts.push(`${this._t("dailyOperationExportPrice")}: ${this._dailyOperationFormatPrice(item.exportPrice)}`);
    if (item.coverage != null) parts.push(`${this._t("dailyOperationCoverage")}: ${Math.round(item.coverage)} s`);
    if (item.actions.length) {
      const actionKind = this._dailyOperationActionKind(item);
      parts.push(`${actionKind}: ${item.actions.map((key) => this._dailyOperationActionLabel(key)).join(", ")}`);
    }
    else if (item.solarWindow) parts.push(this._t("dailyOperationSolarWindow"));
    else if (item.hold) parts.push(this._t("dailyOperationHold"));
    else if (item.decision === "not_needed") parts.push(this._t("dailyOperationNotNeeded"));
    else if (!item.gridStandby) parts.push(this._t("dailyOperationNoAction"));
    if (item.gridStandby) parts.push(this._t("dailyOperationGridStandby"));
    const untrustedSource = this._dailyOperationUntrustedSourceLabel(item);
    if (untrustedSource) parts.push(`${this._t("dailyOperationSource")}: ${untrustedSource}`);
    if (item.hourlyBalance) {
      parts.push(`${this._t("dailyOperationCause")}: ${this._t("dailyOperationHourlyBalance")}`);
    }
    if (item.chargePower != null) parts.push(`${this._t("dailyOperationGridCharge")}: ${this._dailyOperationFormatPower(item.chargePower)}`);
    if (item.dischargePower != null) parts.push(`${this._t("dailyOperationDischarge")}: ${this._dailyOperationFormatPower(item.dischargePower)}`);
    if (item.solarToBattery != null) parts.push(`${this._t("dailyOperationSolarCharge")}: ${this._dailyOperationFormatKwh(item.solarToBattery)}`);
    if (item.gridToBattery != null) parts.push(`${this._t("dailyOperationGridCharge")}: ${this._dailyOperationFormatKwh(item.gridToBattery)}`);
    if (item.chargeToBattery != null && item.actions.some((action) => action === "solar" || action === "grid")) {
      parts.push(`${this._t("dailyOperationEnergyToBattery")}: ${this._dailyOperationFormatKwh(item.chargeToBattery)}`);
    }
    if (item.dischargeFromBattery != null && (item.mask & 4)) {
      parts.push(`${this._t("dailyOperationEnergyFromBattery")}: ${this._dailyOperationFormatKwh(item.dischargeFromBattery)}`);
    }
    if (item.batteryToHome != null && item.dischargeFromBattery == null) {
      parts.push(`${this._t("dailyOperationDischarge")}: ${this._dailyOperationFormatKwh(item.batteryToHome)}`);
    }
    for (const action of item.actions) {
      if (item.actionSeconds[action] != null) parts.push(`${this._t("dailyOperationObserved")} · ${this._dailyOperationActionLabel(action)}: ${Math.round(item.actionSeconds[action])} s`);
    }
    if (item.decision) parts.push(`${this._t("dailyOperationMode")}: ${this._dailyOperationDecisionLabel(item.decision)}`);
    if (item.setpoint) parts.push(this._t("dailyOperationSetpoint"));
    if (item.delay) {
      parts.push(item.delayUntil ? this._t("dailyOperationUnlock", { time: item.delayUntil }) : this._t("dailyOperationDelay"));
    }
    if (item.socEnd != null) parts.push(`SOC: ${this._nf(item.socEnd, 1)} %`);
    const solarSource = this._dailyOperationSourceLabel(snapshot.source("solar"));
    const consumptionSource = this._dailyOperationSourceLabel(snapshot.source("consumption"));
    const planSource = this._dailyOperationSourceLabel(snapshot.source("plan"));
    if (solarSource) parts.push(`${this._t("dailyOperationSolar")} · ${this._t("dailyOperationSource")}: ${solarSource}`);
    if (consumptionSource) parts.push(`${this._t("dailyOperationConsumption")} · ${this._t("dailyOperationSource")}: ${consumptionSource}`);
    if (planSource) parts.push(`${this._t("dailyOperationPlan")} · ${this._t("dailyOperationSource")}: ${planSource}`);
    if (snapshot.planEvaluatedAt) parts.push(`${this._t("dailyOperationPlan")}: ${snapshot.planEvaluatedAt}`);
    if (snapshot.generatedAt) parts.push(`${this._t("dailyOperationSource")}: ${snapshot.generatedAt}`);
    if (snapshot.stale) {
      const staleReason = this._dailyOperationStaleReasonLabel(snapshot.staleReason);
      parts.push(staleReason ? `${this._t("dailyOperationStale")}: ${staleReason}` : this._t("dailyOperationStale"));
    }
    return parts.join(". ");
  }

  _dailyOperationTooltipHTML(snapshot, item) {
    const escape = (value) => this._dailyOperationEscape(value);
    const row = (label, value) => `<div class="daily-op-tip-row"><span>${escape(label)}</span><strong>${escape(value)}</strong></div>`;
    const rows = [];
    const useForecast = item.status === "forecast";
    const solar = useForecast ? item.solarForecast : item.solarActual;
    const consumption = useForecast ? item.consumptionForecast : item.consumptionActual;
    const ev = useForecast ? item.evForecast : item.evActual;
    const soc = useForecast ? item.socForecast : item.socActual;
    if (solar != null) rows.push(row(this._t("dailyOperationSolar"), this._dailyOperationFormatKwh(solar)));
    if (item.solarMargin > 0) rows.push(row(this._t("dailyOperationSolarMargin"), this._dailyOperationFormatKwh(item.solarMargin)));
    if (consumption != null) rows.push(row(this._t("dailyOperationConsumption"), this._dailyOperationFormatKwh(consumption)));
    if (ev != null) rows.push(row(this._t("dailyOperationEv"), this._dailyOperationFormatKwh(ev)));
    for (const load of item.plannedLoad) rows.push(row(...this._dailyOperationPlannedLoadText(load)));
    if (soc != null) rows.push(row(this._t("dailyOperationSoc"), `${this._nf(soc, 1)} %`));
    if (item.socMargin != null) rows.push(row(this._t("dailyOperationSocMargin"), `${this._nf(item.socMargin, 1)} %`));
    if (item.price != null) rows.push(row(this._t("dailyOperationPrice"), this._dailyOperationFormatPrice(item.price)));
    if (item.exportPrice != null) rows.push(row(this._t("dailyOperationExportPrice"), this._dailyOperationFormatPrice(item.exportPrice)));
    const actionLabels = item.actions.length
      ? item.actions.map((key) => this._dailyOperationActionLabel(key)).join(", ")
      : item.solarWindow ? this._t("dailyOperationSolarWindow")
        : item.hold ? this._t("dailyOperationHold")
        : item.decision === "not_needed" ? this._t("dailyOperationNotNeeded") : this._t("dailyOperationNoAction");
    rows.push(row(this._dailyOperationActionKind(item), actionLabels));
    const untrustedSource = this._dailyOperationUntrustedSourceLabel(item);
    if (untrustedSource) rows.push(row(this._t("dailyOperationSource"), untrustedSource));
    if (item.hourlyBalance) {
      rows.push(row(this._t("dailyOperationCause"), this._t("dailyOperationHourlyBalance")));
    }
    if (item.chargeToBattery != null && item.actions.some((action) => action === "solar" || action === "grid")) {
      rows.push(row(this._t("dailyOperationEnergyToBattery"), this._dailyOperationFormatKwh(item.chargeToBattery)));
    }
    if (item.dischargeFromBattery != null && (item.mask & 4)) {
      rows.push(row(this._t("dailyOperationEnergyFromBattery"), this._dailyOperationFormatKwh(item.dischargeFromBattery)));
    }
    if (item.setpoint) rows.push(row(this._t("dailyOperationMode"), this._t("dailyOperationSetpoint")));
    if (item.delay) rows.push(row(this._t("dailyOperationDelay"), item.delayUntil ? this._t("dailyOperationUnlock", { time: item.delayUntil }) : this._t("dailyOperationDelay")));
    if (item.repeated) rows.push(row(this._t("dailyOperationDSTRepeated"), this._t("dailyOperationDSTRepeated")));
    return `<div class="daily-op-tip-head"><strong>${escape(item.timeRange)}</strong><span>${escape(item.statusLabel)}</span></div>` + rows.join("");
  }

  /** The one cell of the chart that Tab reaches. */
  _dailyOperationTabStop(cell) {
    const ref = this._r.dailyOperation;
    if (!ref || !cell || ref.tabStop === cell) return;
    if (ref.tabStop) ref.tabStop.tabIndex = -1;
    cell.tabIndex = 0;
    ref.tabStop = cell;
  }

  _showDailyOperationTooltip(index, cell) {
    const ref = this._r.dailyOperation;
    const snapshot = this._dailyOperationSnapshot;
    if (!ref || !snapshot || snapshot.unavailable) return;
    const item = this._dailyOperationItem(snapshot, index);
    if (this._dailyOpTooltipCell && this._dailyOpTooltipCell !== cell) {
      this._dailyOpTooltipCell.removeAttribute("aria-describedby");
    }
    ref.tooltip.innerHTML = this._dailyOperationTooltipHTML(snapshot, item);
    ref.tooltip.hidden = false;
    ref.tooltip.setAttribute("aria-label", this._dailyOperationAriaLabel(snapshot, item));
    cell.setAttribute("aria-describedby", ref.tooltip.id);
    this._dailyOpTooltipCell = cell;
    const cellRect = cell.getBoundingClientRect();
    const tipWidth = ref.tooltip.offsetWidth || 250;
    const tipHeight = ref.tooltip.offsetHeight || 100;
    const visualViewport = window.visualViewport;
    const viewportLeft = visualViewport ? visualViewport.offsetLeft : 0;
    const viewportTop = visualViewport ? visualViewport.offsetTop : 0;
    const viewportRight = viewportLeft + (visualViewport ? visualViewport.width : window.innerWidth);
    const viewportBottom = viewportTop + (visualViewport ? visualViewport.height : window.innerHeight);
    let left = cellRect.left + cellRect.width / 2 - tipWidth / 2;
    const above = cellRect.top - tipHeight - 8;
    const below = cellRect.bottom + 8;
    let top = above >= viewportTop + 8 ? above
      : below + tipHeight <= viewportBottom - 8 ? below
        : this._clamp(above, viewportTop + 8, Math.max(viewportTop + 8, viewportBottom - tipHeight - 8));
    left = this._clamp(left, viewportLeft + 8, Math.max(viewportLeft + 8, viewportRight - tipWidth - 8));
    ref.tooltip.style.left = `${left}px`;
    ref.tooltip.style.top = `${top}px`;
  }

  _hideDailyOperationTooltip() {
    const ref = this._r.dailyOperation;
    if (!ref) return;
    ref.tooltip.hidden = true;
    ref.tooltip.removeAttribute("aria-label");
    if (this._dailyOpTooltipCell) {
      this._dailyOpTooltipCell.removeAttribute("aria-describedby");
      this._dailyOpTooltipCell = null;
    }
  }

  _scrollDailyOperation(direction) {
    const ref = this._r.dailyOperation;
    if (!ref) return;
    ref.scrollState.manual = true;
    const amount = Math.max(160, ref.viewport.clientWidth * 0.72);
    if (typeof ref.viewport.scrollBy === "function") {
      ref.viewport.scrollBy({ left: direction * amount, behavior: "smooth" });
    } else {
      ref.viewport.scrollLeft += direction * amount;
    }
  }

  _centerDailyOperationNow(snapshot) {
    const ref = this._r.dailyOperation;
    if (!ref || ref.scrollState.initialized || ref.scrollState.manual) return;
    const center = () => {
      if (ref.scrollState.initialized || ref.scrollState.manual) return;
      if (!ref.viewport.clientWidth) return;
      // Put "now" in the middle of the first view. The part after midnight
      // may fill the right half in the evening; in the first hours of the
      // day the view starts at 00:00, as there is nothing before it.
      const intervalWidth = ref.stage.scrollWidth / this._dailyOperationTotalIntervals();
      const now = (snapshot.currentIndex + snapshot.currentProgress) * intervalWidth;
      const max = Math.max(0, ref.viewport.scrollWidth - ref.viewport.clientWidth);
      ref.scrollState.programmaticUntil = Date.now() + 250;
      ref.viewport.scrollLeft = Math.max(0, Math.min(max, now - ref.viewport.clientWidth / 2));
      ref.scrollState.initialized = true;
      this._updateDailyOperationNav();
    };
    if (ref.viewport.clientWidth) center();
    else if (typeof requestAnimationFrame === "function") requestAnimationFrame(center);
  }

  /** Quarters on the chart now: today plus as far after midnight as the
   *  plan reaches (see _applyDailyOperationSpan). */
  _dailyOperationTotalIntervals() {
    const ref = this._r.dailyOperation;
    return (ref && ref.totalIntervals)
      || DAILY_OPERATION_BASE_INTERVALS + DAILY_OPERATION_DEFAULT_EXTENSION_INTERVALS;
  }

  /** Size the chart to the snapshot's span; hours past it are hidden. */
  _applyDailyOperationSpan(snapshot) {
    const ref = this._r.dailyOperation;
    const total = snapshot.totalIntervals;
    if (!ref || !total || ref.totalIntervals === total) return;
    ref.totalIntervals = total;
    const hours = total / 4;
    if (ref.stage && ref.stage.style && typeof ref.stage.style.setProperty === "function") {
      ref.stage.style.setProperty("--daily-op-hours", String(hours));
    }
    if (ref.svg) {
      ref.svg.setAttribute("viewBox", `0 24 ${total * 10} 146`);
      // The SVG draws with overflow visible: lines past the span would widen
      // the scroll area.
      const gridLines = ref.svg.querySelector(".daily-op-grid-lines");
      if (gridLines) {
        gridLines.innerHTML =
          Array.from({ length: 6 }, (_, i) => `<line x1="0" y1="${32 + i * 26.4}" x2="${total * 10}" y2="${32 + i * 26.4}"/>`).join("") +
          Array.from({ length: hours + 1 }, (_, i) => `<line class="daily-op-hour-line" x1="${i * 40}" y1="24" x2="${i * 40}" y2="170"/>`).join("");
      }
    }
    for (const container of [ref.labels, ref.hours]) {
      if (!container || !container.children) continue;
      Array.from(container.children).forEach((child, hour) => { child.hidden = hour >= hours; });
    }
  }

  _updateDailyOperationNav() {
    const ref = this._r.dailyOperation;
    if (!ref) return;
    const max = Math.max(0, ref.viewport.scrollWidth - ref.viewport.clientWidth);
    ref.previous.disabled = ref.viewport.scrollLeft <= 2;
    ref.next.disabled = ref.viewport.scrollLeft >= max - 2;
    ref.now.disabled = ref.previous.disabled && ref.next.disabled; // all in view
    // The axes end where the plot does, above the scroll bar.
    ref.card.style.setProperty("--daily-op-bar", `${ref.viewport.offsetHeight - ref.viewport.clientHeight}px`);
  }

  _dailyOperationPlotValues(values, coverage, snapshot, future) {
    if (!Array.isArray(values)) return values;
    const plotted = values.slice();
    if (future) return plotted;
    const index = snapshot.currentIndex;
    const value = this._dailyOperationNumber(plotted[index]);
    const seconds = this._dailyOperationValueAt(coverage, index);
    const previous = this._dailyOperationValueAt(plotted, index - 1);
    // The live capture contains energy accumulated so far, so the open cell
    // has to be completed before it is comparable with the closed 15-minute
    // cells. Scaling it (value * 900 / seconds) divides by a small number
    // early in the quarter: an energy sensor that reports every 30 s leaves
    // ~0 kWh over the first minute, which collapsed the point and made the
    // forecast hand-off read as a spike -- and dropping it below a minute
    // punched a 30-minute hole straddling the now marker. Complete it from
    // the previous closed quarter instead: energy already seen plus that
    // quarter's share of the time still to come. Continuous at both ends
    // (all of `previous` at 0 s, all of `value` at 900 s), no small divisor.
    if (seconds != null && seconds < 900 && (value != null || previous != null)) {
      plotted[index] = (value ?? 0) + (previous ?? 0) * (900 - seconds) / 900;
    }
    return plotted;
  }

  _dailyOperationForecastPlotValues(values, actual, snapshot) {
    if (!Array.isArray(values)) return values;
    const plotted = values.slice();
    const index = snapshot.currentIndex;
    const observed = this._dailyOperationValueAt(actual, index);
    // The projection for the open quarter contains only its remaining energy,
    // while the observed series is plotted as a complete quarter. Do not put
    // those different quantities at the same "now" coordinate: use the
    // observed point as the visual hand-off and keep forecast data unchanged
    // from the next interval onward. Without an observed point the open cell
    // is dropped as well, so the forecast never draws its partial remainder
    // at the now marker.
    if (!snapshot.isSkipped[index]) plotted[index] = observed;
    return plotted;
  }

  // Where the local day sits relative to observed PV: "before" until the first
  // production, "during" while it can still produce, "after" once a sustained
  // run of covered zero intervals says it has stopped. A provider curve can
  // remain optimistic past that point, and several fallback reasons only
  // describe the ordinary state of a day with no sun left.
  // ponytail: clock-blind, so an outage longer than the run still reads as
  // sunset; the real fix is a sunset timestamp in the payload.
  _dailyOperationSolarPhase(snapshot) {
    const actual = snapshot.actualSolar;
    if (!Array.isArray(actual)) return "before";
    const index = snapshot.currentIndex;
    // The open cell is not evidence until it has a minute of coverage, so step
    // over it rather than letting it break the run every quarter of an hour.
    const openCoverage = this._dailyOperationValueAt(snapshot.solarCoverage, index);
    const last = openCoverage != null && openCoverage >= 60 ? index : index - 1;
    const produced = actual
      .slice(0, Math.max(0, last + 1))
      .some((value) => (this._dailyOperationNumber(value) || 0) > 0.000001);
    if (!produced) return "before";
    let zeroIntervals = 0;
    for (let cursor = last; cursor >= 0; cursor--) {
      const sample = this._dailyOperationValueAt(actual, cursor);
      const coverage = this._dailyOperationValueAt(snapshot.solarCoverage, cursor);
      if (sample == null || coverage == null || coverage < 60 || sample > 0.000001) break;
      zeroIntervals++;
    }
    return zeroIntervals >= DAILY_OPERATION_SUNSET_ZERO_INTERVALS ? "after" : "during";
  }

  _dailyOperationSolarForecastPlotValues(values, actual, snapshot) {
    const plotted = this._dailyOperationForecastPlotValues(values, actual, snapshot);
    if (!Array.isArray(plotted)) return plotted;
    if (this._dailyOperationSolarPhase(snapshot) !== "after") return plotted;

    // Keep the optional next-day extension intact; only today's impossible
    // post-sunset forecast is removed from the graph.
    for (let cursor = snapshot.currentIndex + 1; cursor < DAILY_OPERATION_BASE_INTERVALS; cursor++) {
      plotted[cursor] = null;
    }
    return plotted;
  }

  /** The forecast sun of a coming interval less the safety margin. */
  _dailyOperationSolarMarginAt(snapshot, values, index) {
    const value = this._dailyOperationValueAt(values, index);
    return value != null && index > snapshot.currentIndex && snapshot.solarMarginFactor < 1
      ? value * snapshot.solarMarginFactor : null;
  }

  _dailyOperationVisibleRange() {
    const ref = this._r.dailyOperation;
    if (!ref || !ref.stage.scrollWidth || !ref.viewport.clientWidth) {
      return [0, DAILY_OPERATION_BASE_INTERVALS - 1];
    }
    const total = this._dailyOperationTotalIntervals();
    const scale = total / ref.stage.scrollWidth;
    const start = Math.max(0, Math.floor(ref.viewport.scrollLeft * scale) - 1);
    const end = Math.min(
      total - 1,
      Math.ceil((ref.viewport.scrollLeft + ref.viewport.clientWidth) * scale) + 1,
    );
    return [start, end];
  }

  _scheduleDailyOperationPathRefresh() {
    if (this._dailyOperationPathRefreshPending) return;
    const refresh = () => {
      this._dailyOperationPathRefreshPending = false;
      if (this._dailyOperationSnapshot) {
        this._dailyOperationUpdatePaths(this._dailyOperationSnapshot);
      }
    };
    this._dailyOperationPathRefreshPending = true;
    if (typeof requestAnimationFrame === "function") requestAnimationFrame(refresh);
    else refresh();
  }

  _dailyOperationPath(values, snapshot, yMax, future) {
    if (!Array.isArray(values)) return "";
    const top = 32, bottom = 164;
    const y = (value) => bottom - (this._clamp(value, 0, yMax) / yMax) * (bottom - top);
    const parts = [];
    let segment = [];
    const flush = () => {
      if (segment.length) parts.push(segment.join(" "));
      segment = [];
    };
    values.forEach((value, index) => {
      const number = this._dailyOperationNumber(value);
      const inRange = future ? index >= snapshot.currentIndex : index <= snapshot.currentIndex;
      if (snapshot.isSkipped[index] || number == null || !inRange) {
        flush();
        return;
      }
      const x = (index === snapshot.currentIndex ? index + snapshot.currentProgress : index + 0.5) * 10;
      segment.push(`${segment.length ? "L" : "M"}${x.toFixed(2)},${y(number).toFixed(2)}`);
    });
    flush();
    return parts.join(" ");
  }

  /** A stepped line: each price holds for its whole interval. The grid and
   *  export prices share the visible price range (there is no price axis; the
   *  legend names each range and the tooltip the value). */
  _dailyOperationPricePath(values, snapshot, low, high) {
    if (!Array.isArray(values)) return "";
    const top = 40, bottom = 156;
    const span = high - low;
    const y = (value) => span > 0
      ? bottom - ((value - low) / span) * (bottom - top)
      : (top + bottom) / 2;
    const parts = [];
    let segment = "";
    values.forEach((value, index) => {
      const number = this._dailyOperationNumber(value);
      if (snapshot.isSkipped[index] || number == null) {
        if (segment) parts.push(segment);
        segment = "";
        return;
      }
      const level = y(number).toFixed(2);
      segment += `${segment ? "L" : "M"}${index * 10},${level} L${(index + 1) * 10},${level} `;
    });
    if (segment) parts.push(segment);
    return parts.join(" ").trim();
  }

  _dailyOperationUpdatePaths(snapshot) {
    const ref = this._r.dailyOperation;
    if (!ref) return;
    const actualSolar = this._dailyOperationPlotValues(snapshot.actualSolar, snapshot.solarCoverage, snapshot, false);
    const actualConsumption = this._dailyOperationPlotValues(snapshot.actualConsumption, snapshot.consumptionCoverage, snapshot, false);
    const forecastSolar = this._dailyOperationSolarForecastPlotValues(snapshot.forecastSolar, actualSolar, snapshot);
    const forecastConsumption = this._dailyOperationForecastPlotValues(snapshot.forecastConsumption, actualConsumption, snapshot);
    const projectedSoc = Array.isArray(snapshot.forecastSoc) ? snapshot.forecastSoc.slice() : snapshot.forecastSoc;
    const currentSoc = this._dailyOperationValueAt(snapshot.actualSoc, snapshot.currentIndex);
    if (Array.isArray(projectedSoc) && currentSoc != null) projectedSoc[snapshot.currentIndex] = currentSoc;
    // The devices' sum, from 0 and back around each stretch so one quarter shows too.
    const plannedLoadKwh = (snapshot.plannedLoad || []).map((loads) => loads.length
      ? loads.reduce((sum, load) => sum + (this._dailyOperationNumber(load.kwh) || 0), 0) : null);
    const plannedLoad = plannedLoadKwh.map((value, index) => value
      ?? (plannedLoadKwh[index - 1] != null || plannedLoadKwh[index + 1] != null ? 0 : null));
    if (ref.plannedLoadLegend) ref.plannedLoadLegend.hidden = !plannedLoadKwh.some((value) => value != null);
    const actualEv = this._dailyOperationPlotValues(snapshot.actualEv, snapshot.coverage, snapshot, false);
    const plannedEv = snapshot.plannedEv;
    const values = [actualSolar, forecastSolar, actualConsumption, forecastConsumption, plannedLoad, actualEv, plannedEv];
    const [visibleStart, visibleEnd] = this._dailyOperationVisibleRange();
    const yMax = Math.max(0.1, ...values.flatMap((array) => Array.isArray(array)
      ? array.slice(visibleStart, visibleEnd + 1)
        .map((value) => this._dailyOperationNumber(value))
        .filter((value) => value != null)
      : []
    )) * 1.12;
    ref.yAxis.innerHTML =
      `<small>${this._t("dailyOperationAxis")}</small>` +
      `<div class="daily-op-yaxis-ticks">` +
      [yMax, yMax * 0.75, yMax * 0.5, yMax * 0.25, 0]
        .map((value) => `<span>${this._nf(value, 2)}</span>`).join("") +
      `</div>`;
    // From the plotted forecast, so both lines leave the same point at now.
    const marginSolar = Array.isArray(forecastSolar)
      ? forecastSolar.map((_, index) => this._dailyOperationSolarMarginAt(snapshot, forecastSolar, index)) : null;
    const solarMarginSeen = !!marginSolar && marginSolar.some((value) => value > 0);
    if (solarMarginSeen) marginSolar[snapshot.currentIndex] = forecastSolar[snapshot.currentIndex];
    if (ref.solarMarginLegend) ref.solarMarginLegend.hidden = !solarMarginSeen;
    const pathValues = [
      [ref.paths.solarActual, actualSolar, false],
      [ref.paths.solarForecast, forecastSolar, true],
      [ref.paths.solarMargin, solarMarginSeen ? marginSolar : null, true],
      [ref.paths.consumptionActual, actualConsumption, false],
      [ref.paths.consumptionForecast, forecastConsumption, true],
      [ref.paths.plannedLoad, plannedLoad, true],
      [ref.paths.evActual, actualEv, false],
      [ref.paths.evForecast, plannedEv, true],
    ];
    for (const [path, series, future] of pathValues) {
      if (!path) continue; // the car's paths exist only in the full card
      const d = this._dailyOperationPath(series, snapshot, yMax, future);
      path.setAttribute("d", d);
      path.style.display = d ? "" : "none";
    }
    // Drawn once the margin moves the line by a whole point somewhere ahead.
    const marginSoc = Array.isArray(snapshot.marginSoc) ? snapshot.marginSoc.slice() : null;
    const marginSeen = !!marginSoc && Array.isArray(projectedSoc) && marginSoc.some((value, index) => {
      const margin = this._dailyOperationNumber(value);
      const shown = this._dailyOperationNumber(projectedSoc[index]);
      return index > snapshot.currentIndex && margin != null && shown != null && Math.abs(margin - shown) >= 1;
    });
    if (marginSeen && currentSoc != null) marginSoc[snapshot.currentIndex] = currentSoc;
    if (ref.socMarginLegend) ref.socMarginLegend.hidden = !marginSeen;
    const socPaths = [
      [ref.paths.socActual, snapshot.actualSoc, false],
      [ref.paths.socForecast, projectedSoc, true],
      [ref.paths.socMargin, marginSeen ? marginSoc : null, true],
    ];
    for (const [path, series, future] of socPaths) {
      const d = this._dailyOperationPath(series, snapshot, 100, future);
      path.setAttribute("d", d);
      path.style.display = d ? "" : "none";
    }
    const visiblePrices = (series) => (Array.isArray(series) ? series : [])
      .slice(visibleStart, visibleEnd + 1)
      .map((value) => this._dailyOperationNumber(value))
      .filter((value) => value != null);
    const priceLines = [
      ["dailyOperationPrice", snapshot.price, ref.paths.price, ref.priceLegend, ref.priceLegendText],
      ["dailyOperationExportPrice", snapshot.exportPrice, ref.paths.exportPrice, ref.exportPriceLegend, ref.exportPriceLegendText],
    ];
    const allPrices = priceLines.flatMap(([, series]) => visiblePrices(series));
    const priceLow = allPrices.length ? Math.min(...allPrices) : null;
    const priceHigh = allPrices.length ? Math.max(...allPrices) : null;
    for (const [label, series, path, legend, legendText] of priceLines) {
      const own = visiblePrices(series);
      const priceD = own.length ? this._dailyOperationPricePath(series, snapshot, priceLow, priceHigh) : "";
      if (path) {
        path.setAttribute("d", priceD);
        path.style.display = priceD ? "" : "none";
      }
      if (legend) {
        legend.hidden = !priceD;
        if (priceD) {
          const low = this._nf(Math.min(...own), 3), high = this._nf(Math.max(...own), 3);
          // An export price is often one flat figure all day.
          legendText.textContent = `${this._t(label)} ${low === high ? low : `${low}–${high}`} ${this._dailyOperationPriceUnit()}`;
        }
      }
    }
    if (ref.priceScale) {
      ref.priceScale.hidden = priceLow == null;
      if (priceLow != null) {
        // Same y as _dailyOperationPricePath, as % of the plot (24–170): high at 40,
        // low at 156, flat at the middle.
        const flat = priceHigh === priceLow;
        ref.priceHigh.textContent = this._nf(priceHigh, 3);
        ref.priceHigh.style.top = flat ? "50.68%" : "10.96%";
        ref.priceLow.textContent = this._nf(priceLow, 3);
        ref.priceLow.hidden = flat;
      }
    }
    const now = (snapshot.currentIndex + snapshot.currentProgress) * 10;
    ref.nowMarker.style.left = `${now / (this._dailyOperationTotalIntervals() * 0.1)}%`;
    ref.nowText.textContent = this._t("dailyOperationNow");
  }

  _dailyOperationUpdateCell(snapshot, index) {
    const ref = this._r.dailyOperation;
    const cell = ref.cells[index];
    const item = this._dailyOperationItem(snapshot, index);
    // A solar window is the background opportunity. If another action (for
    // example a small discharge) overlaps it, keep the yellow window visible
    // and render the action as a hatch instead of replacing the window with
    // the action's solid colour.
    const baseAction = item.solarWindow
      ? "solar-window"
      : item.actions[0] || (item.hold ? "hold" : item.decision === "not_needed" ? "not-needed" : "neutral");
    cell.className = `daily-op-cell daily-op-base-${baseAction}`;
    cell.classList.toggle("daily-op-real", item.status === "real");
    cell.classList.toggle("daily-op-current", item.status === "current");
    cell.classList.toggle("daily-op-forecast", item.status === "forecast");
    cell.classList.toggle("daily-op-delay", item.delay);
    cell.classList.toggle("daily-op-setpoint", item.setpoint);
    cell.classList.toggle("daily-op-hourly-balance", item.hourlyBalance);
    cell.classList.toggle("daily-op-dst-skipped", item.skipped);
    cell.classList.toggle("daily-op-dst-repeated", item.repeated);
    cell.classList.toggle("daily-op-stale", snapshot.stale && item.status === "forecast");
    const actionColor = {
      solar: "var(--daily-op-solar-charge)",
      grid: "var(--daily-op-grid)",
      discharge: "var(--daily-op-discharge)",
    };
    // SVG paint servers cannot be used as CSS backgrounds on HTML buttons.
    // Layer native CSS gradients instead: the base action keeps its fill and
    // each simultaneous action is always visible as an alternating hatch.
    const patternActions = item.solarWindow ? item.actions : item.actions.slice(1, 3);
    const patterns = patternActions.map((action, patternIndex) =>
      `repeating-linear-gradient(${patternIndex ? "45deg" : "135deg"}, transparent 0 4px, color-mix(in oklab, ${actionColor[action]} var(--daily-op-shade-opacity), transparent) 4px 6px)`
    );
    // A held battery has no fill of its own: a hatch in the discharge colour.
    // Inline like the others, since this assignment overrides any class rule.
    if (baseAction === "hold") {
      patterns.push("repeating-linear-gradient(135deg, transparent 0 4px, color-mix(in oklab, var(--daily-op-hold) var(--daily-op-shade-opacity), transparent) 4px 6px)");
    }
    // A stand-by grid charge: the grid colour as a hatch over whatever the
    // drawn day does there.
    if (item.gridStandby) {
      patterns.push("repeating-linear-gradient(45deg, transparent 0 4px, color-mix(in oklab, var(--daily-op-grid) var(--daily-op-shade-opacity), transparent) 4px 6px)");
    }
    cell.style.backgroundImage = patterns.join(", ") || "none";
    cell.setAttribute("aria-label", this._dailyOperationAriaLabel(snapshot, item));
    cell.removeAttribute("title");
    const delayMark = cell.querySelector(".daily-op-delay-mark");
    const setpointMark = cell.querySelector(".daily-op-setpoint-mark");
    delayMark.hidden = !item.delay;
    setpointMark.hidden = !item.setpoint;
    return item;
  }

  _patchDailyOperationTimeline() {
    const ref = this._r.dailyOperation;
    if (!ref) return;
    const snapshot = this._dailyOperationState();
    this._dailyOperationSnapshot = snapshot;
    if (!snapshot) {
      ref.card.hidden = true;
      this._hideDailyOperationTooltip();
      return;
    }
    const dayChanged = ref.localDate != null && snapshot.localDate != null
      && ref.localDate !== snapshot.localDate;
    ref.localDate = snapshot.localDate;
    if (dayChanged) {
      ref.scrollState.manual = false;
      ref.scrollState.initialized = false;
      ref.scrollState.programmaticUntil = Date.now() + 250;
      ref.viewport.scrollLeft = 0;
      this._dailyOpPinnedIndex = null;
      this._hideDailyOperationTooltip();
    }
    ref.card.hidden = false;
    ref.hourlyBalanceLegend.hidden = !snapshot.hourlyBalanceEnabled;
    ref.holdLegend.hidden = !snapshot.holdSeen;
    if (ref.gridStandbyLegend) {
      let standbySeen = false;
      for (let index = snapshot.currentIndex + 1; index < snapshot.totalIntervals && !standbySeen; index += 1) {
        standbySeen = this._dailyOperationItem(snapshot, index).gridStandby;
      }
      ref.gridStandbyLegend.hidden = !standbySeen;
    }
    if (ref.evLegend) ref.evLegend.hidden = !(Array.isArray(snapshot.actualEv) || Array.isArray(snapshot.plannedEv));
    const badgeText = `${this._t("dailyOperationReal")} / ${this._t("dailyOperationForecast")} · ${this._t("dailyOperationInterval")}`;
    ref.badge.querySelector("span:last-child").textContent = badgeText;
    ref.badge.classList.toggle("daily-op-badge-stale", snapshot.stale);
    const notices = [];
    if (snapshot.unavailable || !snapshot.hasValues) notices.push(this._t("dailyOperationNoData"));
    if (snapshot.stale) {
      const staleReason = this._dailyOperationStaleReasonLabel(snapshot.staleReason);
      notices.push(staleReason ? `${this._t("dailyOperationStale")}: ${staleReason}` : this._t("dailyOperationStale"));
    }
    const solarPhase = this._dailyOperationSolarPhase(snapshot);
    for (const kind of ["solar", "consumption"]) {
      const reason = snapshot.fallbackReason(kind);
      const reasonLabel = this._dailyOperationFallbackReasonLabel(reason, solarPhase);
      if (reasonLabel) notices.push(this._t("dailyOperationFallback", { reason: reasonLabel }));
      const source = snapshot.source(kind);
      if (!reason && source && /fallback|sinus/i.test(source)) {
        notices.push(this._t("dailyOperationFallback", { reason: this._dailyOperationSourceLabel(source) }));
      }
    }
    if (snapshot.realtimeNoFuture) notices.push(this._t("dailyOperationRealtimeNoFuture"));
    ref.notice.textContent = notices.join(" · ");
    ref.notice.hidden = !notices.length;
    // Yesterday's check says nothing about today's plan.
    const checkedAt = Date.parse(snapshot.planCheckedAt || "");
    ref.planChecked.hidden = !(checkedAt >= this._dayStartEpoch());
    ref.planChecked.textContent = ref.planChecked.hidden ? ""
      : this._t("dailyOperationPlanChecked", { time: this._fmtClock(checkedAt / 1000) });
    ref.viewport.setAttribute("aria-label", `${this._t("dailyOperationTitle")}. ${badgeText}`);
    this._applyDailyOperationSpan(snapshot);
    let saleSeen = false;
    for (let index = 0; index < this._dailyOperationTotalIntervals(); index++) {
      if (this._dailyOperationUpdateCell(snapshot, index).sale) saleSeen = true;
    }
    ref.saleLegend.hidden = !saleSeen;
    // Tab enters at the current quarter, and stays put while the user is inside.
    if (!ref.tabStop || !ref.tabStop.matches(":focus")) this._dailyOperationTabStop(ref.cells[snapshot.currentIndex]);
    this._dailyOperationUpdatePaths(snapshot);
    this._centerDailyOperationNow(snapshot);
    this._updateDailyOperationNav();
    if (this._dailyOpPinnedIndex != null) {
      const cell = ref.cells[this._dailyOpPinnedIndex];
      if (cell) this._showDailyOperationTooltip(this._dailyOpPinnedIndex, cell);
    }
  }

  // ----- Flow card -----
  _buildFlowCard() {
    const { card, head } = this._card(this._t("cardFlow"), "mdi:transit-connection-variant");
    card.classList.add("flow-card");
    // v1 = square render with corner leaders; v2 = wide render with the flows
    // drawn along its cables (EV + excluded loads on their own cable).
    // v2 is the default; only an explicit "0" (toggled back) keeps v1.
    let v2 = true;
    try { v2 = localStorage.getItem("omnibattery-flow-v2") !== "0"; } catch (e) { /* storage blocked */ }
    delete this._r.nEv; // only v2 builds it; _patch checks for it
    const livePill = document.createElement("span");
    livePill.className = "pill";
    livePill.style.marginLeft = "auto";
    livePill.innerHTML = `<span class="dot live"></span>${this._t("live")}`;
    const toggle = document.createElement("button");
    toggle.type = "button";
    toggle.className = "daily-op-nav-btn";
    toggle.title = this._t("flowToggle");
    toggle.setAttribute("aria-label", this._t("flowToggle"));
    toggle.innerHTML = `<ha-icon icon="mdi:swap-horizontal"></ha-icon>`;
    toggle.addEventListener("click", () => {
      try { localStorage.setItem("omnibattery-flow-v2", v2 ? "0" : "1"); } catch (e) { /* storage blocked */ }
      const fresh = this._buildFlowCard();
      fresh.dataset.tk = card.dataset.tk;
      card.replaceWith(fresh);
      fresh.querySelector(".card-head").append(card.querySelector(".ctl-hide-btn"));
      this._watchCanvasCard(fresh);
      this._cards.flow = fresh;
      this._patch(this._model());
    });
    head.append(livePill, toggle);

    const wrap = document.createElement("div");
    wrap.className = "flow-wrap";
    const sq = document.createElement("div");
    sq.className = v2 ? "scene-stage wide" : "scene-stage";

    // 3D-render backdrop + leader-line callouts (Tesla style). Lines are
    // axis-aligned (straight, or an L-elbow), never diagonal, and stop short of
    // the label text. Day/night renders are swapped by sun position.
    const sceneBase = new URL(".", import.meta.url);
    this._sceneDay = new URL(v2 ? "home-scene-day.webp" : "home-scene-day_2.webp", sceneBase).href;
    this._sceneNight = new URL(v2 ? "home-scene-night.webp" : "home-scene-night_2.webp", sceneBase).href;
    const GAP = 5; // % gap so the line ends before the label text

    // ex,ey = point on the render. lx,ly = label position.
    // shape: "v"  straight vertical (lx == ex)
    //        "hv" horizontal from element, then vertical down/up to the label
    //        "vh" vertical from element, then horizontal to the label
    // v2 adds `cable`: the flow path along the render's conduit, in the point
    // order the shared rev flags expect (rev=false travels toward the first
    // point). Grid joins Home at the window corner, per the render's wiring.
    const EDGES = v2 ? [
      { key: "nGrid", edge: "grid", cap: this._t("grid"), ex: 79.25, ey: 58.98, lx: 90, ly: 83, shape: "hv", gap: 2,
        cable: "58.85,56.22 58.91,76.51 59.81,78.11 79.25,58.98" },
      { key: "nSolar", edge: "solar", cap: this._t("solar"), ex: 54, ey: 36, lx: 54, ly: 9, shape: "v",
        cable: "48.44,50.48 48.44,39.11" },
      { key: "nHome", edge: "home", cap: this._t("home"), ex: 68, ey: 45, lx: 88, ly: 9, shape: "hv",
        cable: "49.94,53.82 56.42,57.55 57.02,57.78 57.82,57.03 58.85,56.22" },
      { key: "nBatt", edge: "batt", cap: this._t("battery"), ex: 47, ey: 73, lx: 30, ly: 83, shape: "hv", gap: 2,
        cable: "48.44,63.23 48.44,56.22" },
      { key: "nExcl", edge: "excl", cap: this._t("excludedDevices"), ex: 55, ey: 77, lx: 66, ly: 83, shape: "vh", hy: 85,
        cable: "52.21,70.14 52.15,56.32 51.73,55.26 49.94,54.41" },
      { key: "nEv", edge: "ev", cap: this._t("evCharger"), ex: 42.2, ey: 52, lx: 20, ly: 9, shape: "vh",
        cable: "42.35,55.26 42.35,50.54 42.46,50.05 42.80,49.85 47.29,52.63" },
    ] : [
      { key: "nGrid", edge: "grid", cap: this._t("grid"), ex: 38, ey: 63, lx: 12, ly: 9, shape: "hv" },
      { key: "nSolar", edge: "solar", cap: this._t("solar"), ex: 50, ey: 33, lx: 50, ly: 9, shape: "v" },
      { key: "nHome", edge: "home", cap: this._t("home"), ex: 66, ey: 48, lx: 88, ly: 9, shape: "hv" },
      { key: "nBatt", edge: "batt", cap: this._t("battery"), ex: 61, ey: 62, lx: 50, ly: 88, shape: "hv" },
      { key: "nExcl", edge: "excl", cap: this._t("excludedDevices"), ex: 80, ey: 70, lx: 88, ly: 88, shape: "hv", gap: 6 },
    ];
    const leadPts = (e) => {
      const g = e.gap ?? GAP; // per-edge override; defaults to the shared GAP
      if (e.shape === "hv") {
        const y2 = e.ly < e.ey ? e.ly + g : e.ly - g;
        return `${e.ex},${e.ey} ${e.lx},${e.ey} ${e.lx},${y2}`;
      }
      if (e.shape === "vh") {
        const x2 = e.lx < e.ex ? e.lx + g : e.lx - g;
        const hy = e.hy ?? e.ly; // top-anchored labels: run into the value line
        return `${e.ex},${e.ey} ${e.ex},${hy} ${x2},${hy}`;
      }
      const y2 = e.ly < e.ey ? e.ly + g : e.ly - g; // "v"
      return `${e.ex},${e.ey} ${e.ex},${y2}`;
    };

    // Points are % of the stage. The wide stage squashes y into a 100×56 viewBox
    // so strokes stay uniform (a 100×100 box would stretch them horizontally).
    const ky = v2 ? 941 / 1672 : 1;
    const sy = (pts) => pts.split(" ").map((p) => {
      const [x, y] = p.split(",");
      return `${x},${+(y * ky).toFixed(2)}`;
    }).join(" ");

    const day = this._isDaytime();
    this._sceneIsDay = day;
    sq.innerHTML =
      `<img class="scene-img" src="${day ? this._sceneDay : this._sceneNight}" alt="" draggable="false">` +
      `<svg class="lead-svg" viewBox="0 0 100 ${100 * ky}" preserveAspectRatio="none">` +
      EDGES.map(
        (e) =>
          `<polyline class="lead" data-edge="${e.edge}" points="${sy(leadPts(e))}"/>` +
          `<polyline class="lead-flow" data-edge="${e.edge}" pathLength="100" points="${sy(e.cable || leadPts(e))}"/>` +
          `<circle class="lead-end" data-edge="${e.edge}" cx="${e.ex}" cy="${e.ey * ky}" r="${v2 ? 0.4 : 0.7}"/>`
      ).join("") +
      `</svg>`;

    const img = sq.querySelector(".scene-img");

    const node = (e) => {
      const n = document.createElement("div");
      n.className = "scene-lbl l-" + e.edge;
      n.style.left = e.lx + "%";
      n.style.top = e.ly + "%";
      // v2 bottom row: anchor by the top edge so the power value lines up even
      // when a label has an extra badge row (battery).
      if (v2 && e.ly > 50) n.classList.add("lbl-bottom");
      n.innerHTML =
        `<div class="lbl-val num"><span class="fn-v">—</span><span class="fn-unit"></span></div>` +
        `<div class="lbl-cap pf-label">${e.cap}</div>` +
        `<div class="lbl-badge pf-badge"></div>`;
      sq.appendChild(n);
      this._r[e.key] = {
        node: n,
        val: n.querySelector(".fn-v"),
        unit: n.querySelector(".fn-unit"),
        label: n.querySelector(".pf-label"),
        badge: n.querySelector(".pf-badge"),
      };
    };
    EDGES.forEach(node);
    // click a flow node -> more-info (history graph). Grid/Solar/Home map to the
    // configured sensors. Battery: use the signed system cell-power aggregate when
    // available (shows total charge+discharge in one graph), else system charge power.
    const fcfg = this._panelConfig;
    const battEid = this._sysEntityId(K.sysBattCellPower) || this._sysEntityId(K.sysChargePower);
    this._linkMoreInfo(this._r.nGrid.node, fcfg.grid_entity);
    this._linkMoreInfo(this._r.nSolar.node, fcfg.solar_entity);
    // home: resolved dynamically (config entity_id if it exists, else translation_key)
    // so clicks still work after an entity rename without an integration reload.
    this._linkMoreInfo(this._r.nHome.node, this._homeEntityId(this._hass));
    this._linkMoreInfo(this._r.nBatt.node, battEid);

    // self-sufficiency chip, bottom-centre of the scene
    const self = document.createElement("div");
    self.className = "scene-self";
    self.innerHTML = `<span class="hub-self">—</span>${this._t("selfSufficiencySuffix")}`;
    sq.appendChild(self);

    wrap.appendChild(sq);
    card.appendChild(wrap);

    this._r.flowSvg = sq; // satisfies the "on Resumen" guard in _patch
    this._r.hubSelf = self.querySelector(".hub-self");
    this._r.sceneImg = img;
    this._r.wires = {}; // no animated wires in scene mode
    this._r.dots = {}; // no particles in scene mode
    this._r.leads = {};
    sq.querySelectorAll(".lead, .lead-end").forEach((el) => {
      (this._r.leads[el.dataset.edge] = this._r.leads[el.dataset.edge] || []).push(el);
    });
    this._r.flows = {}; // animated "snake" polyline per edge (color + direction by state)
    sq.querySelectorAll(".lead-flow").forEach((el) => {
      (this._r.flows[el.dataset.edge] = this._r.flows[el.dataset.edge] || []).push(el);
    });
    return card;
  }

  /** Daytime if the sun is up; falls back to a local-hour heuristic. */
  _isDaytime() {
    const sun = this._hass && this._hass.states && this._hass.states["sun.sun"];
    if (sun) return sun.state !== "below_horizon";
    const h = this._localHour();
    return h >= 7 && h < 20;
  }

  /** Scene day/night driven by solar production: night once PV stops (< 50 W).
   *  Hysteresis (50 W off / 80 W on) prevents flicker on passing clouds. Falls
   *  back to sun position / local hour when no solar sensor is configured. */
  _sceneDaytime(m) {
    if (m && m.hasSolar && m.solar != null) {
      const w = m.solar * 1000;
      if (this._sceneIsDay && w < 50) return false;
      if (!this._sceneIsDay && w >= 80) return true;
      return this._sceneIsDay;
    }
    return this._isDaytime();
  }

  /** Rebuild the animated particles for one flow edge (only when its bucket/dir changes). */
  _patchEdge(edge, pathId, color, active, reversed, mag) {
    const n = active ? this._clamp(Math.round(Math.abs(mag) * 1.8) + 1, 1, 5) : 0;
    const dur = this._clamp(2.6 - Math.abs(mag) * 0.28, 0.75, 2.6);
    const sig = `${active ? 1 : 0}|${reversed ? 1 : 0}|${n}|${dur.toFixed(2)}`;
    if (this._edgeSig[edge] === sig) return;
    this._edgeSig[edge] = sig;

    const g = this._r.dots[edge];
    if (!g) return; // scene mode: no particle layer
    g.textContent = "";
    if (!active) return;
    const SVG = "http://www.w3.org/2000/svg";
    const XLINK = "http://www.w3.org/1999/xlink";
    for (let i = 0; i < n; i++) {
      const c = document.createElementNS(SVG, "circle");
      c.setAttribute("r", "1.7");
      c.setAttribute("fill", color);
      c.style.filter = `drop-shadow(0 0 3px ${color})`;
      const m = document.createElementNS(SVG, "animateMotion");
      m.setAttribute("dur", dur + "s");
      m.setAttribute("repeatCount", "indefinite");
      m.setAttribute("begin", -(i * dur) / n + "s");
      m.setAttribute("keyPoints", reversed ? "1;0" : "0;1");
      m.setAttribute("keyTimes", "0;1");
      m.setAttribute("calcMode", "linear");
      const mp = document.createElementNS(SVG, "mpath");
      mp.setAttribute("href", "#" + pathId);
      mp.setAttributeNS(XLINK, "xlink:href", "#" + pathId);
      m.appendChild(mp);
      c.appendChild(m);
      g.appendChild(c);
    }
  }

  // ----- SOC hero: ring (SOC + capacity + system power) left, diagnostics right -----
  _buildSocCard() {
    const { card } = this._card(this._t("cardSoc"), "mdi:battery-charging-high");
    card.classList.add("soc-card");
    const size = 224, stroke = 16, pad = 12; // pad leaves room for the glow so it isn't clipped by the svg box
    const r = (size - stroke) / 2 - pad;
    const circ = 2 * Math.PI * r;
    const ring = document.createElement("div");
    ring.className = "ring";
    ring.style.width = size + "px";
    ring.style.height = size + "px";
    ring.innerHTML = `
      <svg width="${size}" height="${size}" style="transform:rotate(-90deg)">
        <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="var(--bg-2)" stroke-width="${stroke}"/>
        <circle class="ring-fg" cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="var(--battery)"
          stroke-width="${stroke}" stroke-linecap="round"
          stroke-dasharray="${circ.toFixed(2)}" stroke-dashoffset="${circ.toFixed(2)}"/>
      </svg>
      <div class="ring-center">
        <div class="num ring-val">—<span>%</span></div>
        <div class="dim ring-sub">— / — kWh</div>
      </div>`;

    // System charge / discharge power + available headroom, under the ring.
    const pw = document.createElement("div");
    pw.className = "soc-power";
    pw.innerHTML = `
      <div class="pw-stats">
        <div class="statblock">
          <div class="stat-label"><ha-icon icon="mdi:plus"></ha-icon>${this._t("charge")}</div>
          <div class="stat-value pw-charge" style="color:var(--battery-text)">—<span class="stat-unit"></span></div>
        </div>
        <div class="statblock" style="text-align:right">
          <div class="stat-label" style="justify-content:flex-end"><ha-icon icon="mdi:minus"></ha-icon>${this._t("discharge")}</div>
          <div class="stat-value pw-disch" style="color:var(--grid-text)">—<span class="stat-unit"></span></div>
        </div>
      </div>
      <div class="socbar" style="height:6px;margin-top:9px"><span class="pw-bar"></span></div>
      <div class="dim pw-avail">—</div>`;

    // Left — ring (SOC + capacity) and the power block.
    const left = document.createElement("div");
    left.className = "soc-left";
    left.appendChild(ring);
    left.appendChild(pw);

    // Right — what the system is doing and the diagnostics.
    const inner = document.createElement("div");
    inner.className = "soc-inner";
    inner.appendChild(left);
    // Managed charger: the batteries' column cloned for the car, so the two
    // read the same. Each gets a title, and the second figure is the
    // session's energy (a car does not discharge).
    const charger = this._chargerModel()[0];
    if (charger) {
      const col = left.cloneNode(true);
      const title = (icon, text) => {
        const t = document.createElement("div");
        t.className = "soc-diag-title";
        t.innerHTML = `<ha-icon icon="${icon}"></ha-icon><span></span>`;
        t.lastChild.textContent = text;
        return t;
      };
      left.prepend(title("mdi:battery-high", this._t("tabBaterias")));
      const carTitle = title("mdi:car-electric", this._t("tabCoche"));
      col.prepend(carTitle);
      const blocks = col.querySelectorAll(".statblock");
      const sessionId = charger.ids.charger_session_energy;
      blocks[1].querySelector(".stat-label").innerHTML = `<ha-icon icon="mdi:counter"></ha-icon><span></span>`;
      blocks[1].querySelector(".stat-label span").textContent =
        sessionId ? this._entityShortName(this._hass.states[sessionId], sessionId) : "";
      col.querySelector(".pw-disch").style.color = "var(--ink)";
      this._linkMoreInfo(blocks[0], charger.ids.charger_power);
      this._linkMoreInfo(blocks[1], sessionId);
      this._linkMoreInfo(col.querySelector(".pw-avail"), charger.ids.charger_control_status);
      inner.appendChild(col);
      this._r.car = {
        c: charger,
        col,
        title: carTitle.lastChild,
        ring: col.querySelector(".ring"),
        fg: col.querySelector(".ring-fg"),
        circ,
        val: col.querySelector(".ring-val"),
        sub: col.querySelector(".ring-sub"),
        power: col.querySelector(".pw-charge"),
        session: col.querySelector(".pw-disch"),
        bar: col.querySelector(".pw-bar"),
        status: col.querySelector(".pw-avail"),
      };
    }
    inner.appendChild(this._buildDiagBody());
    card.appendChild(inner);

    // click ring / capacity / power blocks -> more-info (history graph)
    this._linkMoreInfo(ring, this._sysEntityId(K.sysSoc));
    this._linkMoreInfo(ring.querySelector(".ring-sub"), this._sysEntityId(K.sysStored));
    const sb = pw.querySelectorAll(".statblock");
    // On vA/vD the Charge/Discharge blocks show cell power (AC + DC MPPT), so link
    // the matching signed cell-power sensor when it exists; it's only created for
    // MPPT systems, so others fall back to the AC-only charge/discharge sensors (#347).
    const cellId = this._sysEntityId(K.sysBattCellPower);
    this._linkMoreInfo(sb[0], cellId || this._sysEntityId(K.sysChargePower));
    this._linkMoreInfo(sb[1], cellId || this._sysEntityId(K.sysDischargePower));

    this._r.socLeft = left;
    this._r.ringFg = ring.querySelector(".ring-fg");
    this._r.ringCirc = circ;
    this._r.ringVal = ring.querySelector(".ring-val");
    this._r.ringSub = ring.querySelector(".ring-sub");
    this._r.pwCharge = pw.querySelector(".pw-charge");
    this._r.pwDisch = pw.querySelector(".pw-disch");
    this._r.pwBar = pw.querySelector(".pw-bar");
    this._r.pwAvail = pw.querySelector(".pw-avail");
    return card;
  }

  // ----- Daily energy card -----
  /**
   * Cost of the day with and without the battery. Hidden until the backend
   * has counted something: it needs a price source.
   */
  _buildSavingsCard() {
    const { card } = this._card(this._t("cardSavings"), "mdi:piggy-bank-outline");
    card.classList.add("savings-card");
    // right from the start: the place of SOC today depends on it
    card.hidden = this._num(this._stateFor(this._index().byKey, K.sysDailySavings)) == null;
    const body = document.createElement("div");
    body.className = "sav-body";
    const fig = (cls) => `
      <div class="sav-fig sav-fig-${cls}"><span class="muted"></span><span class="num sav-${cls}">—</span></div>`;
    const line = (cls, label) => `
      <div class="sav-line"><span class="muted">${label}</span><span class="num sav-${cls}">—</span></div>`;
    const head = (cls, label) => `
      <div class="sav-block sav-block-${cls}">
        <div class="sav-block-h"><span class="muted">${label}</span><span class="num sav-${cls}">—</span></div>
      </div>`;
    const block = (cls, lines) => `<div class="sav-block sav-block-${cls}">${lines}</div>`;
    body.innerHTML = `
      <div class="sav-blocks sav-heads">${head("saving", this._t("savBattery"))}${head("solar", this._t("savSolar"))}${head("day", this._t("savDayTotal"))}</div>
      <details class="sav-history"><summary>${this._t("savDetails")}</summary>
        <div class="sav-blocks sav-lines">${block("saving",
          line("home_cover", this._t("savHomeCover")) + line("grid_sale", this._t("savGridSale")))}${block("solar",
          line("solar_self", this._t("savSolarSelf")) + line("solar_export", this._t("savSolarExport")))}</div>
      </details>
      <div class="sav-foot"><span class="sav-total"></span></div>
      <div class="sav-cost">
        <span class="muted">${this._t("savCost")}</span>
        <div class="sav-top">${fig("paid")}${fig("without")}${fig("bare")}</div>
        <span class="sav-note dim"></span>
      </div>
      <details class="sav-history sav-by-month"><summary>${this._t("savHistory")}</summary><div class="sav-months"></div></details>`;
    card.appendChild(body);
    const q = (sel) => body.querySelector(sel);
    this._linkMoreInfo(q(".sav-fig-paid"), this._sysEntityId(K.sysDailyCost));
    this._linkMoreInfo(q(".sav-fig-without"), this._sysEntityId(K.sysDailyCostWithout));
    this._linkMoreInfo(q(".sav-fig-bare"), this._sysEntityId(K.sysDailyCostBare));
    this._linkMoreInfo(q(".sav-block-saving .sav-block-h"), this._sysEntityId(K.sysDailySavings));
    this._linkMoreInfo(q(".sav-block-solar .sav-block-h"), this._sysEntityId(K.sysDailySolarSavings));
    this._linkMoreInfo(q(".sav-total"), this._sysEntityId(K.sysTotalSavings));
    this._r.savCard = card;
    this._r.savBody = body;
    return card;
  }

  _updateSavingsCard() {
    const card = this._r.savCard;
    if (!card) return;
    const { byKey } = this._index();
    const day = this._stateFor(byKey, K.sysDailySavings);
    const saving = this._num(day);
    card.hidden = saving == null;
    if (saving == null) return;
    const body = this._r.savBody;
    const symbol = this._dailyOperationPriceUnit().replace("/kWh", "");
    const money = (v, signed) =>
      v == null ? "—" : `${signed && v > 0 ? "+" : ""}${this._nf(v, 2)} ${symbol}`;
    const set = (cls, text) => { body.querySelector(`.sav-${cls}`).textContent = text; };
    // A negative cost is money earned: the label says it, the figure has no sign.
    const cost = (cls, key, v) => {
      set(`fig-${cls} .muted`, this._t(key + (v != null && v <= -0.005 ? "Earned" : "Paid")));
      set(cls, money(v == null ? v : Math.abs(v)));
    };
    const gain = (cls, v) => {
      set(cls, money(v, true));
      body.querySelector(`.sav-${cls}`).classList.toggle("sav-gain", v != null && v >= 0);
    };
    const lines = (attrs, names) => {
      for (const name of names) set(name, money(this._attrNum(attrs, name), true));
    };
    const paid = this._num(this._stateFor(byKey, K.sysDailyCost));
    const without = this._num(this._stateFor(byKey, K.sysDailyCostWithout));
    cost("paid", "savDay", paid);
    cost("without", "savWithout", without);
    const attrs = day.attributes || {};
    gain("saving", saving);
    lines(attrs, ["home_cover", "grid_sale"]);
    // The panels' share exists only with a solar production sensor.
    const solarDay = this._stateFor(byKey, K.sysDailySolarSavings);
    const solar = this._num(solarDay);
    body.querySelector(".sav-fig-bare").hidden = solar == null;
    for (const el of body.querySelectorAll(".sav-block-solar, .sav-block-day")) el.hidden = solar == null;
    if (solar != null) {
      cost("bare", "savBare", this._num(this._stateFor(byKey, K.sysDailyCostBare)));
      gain("solar", solar);
      gain("day", saving + solar);
      lines(solarDay.attributes || {}, ["solar_self", "solar_export"]);
    }
    const total = this._stateFor(byKey, K.sysTotalSavings);
    const since = total && total.attributes && total.attributes.since;
    let foot = "";
    const green = (v) => (v != null && v >= 0 ? `<span class="sav-gain">${money(v)}</span>` : money(v));
    if (since) {
      const date = new Date(`${since}T00:00:00`).toLocaleDateString(this._lang());
      const battery = this._num(total);
      const solarTotal = this._num(this._stateFor(byKey, K.sysTotalSolarSavings));
      foot = solarTotal == null
        ? this._t("savSince", { date, value: green(battery) })
        : this._t("savSinceBoth", {
          date, battery: green(battery), solar: green(solarTotal),
          total: green((battery || 0) + solarTotal),
        });
    }
    body.querySelector(".sav-total").innerHTML = foot;
    const notes = [];
    // Each figure is rounded to cents: one cent apart is still the same sum.
    if (paid != null && without != null && Math.abs(without - paid - saving) > 0.015) notes.push(this._t("savTiming"));
    if (attrs.net_balance) notes.push(this._t("savNetBalance"));
    if (attrs.sell_price === "buy") notes.push(this._t("savSellBuy"));
    const gap = this._attrNum(attrs, "hours_without_data");
    if (gap != null && gap >= 0.1) notes.push(this._t("savNoData", { hours: this._nf(gap, 1) }));
    set("note", notes.join(" "));
    this._updateSavingsMonths(byKey, money, solar != null);
  }

  /** Calendar months, newest first; rebuilt only when the figures change. The
   *  key lives in _r, so a card built anew (tab change) is filled again. */
  _updateSavingsMonths(byKey, money, withSolar) {
    const history = this._stateFor(byKey, K.sysSavingsHistory);
    const months = (history && history.attributes && history.attributes.months) || [];
    const details = this._r.savBody.querySelector(".sav-by-month");
    details.hidden = months.length === 0;
    const key = JSON.stringify([months, withSolar, this._lang()]);
    if (key === this._r.savMonthsKey) return;
    this._r.savMonthsKey = key;
    const cell = (text, cls) => `<span class="${cls}">${text}</span>`;
    const head = [cell(this._t("savMonth"), "muted"), cell(this._t("savColBattery"), "muted num")];
    if (withSolar) head.push(cell(this._t("savColSolar"), "muted num"), cell(this._t("savColTotal"), "muted num"));
    head.push(cell(this._t("savPaid"), "muted num"));
    const rows = months.map((row) => {
      const [year, month] = String(row.month).split("-").map(Number);
      const label = new Date(year, month - 1, 1)
        .toLocaleDateString(this._lang(), { month: "long", year: "numeric" });
      const figure = (v) => cell(money(v), v >= 0 ? "num sav-gain" : "num");
      const cells = [cell(label, ""), figure(Number(row.battery))];
      if (withSolar) {
        cells.push(figure(Number(row.solar)), figure(Number(row.battery) + Number(row.solar)));
      }
      // Months stored before the cost was listed have no such figure.
      cells.push(cell(money(row.paid == null ? null : Number(row.paid)), "num"));
      return cells.join("");
    });
    const box = details.querySelector(".sav-months");
    box.style.gridTemplateColumns = withSolar ? "1fr auto auto auto auto" : "1fr auto auto";
    box.innerHTML = head.join("") + rows.join("");
  }

  _buildDailyCard() {
    const { card } = this._card(this._t("cardDaily"), "mdi:calendar-today");
    card.classList.add("daily-card");
    const body = document.createElement("div");
    body.className = "daily-body";
    const bar = (cls, label, color) => `
      <div class="daily-row daily-row-${cls}">
        <div class="daily-head"><span class="muted">${label}</span>
          <span class="num daily-${cls}-v">—<span class="dim" style="font-size:11px"> kWh</span></span></div>
        <div class="socbar"><span class="daily-${cls}-bar" style="background:${color}"></span></div>
      </div>`;
    body.innerHTML =
      bar("ch", this._t("charged"), "var(--battery)") +
      bar("dis", this._t("discharged"), "var(--grid)") +
      bar("sol", this._t("solar"), "var(--solar)") +
      bar("home", this._t("home"), "var(--home)") +
      bar("ev", this._t("evCharger"), "var(--home)") +
      bar("imp", this._t("gridImport"), "var(--flow-purple)") +
      bar("exp", this._t("gridExport"), "var(--flow-orange)") +
      bar("forecast", this._t("forecastToday"), "var(--solar)") +
      bar("remaining", this._t("solarRemaining"), "var(--solar)") +
      bar("expected", this._t("expectedConsumption"), "var(--home)");
    card.appendChild(body);
    const rows = body.querySelectorAll(".daily-row");
    // click an energy row -> more-info (history graph)
    this._linkMoreInfo(rows[0], this._sysEntityId(K.sysDailyCharge));
    this._linkMoreInfo(rows[1], this._sysEntityId(K.sysDailyDischarge));
    this._linkMoreInfo(rows[2], this._sysEntityId(K.sysDailySolar));
    this._linkMoreInfo(rows[3], this._sysEntityId(K.sysDailyHome));
    this._linkMoreInfo(rows[4], this._sysEntityId(K.sysDailyEv));
    this._linkMoreInfo(rows[5], this._sysEntityId(K.sysDailyGridImport));
    this._linkMoreInfo(rows[6], this._sysEntityId(K.sysDailyGridExport));
    this._r.dForecastRow = rows[7];
    this._r.dRemainingRow = rows[8];
    this._linkForecastRows();
    this._linkMoreInfo(rows[9], this._sysEntityId(K.consumptionProfile));
    this._r.dChRow = rows[0];
    this._r.dDisRow = rows[1];
    this._r.dChV = body.querySelector(".daily-ch-v");
    this._r.dChBar = body.querySelector(".daily-ch-bar");
    this._r.dDisV = body.querySelector(".daily-dis-v");
    this._r.dDisBar = body.querySelector(".daily-dis-bar");
    this._r.dSolRow = rows[2];
    this._r.dSolV = body.querySelector(".daily-sol-v");
    this._r.dSolBar = body.querySelector(".daily-sol-bar");
    this._r.dHomeRow = rows[3];
    this._r.dHomeV = body.querySelector(".daily-home-v");
    this._r.dHomeBar = body.querySelector(".daily-home-bar");
    this._r.dEvRow = rows[4];
    this._r.dEvV = body.querySelector(".daily-ev-v");
    this._r.dEvBar = body.querySelector(".daily-ev-bar");
    this._r.dImpRow = rows[5];
    this._r.dImpV = body.querySelector(".daily-imp-v");
    this._r.dImpBar = body.querySelector(".daily-imp-bar");
    this._r.dExpRow = rows[6];
    this._r.dExpV = body.querySelector(".daily-exp-v");
    this._r.dExpBar = body.querySelector(".daily-exp-bar");
    this._r.dForecastRow = rows[7];
    this._r.dForecastV = body.querySelector(".daily-forecast-v");
    this._r.dForecastBar = body.querySelector(".daily-forecast-bar");
    this._r.dRemainingRow = rows[8];
    this._r.dRemainingV = body.querySelector(".daily-remaining-v");
    this._r.dRemainingBar = body.querySelector(".daily-remaining-bar");
    this._r.dExpectedRow = rows[9];
    this._r.dExpectedV = body.querySelector(".daily-expected-v");
    this._r.dExpectedBar = body.querySelector(".daily-expected-bar");
    return card;
  }

  // ----- Mini SOC history -----
  _buildMiniHistory() {
    const { card, head } = this._card(this._t("cardSocToday"), "mdi:chart-areaspline");
    card.classList.add("chart-card");
    const pct = document.createElement("span");
    pct.className = "num dim mini-pct";
    pct.style.marginLeft = "auto";
    pct.style.fontSize = "13px";
    pct.textContent = "—";
    head.appendChild(pct);

    const sparkWrap = document.createElement("div");
    sparkWrap.className = "mini-spark chart-canvas";
    sparkWrap.innerHTML =
      `<div class="chart-yaxis">${this._yAxisHTML({ yMin: 0, yMax: 100, unit: "%", decimals: 0 })}</div>` +
      `<div class="chart-surface"><svg viewBox="0 0 280 68" width="100%" height="100%" preserveAspectRatio="none">
          <defs><linearGradient id="mv-spark" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" stop-color="var(--accent)" stop-opacity="0.28"/>
            <stop offset="1" stop-color="var(--accent)" stop-opacity="0"/>
          </linearGradient></defs>
          <line class="chart-grid" x1="0" y1="0" x2="280" y2="0"/>
          <line class="chart-grid" x1="0" y1="17" x2="280" y2="17"/>
          <line class="chart-grid" x1="0" y1="34" x2="280" y2="34"/>
          <line class="chart-grid" x1="0" y1="51" x2="280" y2="51"/>
          <line class="chart-grid" x1="0" y1="68" x2="280" y2="68"/>
          <path class="spark-area" fill="url(#mv-spark)"></path>
          <path class="spark-line" fill="none" stroke="var(--accent)" stroke-width="2"
            stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"></path>
        </svg></div>`;
    const axis = document.createElement("div");
    axis.className = "mini-axis dim";
    axis.innerHTML = `<span>00:00</span><span>${this._t("now")}</span>`;

    card.appendChild(sparkWrap);
    card.appendChild(axis);
    card.appendChild(this._buildZoomBar(sparkWrap, "soc"));
    this._r.miniCard = card;
    this._r.miniPct = pct;
    this._r.miniSpark = sparkWrap;
    this._r.miniAxis = axis;
    this._r.sparkArea = sparkWrap.querySelector(".spark-area");
    this._r.sparkLine = sparkWrap.querySelector(".spark-line");
    this._attachHover(sparkWrap);
    this._attachBrush(sparkWrap, "soc");
    this._drawSpark();
    return card;
  }

  _drawSpark() {
    if (!this._r.sparkLine) return;
    const host = this._r.miniSpark;
    const full = this._socSeries;
    if (!full || full.length < 2) {
      this._r.sparkLine.setAttribute("d", "");
      this._r.sparkArea.setAttribute("d", "");
      if (host) host.__hv = null;
      this._updateMiniAxis(null);
      return;
    }
    // SOC samples are evenly spaced from 00:00 → now; map an original index → clock.
    const startS = this._dayStartEpoch() / 1000;
    const elapsed = Date.now() / 1000 - startS;
    const fullLast = full.length - 1;
    const clockOf = (origIdx) => startS + (fullLast > 0 ? origIdx / fullLast : 0) * elapsed;

    // apply zoom (fraction of the index domain), if set
    const z = host && host.__zoom;
    let data = full, i0 = 0;
    if (z) {
      i0 = Math.round(z.lo * fullLast);
      const i1 = Math.round(z.hi * fullLast);
      if (i1 - i0 >= 1) data = full.slice(i0, i1 + 1);
      else i0 = 0;
    }

    const w = 280, h = 68, lo = 0, hi = 100, rng = hi - lo;
    const pts = data.map((d, i) => [
      (i / (data.length - 1)) * w,
      h - ((this._clamp(d, lo, hi) - lo) / rng) * h,
    ]);
    const line = pts.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join(" ");
    this._r.sparkLine.setAttribute("d", line);
    this._r.sparkArea.setAttribute("d", `${line} L${w} ${h} L0 ${h} Z`);
    if (this._r.miniPct) this._r.miniPct.textContent = Math.round(full[full.length - 1]) + "%";
    if (host) {
      host.__hv = {
        kind: "line",
        n: data.length,
        xs: null,
        series: [{ label: "SOC", color: "var(--accent)", data: data.slice() }],
        yMin: 0,
        yMax: 100,
        unit: "%",
        decimals: 0,
        xLabel: (k) => this._fmtClock(clockOf(i0 + k)),
      };
    }
    this._updateMiniAxis(z ? { t0: clockOf(i0), t1: clockOf(i0 + data.length - 1) } : null);
  }

  // ----- Inline SVG chart helpers (ported from the design handoff) -----
  /** Multi-series line chart as an SVG string. Shapes only (no SVG text, so
   *  preserveAspectRatio="none" can stretch it to the card height without
   *  distorting labels); non-scaling-stroke keeps line widths constant. */
  _lineChartSVG({ series, yMin, yMax, xs }) {
    const W = 320, H = 160;
    const n = Math.max(0, ...series.map((s) => (s.data ? s.data.length : 0)));
    if (n < 2) return "";
    const span = yMax - yMin || 1;
    // xs: optional per-sample x positions in [0,1] (e.g. fraction of the day),
    // so a partial day of data sits at its real clock position instead of being
    // stretched across the full width. Falls back to even index spacing.
    const X = (i) => (xs ? this._clamp(xs[i], 0, 1) : i / (n - 1)) * W;
    const Y = (v) => H - ((this._clamp(v, yMin, yMax) - yMin) / span) * H;
    let g = "";
    for (let k = 0; k <= 4; k++) {
      const y = ((k / 4) * H).toFixed(1);
      g += `<line class="chart-grid" x1="0" y1="${y}" x2="${W}" y2="${y}"/>`;
    }
    if (yMin < 0 && yMax > 0) {
      const yz = Y(0).toFixed(1);
      g += `<line class="chart-zero" x1="0" y1="${yz}" x2="${W}" y2="${yz}"/>`;
    }
    let paths = "";
    for (const s of series) {
      if (!s.data || s.data.length < 2) continue;
      const d = s.data
        .map((v, i) => v == null ? "" // a gap
          : (i && s.data[i - 1] != null ? "L" : "M") + X(i).toFixed(1) + " " + Y(v).toFixed(1))
        .join(" ");
      paths +=
        `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="${s.width || 2}" ` +
        `vector-effect="non-scaling-stroke" stroke-linejoin="round" stroke-linecap="round"/>`;
    }
    return `<svg class="chart-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" width="100%" height="100%">${g}${paths}</svg>`;
  }

  _axisDecimals(yMin, yMax) {
    const span = Math.abs(yMax - yMin);
    return span < 1 ? 2 : span < 10 ? 1 : 0;
  }

  _yAxisHTML({ yMin, yMax, unit, decimals = this._axisDecimals(yMin, yMax) }) {
    return Array.from({ length: 5 }, (_, i) => {
      const raw = yMax - ((yMax - yMin) * i) / 4;
      const value = Math.abs(raw) < 10 ** -(decimals + 1) ? 0 : raw;
      return `<span>${this._nf(value, decimals)}<small>${unit}</small></span>`;
    }).join("");
  }

  _chartWithYAxis(svg, { yMin, yMax, unit, decimals }) {
    return (
      `<div class="chart-canvas">` +
      `<div class="chart-yaxis">${this._yAxisHTML({ yMin, yMax, unit, decimals })}</div>` +
      `<div class="chart-surface">${svg}</div>` +
      `</div>`
    );
  }

  // ----- Chart hover readout (crosshair + value tooltip) -----------------
  /** Profile-formatted local clock for an epoch-seconds value. */
  _fmtClock(s) {
    if (s == null) return "";
    return new Date(s * 1000).toLocaleTimeString(
      this._lang(), this._dateTimeOptions({
        hour: this._useAmPm() ? "numeric" : "2-digit",
        minute: "2-digit",
      })
    );
  }

  /** Attach a hover readout to a STABLE element (the .chart-plot or .mini-spark
   *  wrapper). The per-draw model lives on `host.__hv`; the overlay nodes are
   *  (re)created inside the live .chart-surface so they survive the innerHTML
   *  rebuilds that happen on every data refresh. */
  _attachHover(host) {
    if (host.__hoverBound) return;
    host.__hoverBound = true;
    const hide = () => { if (host.__ov) host.__ov.root.style.display = "none"; };
    host.addEventListener("mouseleave", hide);
    host.addEventListener("mousemove", (ev) => {
      if (host.__dragging) return hide();
      const hv = host.__hv;
      const surface = host.querySelector(".chart-surface");
      if (!hv || !surface) return hide();
      const rect = surface.getBoundingClientRect();
      if (rect.width <= 0) return hide();
      const fx = this._clamp((ev.clientX - rect.left) / rect.width, 0, 1);
      let ov = host.__ov;
      if (!ov || ov.surface !== surface || !surface.contains(ov.root)) {
        ov = this._makeHoverOverlay(surface);
        host.__ov = ov;
      }
      ov.root.style.display = "block";
      (hv.kind === "bar" ? this._hoverBar : this._hoverLine).call(this, hv, fx, rect, ov);
    });
  }

  _makeHoverOverlay(surface) {
    const root = document.createElement("div");
    root.className = "chart-hover";
    root.innerHTML = `<div class="hv-line"></div><div class="hv-dots"></div><div class="hv-tip"></div>`;
    surface.appendChild(root);
    return {
      surface, root,
      line: root.querySelector(".hv-line"),
      dots: root.querySelector(".hv-dots"),
      tip: root.querySelector(".hv-tip"),
    };
  }

  _hoverRow(color, label, valueHTML) {
    return (
      `<div class="hv-r"><span class="hv-k"><i style="background:${color}"></i>${label}</span>` +
      `<span class="hv-v">${valueHTML}</span></div>`
    );
  }

  _placeTip(ov, rect, leftPx, headHTML, rows) {
    ov.line.style.left = leftPx.toFixed(1) + "px";
    ov.tip.innerHTML = `<div class="hv-h">${headHTML}</div>` + rows.join("");
    const tw = ov.tip.offsetWidth || 0;
    let tl = leftPx + 12;
    if (tl + tw > rect.width) tl = leftPx - 12 - tw;
    ov.tip.style.left = this._clamp(tl, 0, Math.max(0, rect.width - tw)).toFixed(1) + "px";
  }

  _hoverLine(hv, fx, rect, ov) {
    const n = hv.n;
    if (!n) return;
    const frac = (k) => (hv.xs ? this._clamp(hv.xs[k], 0, 1) : n > 1 ? k / (n - 1) : 0);
    let bi = 0, bd = Infinity;
    for (let k = 0; k < n; k++) { const d = Math.abs(frac(k) - fx); if (d < bd) { bd = d; bi = k; } }
    const leftPx = frac(bi) * rect.width;
    const span = hv.yMax - hv.yMin || 1;
    let dots = "";
    const rows = [];
    for (const s of hv.series) {
      const v = s.data ? s.data[bi] : null;
      if (v == null || Number.isNaN(v)) continue;
      const top = (1 - (this._clamp(v, hv.yMin, hv.yMax) - hv.yMin) / span) * rect.height;
      dots += `<span class="hv-dot" style="left:${leftPx.toFixed(1)}px;top:${top.toFixed(1)}px;background:${s.color}"></span>`;
      rows.push(this._hoverRow(s.color, s.label, `${this._nf(v, hv.decimals)} ${hv.unit}`));
    }
    ov.dots.innerHTML = dots;
    this._placeTip(ov, rect, leftPx, hv.xLabel(bi), rows);
  }

  _hoverBar(hv, fx, rect, ov) {
    const c = hv.count;
    if (!c) return;
    const li = this._clamp(Math.floor(fx * c), 0, c - 1);
    const leftPx = ((li + 0.5) / c) * rect.width;
    ov.dots.innerHTML = "";
    const rows = hv.groups.map((g) =>
      this._hoverRow(g.color, g.label, `${this._nf(g.values[li] || 0, hv.decimals)} ${hv.unit}`)
    );
    this._placeTip(ov, rect, leftPx, hv.xLabel(li), rows);
  }

  /** Grouped bar chart as an SVG string plus its calculated Y maximum. */
  _barChartSVG({ groups, count }) {
    const W = 320, H = 160;
    const all = groups.flatMap((g) => g.values.map((v) => v || 0));
    const yMax = Math.max(0.1, ...all) * 1.12;
    const Y = (v) => H - (Math.max(0, v) / yMax) * H;
    const slot = W / Math.max(1, count);
    const ng = groups.length;
    // thinner bars: cap per-bar width low and keep the cluster compact so 4
    // series per day still read clearly with gaps between them
    const bw = Math.min(slot * 0.18, (slot * 0.66) / ng);
    let grid = "";
    for (let k = 0; k <= 4; k++) {
      const y = ((k / 4) * H).toFixed(1);
      grid += `<line class="chart-grid" x1="0" y1="${y}" x2="${W}" y2="${y}"/>`;
    }
    let rects = "";
    for (let li = 0; li < count; li++) {
      groups.forEach((grp, gi) => {
        const v = grp.values[li] || 0;
        const x = slot * li + slot / 2 - (ng * bw) / 2 + gi * bw;
        const y = Y(v);
        rects +=
          `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${(bw - 1.5).toFixed(1)}" ` +
          `height="${(H - y).toFixed(1)}" rx="2" fill="${grp.color}"/>`;
      });
    }
    return {
      svg: `<svg class="chart-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" width="100%" height="100%">${grid}${rects}</svg>`,
      yMax,
    };
  }

  _legendHTML(items) {
    return items
      .map(
        (it) =>
          `<span class="legend-item"><span class="legend-dot" style="background:${it.color}"></span>${it.label}</span>`
      )
      .join("");
  }

  // ----- Potencias (24 h, up to 5 series) -----
  _buildPowerHistoryCard() {
    const { card, head } = this._card(this._t("cardPower"), "mdi:flash");
    card.classList.add("chart-card");
    const legend = document.createElement("span");
    legend.className = "chart-legend";
    legend.style.marginLeft = "auto";
    head.appendChild(legend);
    const plot = document.createElement("div");
    plot.className = "chart-plot";
    const xaxis = document.createElement("div");
    xaxis.className = "chart-xaxis dim";
    xaxis.innerHTML = `<span>00</span><span>06</span><span>12</span><span>18</span><span>24</span>`;
    card.appendChild(plot);
    card.appendChild(xaxis);
    card.appendChild(this._buildZoomBar(plot, "power"));
    this._r.powerLegend = legend;
    this._r.powerPlot = plot;
    this._r.powerXaxis = xaxis;
    this._attachHover(plot);
    this._attachBrush(plot, "power");
    this._drawPowerHistory();
    return card;
  }

  _drawPowerHistory() {
    const plot = this._r.powerPlot;
    if (!plot) return;
    const ps = this._powerSeries;
    const defs = [
      { key: "solar", label: this._t("solar"), color: "var(--solar)" },
      { key: "home", label: this._t("home"), color: "var(--home)" },
      { key: "battery", label: this._t("battery"), color: "var(--battery)" },
      // Colored as in the daily operation chart. Wide and under the grid: a car
      // charging at night is nearly the same line.
      { key: "ev", label: this._t("dailyOperationEv"), color: "var(--grid)", width: 5 },
      { key: "grid", label: this._t("grid"), color: "var(--flow-purple)" }, // as in the energy charts; blue is discharge
    ];
    const avail = ps
      ? defs.filter((d) => Array.isArray(ps[d.key]) && ps[d.key].some((v) => v != null))
      : [];
    if (this._r.powerLegend) this._r.powerLegend.innerHTML = this._legendHTML(avail);
    if (!avail.length) {
      plot.innerHTML = `<div class="chart-empty dim">${this._t("noData")}</div>`;
      plot.__hv = null;
      return;
    }
    const fullSeries = avail.map((d) => ({ color: d.color, width: d.width, data: ps[d.key].map((v) => (v == null && d.key !== "ev" ? 0 : v)) }));
    // Anchor each sample to its real time-of-day so a partial day (e.g. 03:00)
    // only fills the left of the fixed 00–24 axis instead of stretching across it.
    const startS = this._dayStartEpoch() / 1000;
    const endS = this._dayStartEpoch(1) / 1000;
    const daySpan = endS - startS;
    const t = Array.isArray(ps.t) ? ps.t : null;
    const fullXs = t && t.length ? t.map((ts) => (ts - startS) / daySpan) : null;

    // apply the active zoom window (fraction of the 24 h day), if set
    const z = plot.__zoom;
    let series = fullSeries, xs = fullXs, times = t;
    if (z && fullXs) {
      const idx = [];
      for (let i = 0; i < fullXs.length; i++) if (fullXs[i] >= z.lo && fullXs[i] <= z.hi) idx.push(i);
      if (idx.length >= 2) {
        const sp = z.hi - z.lo || 1;
        xs = idx.map((i) => (fullXs[i] - z.lo) / sp);
        series = fullSeries.map((s) => ({ ...s, data: idx.map((i) => s.data[i]) }));
        times = t ? idx.map((i) => t[i]) : null;
      }
    }

    let lo = 0, hi = 0;
    for (const s of series) for (const v of s.data) { if (v < lo) lo = v; if (v > hi) hi = v; }
    const pad = (hi - lo) * 0.08 || 0.2;
    const yMin = lo - pad;
    const yMax = hi + pad;
    plot.innerHTML = this._chartWithYAxis(this._lineChartSVG({ series, yMin, yMax, xs }), {
      yMin,
      yMax,
      unit: "kW",
    });
    plot.__hv = {
      kind: "line",
      n: Math.max(0, ...series.map((s) => s.data.length)),
      xs,
      series: avail.map((d, i) => ({ label: d.label, color: d.color, data: series[i].data })),
      yMin,
      yMax,
      unit: "kW",
      decimals: 2,
      xLabel: (i) => (times ? this._fmtClock(times[i]) : ""),
    };
    this._updatePowerXaxis(z, startS, endS);
  }

  // ----- Energía semanal (7 días, barras agrupadas) -----
  _buildWeeklyCard() {
    const { card, head } = this._card(this._t("cardWeekly"), "mdi:calendar-week");
    card.classList.add("chart-card");
    const legend = document.createElement("span");
    legend.className = "chart-legend";
    legend.style.marginLeft = "auto";
    head.appendChild(legend);
    const plot = document.createElement("div");
    plot.className = "chart-plot";
    const xaxis = document.createElement("div");
    xaxis.className = "chart-xaxis dim";
    card.appendChild(plot);
    card.appendChild(xaxis);
    this._r.weeklyPlot = plot;
    this._r.weeklyXaxis = xaxis;
    this._r.weeklyLegend = legend;
    this._attachHover(plot);
    this._drawWeekly();
    return card;
  }

  /** Bar groups of the week: charge and discharge only where there are batteries. */
  _weeklyGroups(wk) {
    const groups = [];
    if (wk.charge) groups.push({ label: this._t("charge"), color: "var(--battery)", values: wk.charge });
    if (wk.discharge) groups.push({ label: this._t("discharge"), color: "var(--grid)", values: wk.discharge });
    if (wk.import) groups.push({ label: this._t("imported"), color: "var(--flow-purple)", values: wk.import });
    if (wk.export) groups.push({ label: this._t("exported"), color: "var(--flow-orange)", values: wk.export });
    return groups;
  }

  _drawWeekly() {
    const plot = this._r.weeklyPlot;
    if (!plot) return;
    const wk = this._weekly;
    if (!wk || !wk.days || !wk.days.length) {
      plot.innerHTML = `<div class="chart-empty dim">${this._t("noData")}</div>`;
      plot.__hv = null;
      if (this._r.weeklyXaxis) this._r.weeklyXaxis.innerHTML = "";
      if (this._r.weeklyLegend) this._r.weeklyLegend.innerHTML = "";
      return;
    }
    const groups = this._weeklyGroups(wk);
    if (this._r.weeklyLegend) this._r.weeklyLegend.innerHTML = this._legendHTML(groups);
    const { svg, yMax } = this._barChartSVG({ groups, count: wk.days.length });
    plot.innerHTML = this._chartWithYAxis(svg, { yMin: 0, yMax, unit: "kWh" });
    plot.__hv = {
      kind: "bar",
      count: wk.days.length,
      groups,
      unit: "kWh",
      decimals: 2,
      xLabel: (i) => wk.days[i] || "",
    };
    if (this._r.weeklyXaxis) this._r.weeklyXaxis.innerHTML = wk.days.map((d) => `<span>${d}</span>`).join("");
  }

  // ----- Chart zoom (drag-to-brush on desktop + range buttons everywhere) -----
  _zoomHostFor(kind) {
    return kind === "power" ? this._r.powerPlot : this._r.miniSpark;
  }
  _redrawChart(kind) {
    if (kind === "power") this._drawPowerHistory();
    else this._drawSpark();
  }
  /** Natural time domain (epoch s) for a chart: Potencias spans the full day,
   *  SOC spans midnight -> now. */
  _chartDomain(kind) {
    const startS = this._dayStartEpoch() / 1000;
    const nowS = Date.now() / 1000;
    return {
      startS,
      nowS,
      endS: kind === "power" ? this._dayStartEpoch(1) / 1000 : nowS,
    };
  }
  /** Range-preset buttons + reset, placed under the chart. */
  _buildZoomBar(host, kind) {
    const bar = document.createElement("div");
    bar.className = "chart-zoom";
    const opts = [["1h", 1], ["6h", 6], ["12h", 12], [this._t("zoomReset"), null]];
    for (const [label, h] of opts) {
      const b = document.createElement("button");
      b.className = "zoom-btn";
      b.textContent = label;
      b.dataset.h = h == null ? "" : String(h);
      b.addEventListener("click", () => this._setRangeHours(host, kind, h));
      bar.appendChild(b);
    }
    host.__zoomBar = bar;
    host.__activeH = null; // full view
    const resetBtn = bar.querySelector('.zoom-btn[data-h=""]');
    if (resetBtn) resetBtn.classList.add("active");
    return bar;
  }
  /** Set the window to the last `hours` ending at now (null = full/reset). */
  _setRangeHours(host, kind, hours) {
    if (hours == null) {
      host.__zoom = null;
      host.__activeH = null;
    } else {
      const { startS, endS, nowS } = this._chartDomain(kind);
      const span = endS - startS || 1;
      const lo = this._clamp((nowS - hours * 3600 - startS) / span, 0, 1);
      const hi = this._clamp((nowS - startS) / span, 0, 1);
      host.__zoom = hi - lo > 0.005 ? { lo, hi } : null;
      host.__activeH = host.__zoom ? hours : null;
    }
    this._redrawChart(kind);
    this._syncZoomBtns(kind);
  }
  _syncZoomBtns(kind) {
    const host = this._zoomHostFor(kind);
    if (!host || !host.__zoomBar) return;
    const active = host.__activeH;
    host.__zoomBar.querySelectorAll(".zoom-btn").forEach((b) => {
      const h = b.dataset.h === "" ? null : Number(b.dataset.h);
      b.classList.toggle("active", h === active);
    });
  }
  _makeBrushBox(surface) {
    const box = document.createElement("div");
    box.className = "brush-box";
    surface.appendChild(box);
    return box;
  }
  /** Compose a brush selection (fraction of the visible width) with the current
   *  zoom to produce the new absolute window. */
  _applyBrush(host, kind, f0, f1) {
    const z = host.__zoom || { lo: 0, hi: 1 };
    const sp = z.hi - z.lo || 1;
    const lo = z.lo + f0 * sp;
    const hi = z.lo + f1 * sp;
    if (hi - lo < 0.01) return;
    host.__zoom = { lo, hi };
    host.__activeH = "custom"; // no preset highlighted
    this._redrawChart(kind);
    this._syncZoomBtns(kind);
  }
  /** Drag-to-zoom with the mouse (pointer). Touch is left to scroll + the range
   *  buttons, so touch pointers are ignored here. */
  _attachBrush(host, kind) {
    if (host.__brushBound) return;
    host.__brushBound = true;
    let startX = null, box = null, rect = null, pid = null;
    const onDown = (ev) => {
      if (ev.pointerType === "touch") return;
      const surface = host.querySelector(".chart-surface");
      if (!surface) return;
      rect = surface.getBoundingClientRect();
      if (rect.width <= 0) return;
      startX = this._clamp((ev.clientX - rect.left) / rect.width, 0, 1);
      host.__dragging = true;
      box = this._makeBrushBox(surface);
      box.style.left = (startX * 100).toFixed(2) + "%";
      box.style.width = "0%";
      pid = ev.pointerId;
      try { host.setPointerCapture(pid); } catch (e) { /* ignore */ }
    };
    const onMove = (ev) => {
      if (startX == null || !box || !rect) return;
      const cx = this._clamp((ev.clientX - rect.left) / rect.width, 0, 1);
      const l = Math.min(startX, cx), r = Math.max(startX, cx);
      box.style.left = (l * 100).toFixed(2) + "%";
      box.style.width = ((r - l) * 100).toFixed(2) + "%";
    };
    const onUp = (ev) => {
      if (startX == null) return;
      const cx = rect ? this._clamp((ev.clientX - rect.left) / rect.width, 0, 1) : startX;
      const f0 = Math.min(startX, cx), f1 = Math.max(startX, cx);
      if (box && box.parentNode) box.parentNode.removeChild(box);
      try { if (pid != null) host.releasePointerCapture(pid); } catch (e) { /* ignore */ }
      box = null; startX = null; pid = null;
      host.__dragging = false;
      if (f1 - f0 > 0.02) this._applyBrush(host, kind, f0, f1);
    };
    host.addEventListener("pointerdown", onDown);
    host.addEventListener("pointermove", onMove);
    host.addEventListener("pointerup", onUp);
    window.addEventListener("pointerup", onUp);
  }
  _updatePowerXaxis(z, startS, endS) {
    const ax = this._r.powerXaxis;
    if (!ax) return;
    if (!z) {
      ax.innerHTML = `<span>00</span><span>06</span><span>12</span><span>18</span><span>24</span>`;
      return;
    }
    const span = endS - startS;
    const t0 = startS + z.lo * span, t1 = startS + z.hi * span;
    ax.innerHTML = Array.from({ length: 5 }, (_, i) =>
      `<span>${this._fmtClock(t0 + ((t1 - t0) * i) / 4)}</span>`
    ).join("");
  }
  _updateMiniAxis(win) {
    const ax = this._r.miniAxis;
    if (!ax) return;
    ax.innerHTML = win
      ? `<span>${this._fmtClock(win.t0)}</span><span>${this._fmtClock(win.t1)}</span>`
      : `<span>00:00</span><span>${this._t("now")}</span>`;
  }

  // ----- Headline and diagnostics (section 2 of the SOC card) -----
  _buildDiagBody() {
    const wrap = document.createElement("div");
    wrap.className = "soc-diag";
    // What the system is doing, what the plan does next, and one row per battery.
    const now = document.createElement("div");
    now.className = "soc-now";
    now.innerHTML =
      `<div class="now-head"><i class="now-dot"></i><span>—</span></div>` +
      `<div class="now-next muted" hidden></div><div class="now-bats diag-grid"></div>`;
    const [head, next, bats] = now.children;
    this._linkMoreInfo(head, this._sysEntityId(K.integration));
    this._linkMoreInfo(next, this._sysEntityId(K.plannedAction));
    this._r.now = { dot: head.firstChild, text: head.lastChild, bats, next, chips: [] };

    // Every status row in the fold; over it, only the ones with something to say.
    const rows = DIAG_ROWS
      // Without batteries most of these entities do not exist: no "—" rows.
      .filter((row) => !(this._noBatteries() && !this._sysEntityId(row.key)));
    const grid = (cls) => {
      const box = document.createElement("div");
      box.className = `diag-grid ${cls}`;
      const chips = {};
      for (const row of rows) {
        const cell = this._diagCell(this._t(row.lk));
        chips[row.key] = cell.lastChild;
        // click a diagnostic -> more-info (history graph)
        this._linkMoreInfo(cell, this._sysEntityId(row.key));
        box.appendChild(cell);
      }
      return { box, chips };
    };
    const top = grid("diag-top");
    const all = grid("");
    const fold = document.createElement("details");
    fold.className = "diag-all";
    fold.innerHTML =
      `<summary><span>${this._t("diagAll")}</span><span class="chip chip-good">${this._t("diagQuiet")}</span></summary>`;
    try { fold.open = localStorage.getItem("omnibattery:status-open") === "1"; } catch { /* private mode */ }
    fold.addEventListener("toggle", () => {
      try { localStorage.setItem("omnibattery:status-open", fold.open ? "1" : "0"); } catch { /* private mode */ }
    });
    fold.appendChild(all.box);
    Object.assign(this._r, { diag: all.chips, diagTop: top.chips, diagQuiet: fold.querySelector(".chip") });
    // A home without batteries has no integration status, and maybe no row at all.
    if (this._noBatteries()) now.style.display = "none";
    if (!rows.length) wrap.style.display = "none";
    wrap.append(now, top.box, fold);
    return wrap;
  }

  _diagCell(label) {
    const cell = document.createElement("div");
    cell.className = "diag-cell";
    cell.innerHTML =
      `<span class="muted diag-cell-label"></span><span class="chip"><span class="chip-scroll"><span>—</span></span></span>`;
    cell.firstChild.textContent = label;
    return cell;
  }

  /** Whether a status row shows over the fold (see DIAG_ROWS). */
  _diagOnTop(row, { tone, on }) {
    if (row.onlyOn) return !!on;
    if (row.fold === "always") return false;
    return tone === "warn" || tone === "bad" || (tone === "good" && row.fold !== "good");
  }

  /** What one battery is doing or, when it is known, why it does nothing.
   *  `flow` is the power of all of them (kW, + charging). */
  _nowBattery(b, flow) {
    const attrs = (key) => (this._stateFor(this._index().byKey, key) || {}).attributes || {};
    const status = attrs(K.integration);
    const dev = this._hass.devices && this._hass.devices[b.dev];
    const id = (dev && dev.name) || b.name; // the backend's name, not the user's
    const nr = attrs(K.nonResponsive)[id] || {};
    if (nr.excluded || nr.unreachable) return { text: this._t("diagNonResponsive"), tone: "warn" };
    const power = Math.abs(b.powerW || 0) > 30
      ? `${this._t(b.powerW > 0 ? "charging" : "discharging")} · ${this._fmtPowerStr(Math.abs(b.powerW))}` : "";
    if (b.readOnly) return { text: power || this._t("batReadOnly"), tone: "neutral" };
    if ((status.manual_batteries || []).includes(id)) return { text: power || this._t("secManual"), tone: "warn" };
    if (power) return { text: power, tone: "good" };
    // Only a block of what the system does now is a reason: most of the time an
    // idle battery is just not needed.
    const blocked = (dir, source) => !!((status[`battery_${dir}_blockers`] || {})[id] || {})[source];
    const why = flow > -0.03 && blocked("charge", "max_soc") ? "nowFull"
      : flow > -0.03 && blocked("charge", "charge_hysteresis") ? "mHysteresis"
        : flow < 0.03 && blocked("discharge", "min_soc") ? "nowMin" : null;
    return { text: this._t("idle") + (why ? ` · ${this._lower(this._t(why))}` : ""), tone: "neutral" };
  }

  /** With a single battery, its line adds nothing to the headline and the ring
   *  unless it is stopped for a reason or needs attention. */
  _nowRepeats(says) {
    return says.tone === "good" || says.text === this._t("idle");
  }

  /** A label inside a sentence. German keeps the capital of its nouns. */
  _lower(text) {
    return this._lang2() === "de" ? text : text[0].toLowerCase() + text.slice(1);
  }

  /** "Next: solar charge, tomorrow 10:00", from the planned action sensor; ""
   *  when nothing changes or the sensor is disabled. */
  _nowNext() {
    const planned = this._stateFor(this._index().byKey, K.plannedAction);
    const { next_action: action, next_action_start: start } = (planned && planned.attributes) || {};
    if (!action || !start) return "";
    // Home Assistant's own clock, like the start: "2026-12-30T22:30:00+01:00".
    const today = new Date().toLocaleDateString("en-CA", { timeZone: this._hass.config.time_zone });
    const day = start.startsWith(today) ? ""
      : new Intl.RelativeTimeFormat(this._lang(), { numeric: "auto" }).format(1, "day") + " ";
    const label = {
      solar_charge: "dailyOperationSolarCharge", grid_charge: "dailyOperationGridCharge",
      discharge: "dailyOperationDischarge", sell: "grpGridSale", hold: "dailyOperationHold",
    }[action];
    return this._t("nowNext", { action: this._lower(this._t(label)), when: day + start.slice(11, 16) });
  }

  /** Refresh the headline, the battery rows and what comes next. True on a warning. */
  _patchNow(m) {
    const n = this._r.now;
    const so = m.diagStates[K.integration];
    // No power here: the ring next to it has the total.
    const { text, tone } = this._diagDisplay(K.integration, so, m);
    n.text.textContent = text;
    n.dot.style.background = tone === "warn" ? "var(--warn-text)"
      : Math.abs(m.battery) <= 0.03 ? "var(--ink-dim)" : m.battery > 0 ? "var(--battery)" : "var(--grid)";

    const list = this._batteryModel();
    const key = JSON.stringify(list.map((b) => [b.dev, b.name]));
    if (n.key !== key) {
      n.key = key;
      n.chips = list.map((b) => {
        const cell = this._diagCell("");
        const name = document.createElement("b");
        name.textContent = b.name;
        cell.firstChild.append(name, document.createElement("span"));
        this._linkMoreInfo(cell, b.entIds[K.batterySoc]);
        return cell;
      });
      n.bats.replaceChildren(...n.chips);
    }
    list.forEach((b, i) => {
      const says = this._nowBattery(b, m.battery);
      const cell = n.chips[i];
      cell.firstChild.lastChild.textContent = b.soc == null ? "" : `${Math.round(b.soc)}%`;
      this._setChip(cell.lastChild, says.text, says.tone);
      cell.title = `${b.name}: ${says.text}`;
      n.bats.hidden = list.length === 1 && this._nowRepeats(says);
    });

    const nextText = this._nowNext();
    // Manual Mode does not follow the plan.
    n.next.hidden = !nextText || (so && so.state === "manual");
    n.next.textContent = nextText;
    return tone === "warn";
  }

  /** Localized chip text + tone for one diagnostic entity. */
  _diagDisplay(key, so, m) {
    if (key === K.nonResponsive) {
      const off = m.offline || 0;
      return off > 0
        ? { text: this._t("nResponsive", { n: off }), tone: "warn" }
        : { text: this._t("none"), tone: "good" };
    }
    if (!so || so.state == null || so.state === "unknown" || so.state === "unavailable") {
      return { text: "—", tone: "neutral" };
    }
    const raw = String(so.state).toLowerCase();
    const disp =
      typeof this._hass.formatEntityState === "function"
        ? this._hass.formatEntityState(so)
        : so.state;
    switch (key) {
      case K.netBalance: {
        // Switched off, the sensor holds 0.0; show the feature as disabled
        // like the other status rows instead of a green "+0.00 kWh".
        if (m.hourlyBalanceOff) return { text: this._t("disabled"), tone: "neutral" };
        const n = this._num(so);
        if (n == null) return { text: "—", tone: "neutral" };
        return { text: `${n >= 0 ? "+" : ""}${this._nf(n, 2)} kWh`, tone: n >= 0 ? "good" : "warn" };
      }
      case K.sysAlarm:
        return {
          text: disp,
          tone: raw === "ok" ? "good" : raw === "warning" ? "warn" : raw === "fault" ? "bad" : "neutral",
        };
      case K.pdQuality:
        // stable=good, oscillating/sluggish=warn, battery_limited/collecting_data=neutral
        return {
          text: disp,
          tone: raw === "stable" ? "good" : (raw === "oscillating" || raw === "sluggish") ? "warn" : "neutral",
        };
      case K.predictiveActive:
      case K.curtailmentActive:
      case K.surplusHold:
      case K.capacityActive:
        // Switched off, the entity reads "Not running" like an enabled feature
        // that has nothing to do; show it as disabled like the other rows.
        if (raw !== "on" && m.featureOff && m.featureOff[key]) {
          return { text: this._t("disabled"), tone: "neutral" };
        }
        return { text: disp, tone: raw === "on" ? "good" : "neutral" };
      case K.highPriceDischarge: {
        if (raw === "active") return { text: disp, tone: "good" };
        if (raw === "blocked") return { text: disp, tone: "warn" };
        if (raw === "invalid_configuration") return { text: disp, tone: "bad" };
        return { text: disp, tone: "neutral" };
      }
      case K.dischargeWindow: {
        const n = so.attributes && so.attributes.active_slot;
        const txt = raw === "active" && n ? `${disp} · ${this._t("itemSlot")} ${n}` : disp;
        return { text: txt, tone: raw === "active" ? "good" : "neutral" };
      }
      case K.weeklyFullCharge:
        return { text: disp, tone: raw === "charging" || raw === "complete" ? "good" : "neutral" };
      case K.chargeDelay: {
        if (raw === "charging_allowed" || raw === "charging_to_setpoint") return { text: disp, tone: "good" };
        if (raw === "delayed" || raw === "waiting_for_solar") {
          // Append the estimated release time when known (attribute may be
          // empty while still "waiting_for_solar" before solar production starts).
          const until = so.attributes && so.attributes.estimated_unlock_time;
          return { text: until ? `${disp} · ${until}` : disp, tone: "warn" };
        }
        return { text: disp, tone: "neutral" };
      }
      case K.vacationMode:
      case K.offgridMode:
        return { text: disp, tone: "warn", on: raw === "on" };
      case K.integration: {
        let tone = "good";
        if (raw === "manual" || raw.includes("blocked") || raw.includes("pause") || raw.includes("backup")) tone = "warn";
        else if (raw === "initializing") tone = "neutral";
        const temp = (so.attributes && so.attributes.temperature_charge_limit) || {};
        const limited = Object.values(temp).some((battery) => battery.limiting);
        return { text: limited ? `${disp} - ${this._t("limitedByTemp")}` : disp, tone };
      }
      case K.phaseProtection: {
        const limited = so.attributes && so.attributes.limited_batteries;
        const names = Array.isArray(limited) ? limited.join(", ") : "";
        if (raw === "limiting") {
          return { text: names ? `${disp}: ${names}` : disp, tone: "warn" };
        }
        if (raw === "degraded") return { text: disp, tone: "bad" };
        return { text: disp, tone: raw === "active" ? "good" : "neutral" };
      }
      default:
        return { text: disp, tone: "neutral" };
    }
  }

  // --- patch (data -> DOM) ---------------------------------------------------
  _setChip(el, text, tone) {
    if (!el) return;
    el.className = "chip chip-" + (tone || "neutral");
    // Diagnostic chips keep their text in an inner span, which scrolls when too long.
    (el.firstElementChild?.firstElementChild || el).textContent = text;
  }

  _patch(m) {
    const r = this._r;
    if (!r.flowSvg) return; // not on Resumen
    if (!m.hasBattery) this._hideBatteryParts(r);
    r.miniCard.hidden = !m.hasBattery;
    const p = (kw) => {
      const f = this._fmtPower(Math.abs(kw * 1000));
      return f.v + (f.u ? " " + f.u : "");
    };
    const off = (kw) => Math.abs(kw) > 0.03;

    // ----- flow nodes -----
    const { solar, home, grid, battery } = m;
    // solar
    const solActive = m.hasSolar && solar > 0.05;
    r.nSolar.node.style.display = m.hasSolar ? "" : "none";
    r.nSolar.node.classList.toggle("active", solActive);
    r.nSolar.val.textContent = m.hasSolar ? (solar > 0.03 ? p(solar) : "—") : "—";
    r.nSolar.unit.textContent = "";
    // grid
    const gridKnown = grid != null;
    const gridLabel = !gridKnown ? this._t("grid") : Math.abs(grid) < 0.03 ? this._t("grid") : grid > 0 ? this._t("importing") : this._t("exporting");
    r.nGrid.label.textContent = gridLabel;
    r.nGrid.node.classList.toggle("active", gridKnown && off(grid));
    r.nGrid.val.textContent = gridKnown ? p(grid) : "—";
    // home
    r.nHome.node.classList.toggle("active", home > 0.05);
    r.nHome.val.textContent = home != null ? p(home) : "—";
    // battery
    const battLabel = Math.abs(battery) < 0.03 ? this._t("idle") : battery > 0 ? this._t("charging") : this._t("discharging");
    r.nBatt.label.textContent = battLabel;
    r.nBatt.node.classList.toggle("active", off(battery));
    r.nBatt.val.textContent = p(battery);
    r.nBatt.badge.textContent =
      (m.soc != null ? Math.round(m.soc) : "—") + "% · " + m.active + " " + this._t("units");
    // excluded devices (summed power → into the car). Node hidden when no
    // excluded device exposes a power sensor.
    let exclActive = m.hasExcluded && m.excluded > 0.03;
    let exclShown = m.hasExcluded;
    r.nExcl.node.style.display = m.hasExcluded ? "" : "none";
    r.nExcl.node.classList.toggle("active", exclActive);
    r.nExcl.val.textContent = m.hasExcluded ? (m.excluded > 0.03 ? p(m.excluded) : "—") : "—";
    // v2 scene: the excluded cable carries only non-EV loads; EV chargers get
    // their own (a no-telemetry charger shows "—" and flows from its activity).
    let evOn = false;
    if (r.nEv) {
      exclShown = m.exclOther != null;
      exclActive = exclShown && m.exclOther > 0.03;
      r.nExcl.node.style.display = exclShown ? "" : "none";
      r.nExcl.node.classList.toggle("active", exclActive);
      r.nExcl.val.textContent = exclActive ? p(m.exclOther) : "—";
      evOn = m.hasEv && ((m.ev != null && m.ev > 0.03) || m.evActive);
      r.nEv.node.style.display = m.hasEv ? "" : "none";
      r.nEv.node.classList.toggle("active", evOn);
      r.nEv.val.textContent = m.ev != null && m.ev > 0.03 ? p(m.ev) : "—";
    }

    // wires (animated node-graph) — skipped in scene mode
    if (r.wires.solar) {
      r.wires.solar.classList.toggle("on", solActive);
      r.wires.grid.classList.toggle("on", gridKnown && off(grid));
      r.wires.home.classList.toggle("on", home > 0.03);
      r.wires.batt.classList.toggle("on", off(battery));
    }

    // leader lines + element end-dots (scene mode)
    if (r.leads) {
      const lead = (edge, on) =>
        (r.leads[edge] || []).forEach((el) => el.classList.toggle("on", on));
      lead("solar", solActive);
      lead("grid", gridKnown && off(grid));
      lead("home", home > 0.05);
      lead("batt", off(battery));
      lead("excl", exclActive);
      lead("ev", evOn);
      (r.leads.solar || []).forEach((el) => (el.style.display = m.hasSolar ? "" : "none"));
      (r.leads.excl || []).forEach((el) => (el.style.display = exclShown ? "" : "none"));
      (r.leads.ev || []).forEach((el) => (el.style.display = m.hasEv ? "" : "none"));
    }

    // animated "snake" flow lines: color + travel direction follow the live state
    //   grid   → morado (import) / naranja (export, e.g. solar surplus)
    //   solar  → naranja
    //   batería→ verde (carga) / azul (descarga)
    // `rev` reverses the snake so it travels "into" the consuming node.
    if (r.flows) {
      const flow = (edge, on, color, rev) =>
        (r.flows[edge] || []).forEach((el) => {
          el.classList.toggle("on", on);
          el.classList.toggle("rev", !!rev);
          if (color) el.style.color = color; // stroke + glow inherit currentColor
        });
      flow("solar", solActive, "var(--solar)", false);
      flow(
        "grid",
        gridKnown && off(grid),
        grid > 0 ? "var(--flow-purple)" : "var(--flow-orange)",
        gridKnown && grid < 0
      );
      flow("home", home > 0.05, "var(--home)", true);
      flow(
        "batt",
        off(battery),
        battery > 0 ? "var(--flow-green)" : "var(--flow-blue)",
        battery < 0
      );
      // excluded loads always flow "into" the car (a consumer): rev=false sends
      // the snake toward the element attach point (the car), not the label.
      flow("excl", exclActive, "var(--home)", false);
      flow("ev", evOn, "var(--home)", false);
      (r.flows.solar || []).forEach((el) => (el.style.display = m.hasSolar ? "" : "none"));
      (r.flows.excl || []).forEach((el) => (el.style.display = exclShown ? "" : "none"));
      (r.flows.ev || []).forEach((el) => (el.style.display = m.hasEv ? "" : "none"));
    }

    // day / night backdrop swap
    if (r.sceneImg) {
      const day = this._sceneDaytime(m);
      if (day !== this._sceneIsDay) {
        this._sceneIsDay = day;
        delete r.sceneImg.dataset.fb;
        r.sceneImg.src = day ? this._sceneDay : this._sceneNight;
      }
    }

    // particles
    this._patchEdge("solar", "mv-e-solar", "var(--solar)", solActive, false, solar);
    this._patchEdge("grid", "mv-e-grid", "var(--grid)", gridKnown && Math.abs(grid) > 0.05, gridKnown && grid < 0, grid || 0);
    this._patchEdge("home", "mv-e-home", "var(--home)", home > 0.05, true, home);
    this._patchEdge("batt", "mv-e-batt", "var(--battery)", Math.abs(battery) > 0.05, battery > 0, battery);

    // hub self-sufficiency: share of the house consumption not bought from the grid
    const self = home > 0.03 ? this._clamp(100 * (1 - m.homeImport / home), 0, 100) : 100;
    r.hubSelf.textContent = Math.round(self);

    if (r.car) this._patchSocCar(r.car);

    // ----- SOC hero (ring colored by charge level) -----
    const socColor = this._socColor(m.soc);
    if (m.soc != null) {
      r.ringFg.setAttribute(
        "stroke-dashoffset",
        (r.ringCirc * (1 - this._clamp(m.soc, 0, 100) / 100)).toFixed(2)
      );
      r.ringVal.innerHTML = Math.round(m.soc) + "<span>%</span>";
    }
    r.ringFg.setAttribute("stroke", socColor);
    r.ringFg.style.filter = `drop-shadow(0 0 8px ${socColor})`;
    r.ringSub.textContent = `${this._nf(m.stored, 2)} / ${this._nf(m.capacity, 2)} kWh`;

    // keep the SOC sparkline alive even if recorder history is empty: append the
    // live SOC (throttled to ~60 s, capped) so the line always renders
    if (m.soc != null) {
      const nowS = Date.now() / 1000;
      const v = this._clamp(m.soc, 0, 100);
      if (this._socSeries.length === 0) {
        this._socSeries.push(v, v);
        this._socLastPush = nowS;
        this._drawSpark();
      } else if (nowS - this._socLastPush > 60) {
        this._socSeries.push(v);
        if (this._socSeries.length > 240) this._socSeries.shift();
        this._socLastPush = nowS;
        this._drawSpark();
      }
    }

    // ----- system power (charge / discharge) + available headroom -----
    const ch = Math.max(0, battery) * 1000;
    const dis = Math.max(0, -battery) * 1000;
    const fc = this._fmtPower(ch), fd = this._fmtPower(dis);
    r.pwCharge.innerHTML = `${fc.v}<span class="stat-unit"> ${fc.u}</span>`;
    r.pwDisch.innerHTML = `${fd.v}<span class="stat-unit"> ${fd.u}</span>`;
    let tcap = battery >= 0 ? m.maxCharge : m.maxDischarge;
    if (!tcap) tcap = 2500 * Math.max(1, m.active);
    r.pwBar.style.width = this._clamp((Math.abs(battery) * 1000 / tcap) * 100, 0, 100) + "%";
    r.pwBar.style.background = battery >= 0 ? "var(--battery)" : "var(--grid)";
    const ftc = this._fmtPower(tcap);
    r.pwAvail.textContent = this._t("availOf", { value: `${ftc.v} ${ftc.u}` });

    // ----- daily energy -----
    const sol = m.dailySolar;
    const hm = m.dailyHome;
    const ev = m.dailyEv;
    const imp = m.dailyGridImport;
    const exp = m.dailyGridExport;
    const forecast = m.forecastInitial;
    const remaining = m.solarRemaining;
    const expected = m.expectedConsumption;
    const u = `<span class="dim" style="font-size:11px"> kWh</span>`;
    const max = Math.max(
      m.dailyCharge || 0, m.dailyDischarge || 0, sol || 0, hm || 0, ev || 0,
      imp || 0, exp || 0, forecast || 0, remaining || 0, expected || 0, 0.1
    );
    r.dChV.innerHTML = `${this._nf(m.dailyCharge, 2)}${u}`;
    r.dChBar.style.width = ((m.dailyCharge || 0) / max) * 100 + "%";
    r.dDisV.innerHTML = `${this._nf(m.dailyDischarge, 2)}${u}`;
    r.dDisBar.style.width = ((m.dailyDischarge || 0) / max) * 100 + "%";
    // solar / home rows hide entirely when no source sensor is configured
    if (r.dSolRow) r.dSolRow.style.display = sol == null ? "none" : "";
    if (sol != null) {
      r.dSolV.innerHTML = `${this._nf(sol, 2)}${u}`;
      r.dSolBar.style.width = (sol / max) * 100 + "%";
    }
    if (r.dHomeRow) r.dHomeRow.style.display = hm == null ? "none" : "";
    if (hm != null) {
      r.dHomeV.innerHTML = `${this._nf(hm, 2)}${u}`;
      r.dHomeBar.style.width = (hm / max) * 100 + "%";
    }
    if (r.dEvRow) r.dEvRow.style.display = ev == null ? "none" : "";
    if (ev != null) {
      r.dEvV.innerHTML = `${this._nf(ev, 2)}${u}`;
      r.dEvBar.style.width = (ev / max) * 100 + "%";
    }
    // grid import / export — hidden until the integrated history is available
    if (r.dImpRow) r.dImpRow.style.display = imp == null ? "none" : "";
    if (imp != null) {
      r.dImpV.innerHTML = `${this._nf(imp, 2)}${u}`;
      r.dImpBar.style.width = (imp / max) * 100 + "%";
    }
    if (r.dExpRow) r.dExpRow.style.display = exp == null ? "none" : "";
    if (exp != null) {
      r.dExpV.innerHTML = `${this._nf(exp, 2)}${u}`;
      r.dExpBar.style.width = (exp / max) * 100 + "%";
    }

    // ----- daily forecasts -----
    if (r.dForecastRow) r.dForecastRow.style.display = forecast == null ? "none" : "";
    if (forecast != null) {
      r.dForecastV.innerHTML = `${this._nf(forecast, 2)}${u}`;
      r.dForecastBar.style.width = (forecast / max) * 100 + "%";
    }
    if (r.dRemainingRow) r.dRemainingRow.style.display = remaining == null ? "none" : "";
    if (remaining != null) {
      r.dRemainingV.innerHTML = `${this._nf(remaining, 2)}${u}`;
      r.dRemainingBar.style.width = (remaining / max) * 100 + "%";
    }
    if (r.dExpectedRow) r.dExpectedRow.style.display = expected == null ? "none" : "";
    if (expected != null) {
      r.dExpectedV.innerHTML = `${this._nf(expected, 2)}${u}`;
      r.dExpectedBar.style.width = (expected / max) * 100 + "%";
    }

    this._updateSavingsCard();

    // ----- diagnostics (section 2) -----
    const ds = m.diagStates || {};
    let warned = this._patchNow(m);
    for (const row of DIAG_ROWS) {
      if (!r.diag[row.key]) continue;
      const shown = this._diagDisplay(row.key, ds[row.key], m);
      const put = (el, visible) => {
        el.parentElement.style.display = visible ? "" : "none";
        this._setChip(el, shown.text, shown.tone);
        el.title = `${this._t(row.lk)}: ${shown.text}`; // full value on hover (long chips scroll)
      };
      const onTop = this._diagOnTop(row, shown);
      put(r.diag[row.key], !row.onlyOn || shown.on);
      put(r.diagTop[row.key], onTop);
      if ((onTop || row.key === K.nonResponsive) && (shown.tone === "warn" || shown.tone === "bad")) warned = true;
    }
    r.diagQuiet.style.display = warned ? "none" : "";

    // ponytail: hass is set on every state change in HA (~1/s); redraw the
    // ~100 KB timeline only when its own inputs changed.
    const dop = this._r.dailyOperation;
    const dopId = this._dailyOperationEntityId();
    const dopState = dopId ? this._hass.states[dopId] : null;
    const dopHourly = this._stateFor(this._index().byKey, "hourly_balance");
    const dopLang = this._lang();
    const dopSettled = dop && (dop.scrollState.initialized || dop.scrollState.manual);
    if (!dopSettled || dop.seenState !== dopState || dop.seenHourly !== dopHourly
      || dop.seenLang !== dopLang) {
      if (dop) Object.assign(dop, { seenState: dopState, seenHourly: dopHourly, seenLang: dopLang });
      this._patchDailyOperationTimeline();
    }
  }

  // --- history (SOC sparkline + Potencias + Energía semanal) -----------------
  _startHistory() {
    this._refreshHistory();
    if (this._histTimer) clearInterval(this._histTimer);
    this._histTimer = setInterval(() => this._refreshHistory(), 5 * 60 * 1000);
  }

  /** Start recorder queries only after the Resumen cards exist. HA can inject
   *  `hass` before connecting this element, in which case a fast response used
   *  to draw into no plot and left Potencias empty until a later UI repaint. */
  _ensureHistoryStarted() {
    if (this._historyStarted || !this._hass || !this._built || !this.isConnected) return;
    this._historyStarted = true;
    this._startHistory();
  }

  _refreshHistory() {
    // A slow recorder must not accumulate another three queries every five
    // minutes.  Keep one refresh in flight and prioritize the two visible
    // charts; the auxiliary SOC sparkline can follow afterwards.
    if (this._historyRefresh) return this._historyRefresh;
    this._historyRefresh = (async () => {
      await Promise.all([this._fetchPowerHistory(), this._fetchWeeklyEnergy()]);
      await this._fetchHistory();
    })().finally(() => { this._historyRefresh = null; });
    return this._historyRefresh;
  }

  async _fetchHistory() {
    if (!this._hass || !this._hass.callWS) return;
    // resolve a SOC entity: prefer system, else first battery SOC
    const { byKey } = this._index();
    const sysSoc = (byKey.get(K.sysSoc) || [])[0];
    const battSoc = (byKey.get(K.batterySoc) || [])[0];
    const socId = sysSoc || battSoc;
    if (!socId) return;
    const { grid, startISO } = this._historyGrid();
    try {
      const res = await this._hass.callWS({
        type: "history/history_during_period",
        start_time: startISO,
        end_time: new Date().toISOString(),
        entity_ids: [socId],
        minimal_response: true,
        no_attributes: true,
      });
      const arr = res && res[socId];
      if (!Array.isArray(arr) || !arr.length) return;
      // Parse (timestamp, %) pairs and step-hold sample onto the uniform
      // midnight→now grid, so the sparkline's index→clock mapping is real time.
      // minimal_response returns one entry per state CHANGE, so a flat SOC
      // plateau yields few samples; plotting those by index alone would compress
      // the plateau to the right edge and make a hours-old peak look like "now".
      const pts = [];
      for (const it of arr) {
        const v = Number(it.s != null ? it.s : it.state);
        const t =
          it.lu != null ? it.lu
            : it.last_updated ? Date.parse(it.last_updated) / 1000
              : it.last_changed ? Date.parse(it.last_changed) / 1000
                : null;
        if (t == null || Number.isNaN(v)) continue;
        pts.push([t, v]);
      }
      if (!pts.length) return;
      pts.sort((a, b) => a[0] - b[0]);
      const nowParts = this._dateParts();
      const localDate = `${nowParts.year}-${String(nowParts.month).padStart(2, "0")}-${String(nowParts.day).padStart(2, "0")}`;
      const changes = new Map();
      let heldSoc = null;
      for (const [timestamp, value] of pts) {
        const parts = this._dateParts(timestamp * 1000);
        const pointDate = `${parts.year}-${String(parts.month).padStart(2, "0")}-${String(parts.day).padStart(2, "0")}`;
        if (pointDate < localDate) {
          heldSoc = value;
          continue;
        }
        if (pointDate !== localDate) continue;
        changes.set(parts.hour * 4 + Math.floor(parts.minute / 15), value);
      }
      const history = Array(96).fill(null);
      const currentIndex = nowParts.hour * 4 + Math.floor(nowParts.minute / 15);
      for (let index = 0; index <= currentIndex; index++) {
        if (changes.has(index)) heldSoc = changes.get(index);
        if (heldSoc != null) history[index] = heldSoc;
      }
      this._dailyOperationSocHistory = history;
      this._dailyOperationSocHistoryDate = localDate;
      const series = [];
      let j = 0, cur = pts[0][1];
      for (const gt of grid) {
        while (j < pts.length && pts[j][0] <= gt) { cur = pts[j][1]; j++; }
        series.push(cur);
      }
      this._socSeries = series;
      this._socLastPush = Date.now() / 1000;
      this._drawSpark();
      this._patchDailyOperationTimeline();
    } catch (e) {
      console.debug("[mvem] SOC history fetch failed", e);
    }
  }

  /** Build a step-hold sampler grid from local midnight to now (N+1 points). */
  _historyGrid(n = 144) {
    const startMs = this._dayStartEpoch();
    const startS = startMs / 1000;
    const nowS = Date.now() / 1000;
    const grid = [];
    for (let i = 0; i <= n; i++) grid.push(startS + (nowS - startS) * (i / n));
    return { grid, startISO: new Date(startMs).toISOString() };
  }

  /** Resample one entity's recorder history onto `grid` (step-hold), in kW. */
  _sampleToGrid(res, id, grid) {
    const arr = res && res[id];
    if (!Array.isArray(arr) || !arr.length) return null;
    const so = this._hass.states[id];
    const unit = ((so && so.attributes.unit_of_measurement) || "").toLowerCase();
    const toKw = unit === "kw" ? 1 : 0.001;
    const pts = [];
    for (const it of arr) {
      const v = Number(it.s != null ? it.s : it.state);
      const t =
        it.lu != null ? it.lu
          : it.last_updated ? Date.parse(it.last_updated) / 1000
            : it.last_changed ? Date.parse(it.last_changed) / 1000
              : null;
      if (t == null || Number.isNaN(v)) continue;
      pts.push([t, v * toKw]);
    }
    if (!pts.length) return null;
    pts.sort((a, b) => a[0] - b[0]);
    const out = [];
    let j = 0, cur = null;
    for (const gt of grid) {
      while (j < pts.length && pts[j][0] <= gt) { cur = pts[j][1]; j++; }
      out.push(cur);
    }
    return out;
  }

  /** Resample Recorder statistics onto a grid.  Statistics rows are already
   *  condensed by Home Assistant, so using them avoids shipping every raw
   *  state transition to the browser. */
  _sampleStatisticsToGrid(res, id, grid, field = "mean") {
    const arr = res && res[id];
    if (!Array.isArray(arr) || !arr.length) return null;
    const so = this._hass.states[id];
    const unit = ((so && so.attributes.unit_of_measurement) || "").toLowerCase();
    const toKw = unit === "kw" ? 1 : 0.001;
    const pts = [];
    for (const it of arr) {
      const v = Number(it[field]);
      // Statistics WebSocket timestamps are milliseconds since epoch.  Accept
      // seconds too, so the panel remains tolerant of older HA responses.
      const rawT = Number(it.start);
      const t = rawT > 1e11 ? rawT / 1000 : rawT;
      if (!Number.isFinite(t) || Number.isNaN(v)) continue;
      pts.push([t, v * toKw]);
    }
    if (!pts.length) return null;
    pts.sort((a, b) => a[0] - b[0]);
    const out = [];
    let j = 0, cur = null;
    for (const gt of grid) {
      while (j < pts.length && pts[j][0] <= gt) { cur = pts[j][1]; j++; }
      out.push(cur);
    }
    return out;
  }

  /** Fetch a bounded Recorder statistics series.  The caller falls back to
   *  raw history only for entities which do not publish statistics. */
  async _fetchStatistics(ids, startISO, endISO, period, types) {
    if (!ids.length || !this._hass || !this._hass.callWS) return null;
    try {
      return await this._hass.callWS({
        type: "recorder/statistics_during_period",
        start_time: startISO,
        end_time: endISO,
        statistic_ids: ids,
        period,
        types,
      });
    } catch (e) {
      // Some externally configured sensors have no statistics metadata.  The
      // regular history endpoint below preserves their charts.
      console.debug("[mvem] statistics fetch failed; using history fallback", e);
      return null;
    }
  }

  /** 24 h power history for the Potencias chart (Solar/Casa/Batería/Red/Coche, kW). */
  async _fetchPowerHistory() {
    if (!this._hass || !this._hass.callWS) return;
    const cfg = this._panelConfig;
    const { byKey } = this._index();
    const sysCh = (byKey.get(K.sysChargePower) || [])[0];
    const sysDis = (byKey.get(K.sysDischargePower) || [])[0];
    const acIds = byKey.get(K.acPower) || [];
    const ids = new Set();
    const homeEid = this._homeEntityId(this._hass);
    if (cfg.solar_entity) ids.add(cfg.solar_entity);
    if (homeEid) ids.add(homeEid);
    if (cfg.grid_entity) ids.add(cfg.grid_entity);
    // Query the system charge/discharge aggregates AND the per-battery AC power.
    // The system sensors are preferred, but they can be `unavailable` (e.g. a
    // single-battery setup where the aggregate stays down); in that case we fall
    // back to per-battery ac_power so the Batería line still renders.
    if (sysCh) ids.add(sysCh);
    if (sysDis) ids.add(sysDis);
    acIds.forEach((x) => x && ids.add(x));
    const cars = (cfg.excluded_devices || []).filter(
      (d) => d.is_ev_charger === true && d.power_sensor && this._excludedEnabled(d)
    );
    cars.forEach((car) => ids.add(car.power_sensor));
    if (!ids.size) { this._powerSeries = null; this._drawPowerHistory(); return; }
    const { grid, startISO } = this._historyGrid();
    const idList = [...ids];
    const endISO = new Date().toISOString();
    const statistics = await this._fetchStatistics(idList, startISO, endISO, "5minute", ["mean"]);
    const hasStatistics = (id) => Array.isArray(statistics && statistics[id]) && statistics[id].length;
    const fallbackIds = idList.filter((id) => !hasStatistics(id));
    let history = null;
    if (fallbackIds.length) {
      try {
        history = await this._hass.callWS({
          type: "history/history_during_period",
          start_time: startISO,
          end_time: endISO,
          entity_ids: fallbackIds,
          minimal_response: true,
          no_attributes: true,
        });
      } catch (e) {
        console.debug("[mvem] power history fallback failed", e);
      }
    }
    const sample = (id) =>
      this._sampleStatisticsToGrid(statistics, id, grid) || this._sampleToGrid(history, id, grid);
    const solar = cfg.solar_entity ? sample(cfg.solar_entity) : null;
    let home = homeEid ? sample(homeEid) : null;
    let gridS = cfg.grid_entity ? sample(cfg.grid_entity) : null;
    // Match the integration's +import / -export convention for an inverted meter.
    if (gridS && cfg.grid_inverted) gridS = gridS.map((v) => (v == null ? v : -v));
    let battery = null;
    if (sysCh || sysDis) {
      const ch = sysCh ? sample(sysCh) : null;
      const di = sysDis ? sample(sysDis) : null;
      if (ch || di) battery = grid.map((_, i) => ((ch && ch[i]) || 0) - ((di && di[i]) || 0));
    }
    // Fall back to per-battery ac_power when the system aggregate has no history
    // (sign in ac_power is - charge / + discharge, so negate to + charge / - discharge).
    if (battery == null && acIds.length) {
      const samples = acIds.map(sample).filter(Boolean);
      if (samples.length) battery = grid.map((_, i) => -samples.reduce((a, s) => a + (s[i] || 0), 0));
    }
    // The car has its own line, as in the energy flow: out of a home sensor
    // that counts it, and on top of a meter that does not see it.
    let ev = null;
    for (const car of cars) {
      const watts = sample(car.power_sensor);
      if (!watts) continue;
      ev = grid.map((_, i) => ((ev && ev[i]) || 0) + (watts[i] || 0));
      if (home && car.included_in_consumption !== false) {
        home = home.map((v, i) => (v == null ? v : Math.max(0, v - (watts[i] || 0))));
      }
      if (gridS && car.outside_grid_meter === true) {
        gridS = gridS.map((v, i) => (v == null ? v : v + (watts[i] || 0)));
      }
    }
    if (ev) ev = ev.map((v) => (v > 0.05 ? v : null)); // drawn only while it charges
    this._powerSeries = { t: grid, solar, home, grid: gridS, battery, ev };
    this._drawPowerHistory();
  }

  /** Last 7 days of daily charge/discharge for the Energía semanal bars (kWh).
   *  Daily sensors are total_increasing that reset at local midnight, so the
   *  per-day max equals that day's total; sum across batteries when no system
   *  aggregate exists. */
  async _fetchWeeklyEnergy() {
    if (!this._hass || !this._hass.callWS) return;
    const { byKey } = this._index();
    const chSys = (byKey.get(K.sysDailyCharge) || [])[0];
    const diSys = (byKey.get(K.sysDailyDischarge) || [])[0];
    const chIds = chSys ? [chSys] : (byKey.get(K.dailyCharge) || []);
    const diIds = diSys ? [diSys] : (byKey.get(K.dailyDischarge) || []);
    const impSys = (byKey.get(K.sysDailyGridImport) || [])[0];
    const expSys = (byKey.get(K.sysDailyGridExport) || [])[0];
    const impIds = impSys ? [impSys] : [];
    const expIds = expSys ? [expSys] : [];
    // Without batteries the week is the grid's import and export alone.
    const noBat = this._noBatteries() && (impIds.length || expIds.length);
    if (!chIds.length && !diIds.length && !noBat) { this._weekly = null; this._drawWeekly(); return; }
    const days = 7;
    const boundaries = Array.from(
      { length: days + 1 }, (_, k) => this._dayStartEpoch(k - (days - 1))
    );
    const allIds = [...new Set([...chIds, ...diIds, ...impIds, ...expIds])];
    const startISO = new Date(boundaries[0]).toISOString();
    const endISO = new Date().toISOString();
    // These sources reset at midnight.  Their Recorder ``sum`` is a
    // lifetime-normalized value, so its daily ``change`` can include reset
    // corrections and wildly overstate the day's energy.  The final daily
    // state is the counter's true total, matching the former history maximum.
    const statistics = await this._fetchStatistics(allIds, startISO, endISO, "day", ["state"]);
    const hasStatistics = (id) =>
      Array.isArray(statistics && statistics[id]) &&
      statistics[id].some((row) => Number.isFinite(Number(row.state)));
    const fallbackIds = allIds.filter((id) => !hasStatistics(id));
    let history = null;
    if (fallbackIds.length) {
      try {
        history = await this._hass.callWS({
          type: "history/history_during_period",
          start_time: startISO,
          end_time: endISO,
          entity_ids: fallbackIds,
          minimal_response: true,
          no_attributes: true,
        });
      } catch (e) {
        console.debug("[mvem] weekly history fallback failed", e);
      }
    }
    if (!statistics && !history) return;
    const dayIndex = (ms) => boundaries.findIndex(
      (start, k) => k < days && ms >= start && ms < boundaries[k + 1]
    );
    // Prefer each entity's final daily statistics state, then sum across ids.
    // Raw history fallbacks retain the former daily-maximum calculation.
    const dailyTotals = (entIds) => {
      const total = new Array(days).fill(null);
      for (const id of entIds) {
        const perDay = new Array(days).fill(null);
        const statRows = statistics && statistics[id];
        if (Array.isArray(statRows) && statRows.length) {
          for (const it of statRows) {
            const v = Number(it.state);
            const t = Number(it.start);
            if (!Number.isFinite(t) || Number.isNaN(v)) continue;
            const k = dayIndex(t);
            if (k >= 0 && k < days) perDay[k] = v;
          }
        } else {
          const arr = history && history[id];
          if (!Array.isArray(arr)) continue;
          for (const it of arr) {
            const v = Number(it.s != null ? it.s : it.state);
            const t =
              it.lu != null ? it.lu * 1000
                : it.last_updated ? Date.parse(it.last_updated)
                  : it.last_changed ? Date.parse(it.last_changed)
                    : null;
            if (t == null || Number.isNaN(v)) continue;
            const k = dayIndex(t);
            if (k < 0 || k >= days) continue;
            if (perDay[k] == null || v > perDay[k]) perDay[k] = v;
          }
        }
        for (let k = 0; k < days; k++) if (perDay[k] != null) total[k] = (total[k] || 0) + perDay[k];
      }
      return total;
    };
    const charge = dailyTotals(chIds);
    const discharge = dailyTotals(diIds);
    // grid import/export: per-day total = daily-reset sensor's max for that day
    const impTot = impIds.length ? dailyTotals(impIds) : null;
    const expTot = expIds.length ? dailyTotals(expIds) : null;

    // The current day has an authoritative live value in hass.states. Prefer it
    // over the historical maximum: a transient bad reading stored earlier today
    // must not make the weekly bar disagree with the Energía hoy card.
    const liveTotal = (entIds) => {
      let total = 0;
      let hasData = false;
      for (const id of entIds) {
        const value = this._num(this._hass.states[id]);
        if (value != null) {
          total += value;
          hasData = true;
        }
      }
      return hasData ? total : null;
    };
    const todayIndex = days - 1;
    const liveCharge = liveTotal(chIds);
    const liveDischarge = liveTotal(diIds);
    const liveImport = liveTotal(impIds);
    const liveExport = liveTotal(expIds);
    if (liveCharge != null) charge[todayIndex] = liveCharge;
    if (liveDischarge != null) discharge[todayIndex] = liveDischarge;
    if (impTot && liveImport != null) impTot[todayIndex] = liveImport;
    if (expTot && liveExport != null) expTot[todayIndex] = liveExport;
    const labels = [];
    for (let k = 0; k < days; k++) {
      const dd = new Date(boundaries[k]);
      labels.push(dd.toLocaleDateString(
        this._lang(), this._dateTimeOptions({ weekday: "short" })
      ));
    }
    this._weekly = {
      days: labels,
      charge: noBat ? null : charge.map((v) => v || 0),
      discharge: noBat ? null : discharge.map((v) => v || 0),
      import: impTot ? impTot.map((v) => v || 0) : null,
      export: expTot ? expTot.map((v) => v || 0) : null,
    };
    this._drawWeekly();
  }

  // ===== Baterías view =======================================================
  /** SOC-tiered ring color: <20 red, <50 amber, else the fixed battery green.
   *  Not the accent: a red or amber accent would make a full battery look low. */
  _socColor(soc) {
    if (soc == null) return "var(--battery)";
    if (soc < 20) return "oklch(0.7 0.18 25)";
    if (soc < 50) return "oklch(0.82 0.14 75)";
    return "var(--battery)";
  }
  /** Trimmed string state, or null when empty/unknown/unavailable. */
  _sval(so) {
    if (!so || so.state == null) return null;
    const s = String(so.state).trim();
    if (!s || s === "unknown" || s === "unavailable") return null;
    return s;
  }
  /** "123 W" / "1.20 kW" as a single string. */
  _fmtPowerStr(w) {
    const f = this._fmtPower(w);
    return f.v + (f.u ? " " + f.u : "");
  }

  /** One model object per battery device (has a battery_soc entity). */
  _batteryModel() {
    const { byKey, byDevice } = this._index();
    const hass = this._hass;
    const list = [];
    const offgridOn = (this._stateFor(byKey, K.offgridMode) || {}).state === "on";
    const weekly = this._stateFor(byKey, K.weeklyFullCharge);
    const weeklyRun = (weekly && weekly.state === "charging" && weekly.attributes.batteries) || {};
    for (const [dev, ids] of byDevice) {
      const byTk = {};
      // translation_key -> entity_id (last wins; used for sensors/metrics).
      // Controls also need domain-qualified lookup so Anker's read-only
      // max_charge_power sensor is not mistaken for the soft-max number.
      const idByTk = {};
      const idByTkDomain = {}; // `${domain}:${translation_key}` -> entity_id
      for (const id of ids) {
        const e = hass.entities[id];
        if (e && e.translation_key) {
          byTk[e.translation_key] = hass.states[id];
          idByTk[e.translation_key] = id;
          const domain = id.split(".")[0];
          idByTkDomain[`${domain}:${e.translation_key}`] = id;
        }
      }
      const socObj = byTk[K.batterySoc];
      if (!socObj) continue; // not a battery device
      const acW = this._watts(byTk[K.acPower]);
      const batteryW = this._watts(byTk[K.batteryPower]);
      const offgridW = this._watts(byTk[K.acOffgridPower]);
      const cmax = this._num(byTk[K.cellMax]);
      const cmin = this._num(byTk[K.cellMin]);
      const mppt = MPPT_KEYS.map((k) => this._num(byTk[k]));
      const dcPvConnected = socObj.attributes?.dc_pv_connected;
      const hasMppt = dcPvConnected !== false && mppt.some((v) => v != null);
      const mpptTotalW = hasMppt ? mppt.reduce((sum, value) => sum + (value || 0), 0) : null;
      const inverter = byTk[K.inverterState] || null;
      const invBackup = /backup/i.test(this._sval(inverter) || "");
      // Backup output comes from the cells in Backup Mode or in off-grid mode.
      const cellAcoW = invBackup || offgridOn ? offgridW || 0 : 0;
      // Venus A/D can feed the AC bus while DC-coupled PV charges the cells.
      // Show the real cell balance as the battery flow, while retaining acW as a
      // separate AC-port flow: cell = MPPT - AC output - active backup output.
      const powerW =
        hasMppt && acW != null
          ? -acW - cellAcoW + (mpptTotalW || 0)
          : acW != null
            ? -acW - cellAcoW
            : batteryW;
      const devReg = (hass.devices && hass.devices[dev]) || null;
      const name =
        (devReg && (devReg.name_by_user || devReg.name)) ||
        this._sval(byTk[K.deviceName]) ||
        null;
      // The sensor lists the batteries by registry name, the ones it skips too.
      const inRun = devReg && weeklyRun[devReg.name];
      const maxSoc = this._num(
        hass.states[idByTkDomain["number:charging_cutoff_capacity"]] || byTk.charging_cutoff_capacity
      );
      list.push({
        dev,
        name,
        // model label rides on the battery_soc entity attributes (device-registry
        // model is hardcoded "Venus"): Marstek version / Zendure product.
        model: (socObj.attributes && socObj.attributes.model) || null,
        readOnly: !!(socObj.attributes && socObj.attributes.read_only),
        soc: this._num(socObj),
        // Net cell flow (+charge / -discharge). On Venus A/D this includes MPPT;
        // on AC-only units it remains the inverse of ac_power.
        powerW,
        // AC-port convention: +output to home/grid, -input from the AC bus.
        acFlowW: acW,
        mpptTotalW,
        dcPvConnected,
        offgridW,
        backupOn: (byTk[K.backupFunction] || {}).state === "on",
        hysteresisActive: (() => {
          const s = byTk[K.chargeHysteresisActive];
          return s ? (s.state === "on" ? true : s.state === "off" ? false : null) : null;
        })(),
        stored: this._num(byTk[K.storedEnergy]),
        capacity: this._num(byTk[K.batteryTotalEnergy]),
        // SOC where charging stops; a read-only battery has no Maximum SOC of ours.
        chargeTarget: (inRun && !inRun.skipped_last_full) || maxSoc == null ? 100 : maxSoc,
        inverter,
        controlStatus: byTk[K.controlStatus] || null,
        temp: this._num(byTk[K.internalTemp]),
        soh: this._num(byTk[K.batterySoh]),
        voltage: this._num(byTk[K.batteryVoltage]),
        cellMax: cmax,
        cellMin: cmin,
        // measured delta (mV) from the cell_delta balance sensor — NOT the live
        // max-min, which swings with load. null until the first balance reading.
        cellDelta: this._num(byTk[K.cellDelta]),
        cycles: this._num(byTk[K.cycles]),
        cyclesCalc: this._num(byTk[K.cyclesCalc]),
        rte: this._num(byTk[K.rte]),
        dailyCharge: this._num(byTk[K.dailyCharge]),
        dailyDischarge: this._num(byTk[K.dailyDischarge]),
        maxCharge: this._num(byTk[K.maxChargePower]),
        maxDischarge: this._num(byTk[K.maxDischargePower]),
        mppt,
        hasMppt,
        entIds: idByTk,
        entIdsDomain: idByTkDomain,
        info: {
          sw: this._sval(byTk[K.softwareVersion]),
          // Huawei publishes the serial as a sensor; the registry entry has none.
          serial: (devReg && devReg.serial_number) || this._sval(byTk[K.powerModuleSerial]),
          powerModuleFw: this._sval(byTk[K.powerModuleFirmware]),
          inverterModel: this._sval(byTk[K.deviceName]),
          inverterSn: this._sval(byTk[K.inverterSerial]),
          inverterFw: this._sval(byTk[K.inverterFirmware]),
          // A battery built from packs names each one. Empty slots answer with
          // nothing and are left out rather than listed blank.
          packs: [1, 2, 3]
            .map((n) => ({
              n,
              fw: this._sval(byTk[K["pack" + n + "Firmware"]]),
              sn: this._sval(byTk[K["pack" + n + "Serial"]]),
            }))
            .filter((pack) => pack.fw || pack.sn),
          bms: this._sval(byTk[K.bmsVersion]),
          vms: this._sval(byTk[K.vmsVersion]),
          ems: this._sval(byTk[K.emsVersion]),
          comm: this._sval(byTk[K.commFw]),
          wifiSignal: this._num(byTk[K.wifiSignal]),
          wifiStatus: byTk[K.wifiStatus] || null,
          mac: this._sval(byTk[K.mac]),
        },
      });
    }
    list.sort((a, b) =>
      String(a.name || a.dev).localeCompare(String(b.name || b.dev), this._lang())
    );
    return list;
  }

  _batteryCardSig(b) {
    const keys = BAT_CARD_LAYOUT_KEYS.filter((k) => b.entIds[k]).sort().join(",");
    return `${b.dev}:${keys}`;
  }

  _renderBaterias() {
    this._batCards = {};
    const list = this._batteryModel();
    this._batSig = list.map((b) => this._batteryCardSig(b)).sort().join("|");
    const wrap = document.createElement("div");
    wrap.className = "bat-grid";
    if (!list.length) {
      if (this._barSlot) this._barSlot.innerHTML = ""; // nothing to arrange
      const e = document.createElement("div");
      e.className = "placeholder";
      e.innerHTML =
        `<ha-icon icon="mdi:battery-off-outline"></ha-icon><h3>${this._t("noBatteriesTitle")}</h3>` +
        `<p>${this._t("noBatteriesMsg")}</p>`;
      wrap.appendChild(e);
      return wrap;
    }
    for (const b of list) wrap.appendChild(this._buildBatteryCard(b)).dataset.tk = b.dev;
    return this._canvasView(wrap);
  }

  /** Overview, Batteries and Car tabs: their cards on the Control tab's canvas,
   *  with its arrange bar (move, resize, lock; hide in Overview), saved per
   *  browser under the tab's own keys (see _ctlScope). Cards are keyed by device
   *  id, or by name in Overview. */
  _canvasView(grid) {
    const order = this._loadCtlOrder() || [];
    const rank = (c) => (order.indexOf(c.dataset.tk) + 1) || order.length + 1;
    // saved order first; a new card keeps its place after them (stable sort)
    [...grid.children].sort((a, b) => rank(a) - rank(b)).forEach((c) => grid.appendChild(c));
    if (this._ctlRO) this._ctlRO.disconnect(); // the previous canvas is gone
    const hidden = this._ctlScope() === "overview" && this._parkHiddenCards(grid);
    this._initCanvas(grid);
    const root = document.createElement("div");
    root.className = "ctl-root";
    this._ctlRoot = root;
    root.appendChild(this._buildArrangeBar(grid));
    root.appendChild(grid);
    if (hidden) root.appendChild(hidden);
    return root;
  }

  /** Small SOC ring (DOM built once, animated via stroke-dashoffset on patch). */
  _buildBatRing() {
    const size = 116, stroke = 11, pad = 6;
    const r = (size - stroke) / 2 - pad;
    const circ = 2 * Math.PI * r;
    const ring = document.createElement("div");
    ring.className = "ring bat-ring";
    ring.style.width = size + "px";
    ring.style.height = size + "px";
    ring.innerHTML = `
      <svg width="${size}" height="${size}" style="transform:rotate(-90deg)">
        <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="var(--bg-2)" stroke-width="${stroke}"/>
        <circle class="ring-fg" cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="var(--battery)"
          stroke-width="${stroke}" stroke-linecap="round"
          stroke-dasharray="${circ.toFixed(2)}" stroke-dashoffset="${circ.toFixed(2)}"/>
      </svg>
      <div class="ring-center"><div class="num ring-val">—<span>%</span></div></div>`;
    return { ring, fg: ring.querySelector(".ring-fg"), circ, val: ring.querySelector(".ring-val") };
  }

  _buildBatteryCard(b) {
    const card = document.createElement("div");
    card.className = "card bat-card";

    const head = document.createElement("div");
    head.className = "bat-head";
    head.innerHTML =
      `<div class="bat-title"><span class="ic"><ha-icon icon="mdi:battery-high"></ha-icon></span>` +
      `<span class="bat-name"></span></div>` +
      `<div class="bat-chips"><span class="chip bat-noresp" style="display:none"></span>` +
      `<button class="chip bat-retry" style="display:none"><ha-icon icon="mdi:refresh"></ha-icon>${this._t("batRetry")}</button>` +
      `<span class="chip bat-control" style="display:none"></span>` +
      `<span class="chip bat-state">—</span></div>`;
    head.querySelector(".bat-retry").addEventListener("click", (ev) => {
      const id = ev.currentTarget.dataset.eid;
      if (id) this._hass.callService("button", "press", { entity_id: id });
    });
    card.appendChild(head);
    // what scrolls when the canvas card is made shorter than its content
    const body = document.createElement("div");
    body.className = "card-body";
    card.appendChild(body);

    // ----- top: SOC ring + power readout -----
    const top = document.createElement("div");
    top.className = "bat-top";
    const ring = this._buildBatRing();
    const pw = document.createElement("div");
    pw.className = "bat-power";
    pw.innerHTML =
      `<div class="bat-standard-flow">` +
      `<div class="bat-pwr"><span class="num bat-pwr-val">—</span><span class="bat-pwr-unit dim"></span></div>` +
      `<div class="muted bat-pwr-lbl">—</div></div>` +
      `<div class="bat-mppt-flows" style="display:none">` +
      `<div class="bat-flow bat-ac-flow">` +
      `<div class="muted bat-flow-label bat-ac-title">${this._t("acOutput")}</div>` +
      `<div><span class="num bat-flow-value bat-ac-val">—</span><span class="dim bat-flow-unit bat-ac-unit"></span></div>` +
      `<div class="muted bat-flow-sub bat-ac-sub">—</div></div>` +
      `<div class="bat-flow bat-cell-flow">` +
      `<div class="muted bat-flow-label">${this._t("battery")}</div>` +
      `<div><span class="num bat-flow-value bat-cell-val">—</span><span class="dim bat-flow-unit bat-cell-unit"></span></div>` +
      `<div class="muted bat-flow-sub bat-cell-sub">—</div></div>` +
      `<div class="bat-mppt-total"><span class="muted">${this._t("solarMppt")}</span><span class="num bat-mppt-total-val">—</span></div>` +
      `</div>` +
      `<div class="socbar bat-pwr-track" style="height:6px;margin-top:8px"><span class="bat-pwr-bar"></span></div>` +
      `<div class="dim bat-pwr-avail">—</div>` +
      `<div class="dim bat-cap">— / — kWh</div>` +
      `<div class="dim bat-eta"></div>` +
      // off-grid power, pinned to the right edge at the AC-power line; shown only
      // when the backup function switch is on (see _patchBatteryCard).
      `<div class="bat-offgrid" style="display:none">` +
      `<div class="bat-pwr"><span class="num bat-og-val">—</span><span class="bat-og-unit dim"></span></div>` +
      `<div class="muted bat-og-lbl">${this._t("offgrid")}</div>` +
      `</div>`;
    top.appendChild(ring.ring);
    top.appendChild(pw);
    // click SOC ring / power / capacity -> more-info (history graph)
    this._linkMoreInfo(ring.ring, b.entIds[K.batterySoc]);
    // AC-only models retain their single power readout. Venus A/D links each
    // side of the dual readout to its matching AC/cell/solar history sensor.
    this._linkMoreInfo(pw.querySelector(".bat-pwr"), b.entIds[K.acPower] || b.entIds[K.batteryPower]);
    this._linkMoreInfo(pw.querySelector(".bat-ac-flow"), b.entIds[K.acPower]);
    this._linkMoreInfo(pw.querySelector(".bat-cell-flow"), b.entIds[K.batteryCellPower]);
    this._linkMoreInfo(pw.querySelector(".bat-mppt-total"), b.entIds[K.solarPower]);
    this._linkMoreInfo(pw.querySelector(".bat-cap"), b.entIds[K.storedEnergy]);
    body.appendChild(top);

    // ----- salud y celdas -----
    const health = document.createElement("div");
    health.className = "bat-sect";
    health.innerHTML = `<div class="bat-sect-t">${this._t("healthCells")}</div>`;
    const hgrid = document.createElement("div");
    hgrid.className = "bat-metrics";
    const M = {};
    const addMetric = (id, label, tk) => {
      const c = document.createElement("div");
      c.className = "metric";
      c.innerHTML = `<span class="m-k muted">${label}</span><span class="m-v num">—</span>`;
      // click the metric -> open HA's more-info dialog (shows the history graph)
      if (tk) this._linkMoreInfo(c, b.entIds[tk]);
      hgrid.appendChild(c);
      M[id] = c.querySelector(".m-v");
    };
    if (b.entIds[K.batterySoh]) addMetric("soh", this._t("mSoh"), K.batterySoh);
    addMetric("temp", this._t("mTemp"), K.internalTemp);
    if (b.entIds[K.batteryVoltage]) addMetric("volt", this._t("mVoltage"), K.batteryVoltage);
    if (b.entIds[K.cellMax]) addMetric("cmax", this._t("mCellMax"), K.cellMax);
    if (b.entIds[K.cellMin]) addMetric("cmin", this._t("mCellMin"), K.cellMin);
    if (b.entIds[K.cellDelta]) addMetric("cdelta", this._t("mCellDelta"), K.cellDelta);
    addMetric("cycles", this._t("mCycles"), b.entIds[K.cycles] ? K.cycles : K.cyclesCalc);
    addMetric("rte", this._t("mEfficiency"), K.rte);
    addMetric("hyst", this._t("mHysteresis"), K.chargeHysteresisActive); // col2 row4: right of Efficiency, below Cycles
    health.appendChild(hgrid);
    body.appendChild(health);

    // ----- energía hoy -----
    const en = document.createElement("div");
    en.className = "bat-sect";
    en.innerHTML = `<div class="bat-sect-t">${this._t("cardDaily")}</div>`;
    const ebody = document.createElement("div");
    ebody.className = "daily-body";
    const ebar = (cls, label, color) => `
      <div class="daily-row">
        <div class="daily-head"><span class="muted">${label}</span>
          <span class="num bat-${cls}-v">—<span class="dim" style="font-size:11px"> kWh</span></span></div>
        <div class="socbar"><span class="bat-${cls}-bar" style="background:${color}"></span></div>
      </div>`;
    ebody.innerHTML =
      ebar("ch", this._t("charged"), "var(--battery)") + ebar("dis", this._t("discharged"), "var(--grid)");
    const dRows = ebody.querySelectorAll(".daily-row");
    this._linkMoreInfo(dRows[0], b.entIds[K.dailyCharge]);
    this._linkMoreInfo(dRows[1], b.entIds[K.dailyDischarge]);
    en.appendChild(ebody);
    body.appendChild(en);

    // ----- solar (MPPT) — hidden when the model exposes none -----
    const mppt = document.createElement("div");
    mppt.className = "bat-sect bat-mppt";
    mppt.innerHTML = `<div class="bat-sect-t">${this._t("solarMppt")}</div><div class="bat-mppt-chips"></div>`;
    body.appendChild(mppt);

    // ----- controles (collapsible) -----
    const controls = document.createElement("details");
    controls.className = "bat-info bat-controls";
    controls.innerHTML =
      `<summary><ha-icon icon="mdi:tune-variant"></ha-icon>${this._t("controls")}</summary>` +
      `<div class="bat-ctl-grid sys-grid"></div>`;
    body.appendChild(controls);

    // ----- info (collapsible) -----
    const info = document.createElement("details");
    info.className = "bat-info";
    info.innerHTML = `<summary><ha-icon icon="mdi:information-outline"></ha-icon>${this._t("deviceInfo")}</summary><div class="bat-info-grid"></div>`;
    body.appendChild(info);

    this._batCards[b.dev] = {
      card,
      name: head.querySelector(".bat-name"),
      state: head.querySelector(".bat-state"),
      control: head.querySelector(".bat-control"),
      noresp: head.querySelector(".bat-noresp"),
      retry: head.querySelector(".bat-retry"),
      ringFg: ring.fg,
      ringCirc: ring.circ,
      ringVal: ring.val,
      powerRoot: pw,
      standardFlow: pw.querySelector(".bat-standard-flow"),
      mpptFlows: pw.querySelector(".bat-mppt-flows"),
      pwrVal: pw.querySelector(".bat-pwr-val"),
      pwrUnit: pw.querySelector(".bat-pwr-unit"),
      pwrLbl: pw.querySelector(".bat-pwr-lbl"),
      pwrBar: pw.querySelector(".bat-pwr-bar"),
      pwrTrack: pw.querySelector(".bat-pwr-track"),
      pwrAvail: pw.querySelector(".bat-pwr-avail"),
      cap: pw.querySelector(".bat-cap"),
      eta: pw.querySelector(".bat-eta"),
      acTitle: pw.querySelector(".bat-ac-title"),
      acVal: pw.querySelector(".bat-ac-val"),
      acUnit: pw.querySelector(".bat-ac-unit"),
      acSub: pw.querySelector(".bat-ac-sub"),
      cellVal: pw.querySelector(".bat-cell-val"),
      cellUnit: pw.querySelector(".bat-cell-unit"),
      cellSub: pw.querySelector(".bat-cell-sub"),
      mpptTotal: pw.querySelector(".bat-mppt-total-val"),
      ogWrap: pw.querySelector(".bat-offgrid"),
      ogVal: pw.querySelector(".bat-og-val"),
      ogUnit: pw.querySelector(".bat-og-unit"),
      M,
      chV: ebody.querySelector(".bat-ch-v"),
      chBar: ebody.querySelector(".bat-ch-bar"),
      disV: ebody.querySelector(".bat-dis-v"),
      disBar: ebody.querySelector(".bat-dis-bar"),
      mpptSect: mppt,
      mpptChips: mppt.querySelector(".bat-mppt-chips"),
      ctlGrid: controls.querySelector(".bat-ctl-grid"),
      ctlSig: null,
      controls: {},
      infoGrid: info.querySelector(".bat-info-grid"),
    };
    return card;
  }

  _patchBatteries(list) {
    if (!this._batCards) return;
    const sig = list.map((b) => this._batteryCardSig(b)).sort().join("|");
    if (sig !== this._batSig && this._main) {
      // battery set changed under us: rebuild the whole view, then patch fresh
      this._main.innerHTML = "";
      this._main.appendChild(this._renderBaterias());
      this._main.appendChild(this._kofi());
      list = this._batteryModel();
    }
    const nr = this._stateFor(this._index().byKey, K.nonResponsive);
    for (const b of list) {
      const r = this._batCards[b.dev];
      if (r) this._patchBatteryCard(r, b, nr);
    }
  }

  /** No-response chip + retry button. The system diagnostic sensor lists every
   *  battery under its registry name (not the user's rename) with its state. */
  _patchNoResponse(r, b, nr) {
    const dev = this._hass.devices && this._hass.devices[b.dev];
    const ex = (nr && nr.attributes && dev && nr.attributes[dev.name]) || null;
    const flagged = !!(ex && ex.excluded);
    if (flagged) {
      const rem = ex.remaining_minutes;
      const text = this._t("diagNonResponsive") + (rem != null ? ` · ${Math.ceil(rem)} min` : "");
      this._setChip(r.noresp, text, "warn");
    }
    r.noresp.style.display = flagged ? "" : "none";
    // A retry only helps a battery sitting out its cooldown, not an unreachable one.
    const id = b.entIdsDomain["button:reset_non_responsive"];
    r.retry.dataset.eid = id || "";
    r.retry.style.display = flagged && !ex.unreachable && id ? "" : "none";
    return flagged;
  }

  /** "90% in 1 h 15 min": time to the SOC where this battery stops charging.
   *  "" when it is not charging or a reading is missing. */
  _timeToFull(r, b) {
    if (b.soc == null) return "";
    const value = this._timeLeft(r, ((b.chargeTarget - b.soc) / 100) * b.capacity, b.powerW);
    if (!value) return "";
    return b.chargeTarget < 100
      ? this._t("timeToSoc", { soc: Math.round(b.chargeTarget), value })
      : this._t("timeToFull", { value });
  }

  /** "1 h 15 min": time to take `kwh` at the present power. "" when not charging. */
  _timeLeft(r, kwh, watts) {
    if (!(watts > 30)) return "";
    // Solar charging swings every second: a ~2 min average and coarse steps keep the text calm.
    // After a pause it starts over, or the first watts of a new charge would weigh as much as the pause.
    const now = Date.now(), gap = now - r.etaAt, dt = gap < 60000 ? gap : 0;
    const keep = gap < 60000 ? Math.exp(-dt / 120000) : 0;
    r.etaAt = now;
    r.etaMs = (r.etaMs || 0) * keep + dt;
    r.etaWms = (r.etaWms || 0) * keep + watts * dt;
    const min = (kwh * 60000 * r.etaMs) / r.etaWms;
    if (!(min > 0 && min <= 24 * 60)) return "";
    const step = min < 60 ? 5 : min < 240 ? 15 : 30;
    const t = Math.max(5, Math.round(min / step) * step);
    const h = Math.floor(t / 60), m = t % 60;
    return [h && `${h} ${this._t("hourShort")}`, m && `${m} min`].filter(Boolean).join(" ");
  }

  _patchBatteryCard(r, b, nr) {
    r.name.textContent = b.name || this._t("battery");

    // inverter-state chip (localized; tone by state)
    const inv = b.inverter;
    const invState = this._sval(inv);
    const ctlState = this._sval(b.controlStatus);
    if (ctlState === "soc_calibration") {
      // Zendure SOC calibration (#799): ignores setpoints, charges on its own.
      this._setChip(r.state, this._t("invCalibrating"), "warn");
      r.state.style.display = "";
    } else if (invState) {
      const raw = invState.toLowerCase();
      let tone = "neutral", disp;
      // inverter_state exposes the English label (sensor.py states map); localize
      // here since HA has no state translation for these free-text values.
      if (raw.includes("backup")) { disp = this._t("invBackup"); tone = "warn"; }
      else if (raw.includes("ota") || raw.includes("upgrade")) { disp = this._t("invUpdating"); tone = "warn"; }
      else if (raw.includes("discharge")) { disp = this._t("discharging"); tone = "good"; }
      else if (raw.includes("charge")) { disp = this._t("charging"); tone = "good"; }
      else if (raw.includes("standby")) disp = this._t("invStandby");
      else if (raw.includes("sleep")) disp = this._t("idle");
      else if (raw.includes("bypass")) disp = this._t("invBypass");
      else disp =
        typeof this._hass.formatEntityState === "function"
          ? this._hass.formatEntityState(inv)
          : invState;
      if (b.hasMppt) disp = this._t("inverterMode", { state: disp });
      this._setChip(r.state, disp, tone);
      r.state.style.display = "";
    } else if (b.powerW != null) {
      // No inverter_state sensor (e.g. Zendure): derive the chip from power flow.
      const w = b.powerW;
      const disp = w > 30 ? this._t("charging") : w < -30 ? this._t("discharging") : this._t("invStandby");
      this._setChip(r.state, disp, w > 30 || w < -30 ? "good" : "neutral");
      r.state.style.display = "";
    } else {
      r.state.style.display = "none";
    }

    // control-status chip: only while Omnibattery is not steering the battery.
    // The inverter chip above still shows what the battery itself is doing
    // (in its own self-consumption mode it may well be discharging).
    if (b.readOnly) {
      // Read-only battery: its own app runs it, whatever the driver reports.
      this._setChip(r.control, this._t("batReadOnly"), "neutral");
      r.control.style.display = "";
    } else if (ctlState && ctlState !== "active" && ctlState !== "starting" && ctlState !== "soc_calibration") {
      const disp =
        typeof this._hass.formatEntityState === "function"
          ? this._hass.formatEntityState(b.controlStatus)
          : ctlState;
      this._setChip(r.control, disp, ctlState === "not_configured" ? "neutral" : "warn");
      r.control.style.display = "";
    } else if (r.control) {
      r.control.style.display = "none";
    }

    const noResponse = this._patchNoResponse(r, b, nr);

    // SOC ring
    if (b.soc != null) {
      r.ringFg.setAttribute(
        "stroke-dashoffset",
        (r.ringCirc * (1 - this._clamp(b.soc, 0, 100) / 100)).toFixed(2)
      );
      r.ringVal.innerHTML = Math.round(b.soc) + "<span>%</span>";
    } else {
      r.ringVal.innerHTML = "—<span>%</span>";
    }
    const col = this._socColor(b.soc);
    r.ringFg.setAttribute("stroke", col);
    r.ringFg.style.filter = `drop-shadow(0 0 6px ${col})`;

    // Power readout (+ charge / - discharge). Venus A/D gets a dual view:
    // AC-port output/input on the left and net cell flow on the right.
    const w = b.powerW;
    const charging = w != null && w > 30;
    const discharging = w != null && w < -30;
    const f = this._fmtPower(w == null ? null : Math.abs(w));
    r.pwrVal.textContent = f.v;
    r.pwrUnit.textContent = f.u ? " " + f.u : "";
    let lbl = this._t("idle"), pcol = "var(--ink)";
    if (charging) { lbl = this._t("charging"); pcol = "var(--battery-text)"; }
    else if (discharging) { lbl = this._t("discharging"); pcol = "var(--grid-text)"; }
    r.pwrLbl.textContent = lbl;
    r.pwrVal.style.color = pcol;
    r.powerRoot.classList.toggle("has-mppt", b.hasMppt);
    r.standardFlow.style.display = b.hasMppt ? "none" : "";
    r.mpptFlows.style.display = b.hasMppt ? "" : "none";
    r.pwrTrack.style.display = b.hasMppt ? "none" : "";
    r.pwrAvail.style.display = b.hasMppt ? "none" : "";

    if (b.hasMppt) {
      const ac = b.acFlowW;
      const acOutput = ac != null && ac > 30;
      const acInput = ac != null && ac < -30;
      const af = this._fmtPower(ac == null ? null : Math.abs(ac));
      r.acTitle.textContent = this._t(acInput ? "acInput" : "acOutput");
      r.acVal.textContent = af.v;
      r.acUnit.textContent = af.u ? " " + af.u : "";
      r.acSub.textContent = acOutput
        ? this._t("toHomeGrid")
        : acInput
          ? this._t("fromAcBus")
          : this._t("idle");
      r.acVal.style.color = acOutput ? "var(--grid-text)" : acInput ? "var(--battery-text)" : "var(--ink)";

      r.cellVal.textContent = f.v;
      r.cellUnit.textContent = f.u ? " " + f.u : "";
      r.cellSub.textContent = lbl;
      r.cellVal.style.color = pcol;
      r.mpptTotal.textContent = this._fmtPowerStr(b.mpptTotalW);
    }
    let tcap = charging ? b.maxCharge : discharging ? b.maxDischarge : b.maxCharge || b.maxDischarge;
    if (!tcap) tcap = 2500;
    r.pwrBar.style.width = this._clamp((Math.abs(w || 0) / tcap) * 100, 0, 100) + "%";
    r.pwrBar.style.background = discharging ? "var(--grid)" : "var(--battery)";
    const ftc = this._fmtPower(tcap);
    r.pwrAvail.textContent = this._t("availOf", { value: `${ftc.v} ${ftc.u}` });
    r.cap.textContent = `${this._nf(b.stored, 2)} / ${this._nf(b.capacity, 2)} kWh`;
    r.eta.textContent = noResponse ? "" : this._timeToFull(r, b);

    // off-grid power — only while the backup function switch is on
    if (b.backupOn && b.offgridW != null) {
      const fo = this._fmtPower(b.offgridW);
      r.ogVal.textContent = fo.v;
      r.ogUnit.textContent = fo.u ? " " + fo.u : "";
      r.ogWrap.style.display = "";
    } else {
      r.ogWrap.style.display = "none";
    }

    // health / cells
    const M = r.M;
    if (M.soh) M.soh.textContent = b.soh != null ? `${this._nf(b.soh, 0)} %` : "—";
    M.temp.textContent = b.temp != null ? `${this._nf(b.temp, 1)} °C` : "—";
    if (M.volt) M.volt.textContent = b.voltage != null ? `${this._nf(b.voltage, 2)} V` : "—";
    if (M.cmax) M.cmax.textContent = b.cellMax != null ? `${this._nf(b.cellMax, 3)} V` : "—";
    if (M.cmin) M.cmin.textContent = b.cellMin != null ? `${this._nf(b.cellMin, 3)} V` : "—";
    if (M.cdelta) {
      if (b.cellDelta != null) {
        const d = b.cellDelta;
        M.cdelta.textContent = `${Math.round(d)} mV`;
        // tiers mirror const.py BALANCE_THRESHOLD_YELLOW/ORANGE/RED (raw delta)
        M.cdelta.style.color =
          d >= DELTA_MV_RED ? "var(--bad-text)"
            : d >= DELTA_MV_ORANGE ? "var(--orange-text)"
              : d >= DELTA_MV_YELLOW ? "var(--warn-text)"
                : "";
      } else {
        M.cdelta.textContent = "—";
        M.cdelta.style.color = "";
      }
    }
    // cycles: prefer the BMS modbus register; fall back to the calculated sensor
    // when the model exposes no cycle-count register.
    const cyc = b.cycles != null ? b.cycles : b.cyclesCalc;
    M.cycles.textContent = cyc != null ? Math.round(cyc) : "—";
    M.rte.textContent = b.rte != null ? `${this._nf(b.rte, 1)} %` : "—";
    // charge hysteresis active state ("—" when the sensor isn't exposed)
    if (b.hysteresisActive == null) {
      M.hyst.textContent = "—";
      M.hyst.style.color = "";
    } else {
      M.hyst.textContent = b.hysteresisActive ? this._t("active") : this._t("inactive");
      M.hyst.style.color = b.hysteresisActive ? "var(--warn-text)" : "";
    }

    // energía hoy
    const u = `<span class="dim" style="font-size:11px"> kWh</span>`;
    const max = Math.max(b.dailyCharge || 0, b.dailyDischarge || 0, 0.1);
    r.chV.innerHTML = `${this._nf(b.dailyCharge, 2)}${u}`;
    r.chBar.style.width = ((b.dailyCharge || 0) / max) * 100 + "%";
    r.disV.innerHTML = `${this._nf(b.dailyDischarge, 2)}${u}`;
    r.disBar.style.width = ((b.dailyDischarge || 0) / max) * 100 + "%";

    // solar (MPPT)
    if (b.hasMppt) {
      r.mpptSect.style.display = "";
      r.mpptChips.innerHTML = b.mppt
        .map((v, i) =>
          v == null ? null : `<span class="chip mppt-chip">MPPT${i + 1} · ${this._fmtPowerStr(v)}</span>`
        )
        .filter(Boolean)
        .join("");
    } else {
      r.mpptSect.style.display = "none";
    }

    // info (firmware / wifi / mac)
    const rows = [];
    const addRow = (label, val) => {
      if (val != null && val !== "")
        rows.push(`<div class="info-row"><span class="muted">${label}</span><span>${val}</span></div>`);
    };
    addRow(this._t("infoModel"), b.model);
    addRow(this._t("infoSoftware"), b.info.sw);
    addRow("BMS", b.info.bms);
    addRow("VMS", b.info.vms);
    addRow("EMS", b.info.ems);
    addRow(this._t("infoComm"), b.info.comm);
    let wifi = b.info.wifiSignal != null ? `${Math.round(b.info.wifiSignal)} dBm` : null;
    const wstat = this._sval(b.info.wifiStatus);
    if (wstat) {
      const wdisp =
        typeof this._hass.formatEntityState === "function"
          ? this._hass.formatEntityState(b.info.wifiStatus)
          : wstat;
      wifi = wifi ? `${wifi} · ${wdisp}` : wdisp;
    }
    addRow("WiFi", wifi);
    addRow("MAC", b.info.mac);
    // A Huawei storage is three kinds of hardware — inverter, power module,
    // packs — and each carries its own serial and firmware. Brands with a
    // single identity keep the plain serial row.
    if (b.info.powerModuleFw || b.info.inverterSn) {
      addRow(
        this._t("infoInverter"),
        [b.info.inverterModel, b.info.inverterSn, b.info.inverterFw].filter(Boolean).join(" · ")
      );
      addRow(this._t("infoPowerModule"), [b.info.serial, b.info.powerModuleFw].filter(Boolean).join(" · "));
    } else {
      addRow(this._t("infoSerial"), b.info.serial);
    }
    for (const pack of b.info.packs || [])
      addRow(`Pack ${pack.n}`, [pack.sn, pack.fw].filter(Boolean).join(" · "));
    r.infoGrid.innerHTML = rows.length ? rows.join("") : `<div class="dim">${this._t("noData")}</div>`;

    // controls (rebuilt when the available-control set changes; else value-patched)
    this._syncControls(r, b);
  }

  // ----- per-battery controls -----------------------------------------------
  /** Localized label for a select option (uses HA's state override formatter). */
  _fmtOption(stateObj, option) {
    // Force Mode: its options cannot be translated in HA (capital letters), and
    // new ones would break the automations that use them.
    const force = { None: "forceNone", Charge: "charge", Discharge: "discharge" }[option];
    if (force) return this._t(force);
    if (typeof this._hass.formatEntityState === "function") {
      try { return this._hass.formatEntityState(stateObj, option); } catch (e) { /* fall through */ }
    }
    return option;
  }

  _syncControls(r, b) {
    const hass = this._hass;
    const controlId = (c) =>
      (b.entIdsDomain && b.entIdsDomain[`${c.domain}:${c.key}`]) ||
      (b.entIds[c.key] && b.entIds[c.key].startsWith(c.domain + ".")
        ? b.entIds[c.key]
        : null);
    const avail = BAT_CONTROLS.filter((c) => {
      const id = controlId(c);
      const st = id && hass.states[id];
      // Hide controls with no live value (e.g. stale registry entities left from
      // re-adding a device under a different driver) — their slider is dead anyway.
      return st && st.state !== "unavailable" && st.state !== "unknown";
    });
    const sig = avail.map((c) => c.key).join("|");
    if (sig !== r.ctlSig) {
      r.ctlSig = sig;
      r.controls = {};
      r.ctlGrid.innerHTML = "";
      if (!avail.length) {
        const e = document.createElement("div");
        e.className = "dim ctl-empty";
        e.textContent = this._t("ctlEmpty");
        r.ctlGrid.appendChild(e);
      } else {
        for (const c of avail) r.ctlGrid.appendChild(this._buildControlRow(r, b, c));
      }
    }
    for (const c of avail) {
      const w = r.controls[c.key];
      if (w) this._patchControlRow(w, hass.states[controlId(c)]);
    }
  }

  /** Returns a fragment with the control's grid items (label + control, or a
   *  full-width button), so the parent .bat-ctl-grid aligns labels/controls
   *  across rows and every slider gets the same width. */
  _buildControlRow(r, b, c) {
    const id =
      (b.entIdsDomain && b.entIdsDomain[`${c.domain}:${c.key}`]) ||
      (b.entIds[c.key] && b.entIds[c.key].startsWith(c.domain + ".")
        ? b.entIds[c.key]
        : null);
    const state = id && this._hass.states[id];
    const frag = document.createDocumentFragment();

    const cLabel = this._t(c.lk);
    if (c.domain === "button") {
      const btn = document.createElement("button");
      btn.className = "ctl-btn";
      btn.innerHTML = `<ha-icon icon="${c.icon}"></ha-icon>${cLabel}`;
      btn.addEventListener("click", () => {
        if (c.confirm && !window.confirm(`${cLabel}?`)) return;
        this._hass.callService("button", "press", { entity_id: id });
      });
      frag.appendChild(btn);
      r.controls[c.key] = { type: "button" };
      return frag;
    }

    const label = document.createElement("span");
    label.className = "ctl-k";
    label.innerHTML = `<ha-icon icon="${c.icon}"></ha-icon><span>${cLabel}</span>`;
    if (c.warnLk) this._attachHelp(label, this._t(c.warnLk), "mdi:alert-circle-outline");
    frag.appendChild(label);

    if (c.domain === "switch") {
      const btn = document.createElement("button");
      btn.className = "ctl-toggle";
      btn.innerHTML = `<span class="ctl-knob"></span>`;
      btn.addEventListener("click", () => {
        if (c.confirmOn) {
          const st = this._hass.states[id];
          if (!window.confirm(this._t(st && st.state === "on" ? c.confirmOff : c.confirmOn))) return;
        }
        this._hass.callService("switch", "toggle", { entity_id: id });
      });
      frag.appendChild(btn);
      r.controls[c.key] = { type: "switch", el: btn };
    } else if (c.domain === "select") {
      const sel = document.createElement("select");
      sel.className = "ctl-select";
      sel.addEventListener("change", () =>
        this._hass.callService("select", "select_option", { entity_id: id, option: sel.value })
      );
      frag.appendChild(sel);
      r.controls[c.key] = { type: "select", el: sel };
      if (c.status) {
        const note = document.createElement("div");
        note.className = "ctl-status dim";
        frag.appendChild(note);
        r.controls[c.key].note = note;
      }
    } else {
      // number → slider + value
      const wrap = document.createElement("div");
      wrap.className = "ctl-num";
      const range = document.createElement("input");
      range.type = "range";
      this._wireRangeInteraction(range);
      const valEl = document.createElement("span");
      valEl.className = "ctl-val";
      const a = (state && state.attributes) || {};
      const unit = a.unit_of_measurement || "";
      range.addEventListener("input", () => {
        range.__sliding = true;
        valEl.textContent = `${Math.round(this._clampToEntity(id, range.value))}${unit ? " " + unit : ""}`;
      });
      range.addEventListener("change", () => {
        const value = this._clampToEntity(id, range.value);
        this._markRangePending(range, value);
        this._hass.callService("number", "set_value", {
          entity_id: id,
          value,
        });
      });
      this._wireValueEdit(valEl, range, id, (v) => `${Math.round(v)}${unit ? " " + unit : ""}`);
      wrap.appendChild(range);
      wrap.appendChild(valEl);
      frag.appendChild(wrap);
      r.controls[c.key] = { type: "number", el: range, val: valEl };
    }
    this._nameControl(r.controls[c.key], cLabel);
    return frag;
  }

  /** The label is a separate cell: tell a screen reader whose control this is. */
  _nameControl(w, label) {
    if (!w.el) return;
    w.el.setAttribute("aria-label", label);
    if (w.type === "switch") w.el.setAttribute("role", "switch");
  }
  _showSwitch(el, on) {
    el.classList.toggle("on", on);
    el.setAttribute("aria-checked", String(on));
  }

  /** Status line under a select: hidden while the battery does what it was asked. */
  _patchStatusNote(note, state) {
    const status = state.attributes && state.attributes.status;
    const quiet = !status || status === "manual" || status === "nom_active";
    note.hidden = quiet;
    if (quiet) return;
    let text = status;
    if (typeof this._hass.formatEntityAttributeValue === "function") {
      try { text = this._hass.formatEntityAttributeValue(state, "status"); } catch (e) { /* fall through */ }
    }
    note.textContent = text;
    note.classList.toggle("warn", status === "degraded");
  }

  _patchControlRow(w, state) {
    if (!state || w.type === "button") return;
    if (w.note) this._patchStatusNote(w.note, state);
    const focused = this.shadowRoot && this.shadowRoot.activeElement === w.el;
    if (w.type === "switch") {
      this._showSwitch(w.el, state.state === "on");
    } else if (w.type === "select") {
      const opts = Array.isArray(state.attributes.options) ? state.attributes.options : [];
      const sig = opts.join("|");
      if (w.el.__opts !== sig) {
        w.el.__opts = sig;
        w.el.innerHTML = opts
          .map((o) => `<option value="${o}">${this._fmtOption(state, o)}</option>`)
          .join("");
      }
      if (!focused) w.el.value = state.state;
    } else if (w.type === "number") {
      const a = state.attributes || {};
      if (a.step != null) w.el.step = a.step;
      // Floor min to a step boundary so the grid is absolute multiples of step
      // (matches HA's number slider, e.g. 12,15,20,…); commits clamp to real min.
      if (a.min != null) w.el.min = this._sliderMin(a.min, a.step != null ? a.step : 1);
      if (a.max != null) w.el.max = a.max;
      const unit = a.unit_of_measurement || "";
      if (!this._rangePatchLocked(w.el, state, a.step)) {
        const v = Number(state.state);
        if (!Number.isNaN(v)) w.el.value = v;
        // Show the real state value, not w.el.value: a native range input snaps
        // its value to the min+k*step grid, so an off-grid state (e.g. 60 with
        // min 12 / step 5) would otherwise display as the snapped 62.
        w.val.textContent =
          state.state == null || state.state === "unknown" || state.state === "unavailable"
            ? "—"
            : `${Math.round(v)}${unit ? " " + unit : ""}`;
      }
    }
  }

  // ===== Control view ========================================================
  // A sectioned list of system-level entities grouped by feature (switch + its
  // related CONFIG params), matched by translation_key and resolved by entity_id,
  // reusing the per-battery control widgets/CSS.

  _renderControl() {
    this._ctlStore = {};
    if (this._ctlRO) this._ctlRO.disconnect(); // the previous canvas is gone
    this._ctlCanvas = null;
    const { wrap, sig } = this._renderSysSections(SYS_SECTIONS, this._ctlStore, {
      icon: "mdi:tune-variant",
      title: this._t("sysEmptyTitle"),
      msg: this._t("sysEmptyMsg"),
    });
    this._ctlSig = sig;
    // Only offer drag-to-arrange when there are real cards (not the empty state).
    if (wrap.querySelector(".placeholder")) {
      if (this._barSlot) this._barSlot.innerHTML = "";
      return wrap;
    }
    const hidden = this._parkHiddenCards(wrap);
    this._initCanvas(wrap);
    const root = document.createElement("div");
    root.className = "ctl-root";
    this._ctlRoot = root; // _applyArrangeMode toggles .arranging here too
    root.appendChild(this._buildArrangeBar(wrap));
    root.appendChild(wrap);
    if (hidden) root.appendChild(hidden);
    return root;
  }

  /** Hidden cards move to their own stack BEFORE layout so the canvas only
   *  places the visible ones. Each card gets its eye toggle (arrange mode only).
   *  Returns the "Hidden cards" section, or null when there are none. */
  _parkHiddenCards(wrap) {
    const hiddenSet = new Set(this._loadCtlHidden());
    const hiddenStack = document.createElement("div");
    hiddenStack.className = "sys-stack ctl-hidden-stack";
    for (const card of [...wrap.querySelectorAll(".card")]) {
      const isHidden = hiddenSet.has(card.dataset.tk);
      this._addHideBtn(card, isHidden);
      if (isHidden) hiddenStack.appendChild(card);
    }
    if (!hiddenStack.childElementCount) return null;
    const sec = document.createElement("div");
    sec.className = "ctl-hidden";
    sec.innerHTML =
      `<div class="ctl-hidden-title"><ha-icon icon="mdi:eye-off-outline"></ha-icon>` +
      `<span>${this._t("ctlHidden")}</span></div>`;
    sec.appendChild(hiddenStack);
    return sec;
  }

  /** Eye toggle in the card header: hides the card into the "Hidden cards"
   *  section (or restores it). Only visible while arrange mode is ON (CSS). */
  _addHideBtn(card, isHidden) {
    const btn = document.createElement("button");
    btn.className = "ctl-hide-btn";
    btn.title = this._t(isHidden ? "ctlShow" : "ctlHide");
    btn.innerHTML = `<ha-icon icon="mdi:${isHidden ? "eye" : "eye-off"}-outline"></ha-icon>`;
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const set = new Set(this._loadCtlHidden());
      if (isHidden) set.delete(card.dataset.tk);
      else set.add(card.dataset.tk);
      this._saveCtlHidden([...set]);
      // Rebuilt: the card changes between the canvas and the hidden stack. Laid
      // out before scrolling back, as the canvas has no height until then.
      const { scrollTop } = this._main;
      this._setView(this._view);
      this._layoutCanvas();
      this._main.scrollTop = scrollTop;
    });
    card.querySelector(".card-head").appendChild(btn);
  }

  /** The arrange-mode toggle, in the app bar: there it takes no room from the
   *  cards and stays reachable while scrolling. While ON, cards are draggable and
   *  their inner controls are locked (so a drag never grabs a slider); OFF
   *  restores normal interaction. State is sticky across rebuilds. Returns the
   *  bar above the cards with the hint, only seen while ON. */
  _buildArrangeBar(stack) {
    const bar = document.createElement("div");
    bar.className = "ctl-bar";
    const hint = document.createElement("span");
    hint.className = "ctl-hint";
    bar.appendChild(hint);
    const btn = document.createElement("button");
    btn.className = "ctl-arrange-btn";
    btn.innerHTML = `<ha-icon icon="mdi:drag-variant"></ha-icon><span>${this._t("ctlArrange")}</span>`;
    btn.addEventListener("click", () => {
      this._arrangeMode = !this._arrangeMode;
      this._applyArrangeMode(stack, btn, hint);
    });
    btn.title = this._t("ctlArrange"); // a phone shows only the icon
    // Overview has nothing to lock. A view rebuilt in place drops its old buttons.
    this._barSlot.replaceChildren(...(this._ctlScope() === "overview" ? [] : [this._buildLockBtn()]), btn);
    this._applyArrangeMode(stack, btn, hint); // restore sticky state on rebuild
    return bar;
  }

  /** Padlock next to Arrange: while ON, sliders/switches/buttons/selects ignore pointer input so
   *  a touch-scroll or stray click can't change a setting. Persisted. */
  _buildLockBtn() {
    const btn = document.createElement("button");
    btn.className = "ctl-arrange-btn ctl-lock-btn";
    const apply = () => {
      const on = this._loadCtlLocked();
      if (this._ctlRoot) this._ctlRoot.classList.toggle("sliders-locked", on);
      btn.classList.toggle("active", on);
      btn.title = this._t(on ? "ctlUnlock" : "ctlLock");
      btn.innerHTML = `<ha-icon icon="mdi:lock${on ? "" : "-open-variant"}-outline"></ha-icon>`;
    };
    btn.addEventListener("click", () => {
      this._saveCtlLocked(!this._loadCtlLocked());
      apply();
    });
    apply();
    return btn;
  }

  _applyArrangeMode(stack, btn, hint) {
    const on = !!this._arrangeMode;
    stack.classList.toggle("arranging", on);
    if (this._ctlRoot) this._ctlRoot.classList.toggle("arranging", on);
    btn.classList.toggle("active", on);
    hint.textContent = on ? this._t("ctlArrangeHint") : "";
    for (const card of stack.querySelectorAll(".card")) card.draggable = on;
    this._layoutCanvas(); // Overview goes by whole rows from now on
  }
  _patchControl() {
    this._patchSysView(SYS_SECTIONS, "_ctlStore", "_ctlSig", "control", () => this._renderControl());
  }

  /** Scan section defs against the live registry: which entities exist + a
   *  signature of the available set (so the view rebuilds when it changes). */
  _sysScan(defs) {
    const { byKey } = this._index();
    const sections = [];
    const sigParts = [];
    for (const sec of defs) {
      const rows = [];
      for (const item of sec.items) {
        const ids = byKey.get(item.key) || [];
        for (const id of ids) {
          // Skip registry leftovers of a de-configured feature (e.g. pricing
          // entities after switching back to time slots): HA restores them
          // with an unavailable state, which would render as dead rows.
          // Buttons sit at "unknown" until first pressed — that's normal, not a
          // leftover — so for them only "unavailable" means truly gone.
          // A number behind a `dep` switch may be "unknown" too: it has no value
          // until one is set (a manual price threshold), and must still render
          // so turning its switch on shows it, as "—".
          const st = this._hass.states[id];
          const unset = item.dep && (item.domain || "number") === "number";
          const alive = item.domain === "button" || unset
            ? st && st.state !== "unavailable"
            : st && st.state !== "unavailable" && st.state !== "unknown";
          // an entity that says it does not apply (Exclusion % of an
          // additional device) has no row
          const applies = !st || !st.attributes || st.attributes.applies !== false;
          if (alive && applies) {
            const row = { item, id, multi: ids.length > 1 };
            const device = st.attributes && st.attributes.excluded_device_index;
            if (device != null) row.grp = `device${device}`;
            rows.push(row);
          }
        }
      }
      // Excluded-device controls arrive grouped by their translation key (all
      // "Enabled" switches, then all "Solar surplus" switches, etc.). Sort
      // their live entities by the displayed name instead, so adding a device
      // does not leave the card in registry/control-type order.
      if (sec.tk === "secExcluded") {
        // devices by name, each device's rows in item order (Enabled first,
        // its options after), so adding a device keeps the card readable
        const device = (r) => {
          const a = (this._hass.states[r.id] || {}).attributes || {};
          return String(a.excluded_device ?? this._entityShortName(this._hass.states[r.id], r.id));
        };
        const order = (r) => sec.items.indexOf(r.item);
        rows.sort((a, b) =>
          device(a).localeCompare(device(b), this._lang())
          || String(a.grp).localeCompare(String(b.grp))
          || order(a) - order(b)
          || a.id.localeCompare(b.id));
      }
      // Without its switch (disabled in HA), the delay of the No-PD card is a
      // setting of a mode nobody can see or turn on here.
      if (sec.tk === "secNoPd" && !rows.some((r) => r.item.gate)) continue;
      if (rows.length) {
        sections.push({ sec, rows });
        sigParts.push(sec.tk + ":" + rows.map((r) => r.id).join(","));
      }
    }
    return { sections, sig: sigParts.join("|") };
  }

  /** Build the sectioned card stack into `store` (id -> widget). */
  _renderSysSections(defs, store, empty) {
    for (const k in store) delete store[k];
    store[DEP_REFRESH] = [];
    const { sections, sig } = this._sysScan(defs);
    const wrap = document.createElement("div");
    wrap.className = "sys-stack";
    if (!sections.length) {
      const e = document.createElement("div");
      e.className = "placeholder";
      e.innerHTML =
        `<ha-icon icon="${empty.icon}"></ha-icon><h3>${empty.title}</h3><p>${empty.msg}</p>`;
      wrap.appendChild(e);
      wrap.appendChild(this._buildAppearanceCard());
      return { wrap, sig };
    }
    // Build one card per live section, keyed by tk. Each card is an independent
    // box on the canvas (see _initCanvas) so it can be moved and resized.
    const cardByTk = {};
    for (const { sec, rows } of sections) {
      const { card, head } = this._card(this._t(sec.tk), sec.icon || "mdi:cog-outline");
      card.dataset.tk = sec.tk;
      // Many cards have an "Enable" row: the card's name says which one it is.
      card.setAttribute("role", "group");
      card.setAttribute("aria-label", this._t(sec.tk));
      card.classList.toggle("adv-off", !this._loadCtlAdv(sec.tk));
      // Tune first, then ⓘ: the toggle that changes what the card shows leads
      // the header cluster (CSS below keys the spacing off this order).
      if (rows.some((r) => r.item.adv)) this._addAdvBtn(card, head, sec.tk);
      this._attachHelp(head, this._help(sec.tk));
      const grid = document.createElement("div");
      grid.className = "bat-ctl-grid sys-grid";
      // A `gate` switch (e.g. predictive_charging) hides its sibling param rows
      // when OFF: the feature's sliders disappear, the switch stays so it can be
      // turned back on. `gateInvert` flips this (PD section: show when no_pd_mode
      // is OFF). _patchSysControl keeps this in sync on state changes.
      // An `adv` item stays in the DOM and in `gatedNodes` (so the gate still
      // governs it); the card's own Advanced button just adds/removes the
      // `adv-off` class, which hides `.adv-row` via CSS. The two dimensions
      // compose without a rebuild: the gate writes inline display, and inline
      // `display: ""` lets the class rule win.
      let gateKey = null;
      const gatedNodes = [];
      // A divider goes between live rows whose `grp` differs (see SYS_SECTIONS).
      // It's gated like a normal row, and marked `adv` when every live row of the
      // group it opens is advanced, so it can't linger alone with Advanced off.
      let lastGrp = null;
      let lastTitle = null;
      // `dep: "<switch key>"` hides a row while that switch in the same card is
      // OFF (e.g. a threshold behind its manual switch), and while any switch the
      // parent row itself depends on is OFF, so a chain (discharge floor ->
      // manual discharge price -> Discharge only above price) hides as a whole.
      // It toggles the `sub-off` class rather than inline display, so it
      // composes with the section gate. A row with `auto: "<text key>"` is
      // replaced by a read-only line with that text while only its own switch
      // is off, so a threshold left on automatic still says so. `orDep` names a
      // second switch of the card that keeps the row visible on its own.
      const depRows = [];
      for (const r of rows) {
        const g = r.grp ?? r.item.grp;
        // Groups under one heading read as one block: the divider goes only where
        // the heading changes (or around an untitled group); bold switches split
        // the features inside it.
        const heading = sec.grpTitles?.[g];
        const inBlock = (x) => (heading ? sec.grpTitles[x.grp ?? x.item.grp] === heading : (x.grp ?? x.item.grp) === g);
        const allAdv = () => rows.filter(inBlock).every((x) => x.item.adv);
        if (g && lastGrp && g !== lastGrp && !(heading && heading === sec.grpTitles[lastGrp])) {
          const sep = document.createElement("div");
          sep.className = "sys-sep";
          if (allAdv()) sep.classList.add("adv-row");
          grid.appendChild(sep);
          gatedNodes.push(sep);
        }
        const title = g && g !== lastGrp && sec.grpTitles && sec.grpTitles[g];
        if (title && title !== lastTitle) {
          const h = document.createElement("div");
          h.className = "sys-grp-title";
          h.textContent = this._t(title);
          // hidden with Advanced off only when every row under it is advanced
          const under = rows.filter((x) => sec.grpTitles[x.grp ?? x.item.grp] === title);
          if (under.every((x) => x.item.adv)) h.classList.add("adv-row");
          grid.appendChild(h);
          gatedNodes.push(h);
        }
        if (title) lastTitle = title;
        if (g) lastGrp = g;
        const frag = this._buildSysControl(r.item, r.id, store, r.multi);
        const nodes = [...frag.childNodes];
        if (r.item.adv) for (const n of nodes) n.classList?.add("adv-row");
        const auto = r.item.auto ? this._sysAutoLine(nodes[0], r.item) : null;
        if (r.item.dep) depRows.push({ item: r.item, nodes, grp: r.grp, auto });
        grid.appendChild(frag);
        if (auto) grid.append(...auto);
        if (r.item.gate) gateKey = this._sysStoreKey(r.item, r.id);
        else gatedNodes.push(...nodes, ...(auto || []));
      }
      if (gateKey && gatedNodes.length && store[gateKey]) {
        const w = store[gateKey];
        w.gatedNodes = gatedNodes;
        const on = (this._hass.states[w.realId || gateKey] || {}).state === "on";
        const shown = w.invert ? !on : on;
        for (const n of gatedNodes) n.style.display = shown ? "" : "none";
      }
      if (depRows.length) {
        // keyed per device for the per-device rows, so a device's option
        // follows its own switch
        const rowKey = (grp, key) => `${grp ?? ""}|${key}`;
        const rowByKey = new Map(rows.map((r) => [rowKey(r.grp, r.item.key), r]));
        // Every switch on the way up; a parent that is not rendered ends the
        // chain (it cannot hide anything).
        for (const d of depRows) {
          d.ids = [];
          const seen = new Set();
          for (let dep = d.item.dep; dep && !seen.has(dep); ) {
            seen.add(dep);
            const parent = rowByKey.get(rowKey(d.grp, dep));
            if (!parent) {
              // a switch on another card (the weekly delay behind Charge Delay);
              // a per-device row never looks outside its device
              const other = d.grp == null ? this._sysEntityId(dep) : null;
              if (other) d.ids.push(other);
              break;
            }
            d.ids.push(parent.id);
            dep = parent.item.dep;
          }
          d.orId = rowByKey.get(rowKey(d.grp, d.item.orDep))?.id;
        }
        const refreshDeps = () => {
          const on = (id) => (this._hass.states[id] || {}).state === "on";
          for (const d of depRows) {
            const shown = d.ids.every(on) || (!!d.orId && on(d.orId));
            for (const n of d.nodes) n.classList?.toggle("sub-off", !shown);
            // own switch off, every switch above it on
            const autoShown = !shown && d.ids.slice(1).every(on);
            for (const n of d.auto || []) n.classList.toggle("sub-off", !autoShown);
          }
        };
        for (const r of rows) {
          if (!depRows.some((d) => d.ids.includes(r.id) || d.orId === r.id)) continue;
          const w = store[this._sysStoreKey(r.item, r.id)];
          if (w) w.depRefresh = refreshDeps;
        }
        // also re-checked after every patch, for parents on another card
        store[DEP_REFRESH].push(refreshDeps);
        refreshDeps();
      }
      if (sec.tk === "secHourly") {
        const warn = this._hourlyWarnEl();
        if (warn) card.appendChild(warn);
      }
      card.appendChild(grid);
      cardByTk[sec.tk] = card;
    }
    cardByTk.secAppearance = this._buildAppearanceCard();
    // Place cards in the user's saved order (drag-and-drop persists it), seeded
    // by the default layout order, with any new/unknown sections appended.
    const seen = new Set();
    const order = [];
    const push = (tk) => { if (cardByTk[tk] && !seen.has(tk)) { order.push(tk); seen.add(tk); } };
    for (const tk of (this._loadCtlOrder() || [])) push(tk);
    for (const tk of DEFAULT_SYS_ORDER) push(tk);
    for (const { sec } of sections) push(sec.tk);
    for (const tk of order) wrap.appendChild(cardByTk[tk]);
    return { wrap, sig };
  }

  /** The panel's own look. Not an entity: it is saved in this browser. */
  _buildAppearanceCard() {
    const { card, head } = this._card(this._t("secAppearance"), "mdi:palette-outline");
    card.dataset.tk = "secAppearance";
    card.setAttribute("role", "group");
    card.setAttribute("aria-label", this._t("secAppearance"));
    this._attachHelp(head, this._help("secAppearance"));
    const grid = document.createElement("div");
    grid.className = "bat-ctl-grid sys-grid";
    const label = document.createElement("span");
    label.className = "ctl-k";
    label.innerHTML = `<ha-icon icon="mdi:palette"></ha-icon><span>${this._t("accentColor")}</span>`;
    grid.appendChild(label);
    grid.appendChild(this._accentPicker());
    card.appendChild(grid);
    return card;
  }

  /** The six presets and the browser's own color picker. */
  _accentPicker() {
    const row = document.createElement("div");
    row.className = "accent-row";
    const presets = ACCENT_PRESETS.map(([hue, name]) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "accent-dot";
      b.style.setProperty("--dot-h", hue);
      b.title = this._t(name);
      b.setAttribute("aria-label", this._t(name));
      b.addEventListener("click", () => pick(hue));
      row.appendChild(b);
      return [hue, b];
    });
    const custom = document.createElement("label");
    custom.className = "accent-dot accent-custom";
    custom.title = this._t("accentCustom");
    custom.innerHTML = `<ha-icon icon="mdi:eyedropper-variant"></ha-icon>`;
    const input = document.createElement("input");
    input.type = "color";
    input.setAttribute("aria-label", this._t("accentCustom"));
    input.value = this._accent.startsWith("#") ? this._accent : "#5bd18b";
    // "input" follows the picker while it is open, so the panel previews the color.
    input.addEventListener("input", () => pick(input.value));
    custom.appendChild(input);
    row.appendChild(custom);
    const mark = () => {
      for (const [hue, b] of presets) b.setAttribute("aria-pressed", String(hue === this._accent));
      custom.classList.toggle("on", this._accent.startsWith("#"));
    };
    const pick = (accent) => {
      this._accent = accent;
      try { localStorage.setItem("omnibattery:accent-hue", accent); } catch { /* storage blocked */ }
      this._applyTheme();
      mark();
    };
    mark();
    return row;
  }

  /** Inline banner for the Hourly Balance card: the feature only applies under
   *  Spain's hourly surplus-compensation scheme (RD 244/2019). Shown only when HA
   *  is configured for a confirmed non-ES country, to deter accidental use abroad.
   *  Returns null (no banner) when the country is ES or unset. */
  _hourlyWarnEl() {
    const c = (this._hass && this._hass.config && this._hass.config.country) || "";
    if (!c || c.toUpperCase() === "ES") return null;
    const el = document.createElement("div");
    el.className = "sys-warn";
    el.textContent = "⚠️ " + this._t("hourlyEsOnly", { c });
    el.style.cssText =
      "margin:2px 0 8px;padding:6px 9px;border-radius:8px;font-size:12px;line-height:1.35;" +
      "background:rgba(255,170,0,.12);color:var(--warning-color,#e8a300);" +
      "border:1px solid rgba(255,170,0,.35);";
    return el;
  }

  // --- Control-tab canvas (cards on a grid of columns and rows; per browser) --
  /** Whose canvas this is: Overview, Control, Batteries and Car each keep their own layout. */
  _ctlScope() {
    return { resumen: "overview", baterias: "batteries", coche: "car" }[this._view] || "control";
  }
  _ctlGeoKey() { return `omnibattery:${this._ctlScope()}-grid`; }
  /** Saved place and size per card: { [tk]: { c, w, h } } in columns and rows.
   *  No `w` = the default 4 columns, no `h` = as many rows as its controls need,
   *  no `c` = the default column whose cards end highest (Overview: OVERVIEW_GEO). The vertical place is
   *  never saved: it follows from the order (control-order) and the heights.
   *  A layout saved in px by the first canvas version is converted once. */
  _loadCtlGeo() {
    try {
      const v = JSON.parse(localStorage.getItem(this._ctlGeoKey()));
      if (v && typeof v === "object") return v;
      const px = this._ctlScope() === "control" && JSON.parse(localStorage.getItem("omnibattery:control-cards"));
      if (!px || typeof px !== "object") return {};
      const geo = {};
      for (const [tk, g] of Object.entries(px)) {
        geo[tk] = {};
        if (Number.isFinite(g.x)) geo[tk].c = Math.round(g.x / CTL_COL);
        if (Number.isFinite(g.w)) geo[tk].w = Math.round((g.w + CTL_GAP) / CTL_COL);
        if (Number.isFinite(g.h)) geo[tk].h = Math.round((g.h + CTL_GAP) / CTL_ROW);
      }
      localStorage.setItem(this._ctlGeoKey(), JSON.stringify(geo));
      localStorage.removeItem("omnibattery:control-cards");
      return geo;
    } catch { return {}; }
  }
  _saveCtlGeo() {
    try { localStorage.setItem(this._ctlGeoKey(), JSON.stringify(this._ctlGeo)); } catch { /* private mode */ }
  }

  /** The columns of a canvas `width` px wide: how many, the step from one to the
   *  next, how many a card takes by default and at least, and if the cards are
   *  `folded` (too narrow for columns of the user's choice; only their order and
   *  height count). */
  _ctlGrid(width) {
    if (this._ctlScope() === "overview") {
      const folded = window.innerWidth <= 1080;
      const col = (width + CTL_GAP) / OVERVIEW_COLS;
      const min = 2 * col - CTL_GAP >= OVERVIEW_MIN_W ? 2 : 3;
      return { cols: OVERVIEW_COLS, col, card: 5, min, folded };
    }
    const cols = Math.floor((width + CTL_GAP) / CTL_COL);
    // Six or seven columns (a laptop) fit two cards of three, but only one of four.
    const card = cols === 6 || cols === 7 ? 3 : CTL_CARD_COLS;
    return { cols, col: CTL_COL, card, min: CTL_MIN_COLS, folded: cols < CTL_CARD_COLS };
  }

  /** The place of an Overview card until it is moved, `c` being its saved column.
   *  SOC today goes under the weekly chart; without the cost card, under the flow
   *  in its place. In that column it is as wide as they are. */
  _overviewPlace(tk, c) {
    const place = OVERVIEW_GEO[tk];
    if (tk !== "socToday") return place;
    const { savings } = this._cards;
    const free = savings.hidden || savings.parentNode !== this._ctlCanvas;
    return (c ?? (free ? 0 : place.c)) === 0 ? { ...place, c: 0, w: OVERVIEW_GEO.savings.w } : place;
  }

  /** Overview goes by whole rows, like the other tabs, while it is being arranged
   *  and once it has been: two cards of the same size in rows are equally tall. */
  _overviewArranged() {
    return this._arrangeMode || Object.keys(this._ctlGeo).length > 0 || !!this._loadCtlOrder();
  }

  /** A card's box in px on a panel `width` px wide, from its saved place and
   *  size `g` (see _loadCtlGeo) and the height its controls need. Sizes are
   *  whole columns and rows. A saved height is kept even when the controls need
   *  more (they scroll) or less. A panel narrower than one default card shows
   *  every card full width in one column (`folded`). Overview cards never scroll:
   *  a saved height too short for one is not used. Until Overview is arranged
   *  they are not rounded up to whole rows either. */
  _gridBox(g, naturalH, width) {
    const int = (v, min) => (Number.isInteger(v) && v >= min ? v : null);
    const overview = this._ctlScope() === "overview";
    const { cols, col, card, min, folded } = this._ctlGrid(width);
    const fixed = int(g.h, CTL_MIN_ROWS);
    const need = Math.max(CTL_MIN_ROWS, Math.ceil((naturalH + CTL_GAP) / CTL_ROW));
    const rows = overview ? Math.max(fixed || 0, need) : fixed || need;
    const box = { h: rows * CTL_ROW - CTL_GAP, rows, fixed: !!fixed };
    if (overview && !this._overviewArranged()) box.h = naturalH;
    const at = (c) => Math.round(c * col); // whole px, so neighbours meet exactly
    if (folded) {
      const half = overview && g.half && window.innerWidth > 720;
      return { ...box, x: half ? null : 0, w: half ? at(card) - CTL_GAP : width, folded };
    }
    // at least `min`: a width saved on a wider window may be too narrow here
    const w = Math.min(Math.max(int(g.w, CTL_MIN_COLS) || card, min), cols);
    const c = int(g.c, 0);
    const x = c == null ? null : Math.min(c, cols - w);
    return { ...box, x: x == null ? null : at(x), w: at((x || 0) + w) - at(x || 0) - CTL_GAP, folded };
  }

  /** Place cards in order. Each item is { x, w, h } in px (x null = no saved
   *  place). A card is clamped into `width`, then falls until it rests on a
   *  card it overlaps horizontally (or on the top edge), so cards never overlap
   *  and no vertical gap is left. Cards closer than the gap count as
   *  overlapping, so they stack instead of touching. A card without a place
   *  takes the default column whose cards end highest. Returns [{ x, y, w, h }]. */
  _packCanvas(items, width) {
    const placed = [];
    const grid = this._ctlGrid(width);
    const step = Math.round(grid.card * grid.col);
    const cols = Math.max(1, Math.floor((width + CTL_GAP) / step));
    const floor = (x, w) => placed.reduce((y, p) =>
      (x < p.x + p.w + CTL_GAP && p.x < x + w + CTL_GAP ? Math.max(y, p.y + p.h + CTL_GAP) : y), 0);
    for (const it of items) {
      const w = Math.min(it.w, width);
      let x = it.x == null ? null : Math.max(0, Math.min(it.x, width - w));
      if (x == null) {
        let best = Infinity;
        for (let c = 0; c < cols && (c === 0 || c * step + w <= width); c++) {
          const y = floor(c * step, w);
          if (y < best) { best = y; x = c * step; }
        }
      }
      placed.push({ x, y: floor(x, w), w, h: it.h });
    }
    return placed;
  }

  /** Overview: heights that close the holes. A card grows down to the first card
   *  under it, or to where the last one ends, if that takes at most `grow[i]`
   *  px. Nothing moves: only cards with room under them grow. */
  _fillCanvas(placed, grow) {
    const end = Math.max(0, ...placed.map((p) => p.y + p.h));
    return placed.map((p, i) => {
      const bottom = placed.reduce((y, q) =>
        (q.y > p.y && q.x < p.x + p.w && p.x < q.x + q.w ? Math.min(y, q.y - CTL_GAP) : y), end);
      const room = bottom - p.y - p.h;
      return room <= grow[i] ? p.h + room : p.h;
    });
  }

  /** The part of a canvas card under its header, which scrolls when the card
   *  is shorter: a Control card's controls, a battery or car card's body. Null
   *  in Overview, whose cards are never shorter than what they show. */
  _canvasBody(card) {
    return card.querySelector(":scope > .card-body") || card.querySelector(".bat-ctl-grid");
  }

  /** Height the card needs to show all its controls, whatever height it has. */
  _cardNaturalH(card) {
    const grid = this._canvasBody(card);
    if (!grid) { // Overview: the card without the height _layoutCanvas gives it
      const { minHeight } = card.style;
      card.style.minHeight = "";
      const h = card.offsetHeight;
      card.style.minHeight = minHeight;
      return h;
    }
    const pad = parseFloat(getComputedStyle(card).paddingBottom) || 0;
    return grid.offsetTop + grid.scrollHeight + pad + card.offsetHeight - card.clientHeight;
  }

  /** Turn the card stack into the canvas: _layoutCanvas places the cards, and
   *  re-runs whenever the panel width or a card's controls change (a feature
   *  switch shows its sliders, Advanced, a new device). */
  _initCanvas(cv) {
    cv.classList.add("ctl-canvas");
    this._ctlCanvas = cv;
    this._ctlGeo = this._loadCtlGeo();
    this._ctlPos = new Map();
    this._ctlDrag = null;
    // Observers run before paint, so the cards never show piled at the top-left.
    // .main for the width (its height is fixed); each card's controls for the
    // height they need (the card itself has a set height, so it can't tell).
    this._ctlRO = new ResizeObserver(() => this._layoutCanvas());
    if (this._main) this._ctlRO.observe(this._main);
    for (const card of cv.querySelectorAll(":scope > .card")) this._watchCanvasCard(card);
    cv.addEventListener("dragover", (e) => {
      if (!this._ctlDrag) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "move";
      this._dragCardTo(e);
    });
    cv.addEventListener("drop", (e) => e.preventDefault());
  }

  /** Take the card being moved to the pointer of a mouse or finger event. */
  _dragCardTo({ clientX, clientY }) {
    const d = this._ctlDrag;
    const r = this._ctlCanvas.getBoundingClientRect();
    const { col } = this._ctlGrid(this._ctlCanvas.clientWidth);
    d.c = Math.max(0, Math.round((clientX - r.left - d.dx) / col));
    d.x = d.c * col;
    d.y = clientY - r.top - d.dy;
    this._layoutCanvas();
    if (!d.finger) return; // the browser draws the card under a mouse, but not under a finger
    const p = this._ctlPos.get(d.card);
    const inside = (v, room) => Math.max(0, Math.min(v, room)); // or the page would grow with it
    const x = inside(clientX - r.left - d.dx, this._ctlCanvas.clientWidth - d.card.offsetWidth);
    const y = inside(d.y, this._ctlCanvas.offsetHeight - d.card.offsetHeight);
    d.card.style.translate = `${x - p.x}px ${y - p.y}px`;
  }

  /** Follow a card's size and let it be moved: every card of the canvas, and one
   *  that takes another's place later. */
  _watchCanvasCard(card) {
    const body = this._canvasBody(card);
    // An Overview card keeps the height it was given when what it shows gets
    // shorter, so its content is followed too.
    for (const el of body ? [body] : [card, ...card.children]) this._ctlRO.observe(el);
    this._wireCanvasCard(card);
  }

  /** Size and place every visible card: width and height from _gridBox,
   *  position from _packCanvas in DOM order (= the saved order). While a card
   *  is dragged it takes the slot under the pointer: it goes before the first
   *  card that sits lower (or level and further right), and is drawn there,
   *  dimmed, as the drop preview. */
  _layoutCanvas() {
    const cv = this._ctlCanvas;
    const width = cv && cv.isConnected ? cv.clientWidth : 0;
    if (!width) return; // view left, or not attached yet
    const d = this._ctlDrag;
    const overview = this._ctlScope() === "overview";
    const geo = (c) => {
      const g = { ...this._ctlGeo[c.dataset.tk] };
      if (d && c === d.card) g.c = d.c;
      return overview ? { ...this._overviewPlace(c.dataset.tk, g.c), ...g } : g;
    };
    let cards = [...cv.children].filter((c) => c.classList.contains("card"));
    // widths first: the height the controls need depends on them
    for (const c of cards) {
      const { w } = this._gridBox(geo(c), 0, width);
      c.style.width = `${w}px`;
      if (!overview) continue;
      c.style.minHeight = "";
      // The status card stacks on a phone, and wherever it is made that narrow.
      c.classList.toggle("narrow", window.innerWidth <= 860 || (w < width && w < 790));
    }
    cards = cards.filter((c) => !c.hidden);
    const natural = new Map(cards.map((c) => [c, this._cardNaturalH(c)]));
    const boxes = new Map(cards.map((c) => [c, this._gridBox(geo(c), natural.get(c), width)]));
    if (!overview) this._sizeControlCards(boxes, natural);
    if (d) {
      const pos = (c) => this._ctlPos.get(c) || { x: 0, y: Infinity };
      const before = (a, b) => a.y - b.y || a.x - b.x;
      const others = cards.filter((c) => c !== d.card).sort((a, b) => before(pos(a), pos(b)));
      const at = others.findIndex((c) => before(pos(c), d) > 0);
      others.splice(at < 0 ? others.length : at, 0, d.card);
      cards = d.order = others;
    }
    const placed = this._packCanvas(cards.map((c) => boxes.get(c)), width);
    if (overview) {
      // Cards line up with their neighbours. With more room than that, a chart
      // would be a tower and the rest an empty box: they keep their own height.
      const grow = cards.map((c) => {
        const { fixed, w } = boxes.get(c);
        return fixed ? 0 : c.classList.contains("chart-card") ? Math.max(400, w / 2) : 120;
      });
      this._fillCanvas(placed, grow).forEach((h, i) => {
        cards[i].style.minHeight = `${h}px`;
      });
    }
    this._ctlPos = new Map(cards.map((c, i) => [c, placed[i]]));
    cards.forEach((c, i) => {
      c.style.left = `${placed[i].x}px`;
      c.style.top = `${placed[i].y}px`;
    });
    cv.style.height = `${Math.max(0, ...placed.map((p) => p.y + p.h))}px`;
  }

  /** Height of the canvas cards that scroll their controls (all but Overview's). */
  _sizeControlCards(boxes, natural) {
    // space between the title and the controls, and under the controls when
    // the card is exactly as tall as they need (its bottom padding)
    const room = new Map([...boxes.keys()].map((c) => {
      const head = c.querySelector(".card-head, .bat-head");
      const above = this._canvasBody(c).offsetTop - head.offsetTop - head.offsetHeight;
      return [c, { above, below: parseFloat(getComputedStyle(c).paddingBottom) || 0 }];
    }));
    for (const [c, b] of boxes) {
      c.style.height = `${b.h}px`;
      c.classList.toggle("fixed-h", b.fixed);
      // Controls that fit sit centred under the title: as much space above
      // them as below, whether the card was made taller or only rounded up to
      // whole rows. A transform, so it moves nothing that _cardNaturalH and
      // `room` measure. Controls that scroll stay at the top.
      const spare = b.h - natural.get(c);
      const { above, below } = room.get(c);
      this._canvasBody(c).style.translate =
        spare >= 0 ? `0 ${Math.floor((spare + below - above) / 2)}px` : "";
    }
  }

  /** Pin every card's current column before a drag or resize, so a card with
   *  no saved place doesn't hop to another column mid-gesture. Not while the
   *  panel shows one column: that would pin every card to column 0. */
  _pinCanvasCols() {
    const { col, folded } = this._ctlGrid(this._ctlCanvas.clientWidth);
    if (folded) return;
    for (const [c, p] of this._ctlPos) {
      const g = (this._ctlGeo[c.dataset.tk] ||= {});
      if (!Number.isInteger(g.c)) g.c = Math.round(p.x / col);
    }
  }

  /** Move (drag the card; on a touch screen, its handle) and resize (drag the
   *  corner grip) for one canvas card, both only in arrange mode, in whole
   *  columns and rows. Saved when the gesture ends. */
  _wireCanvasCard(card) {
    const grid = () => this._ctlGrid(this._ctlCanvas.clientWidth);
    const begin = (e) => {
      this._pinCanvasCols();
      const r = card.getBoundingClientRect();
      const p = this._ctlPos.get(card) || { x: 0, y: 0 };
      this._ctlDrag = { card, dx: e.clientX - r.left, dy: e.clientY - r.top,
        c: Math.round(p.x / grid().col), x: p.x, y: p.y };
      card.classList.add("dragging");
    };
    const end = () => {
      const d = this._ctlDrag;
      this._ctlDrag = null;
      card.classList.remove("dragging", "carried");
      card.style.translate = "";
      if (!d || d.card !== card) return; // the view was rebuilt mid-drag
      const { col, folded } = grid();
      if (!folded) (this._ctlGeo[card.dataset.tk] ||= {}).c = Math.round(this._ctlPos.get(card).x / col);
      // DOM order = packing order (and keyboard order), saved as control-order.
      // A card hidden for now keeps its turn.
      if (d.order) {
        const next = d.order.values();
        const all = [...this._ctlCanvas.children].map((c) => (c.hidden ? c : next.next().value));
        // the plan's timeline goes back to its start when its card is moved
        const { viewport } = this._r.dailyOperation || {};
        const left = viewport && viewport.scrollLeft;
        for (const c of all) this._ctlCanvas.appendChild(c);
        if (viewport) viewport.scrollLeft = left;
      }
      this._saveCtlOrder(this._ctlCanvas);
      this._saveCtlGeo();
      this._layoutCanvas();
    };
    card.addEventListener("dragstart", (e) => {
      if (!this._arrangeMode) { e.preventDefault(); return; }
      begin(e);
      e.dataTransfer.effectAllowed = "move";
      try { e.dataTransfer.setData("text/plain", card.dataset.tk || ""); } catch { /* old browsers */ }
    });
    card.addEventListener("dragend", end);
    // A finger on a card scrolls the page and sends no drag events (#1114), so a
    // touch screen moves the card by this handle, with pointer events like the grip.
    const handle = document.createElement("div");
    handle.className = "ctl-move";
    handle.innerHTML = `<ha-icon icon="mdi:drag-variant"></ha-icon>`;
    handle.addEventListener("pointerdown", (e) => {
      if (!this._arrangeMode || e.pointerType === "mouse" || !e.isPrimary) return;
      e.preventDefault();
      card.draggable = false; // a long press must not start a native drag as well
      handle.setPointerCapture(e.pointerId);
      begin(e);
      const drag = Object.assign(this._ctlDrag, { finger: true });
      card.classList.add("carried");
      let last = e;
      const move = (ev) => { last = ev; this._dragCardTo(ev); };
      // A mouse drag scrolls the page by itself at its edges; a finger needs this.
      const scroll = () => {
        if (this._ctlDrag !== drag) return; // the gesture ended, or the view was rebuilt
        const { top, bottom } = this._main.getBoundingClientRect();
        const by = Math.min(0, last.clientY - top - CTL_SCROLL_EDGE) + Math.max(0, last.clientY - bottom + CTL_SCROLL_EDGE);
        // only towards the edge the finger moved to: a card may be picked up near one
        if (by * (last.clientY - e.clientY) > 0) {
          this._main.scrollTop += by / 6;
          this._dragCardTo(last);
        }
        requestAnimationFrame(scroll);
      };
      requestAnimationFrame(scroll);
      handle.addEventListener("pointermove", move);
      handle.addEventListener("lostpointercapture", () => {
        handle.removeEventListener("pointermove", move);
        card.draggable = !!this._arrangeMode;
        end();
      }, { once: true });
    });
    card.querySelector(".card-head, .bat-head").prepend(handle);
    const grip = document.createElement("div");
    grip.className = "ctl-resize";
    grip.title = this._t("ctlResize");
    grip.innerHTML = `<ha-icon icon="mdi:resize-bottom-right"></ha-icon>`;
    grip.addEventListener("pointerdown", (e) => {
      if (!this._arrangeMode || e.button !== 0) return;
      e.preventDefault();
      card.draggable = false; // a grip drag resizes; it must not move the card
      grip.setPointerCapture(e.pointerId);
      this._pinCanvasCols();
      const g = (this._ctlGeo[card.dataset.tk] ||= {});
      const sx = e.clientX;
      const sy = e.clientY;
      const sw = card.offsetWidth;
      const startH = g.h;
      const startRows = Math.round((card.offsetHeight + CTL_GAP) / CTL_ROW);
      // the size in columns × height steps, shown while resizing; the height
      // counts from the shortest card (1), one per row above it
      const size = document.createElement("span");
      size.className = "ctl-size";
      const show = () => {
        size.textContent = `${Math.round((card.offsetWidth + CTL_GAP) / grid().col)} × ` +
          `${Math.round((card.offsetHeight + CTL_GAP) / CTL_ROW) - CTL_MIN_ROWS + 1}`;
      };
      card.appendChild(size);
      show();
      const move = (ev) => {
        const width = this._ctlCanvas.clientWidth;
        const { cols: total, col, min, folded } = grid();
        if (!folded) {
          const free = total - Math.round(this._ctlPos.get(card).x / col);
          const cols = Math.round((sw + ev.clientX - sx + CTL_GAP) / col);
          g.w = Math.max(min, Math.min(cols, free));
        }
        // The height changes only once the pointer has moved a whole row:
        // narrowing a card must not pin its height (its controls may then
        // stack and need more). Asking for exactly what the controls need
        // stores nothing, so the card keeps following them. Overview stores it:
        // without a set height the card would grow back to fill the hole.
        const dRows = Math.round((ev.clientY - sy) / CTL_ROW);
        if (!dRows) g.h = startH;
        else {
          card.style.width = `${this._gridBox(g, 0, width).w}px`;
          const need = this._gridBox({ ...g, h: undefined }, this._cardNaturalH(card), width).rows;
          const rows = Math.max(CTL_MIN_ROWS, startRows + dRows);
          g.h = rows === need && this._ctlScope() !== "overview" ? undefined : rows;
        }
        this._layoutCanvas();
        show();
      };
      grip.addEventListener("pointermove", move);
      grip.addEventListener("lostpointercapture", () => {
        grip.removeEventListener("pointermove", move);
        size.remove();
        card.draggable = !!this._arrangeMode;
        this._saveCtlGeo();
      }, { once: true });
    });
    grip.addEventListener("dblclick", () => {
      const g = this._ctlGeo[card.dataset.tk];
      if (g) { delete g.w; delete g.h; }
      this._saveCtlGeo();
      this._layoutCanvas();
    });
    card.appendChild(grip);
  }

  // --- Control-tab card reordering (drag-and-drop, persisted per browser) -----
  _ctlOrderKey() { return `omnibattery:${this._ctlScope()}-order`; }
  _loadCtlOrder() {
    try {
      const v = JSON.parse(localStorage.getItem(this._ctlOrderKey()));
      return Array.isArray(v) ? v : null;
    } catch { return null; }
  }
  _saveCtlOrder(stack) {
    const order = [...stack.querySelectorAll(".card")].map((c) => c.dataset.tk).filter(Boolean);
    try { localStorage.setItem(this._ctlOrderKey(), JSON.stringify(order)); } catch { /* private mode */ }
  }
  // --- Hidden cards of Control and Overview (eye toggle in arrange mode, persisted) --
  _ctlHiddenKey() { return `omnibattery:${this._ctlScope()}-hidden`; }
  _loadCtlHidden() {
    try {
      const v = JSON.parse(localStorage.getItem(this._ctlHiddenKey()));
      return Array.isArray(v) ? v : [];
    } catch { return []; }
  }
  _saveCtlHidden(tks) {
    try { localStorage.setItem(this._ctlHiddenKey(), JSON.stringify(tks)); } catch { /* private mode */ }
  }
  // --- Control-tab controls lock (padlock in the Control bar, persisted) --------
  _loadCtlLocked() {
    try { return localStorage.getItem("omnibattery:control-locked") === "1"; } catch { return false; }
  }
  _saveCtlLocked(on) {
    try {
      if (on) localStorage.setItem("omnibattery:control-locked", "1");
      else localStorage.removeItem("omnibattery:control-locked");
    } catch { /* private mode */ }
  }
  // --- Control-tab advanced settings toggle (per-item `adv` flag, persisted) --
  _ctlAdvKey(tk) { return "omnibattery:control-advanced:" + tk; }
  _loadCtlAdv(tk) { return localStorage.getItem(this._ctlAdvKey(tk)) === "1"; }
  _saveCtlAdv(tk, on) {
    try {
      if (on) localStorage.setItem(this._ctlAdvKey(tk), "1");
      else localStorage.removeItem(this._ctlAdvKey(tk));
    } catch { /* private mode */ }
  }
  /** Tune toggle in the card header of a section that owns `adv` items: shows or
   *  hides that card's advanced rows. Per-card, so a future card with advanced
   *  settings gets its own button and its own persisted state. */
  _addAdvBtn(card, head, tk) {
    const btn = document.createElement("button");
    btn.className = "ctl-adv-btn";
    btn.classList.toggle("active", this._loadCtlAdv(tk));
    btn.title = this._t("ctlAdvanced");
    btn.setAttribute("aria-label", this._t("ctlAdvanced"));
    btn.innerHTML = `<ha-icon icon="mdi:tune-variant"></ha-icon>`;
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const on = !this._loadCtlAdv(tk);
      this._saveCtlAdv(tk, on);
      // In-place: only this card's advanced rows appear/disappear. No rebuild,
      // so no other card's sliders or switches are recreated under the user.
      card.classList.toggle("adv-off", !on);
      btn.classList.toggle("active", on);
    });
    head.appendChild(btn);
  }
  /** Patch all widgets in a system view; rebuild it if the available set changed. */
  _patchSysView(defs, storeKey, sigKey, view, renderFn) {
    const store = this[storeKey];
    if (!store) return;
    const sig = this._sysScan(defs).sig;
    if (sig !== this[sigKey] && this._main && this._view === view) {
      this._main.innerHTML = "";
      this._main.appendChild(renderFn()); // resets store + sig
      this._main.appendChild(this._kofi());
    }
    for (const [id, w] of Object.entries(this[storeKey])) {
      const st = this._hass.states[w.realId || id];
      if (st) this._patchSysControl(w, st);
    }
    for (const refresh of this[storeKey][DEP_REFRESH] || []) refresh();
  }

  /** Slider grid floor: a native <input type=range> snaps to min+k*step, but HA
   *  number sliders snap to absolute multiples of step (e.g. min 12 / step 5 →
   *  12,15,20,…,90). Flooring the element's min to a step boundary reproduces
   *  that grid; commits/display are clamped back to the real min. */
  _sliderMin(min, step) {
    const m = Number(min), s = Number(step);
    if (Number.isNaN(m) || Number.isNaN(s) || s <= 0) return min;
    return Math.floor(m / s) * s;
  }
  /** Clamp a slider value to the entity's real [min,max] (live attributes). */
  _clampToEntity(id, value) {
    const a = ((this._hass.states[id] || {}).attributes) || {};
    let v = Number(value);
    if (a.min != null) v = Math.max(Number(a.min), v);
    if (a.max != null) v = Math.min(Number(a.max), v);
    return v;
  }

  /** Tap a slider's value to type an exact number (#783): wide ranges move
   *  10-20 units per pixel, so a precise target is hard to hit by dragging.
   *  Enter/blur commits (clamped to the entity's range), Escape cancels. */
  _wireValueEdit(valEl, range, id, fmt) {
    valEl.classList.add("ctl-val-edit");
    valEl.addEventListener("click", () => {
      if (valEl.hidden) return;
      const input = document.createElement("input");
      input.type = "number";
      input.step = "any";
      input.className = "ctl-val-input";
      input.value = (this._hass.states[id] || {}).state;
      const initial = input.value;
      // A setting that follows a value until one is set (`valEl.__reset`, the
      // measured efficiency): while a fixed value is set, a button here drops
      // it, since a number cannot be cleared.
      const reset = valEl.__reset;
      const fixed = ((this._hass.states[id] || {}).attributes || {}).uses_default === false;
      const resetBtn = reset && fixed ? document.createElement("button") : null;
      let done = false;
      const close = () => {
        input.remove();
        if (resetBtn) resetBtn.remove();
        valEl.hidden = false;
      };
      const finish = (commit) => {
        if (done) return;
        done = true;
        const raw = input.value;
        close();
        const v = Number(raw);
        if (!commit || raw === "" || !Number.isFinite(v)) return;
        const value = this._clampToEntity(id, v);
        range.value = value;
        valEl.textContent = fmt(value);
        this._markRangePending(range, value);
        this._hass.callService("number", "set_value", { entity_id: id, value });
      };
      input.addEventListener("keydown", (e) => {
        if (e.key === "Enter") finish(true);
        else if (e.key === "Escape") finish(false);
      });
      input.addEventListener("blur", (e) => {
        // moving to the reset button is not "tap away to apply"
        if (resetBtn && e.relatedTarget === resetBtn) return;
        // Leaving without a change must not fix a value that follows a measurement.
        finish(input.value !== initial);
      });
      valEl.hidden = true;
      valEl.after(input);
      if (resetBtn) {
        resetBtn.type = "button";
        resetBtn.className = "ctl-reset";
        resetBtn.textContent = this._t(reset.lk);
        // keep the input focused on press: its blur would apply the typed value
        resetBtn.addEventListener("mousedown", (e) => e.preventDefault());
        resetBtn.addEventListener("blur", () => finish(false));
        resetBtn.addEventListener("click", () => {
          if (done) return;
          done = true;
          close();
          this._hass.callService("omnibattery", reset.service, {});
        });
        input.after(resetBtn);
      }
      input.focus();
      input.select();
    });
  }

  /** Track range interaction explicitly: iOS Safari does not reliably focus a
   *  range input on touch, so activeElement alone cannot protect a drag from
   *  the frequent HA state patches. */
  _wireRangeInteraction(range) {
    const begin = () => { range.__sliding = true; };
    const end = () => { range.__sliding = false; };
    range.addEventListener("pointerdown", begin);
    range.addEventListener("pointerup", end);
    range.addEventListener("pointercancel", end);
    // Older iOS versions may expose touch events without Pointer Events.
    range.addEventListener("touchstart", begin, { passive: true });
    range.addEventListener("touchend", end, { passive: true });
    range.addEventListener("touchcancel", end, { passive: true });
  }

  /** Keep the thumb at the submitted value until HA echoes it back. Without
   *  this short optimistic window, an update carrying the previous entity
   *  state can snap the slider back immediately after the finger is lifted. */
  _markRangePending(range, value) {
    range.__sliding = false;
    range.__pendingValue = Number(value);
    range.__pendingUntil = Date.now() + 4000;
  }

  _rangePatchLocked(range, state, step = 1) {
    const pending = Number(range.__pendingValue);
    const actual = Number(state.state);
    const tolerance = Math.max(1e-9, Math.abs(Number(step) || 1) * 1e-6);
    if (Number.isFinite(pending) && Number.isFinite(actual) && Math.abs(actual - pending) <= tolerance) {
      range.__pendingValue = undefined;
      range.__pendingUntil = 0;
    }
    if (range.__sliding) return true;
    if ((range.__pendingUntil || 0) > Date.now()) return true;
    range.__pendingValue = undefined;
    range.__pendingUntil = 0;
    return false;
  }

  /** Decimals implied by a number's step ("0.05" -> 2), capped at 3. */
  _stepDecimals(step) {
    const s = String(step);
    const i = s.indexOf(".");
    return i < 0 ? 0 : Math.min(3, s.length - i - 1);
  }
  /** Step that sets the decimals of a slider with a panel `range`: its coarser
   *  step while the value sits on it (0.02 €/kWh, whole cents), else the
   *  entity's, so a typed 0.025 still shows exactly. */
  _ctlDisplayStep(value, step, range) {
    if (!range) return step;
    const q = Number(value) / range[2];
    return Math.abs(q - Math.round(q)) < 1e-6 ? range[2] : step;
  }
  _fmtCtlNum(value, step, unit) {
    const v = Number(value);
    const txt = this._nf(v, this._stepDecimals(step));
    return unit ? `${txt} ${unit}` : txt;
  }
  /** Friendly name minus the device prefix, for multi-instance controls. */
  _entityShortName(state, id) {
    let fn = (state && state.attributes && state.attributes.friendly_name) || id;
    const e = this._hass.entities[id];
    const dev = e && e.device_id && this._hass.devices && this._hass.devices[e.device_id];
    const dn = dev && (dev.name_by_user || dev.name);
    if (dn && fn.startsWith(dn + " ")) fn = fn.slice(dn.length + 1);
    return fn;
  }

  /** Store key for a sys control. Inverted gates get a suffixed key so the same
   *  entity can back two widgets (e.g. PD "Use PD controller" + No-PD switch). */
  _sysStoreKey(item, id) {
    return item.gateInvert ? id + "::inv" : id;
  }

  /** Build one system control's grid items (label + widget), keyed by entity_id
   *  in `store`. Mirrors _buildControlRow but resolves by id and formats numbers
   *  with step-derived decimals (PD params use fractional steps). */
  /** The read-only "automatic" stand-in for a `dep` row with `auto` (see
   *  _renderSysSections): its label, then the text. */
  _sysAutoLine(k, item) {
    const key = k.cloneNode(true);
    const help = this._help(item.key);
    if (help) {
      key.addEventListener("click", (e) => {
        e.stopPropagation();
        this._showInfoPopover(key, help);
      });
    }
    const val = document.createElement("span");
    val.className = "ctl-val ctl-sensor";
    val.textContent = this._t(item.auto);
    const nodes = [key, val];
    for (const n of nodes) {
      n.classList.add("sub-off");
      if (item.adv) n.classList.add("adv-row");
    }
    return nodes;
  }

  _buildSysControl(item, id, store, multi) {
    const hass = this._hass;
    const state = hass.states[id];
    const domain = item.domain || "number";
    // An inverted gate reuses the same entity as a normal gate elsewhere (e.g.
    // no_pd_mode in both PD and No-PD sections), so key its widget separately to
    // avoid one overwriting the other in the store.
    const sk = this._sysStoreKey(item, id);
    const shortName = this._entityShortName(state, id);
    const t = this._t.bind(this);
    let label = this._t(item.lk);
    if (item.labelFn) label = item.labelFn(state, t) || shortName;
    else if (multi || item.useName) label = shortName;
    const frag = document.createDocumentFragment();

    if (domain === "button") {
      const btn = document.createElement("button");
      btn.className = "ctl-btn";
      btn.innerHTML = `<ha-icon icon="${item.icon}"></ha-icon>${label}`;
      // A button has no label column, so its options-flow help goes on the
      // button (desktop hover) and on an info mark that opens it on touch
      // without pressing the button.
      const help = this._help(item.key);
      if (help) {
        btn.title = help;
        const info = document.createElement("ha-icon");
        info.className = "ctl-btn-info";
        info.setAttribute("icon", "mdi:information-outline");
        info.addEventListener("click", (e) => {
          e.stopPropagation();
          this._showInfoPopover(info, help);
        });
        btn.appendChild(info);
      }
      btn.addEventListener("click", async () => {
        if (item.confirm && !window.confirm(`${label}?`)) return;
        const icon = btn.querySelector("ha-icon");
        btn.disabled = true; // the style spins the icon
        icon.setAttribute("icon", "mdi:loading");
        try {
          await this._hass.callService("button", "press", { entity_id: id });
          // Asked to the server: this._hass can still hold the state before the press.
          const { attributes } = await this._hass.callApi("GET", `states/${id}`);
          if (attributes.plan_changed === false) this._toast(this._t("noNewPlan"));
        } catch (_e) {
          // Home Assistant already shows why the press failed.
        } finally {
          btn.disabled = false;
          icon.setAttribute("icon", item.icon);
        }
      });
      frag.appendChild(btn);
      store[sk] = { type: "button" };
      return frag;
    }

    const k = document.createElement("span");
    k.className = "ctl-k";
    k.innerHTML = `<ha-icon icon="${item.icon || "mdi:cog-outline"}"></ha-icon><span>${label}</span>`;
    // bold: a card's on/off switch (`gate`) and a group's own switch (`lead`)
    if (item.lead || item.gate) k.classList.add("ctl-k-lead");
    if (item.titleFn) {
      k.classList.add("ctl-k-info");
      // tap/click shows the detail popover — mobile has no hover. The native
      // `title` set in _patchSysControl still covers desktop hover.
      k.addEventListener("click", (e) => {
        e.stopPropagation();
        const st = (this._hass && this._hass.states && this._hass.states[id]) || state;
        this._showInfoPopover(k, item.titleFn(st, this._t.bind(this)));
      });
    } else {
      // static options-flow help (desktop hover title + tap popover for touch)
      // An inverted row ("Use PD controller") reads the opposite of its key's help.
      const help = item.gateInvert ? "" : this._help(item.key, state && state.attributes && state.attributes.unit_of_measurement);
      if (help) {
        k.classList.add("ctl-k-info");
        k.title = help;
        k.addEventListener("click", (e) => {
          e.stopPropagation();
          this._showInfoPopover(k, help);
        });
      }
    }
    if (item.typeTag) {
      // excluded (the home sensor includes it) or additional (the battery
      // covers it): the setting that matters most, otherwise only in setup
      const type = state && state.attributes && state.attributes.type;
      if (type) {
        const tag = document.createElement("span");
        tag.className = "ctl-type";
        tag.textContent = this._t(type === "additional" ? "typeAdditional" : "typeExcluded");
        k.appendChild(tag);
      }
    }
    frag.appendChild(k);

    if (domain === "switch") {
      const btn = document.createElement("button");
      btn.className = "ctl-toggle";
      btn.innerHTML = `<span class="ctl-knob"></span>`;
      btn.addEventListener("click", () => hass.callService("switch", "toggle", { entity_id: id }));
      frag.appendChild(btn);
      store[sk] = { type: "switch", el: btn };
      if (item.gateInvert) { store[sk].realId = id; store[sk].invert = true; }
    } else if (domain === "select") {
      const sel = document.createElement("select");
      sel.className = "ctl-select";
      sel.addEventListener("change", () =>
        hass.callService("select", "select_option", { entity_id: id, option: sel.value })
      );
      frag.appendChild(sel);
      store[sk] = { type: "select", el: sel };
    } else if (domain === "sensor" || domain === "binary_sensor") {
      // read-only verdict (e.g. PD control quality) — localized state, no input.
      // Clicking the value opens HA more-info (state history graph).
      const valEl = document.createElement("span");
      valEl.className = "ctl-val ctl-sensor";
      this._linkMoreInfo(valEl, id);
      frag.appendChild(valEl);
      store[sk] = { type: "sensor", val: valEl };
    } else {
      const wrap = document.createElement("div");
      wrap.className = "ctl-num";
      const range = document.createElement("input");
      range.type = "range";
      this._wireRangeInteraction(range);
      const valEl = document.createElement("span");
      valEl.className = "ctl-val";
      const a = (state && state.attributes) || {};
      const unit = a.unit_of_measurement || "";
      const step = Number(a.step) || 1;
      range.addEventListener("input", () => {
        range.__sliding = true;
        const v = this._clampToEntity(id, range.value);
        valEl.textContent = this._fmtCtlNum(v, this._ctlDisplayStep(v, step, item.range), unit);
      });
      range.addEventListener("change", () => {
        const value = this._clampToEntity(id, range.value);
        this._markRangePending(range, value);
        hass.callService("number", "set_value", { entity_id: id, value });
      });
      if (item.reset) valEl.__reset = item.reset;
      this._wireValueEdit(valEl, range, id, (v) => this._fmtCtlNum(v, this._ctlDisplayStep(v, step, item.range), unit));
      wrap.appendChild(range);
      wrap.appendChild(valEl);
      // tag for a value that follows something until one is set (uses_default)
      const defEl = document.createElement("span");
      defEl.className = "ctl-default";
      defEl.hidden = true;
      wrap.appendChild(defEl);
      frag.appendChild(wrap);
      // `range: [min, max, step]` narrows the slider only (per-kWh values whose
      // entity range is far wider than anyone drags); a typed value outside it
      // is still accepted and the thumb then sits at the end.
      store[sk] = { type: "number", el: range, val: valEl, def: defEl, step, unit, range: item.range };
    }
    this._nameControl(store[sk], label);
    // optional hover tooltip (set on the label cell, kept fresh on patch)
    if (item.titleFn && store[sk]) {
      store[sk].titleEl = k;
      store[sk].titleFn = item.titleFn;
    }
    return frag;
  }

  _patchSysControl(w, state) {
    if (!state || w.type === "button") return;
    if (w.titleEl && w.titleFn) w.titleEl.title = w.titleFn(state, this._t.bind(this)) || "";
    const focused = this.shadowRoot && this.shadowRoot.activeElement === w.el;
    if (w.type === "switch") {
      const shown = w.invert ? state.state !== "on" : state.state === "on";
      this._showSwitch(w.el, shown);
      // gated feature switch: show/hide its sibling param rows when toggled
      if (w.gatedNodes) for (const n of w.gatedNodes) n.style.display = shown ? "" : "none";
      // a switch other rows depend on: re-check every chain in its card
      if (w.depRefresh) w.depRefresh();
    } else if (w.type === "select") {
      const opts = Array.isArray(state.attributes.options) ? state.attributes.options : [];
      const sig = opts.join("|");
      if (w.el.__opts !== sig) {
        w.el.__opts = sig;
        w.el.innerHTML = opts
          .map((o) => `<option value="${o}">${this._fmtOption(state, o)}</option>`)
          .join("");
      }
      if (!focused) w.el.value = state.state;
    } else if (w.type === "sensor") {
      const bad = state.state == null || state.state === "unknown" || state.state === "unavailable";
      w.val.textContent = bad
        ? "—"
        : (typeof this._hass.formatEntityState === "function"
          ? this._hass.formatEntityState(state)
          : state.state);
      const a = state.attributes || {};
      if (a.rms_error_w != null) {
        w.val.title = `RMS ${a.rms_error_w} W · ${a.oscillation_per_min ?? 0}/min`;
      }
    } else if (w.type === "number") {
      const a = state.attributes || {};
      const step = Number(a.step) || w.step || 1;
      if (w.range) {
        const [lo, hi, sliderStep] = w.range;
        w.el.min = lo;
        w.el.max = hi;
        w.el.step = sliderStep;
      } else {
        if (a.step != null) w.el.step = a.step;
        // Floor min to a step boundary so the grid is absolute multiples of step
        // (matches HA's number slider, e.g. 12,15,20,…); commits clamp to real min.
        if (a.min != null) w.el.min = this._sliderMin(a.min, step);
        if (a.max != null) w.el.max = a.max;
      }
      const unit = a.unit_of_measurement || w.unit || "";
      if (!this._rangePatchLocked(w.el, state, step)) {
        const v = Number(state.state);
        if (!Number.isNaN(v)) w.el.value = v;
        // Format the real state value, not w.el.value: a native range input snaps
        // its value to the min+k*step grid, so an off-grid state (e.g. 60 with
        // min 12 / step 5) would otherwise display as the snapped 62.
        w.val.textContent =
          state.state == null || state.state === "unknown" || state.state === "unavailable"
            ? "—"
            : this._fmtCtlNum(state.state, this._ctlDisplayStep(state.state, step, w.range), unit);
      }
      if (w.def) {
        const usesDefault = a.uses_default === true;
        w.def.hidden = !usesDefault;
        // "measured", or "default" while no battery has enough history
        const tag = a.default_kind === "measured" ? "tagMeasured" : "tagDefault";
        w.def.textContent = usesDefault ? this._t(tag) : "";
      }
    }
  }

  // Click/tap detail popover (works on touch, unlike hover `title`). One shared
  // node in the shadow root, repositioned per anchor; tap-again or tap-outside
  // closes it. Anchored under the label, flipped/clamped to stay on screen.
  _showInfoPopover(anchor, text) {
    if (!text) return;
    let pop = this._infoPop;
    if (!pop) {
      pop = document.createElement("div");
      pop.className = "info-pop";
      this.shadowRoot.appendChild(pop);
      this._infoPop = pop;
      this._infoPopDismiss = (ev) => {
        const p = this._infoPop;
        if (!p || !p._open) return;
        const t = ev.target;
        if (p.contains(t) || (p._anchor && p._anchor.contains(t))) return;
        this._hideInfoPopover();
      };
    }
    // second tap on the same anchor toggles it closed
    if (pop._open && pop._anchor === anchor) {
      this._hideInfoPopover();
      return;
    }
    pop._anchor = anchor;
    pop.textContent = text;
    pop.style.maxWidth = Math.min(340, window.innerWidth - 24) + "px";
    pop.style.display = "block";
    pop.style.left = "0px";
    pop.style.top = "0px";
    pop._open = true;
    const r = anchor.getBoundingClientRect();
    const pr = pop.getBoundingClientRect();
    let left = r.left;
    if (left + pr.width > window.innerWidth - 12) left = window.innerWidth - pr.width - 12;
    if (left < 12) left = 12;
    let top = r.bottom + 6;
    if (top + pr.height > window.innerHeight - 12) top = r.top - pr.height - 6;
    if (top < 12) top = 12;
    pop.style.left = left + "px";
    pop.style.top = top + "px";
    // defer so the opening click doesn't immediately dismiss it
    setTimeout(() => window.addEventListener("click", this._infoPopDismiss, true), 0);
  }

  /** Append an info (ⓘ) button to a section card header carrying options-flow
   *  help: native title for desktop hover + tap popover for touch. No-op without
   *  text (sections lacking an options-flow description get no button). */
  _attachHelp(head, text, icon = "mdi:information-outline") {
    if (!head || !text) return;
    const b = document.createElement("button");
    b.className = icon === "mdi:information-outline" ? "card-info" : "card-info warn";
    b.setAttribute("aria-label", "info");
    b.title = text;
    b.innerHTML = `<ha-icon icon="${icon}"></ha-icon>`;
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      this._showInfoPopover(b, text);
    });
    head.appendChild(b);
  }

  _hideInfoPopover() {
    const pop = this._infoPop;
    if (!pop) return;
    pop.style.display = "none";
    pop._open = false;
    pop._anchor = null;
    window.removeEventListener("click", this._infoPopDismiss, true);
  }

  // Open Home Assistant's native more-info dialog for an entity (it includes the
  // history graph). Fired as a bubbling/composed event the HA frontend listens for.
  _moreInfo(entityId) {
    if (!entityId) return;
    this.dispatchEvent(
      new CustomEvent("hass-more-info", { detail: { entityId }, bubbles: true, composed: true })
    );
  }

  // Home Assistant's own short message at the bottom of the screen.
  _toast(message) {
    this.dispatchEvent(
      new CustomEvent("hass-notification", { detail: { message }, bubbles: true, composed: true })
    );
  }

  // Mark an element as a more-info trigger (cursor + tooltip + click). No-op when
  // the entity is absent, so missing sensors stay non-clickable.
  _linkMoreInfo(el, entityId) {
    if (!el) return;
    if (!entityId) {
      // The sensor disappeared: drop the stale listener so the row stops opening it.
      if (el._moreInfoHandler) {
        el.removeEventListener("click", el._moreInfoHandler);
        el._moreInfoHandler = null;
      }
      el._moreInfoEntity = null;
      el.classList.remove("clickable");
      el.title = "";
      return;
    }
    el.classList.add("clickable");
    el.title = this._t("moreInfo");
    // Re-linking only swaps the target; the listener is attached once.
    el._moreInfoEntity = entityId;
    if (el._moreInfoHandler) return;
    el._moreInfoHandler = (e) => {
      e.stopPropagation();
      this._moreInfo(el._moreInfoEntity);
    };
    el.addEventListener("click", el._moreInfoHandler);
  }

  _linkForecastRows() {
    const cfg = this._panelConfig || {};
    // Each row opens only its own sensor; a missing one stays unlinked.
    this._linkMoreInfo(this._r.dForecastRow, cfg.solar_forecast_entity);
    this._linkMoreInfo(this._r.dRemainingRow, cfg.solar_forecast_remaining_entity);
  }

  // --- styles ----------------------------------------------------------------
  _styleEl() {
    const style = document.createElement("style");
    style.textContent = `
      :host {
        --accent-h: 155; --accent-c: 0.15;
        --accent: oklch(0.78 var(--accent-c) var(--accent-h));
        --accent-soft: oklch(0.78 var(--accent-c) var(--accent-h) / 0.14);
        --accent-line: oklch(0.78 var(--accent-c) var(--accent-h) / 0.35);
        --accent-ink: oklch(0.22 calc(var(--accent-c) * 0.27) var(--accent-h));
        --solar: oklch(0.84 0.15 88);
        --grid: oklch(0.72 0.12 268);
        --home: oklch(0.82 0.07 220);
        --flow-purple: oklch(0.50 0.27 295);
        --flow-orange: oklch(0.75 0.17 58);
        --flow-blue: oklch(0.70 0.15 245);
        --flow-green: oklch(0.78 0.16 150);
        /* Fixed green: charge keeps its color next to discharge, solar and grid. */
        --battery: oklch(0.78 0.15 155);
        --daily-op-solar-window: var(--solar);
        --daily-op-solar-charge: var(--flow-green);
        --daily-op-solar-line: var(--solar);
        --daily-op-grid: var(--flow-purple);
        --daily-op-hourly-balance: var(--flow-orange);
        --daily-op-discharge: var(--flow-blue);
        --daily-op-sale: var(--flow-orange);
        --daily-op-not-needed: var(--ink-dim);
        --daily-op-hold: var(--flow-blue);
        --daily-op-soc: oklch(0.74 0.18 330);
        --daily-op-price: var(--ink-mid);
        --daily-op-export-price: var(--ink);
        --daily-op-delay: oklch(0.78 0.15 58);
        --font-ui: "Manrope", system-ui, sans-serif;
        --font-display: "Space Grotesk", system-ui, sans-serif;
        --gap: 18px; --pad: 22px; --radius: 20px; --radius-sm: 13px;
        display: block; height: 100%;
        font-family: var(--font-ui);
      }
      :host([data-theme="dark"]) {
        --bg-0: oklch(0.17 0.008 250); --bg-1: oklch(0.215 0.009 250);
        --bg-2: oklch(0.255 0.01 250); --bg-hover: oklch(0.30 0.012 250);
        --line: oklch(1 0 0 / 0.08); --line-strong: oklch(1 0 0 / 0.14);
        --ink: oklch(0.97 0.003 250); --ink-mid: oklch(0.74 0.008 250); --ink-dim: oklch(0.62 0.01 250);
        /* The same colours for text: on a light background they must be darker. */
        --accent-text: var(--accent); --battery-text: var(--battery); --grid-text: var(--grid);
        --flow-purple: oklch(0.60 0.22 295);
        --warn-text: oklch(0.82 0.14 75); --orange-text: oklch(0.75 0.17 58); --bad-text: oklch(0.7 0.18 25);
        color-scheme: dark;
      }
      :host([data-theme="light"]) {
        --bg-0: oklch(0.965 0.004 250); --bg-1: oklch(0.995 0.002 250);
        --bg-2: oklch(0.975 0.003 250); --bg-hover: oklch(0.93 0.005 250);
        --line: oklch(0 0 0 / 0.09); --line-strong: oklch(0 0 0 / 0.16);
        --ink: oklch(0.25 0.01 250); --ink-mid: oklch(0.45 0.01 250); --ink-dim: oklch(0.54 0.01 250);
        --accent-text: oklch(0.50 calc(var(--accent-c) * 0.87) var(--accent-h)); --battery-text: oklch(0.50 0.13 155); --grid-text: oklch(0.50 0.13 268);
        --warn-text: oklch(0.50 0.10 75); --orange-text: oklch(0.52 0.13 50); --bad-text: oklch(0.52 0.19 25);
        --home: oklch(0.58 0.10 220);
        color-scheme: light;
      }
      * { box-sizing: border-box; margin: 0; padding: 0; }
      .num { font-family: var(--font-display); font-feature-settings: "tnum" 1; letter-spacing: -0.01em; }
      .muted { color: var(--ink-mid); } .dim { color: var(--ink-dim); }
      ha-icon { display: inline-flex; }

      .app {
        display: flex; flex-direction: column; height: 100%;
        /* cap at the viewport: when HA's panel wrapper gives no height, 100% is
           ignored and the whole app grew, so the page scrolled outside .main. */
        max-height: 100vh; max-height: 100dvh;
        --app-glow: radial-gradient(120% 80% at 80% -10%, oklch(0.78 var(--accent-c) var(--accent-h) / 0.06), transparent 60%);
        --appbar-h: 66px;
        background: var(--app-glow), var(--bg-0);
        color: var(--ink);
      }
      .appbar {
        display: flex; align-items: center; gap: 26px; height: var(--appbar-h); padding: 0 30px; flex-shrink: 0;
        border-bottom: 1px solid var(--line);
        background: color-mix(in oklab, var(--bg-1) 80%, transparent);
        backdrop-filter: blur(10px);
        container-type: inline-size;
      }
      /* room for the tabs first (by its own width: Home Assistant's sidebar takes some) */
      @container (max-width: 1040px) { .bar-slot .ctl-arrange-btn span { display: none; } }
      @container (max-width: 920px) { .brand .btext { display: none; } }
      .brand { display: flex; align-items: center; gap: 12px; flex-shrink: 0; }
      .brand .logo {
        width: 36px; height: 36px; border-radius: 11px; cursor: pointer;
        box-shadow: 0 0 16px oklch(0.78 var(--accent-c) var(--accent-h) / 0.4);
      }
      .brand .bt-name { font-family: var(--font-display); font-size: 15px; font-weight: 600; }
      .brand .bt-sub { font-size: 11px; color: var(--ink-dim); }

      .tabs { display: flex; align-items: stretch; gap: 2px; height: 100%; overflow-x: auto; scrollbar-width: none; }
      .tabs::-webkit-scrollbar { display: none; }
      .kofi { display: flex; color: var(--ink-dim); --mdc-icon-size: 18px; }
      .kofi:hover { color: var(--ink-mid); }
      .bar-slot { display: flex; gap: 8px; flex-shrink: 0; margin-left: auto; }
      .kofi-bottom { display: none; width: fit-content; margin: 24px 0 0 auto; }
      .tab {
        display: flex; align-items: center; gap: 9px; padding: 0 17px; height: 100%;
        border: none; background: none; cursor: pointer; color: var(--ink-mid);
        font-family: var(--font-ui); font-size: 14px; font-weight: 600;
        border-bottom: 2.5px solid transparent; transition: color 0.16s; white-space: nowrap;
        --mdc-icon-size: 18px;
      }
      .tab:hover { color: var(--ink); }
      .tab.active { color: var(--accent-text); border-bottom-color: var(--accent); }
      @container (max-width: 800px) { .tab { padding: 0 10px; } }


      /* min-height:0 lets .main shrink to the viewport and be the real scroller
         (else it grows to its content and the page scrolls outside it, so the
         sticky Control bar has nothing to stick to). */
      .main { --main-pt: 26px; --main-px: 30px; flex: 1; min-height: 0; overflow-y: auto; padding: var(--main-pt) var(--main-px) 44px; }
      .main::-webkit-scrollbar { width: 10px; }
      .main::-webkit-scrollbar-thumb { background: var(--line-strong); border-radius: 10px; border: 3px solid transparent; background-clip: content-box; }

      .pill { display: inline-flex; align-items: center; gap: 8px; padding: 9px 14px; border-radius: 999px;
        background: var(--bg-1); border: 1px solid var(--line); font-size: 13px; color: var(--ink-mid); }
      .pill .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--accent); box-shadow: 0 0 10px var(--accent); }
      .pill .dot.live { animation: mvpulse 2.4s ease-in-out infinite; }
      @keyframes mvpulse { 0%,100%{opacity:1;} 50%{opacity:.35;} }

      .card { background: var(--bg-1); border: 1px solid var(--line); border-radius: var(--radius); padding: var(--pad); }
      .card-head { display: flex; align-items: center; gap: 9px; margin-bottom: 16px; --mdc-icon-size: 17px; }
      .card-head h2 { font-size: 13px; font-weight: 600; letter-spacing: 0.06em; text-transform: uppercase; color: var(--ink-mid); }
      .card-head .ic { color: var(--ink-dim); display: grid; place-items: center; }

      /* chart cards (Potencias / Energía semanal / SOC hoy) */
      .chart-card { display: flex; flex-direction: column; min-height: 0; }
      .chart-plot { display: grid; flex: 1 1 auto; min-height: 96px; position: relative; }
      .chart-canvas { display: flex; height: 100%; min-height: 0; }
      .chart-yaxis { display: flex; flex: 0 0 48px; flex-direction: column; align-items: flex-end; justify-content: space-between; padding: 1px 8px 1px 0; color: var(--ink-dim); font-size: 10px; line-height: 1; white-space: nowrap; }
      .chart-yaxis small { margin-left: 2px; color: var(--ink-dim); font-size: 9px; }
      .chart-surface { position: relative; flex: 1 1 auto; min-width: 0; min-height: 0; }
      /* absolute so the SVG's intrinsic (viewBox) height never feeds back into the
         grid's min-content sizing — otherwise Energía semanal would inflate the
         shared top row past Energía hoy instead of matching it. */
      .chart-svg { display: block; position: absolute; inset: 0; width: 100%; height: 100%; }
      .chart-hover { position: absolute; inset: 0; pointer-events: none; z-index: 4; display: none; }
      .hv-line { position: absolute; top: 0; bottom: 0; width: 1px; background: var(--line-strong); transform: translateX(-0.5px); }
      .hv-dot { position: absolute; width: 7px; height: 7px; border-radius: 50%; transform: translate(-50%, -50%); box-shadow: 0 0 0 2px var(--bg-1); }
      .hv-tip { position: absolute; top: 4px; padding: 6px 8px; border-radius: var(--radius-sm); background: var(--bg-2);
        border: 1px solid var(--line-strong); color: var(--ink); font-size: 11px; line-height: 1.4; white-space: nowrap;
        box-shadow: 0 6px 18px oklch(0 0 0 / 0.35); }
      .hv-tip .hv-h { font-weight: 600; margin-bottom: 3px; color: var(--ink-mid); }
      .hv-tip .hv-r { display: flex; justify-content: space-between; gap: 14px; }
      .hv-tip .hv-k { display: inline-flex; align-items: center; gap: 6px; color: var(--ink-mid); }
      .hv-tip .hv-k i { width: 8px; height: 8px; border-radius: 2px; display: inline-block; flex-shrink: 0; }
      .hv-tip .hv-v { font-variant-numeric: tabular-nums; color: var(--ink); }
      .chart-grid { stroke: var(--line); stroke-width: 1; vector-effect: non-scaling-stroke; }
      .chart-zero { stroke: var(--line-strong); stroke-width: 1; vector-effect: non-scaling-stroke; }
      .chart-xaxis { display: flex; justify-content: space-between; margin-top: 6px; padding-left: 48px; font-size: 11px; }
      .chart-legend { display: inline-flex; gap: 12px; flex-wrap: wrap; }
      .legend-item { display: inline-flex; align-items: center; gap: 5px; font-size: 11px; color: var(--ink-mid); }
      .legend-dot { width: 9px; height: 9px; border-radius: 2px; display: inline-block; flex-shrink: 0; }
      .chart-empty { display: grid; place-items: center; height: 100%; min-height: 96px; font-size: 12px; }
      /* zoom: range buttons under the chart + drag-to-brush selection box */
      .chart-zoom { display: flex; gap: 4px; justify-content: flex-end; margin-top: 6px; padding-left: 48px; }
      .zoom-btn { font-family: var(--font-ui); font-size: 11px; color: var(--ink-mid); background: var(--bg-2);
        border: 1px solid var(--line); border-radius: 7px; padding: 2px 8px; cursor: pointer; line-height: 1.5; }
      .zoom-btn:hover { background: var(--bg-hover); color: var(--ink); }
      .zoom-btn.active { background: var(--accent-soft); border-color: var(--accent-line); color: var(--accent-text); }
      .chart-plot, .mini-spark { touch-action: pan-y; }
      .brush-box { position: absolute; top: 0; bottom: 0; background: var(--accent-soft);
        border-left: 1px solid var(--accent-line); border-right: 1px solid var(--accent-line);
        pointer-events: none; z-index: 5; }

      /* ===== Daily operation timeline ===== */
      /* no room for both: the title breaks first, then the badge goes under it */
      .daily-operation-card .card-head { flex-wrap: wrap; }
      .daily-operation-card .card-head h2 { flex: 1 1 0; min-width: min-content; }
      .daily-operation-card { position: relative; min-width: 0; overflow: visible; --daily-op-confirmed-shade-opacity: 50%; --daily-op-future-shade-opacity: 25%; --daily-op-shade-opacity: var(--daily-op-confirmed-shade-opacity); }
      .daily-operation-card[hidden], .daily-operation-card [hidden] { display: none !important; }
      .daily-op-toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; min-width: 0; margin-bottom: 9px; }
      /* under this width the buttons go below the legend, on a phone */
      .daily-op-toolbar > .daily-op-legend { flex: 1 1 230px; }
      .daily-op-legend, .daily-op-legend-group { display: flex; align-items: center; gap: 12px; row-gap: 6px; flex-wrap: wrap; min-width: 0; }
      .daily-op-legend-item { display: inline-flex; align-items: center; gap: 5px; color: var(--ink-mid); font-size: 11px; white-space: nowrap; }
      /* the longest entry: in some languages wider than a phone's legend */
      .daily-op-legend-export-price { white-space: normal; }
      .daily-op-swatch { display: inline-block; width: 12px; height: 12px; border: 1px solid var(--line-strong); border-radius: 3px; }
      .daily-op-swatch-solar-window { background: color-mix(in oklab, var(--daily-op-solar-window) var(--daily-op-shade-opacity), transparent); }
      .daily-op-swatch-solar { background: color-mix(in oklab, var(--daily-op-solar-charge) var(--daily-op-shade-opacity), transparent); }
      .daily-op-swatch-grid { background: color-mix(in oklab, var(--daily-op-grid) var(--daily-op-shade-opacity), transparent); }
      .daily-op-swatch-hourly-balance { background: repeating-linear-gradient(135deg, transparent 0 3px, color-mix(in oklab, var(--daily-op-hourly-balance) var(--daily-op-shade-opacity), transparent) 3px 5px); border-color: var(--daily-op-hourly-balance); }
      .daily-op-swatch-discharge { background: color-mix(in oklab, var(--daily-op-discharge) var(--daily-op-shade-opacity), transparent); }
      .daily-op-swatch-sale { background: color-mix(in oklab, var(--daily-op-sale) 90%, transparent); }
      .daily-op-swatch-hold { background-image: linear-gradient(135deg, color-mix(in oklab, var(--daily-op-hold) var(--daily-op-shade-opacity), transparent) 25%, transparent 25%, transparent 50%, color-mix(in oklab, var(--daily-op-hold) var(--daily-op-shade-opacity), transparent) 50%, color-mix(in oklab, var(--daily-op-hold) var(--daily-op-shade-opacity), transparent) 75%, transparent 75%); background-size: 6px 6px; border-color: var(--daily-op-hold); }
      .daily-op-swatch-grid-standby { background-image: linear-gradient(135deg, color-mix(in oklab, var(--daily-op-grid) var(--daily-op-shade-opacity), transparent) 25%, transparent 25%, transparent 50%, color-mix(in oklab, var(--daily-op-grid) var(--daily-op-shade-opacity), transparent) 50%, color-mix(in oklab, var(--daily-op-grid) var(--daily-op-shade-opacity), transparent) 75%, transparent 75%); background-size: 6px 6px; border-color: var(--daily-op-grid); }
      .daily-op-swatch-not-needed { background: color-mix(in oklab, var(--daily-op-not-needed) var(--daily-op-shade-opacity), transparent); }
      .daily-op-line { display: inline-block; width: 15px; height: 0; border-top: 2px solid var(--ink); }
      .daily-op-line-solar { border-color: var(--daily-op-solar-line); }
      .daily-op-line-solar-margin { border-color: var(--daily-op-solar-line); border-top-style: dotted; opacity: .75; }
      .daily-op-line-consumption { border-color: var(--home); border-top-style: dashed; }
      .daily-op-line-planned-load { border-color: var(--grid); border-top-style: dashed; }
      .daily-op-line-soc { border-color: var(--daily-op-soc); }
      .daily-op-line-soc-margin { border-color: var(--daily-op-soc); border-top-style: dotted; opacity: .75; }
      .daily-op-line-price { border-color: var(--daily-op-price); border-top-width: 1.5px; }
      .daily-op-line-export-price { border-color: var(--daily-op-export-price); border-top-width: 1.5px; }
      .daily-op-nav { display: inline-flex; gap: 5px; margin-left: auto; flex-shrink: 0; }
      .daily-op-nav-btn { display: grid; place-items: center; width: 29px; height: 29px; padding: 0; border: 1px solid var(--line); border-radius: 8px; background: var(--bg-2); color: var(--ink-mid); cursor: pointer; --mdc-icon-size: 18px; }
      .daily-op-nav-btn:hover:not(:disabled) { color: var(--ink); background: var(--bg-hover); }
      .daily-op-nav-btn:disabled { opacity: .38; cursor: default; }
      .daily-op-badge { display: inline-flex; align-items: center; gap: 6px; margin-left: auto; padding: 5px 9px; border: 1px solid var(--accent-line); border-radius: 999px; color: var(--accent-text); background: var(--accent-soft); font-size: 11px; font-weight: 600; white-space: nowrap; }
      .daily-op-badge-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--accent); }
      .daily-op-badge-stale { color: var(--warn-text); border-color: oklch(0.82 0.14 75 / .4); background: oklch(0.82 0.14 75 / .1); }
      .daily-op-plan-checked { margin-top: 8px; color: var(--ink-mid); font-size: 11px; text-align: right; }
      .daily-op-notice { margin: 0 0 9px; padding: 7px 10px; border: 1px solid oklch(0.82 0.14 75 / .35); border-radius: 9px; color: var(--warn-text); background: oklch(0.82 0.14 75 / .08); font-size: 11px; line-height: 1.4; }
      .daily-op-layout { position: relative; display: grid; grid-template-columns: 62px minmax(0, 1fr) 42px; gap: 0; flex: 1 1 auto; min-width: 0; }
      .daily-op-price-scale { position: absolute; top: 24px; right: 42px; bottom: calc(20px + var(--daily-op-bar, 0px)); z-index: 4; pointer-events: none; color: var(--daily-op-price); font-size: 9px; line-height: 1; }
      .daily-op-price-scale span { position: absolute; right: 2px; transform: translateY(-50%); padding: 1px 3px; border-radius: 4px; background: var(--bg-1); white-space: nowrap; }
      .daily-op-price-low { top: 90.41%; }
      .daily-op-yaxis { position: relative; margin-bottom: var(--daily-op-bar, 0px); color: var(--ink-dim); font-size: 10px; line-height: 1; white-space: nowrap; }
      .daily-op-yaxis small { position: absolute; top: 7px; right: 8px; font-size: 9px; writing-mode: horizontal-tb; transform: none; }
      .daily-op-yaxis-ticks { position: absolute; top: calc(24px + (100% - 44px) * 8 / 146); right: 8px; bottom: calc(20px + (100% - 44px) * 6 / 146); display: flex; flex-direction: column; align-items: flex-end; justify-content: space-between; }
      .daily-op-soc-axis { position: relative; margin-bottom: var(--daily-op-bar, 0px); color: var(--ink-dim); font-size: 10px; line-height: 1; white-space: nowrap; }
      .daily-op-soc-axis small { position: absolute; top: 7px; left: 8px; font-size: 9px; }
      .daily-op-soc-axis-ticks { position: absolute; top: calc(24px + (100% - 44px) * 8 / 146); left: 8px; bottom: calc(20px + (100% - 44px) * 6 / 146); display: flex; flex-direction: column; align-items: flex-start; justify-content: space-between; }
      .daily-op-viewport { position: relative; min-width: 0; overflow-x: auto; overflow-y: hidden; scroll-snap-type: x proximity; scrollbar-width: thin; overscroll-behavior-x: contain; outline: none; }
      .daily-op-viewport:focus-visible { box-shadow: inset 0 0 0 2px var(--accent-line); border-radius: 8px; }
      .daily-op-stage { position: relative; width: calc(150% * var(--daily-op-hours, 36) / 36); min-width: calc(40px * var(--daily-op-hours, 36)); height: 100%; min-height: 190px; }
      .daily-op-svg { position: absolute; top: 24px; left: 0; z-index: 3; display: block; width: 100%; height: calc(100% - 44px); overflow: visible; pointer-events: none; }
      .daily-op-grid-lines line { stroke: var(--line); stroke-width: 1; vector-effect: non-scaling-stroke; }
      .daily-op-grid-lines .daily-op-hour-line { stroke: var(--line-strong); }
      .daily-op-path { stroke-width: 2.2; vector-effect: non-scaling-stroke; stroke-linecap: round; stroke-linejoin: round; }
      .daily-op-path-solar-actual { stroke: var(--daily-op-solar-line); }
      .daily-op-path-solar-forecast { stroke: var(--daily-op-solar-line); stroke-dasharray: 5 4; opacity: .78; }
      .daily-op-path-solar-margin { stroke: var(--daily-op-solar-line); stroke-width: 1.4; stroke-dasharray: 1 5; opacity: .7; }
      .daily-op-path-consumption-actual { stroke: var(--home); }
      .daily-op-path-consumption-forecast { stroke: var(--home); stroke-dasharray: 5 4; opacity: .78; }
      .daily-op-path-planned-load { stroke: var(--grid); stroke-dasharray: 2 3; opacity: .78; }
      .daily-op-path-ev-actual { stroke: var(--grid); }
      .daily-op-path-ev-forecast { stroke: var(--grid); stroke-dasharray: 2 3; opacity: .78; }
      .daily-op-line-ev { border-color: var(--grid); }
      .daily-op-path-soc-actual { stroke: var(--daily-op-soc); }
      .daily-op-path-soc-forecast { stroke: var(--daily-op-soc); stroke-dasharray: 5 4; opacity: .82; }
      .daily-op-path-soc-margin { stroke: var(--daily-op-soc); stroke-width: 1.4; stroke-dasharray: 1 5; opacity: .7; }
      .daily-op-path-price, .daily-op-path-export-price { stroke: var(--daily-op-price); stroke-width: 1.5; stroke-linecap: butt; stroke-linejoin: miter; opacity: .85; }
      .daily-op-path-export-price { stroke: var(--daily-op-export-price); opacity: 1; }
      .daily-op-grid { position: absolute; inset: 0; z-index: 2; display: grid; grid-template-rows: 24px minmax(0, 1fr) 20px; pointer-events: none; }
      .daily-op-now-marker { position: absolute; z-index: 5; top: 3px; bottom: 20px; width: 0; pointer-events: none; }
      .daily-op-now-marker::before { content: ""; position: absolute; top: 21px; bottom: 0; left: 0; border-left: 1.5px solid var(--accent); }
      .daily-op-now-marker::after { content: ""; position: absolute; top: 18px; left: -3px; width: 7px; height: 7px; border: 1px solid var(--bg-1); border-radius: 50%; background: var(--accent); }
      .daily-op-now-text { position: absolute; top: 0; left: 0; transform: translateX(-50%); padding: 2px 7px; border: 1px solid var(--accent-line); border-radius: 999px; background: var(--bg-2); color: var(--accent-text); box-shadow: 0 2px 8px oklch(0 0 0 / .22); font-size: 9px; line-height: 14px; font-weight: 700; letter-spacing: .01em; white-space: nowrap; }
      .daily-op-hour-labels, .daily-op-hours { display: grid; grid-template-columns: repeat(var(--daily-op-hours, 36), minmax(0, 1fr)); min-width: 0; }
      .daily-op-hour[hidden], .daily-op-hour-label[hidden] { display: none; }
      .daily-op-hour-label { padding-left: 4px; color: var(--ink-dim); font-size: 10px; font-variant-numeric: tabular-nums; }
      .daily-op-hour { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); min-width: 0; scroll-snap-align: start; border-right: 1px solid var(--line-strong); }
      .daily-op-cell { position: relative; display: block; min-width: 0; padding: 0; border: 0; border-left: 1px solid var(--line); border-radius: 0; background-color: transparent; background-repeat: repeat; background-size: 8px 8px; cursor: pointer; pointer-events: auto; transition: filter .12s, opacity .12s; }
      .daily-op-cell:hover, .daily-op-cell:focus-visible { z-index: 4; filter: brightness(1.18); outline: 2px solid var(--accent); outline-offset: -2px; }
      .daily-op-cell.daily-op-current { box-shadow: inset 0 0 0 1px var(--accent); }
      .daily-op-cell.daily-op-forecast { border-bottom: 1px dashed var(--line-strong); --daily-op-shade-opacity: var(--daily-op-future-shade-opacity); }
      .daily-op-cell.daily-op-stale { opacity: .55; }
      .daily-op-base-solar-window { background-color: color-mix(in oklab, var(--daily-op-solar-window) var(--daily-op-shade-opacity), transparent); }
      .daily-op-base-solar { background-color: color-mix(in oklab, var(--daily-op-solar-charge) var(--daily-op-shade-opacity), transparent); }
      .daily-op-base-grid { background-color: color-mix(in oklab, var(--daily-op-grid) var(--daily-op-shade-opacity), transparent); }
      .daily-op-base-discharge { background-color: color-mix(in oklab, var(--daily-op-discharge) var(--daily-op-shade-opacity), transparent); }
      /* Stronger than its neighbours: at their shade the orange reads as the solar window's yellow. */
      .daily-op-base-sale { background-color: color-mix(in oklab, var(--daily-op-sale) 90%, transparent); }
      .daily-op-forecast.daily-op-base-sale { background-color: color-mix(in oklab, var(--daily-op-sale) 50%, transparent); }
      .daily-op-base-not-needed { background-color: color-mix(in oklab, var(--daily-op-not-needed) var(--daily-op-shade-opacity), transparent); }
      .daily-op-base-neutral { background-color: color-mix(in oklab, var(--bg-2) var(--daily-op-shade-opacity), transparent); }
      .daily-op-cell.daily-op-hourly-balance::after { content: ""; position: absolute; left: 1px; right: 1px; bottom: 0; height: 3px; background: color-mix(in oklab, var(--daily-op-hourly-balance) var(--daily-op-shade-opacity), transparent); opacity: .9; }
      .daily-op-cell.daily-op-delay::before { content: ""; position: absolute; left: 1px; right: 1px; top: 0; height: 3px; background: var(--daily-op-delay); }
      .daily-op-delay-mark, .daily-op-setpoint-mark { position: absolute; z-index: 2; display: grid; place-items: center; color: var(--daily-op-delay); --mdc-icon-size: 12px; }
      .daily-op-delay-mark { top: 4px; right: 2px; }
      .daily-op-setpoint-mark { right: 2px; bottom: 3px; color: var(--ink-mid); opacity: .85; }
      .daily-op-dst-skipped { opacity: .25; background-image: repeating-linear-gradient(135deg, transparent 0 4px, var(--line-strong) 4px 5px) !important; }
      .daily-op-dst-repeated { box-shadow: inset 0 0 0 1px var(--ink-dim); }
      .daily-op-tooltip { position: fixed; z-index: 10; max-width: min(280px, calc(100vw - 16px)); min-width: min(190px, calc(100vw - 16px)); padding: 8px 10px; border: 1px solid var(--line-strong); border-radius: 10px; background: var(--bg-2); color: var(--ink); box-shadow: 0 8px 24px oklch(0 0 0 / .35); font-size: 11px; line-height: 1.35; pointer-events: none; }
      .daily-op-tip-head { display: flex; align-items: center; justify-content: space-between; gap: 14px; margin-bottom: 5px; font-variant-numeric: tabular-nums; }
      .daily-op-tip-head strong { color: var(--ink); font-weight: 700; }
      .daily-op-tip-head span { color: var(--ink-dim); font-size: 10px; font-weight: 600; }
      .daily-op-tip-row { display: flex; justify-content: space-between; gap: 14px; border-top: 1px solid var(--line); padding-top: 3px; margin-top: 3px; }
      .daily-op-tip-row span { color: var(--ink-mid); }
      .daily-op-tip-row strong { color: var(--ink); text-align: right; font-weight: 600; font-variant-numeric: tabular-nums; }
      @media (max-width: 720px) {
        .daily-op-toolbar { align-items: flex-start; }
        .daily-op-legend, .daily-op-legend-group { gap: 8px; }
        .daily-op-layout { grid-template-columns: 54px minmax(0, 1fr) 38px; }
        .daily-op-price-scale { right: 38px; }
        .daily-op-yaxis { padding-right: 6px; }
      }

      .stat-label { font-size: 12.5px; color: var(--ink-mid); font-weight: 600; display: flex; align-items: center; gap: 7px; --mdc-icon-size: 15px; }
      .stat-value { font-family: var(--font-display); font-weight: 600; letter-spacing: -0.02em; line-height: 1; font-size: 26px; }
      .stat-unit { color: var(--ink-dim); font-weight: 500; font-size: 0.5em; }

      /* flow — 3D-render scene with leader-line callouts */
      /* width-based square: fills the column width and stays square (never
         letterboxed). It anchors the block height; the 2×2 column matches it. */
      .flow-card { position: relative; overflow: hidden; }
      .flow-wrap { display: grid; place-items: center; }
      /* a card taller than what it shows: centred under the title, as in Control */
      .flow-wrap, .soc-inner, .daily-body, .sav-body { margin-block: auto; }
      .scene-stage { position: relative; width: 100%; max-width: 540px; aspect-ratio: 1; margin: 0 auto; container-type: inline-size; }
      .scene-stage.wide { max-width: none; aspect-ratio: 1672 / 941; }
      .scene-stage.wide .scene-self { left: 3%; transform: none; }
      .scene-stage.wide .lbl-bottom { transform: translate(-50%, 0); }
      /* phone width: the 16:9 stage is ~200px tall, so the bottom row has no
         room for the battery badge (SOC is in the hero card) and the
         self-sufficiency chip wraps to two lines so it stays in the
         bottom-left corner, clear of the battery label at x=30%. */
      @container (max-width: 560px) {
        .scene-stage.wide .lbl-bottom .lbl-badge { display: none; }
        .scene-stage.wide .scene-self { left: 2%; bottom: 24%; max-width: 16%; line-height: 1.2; }
      }
      .scene-stage.wide .lead { stroke-width: 0.2; }
      .scene-stage.wide .lead.on { stroke-width: 0.25; }
      .scene-stage.wide .lead-flow { stroke-width: 0.25; }
      .scene-img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; border-radius: 14px; user-select: none; -webkit-user-drag: none; }
      .lead-svg { position: absolute; inset: 0; width: 100%; height: 100%; overflow: visible; pointer-events: none; }
      .lead { fill: none; stroke: #8b9197; stroke-width: 0.4; opacity: 0.55; stroke-linecap: round; stroke-linejoin: round; transition: opacity 0.4s, stroke-width 0.4s; }
      .lead.on { opacity: 0.9; stroke-width: 0.5; }
      .lead-end { fill: #c8ccd0; opacity: 0.5; transition: opacity 0.4s; }
      .lead-end.on { opacity: 0.95; }
      /* animated "snake": one dash (15% of the path) travels the whole polyline.
         pathLength=100 normalizes geometry so dasharray is the same on every edge. */
      /* two long colored dashes per path: dasharray sums to 50 → repeats twice
         over pathLength=100, so exactly two segments travel each gray line. */
      /* NOTE: no vector-effect:non-scaling-stroke here — it makes dasharray use
         screen pixels and breaks the pathLength=100 normalization (the dashes
         turn into many short segments). Plain user-unit stroke keeps exactly two
         dashes per path. Width/glow are in viewBox units (~5.4x on screen). */
      .lead-flow { fill: none; stroke: currentColor; color: var(--home); stroke-width: 0.6;
        stroke-linecap: round; stroke-linejoin: round;
        stroke-dasharray: 38 12; stroke-dashoffset: 0; opacity: 0; pointer-events: none;
        transition: opacity 0.45s ease;
        filter: drop-shadow(0 0 0.7px currentColor) drop-shadow(0 0 1.8px currentColor); }
      .lead-flow.on { opacity: 0.95; animation: mv-snake 1.6s linear infinite; }
      /* distinct animation-name (not just animation-direction) so a live direction
         flip restarts the animation and actually reverses travel in Chrome.
         One pattern period is 50, so animate the offset by 50 for a seamless loop. */
      .lead-flow.on.rev { animation-name: mv-snake-rev; }
      @keyframes mv-snake { from { stroke-dashoffset: 0; } to { stroke-dashoffset: 50; } }
      @keyframes mv-snake-rev { from { stroke-dashoffset: 50; } to { stroke-dashoffset: 0; } }
      @media (prefers-reduced-motion: reduce) { .lead-flow.on { animation: none; opacity: 0.6; } }
      .scene-lbl { position: absolute; transform: translate(-50%, -50%); display: flex; flex-direction: column; align-items: center; gap: 1px; text-align: center; pointer-events: none; text-shadow: 0 1px 4px rgba(0,0,0,0.85); }
      .lbl-val { font-size: clamp(12px, 3.52cqw, 19px); font-weight: 700; color: #fff; line-height: 1; white-space: nowrap; }
      .lbl-val .fn-unit { font-size: 0.58em; font-weight: 600; color: rgba(255,255,255,0.7); margin-left: 2px; }
      .lbl-cap { font-size: clamp(7px, 1.67cqw, 9px); letter-spacing: 0.1em; text-transform: uppercase; color: rgba(255,255,255,0.55); font-weight: 600; margin-top: 2px; }
      .lbl-badge { font-size: clamp(7.5px, 1.85cqw, 10px); color: rgba(255,255,255,0.7); }
      .scene-lbl:not(.active) .lbl-val { color: rgba(255,255,255,0.78); }
      .scene-self { position: absolute; left: 50%; bottom: 3%; transform: translateX(-50%); font-size: clamp(8px, 2.04cqw, 11px); color: rgba(255,255,255,0.6); letter-spacing: 0.03em; pointer-events: none; text-shadow: 0 1px 4px rgba(0,0,0,0.85); }
      .scene-self .hub-self { color: var(--accent); font-weight: 700; }

      /* soc hero — ring (SOC + capacity + power) left, diagnostics 2 cols right */
      .soc-card { display: flex; flex-direction: column; gap: 18px; }
      .soc-card .card-head { align-self: stretch; margin-bottom: 4px; }
      .soc-inner { display: flex; gap: 30px; align-items: stretch; }
      .soc-left { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 16px; flex: 0 0 auto; }
      .soc-diag { flex: 1 1 auto; min-width: 0; display: flex; flex-direction: column; justify-content: center; border-left: 1px solid var(--line); padding-left: 30px; }
      .soc-diag-title { display: flex; align-items: center; gap: 9px; margin-bottom: 8px; font-size: 13px; font-weight: 600; letter-spacing: 0.06em; text-transform: uppercase; color: var(--ink-mid); --mdc-icon-size: 17px; }
      .soc-diag-title ha-icon { color: var(--ink-dim); }
      .diag-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 0 30px; }
      /* One battery per line until two fit with their whole name. */
      .now-bats { grid-template-columns: repeat(auto-fit, minmax(min(100%, 340px), 1fr)); }
      .soc-now { display: flex; flex-direction: column; gap: 6px; margin-bottom: 10px; }
      .now-head { display: flex; align-items: center; gap: 11px; font-size: 21px; font-weight: 600; line-height: 1.25; }
      .now-dot { flex: 0 0 auto; width: 10px; height: 10px; border-radius: 50%; }
      /* On a narrow phone a long name is cut, never the charge level. */
      .now-bats .diag-cell-label { display: flex; gap: 8px; }
      .now-bats b { overflow: hidden; text-overflow: ellipsis; font-weight: 600; color: var(--ink); }
      .now-next { padding: 0 0 4px 21px; font-size: 13px; } /* under the headline's text, not its dot */
      .now-bats[hidden], .now-next[hidden] { display: none; }
      .diag-all > summary { display: flex; align-items: center; gap: 10px; padding: 9px 0; cursor: pointer; font-size: 13px; color: var(--ink-mid); list-style: none; }
      .diag-all > summary::-webkit-details-marker { display: none; }
      .diag-all > summary::before { content: ""; width: 6px; height: 6px; margin: 0 3px; border: solid; border-width: 0 1.5px 1.5px 0; transform: rotate(-45deg); }
      .diag-all[open] > summary::before { transform: rotate(45deg); }
      .diag-all > summary > .chip { margin-left: auto; }
      .diag-cell { display: flex; align-items: center; justify-content: space-between; gap: 10px; min-width: 0; padding: 9px 0; border-bottom: 1px solid var(--line); font-size: 13px; }
      .diag-cell-label { color: var(--ink-mid); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
      .diag-cell .chip { flex-shrink: 0; max-width: 58%; overflow: hidden; white-space: nowrap; }
      /* Scrolls only by what does not fit: the outer span is as wide as the chip has
         room for and moves right by that, the inner one moves left by the text's own
         width. Text that fits stays still. No cqw here: Chrome keeps running the
         animation with the old container width after a resize. */
      .chip-scroll { min-width: 0; animation: mv-chip-room 5s ease-in-out infinite alternate; }
      .chip-scroll > span { display: inline-block; animation: mv-chip-text 5s ease-in-out infinite alternate; }
      @keyframes mv-chip-room { 0%, 20% { transform: none; } 80%, 100% { transform: translateX(100%); } }
      @keyframes mv-chip-text { 0%, 20% { transform: none; } 80%, 100% { transform: translateX(-100%); } }
      @media (prefers-reduced-motion: reduce) {
        .chip-scroll { animation: none; overflow: hidden; text-overflow: ellipsis; }
        .chip-scroll > span { display: inline; animation: none; }
      }
      /* narrow: a phone, or a card made that narrow (see _layoutCanvas) */
      .narrow .soc-inner { flex-direction: column; align-items: center; gap: 20px; }
      /* The headline goes over the rings, the status rows stay under them. */
      .narrow .soc-diag { display: contents; }
      .narrow .soc-diag > * { align-self: stretch; }
      .narrow .soc-now { order: -1; }
      .narrow .diag-top { margin-bottom: -20px; } /* no double gap while it is empty */
      /* No car: on a stacked layout its title says it all. */
      .narrow .soc-left.unplugged > .ring, .narrow .soc-left.unplugged > .soc-power { display: none; }
      .narrow .soc-left.unplugged > .soc-diag-title { margin-bottom: 0; }
      /* two columns while each one gets 225 px */
      .narrow .diag-grid:not(.now-bats) { grid-template-columns: repeat(auto-fit, minmax(min(100%, max(225px, 50% - 15px)), 1fr)); }
      .ring { position: relative; }
      /* let the SOC-color glow (drop-shadow) paint outside the svg box instead of being clipped */
      .ring svg { overflow: visible; }
      .ring .ring-fg { transition: stroke-dashoffset 0.8s cubic-bezier(.4,0,.2,1), stroke 0.6s ease; }
      .ring-center { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center; gap: 2px; }
      .ring-val { font-size: 50px; font-weight: 600; line-height: 1; }
      .ring-val span { font-size: 0.42em; color: var(--ink-mid); }
      .ring-nocar { --mdc-icon-size: 64px; display: block; color: var(--ink-mid); opacity: 0.35; }
      .ring-sub { font-size: 12px; }
      .soc-power { width: 100%; max-width: 300px; }
      .soc-power .pw-stats { display: flex; justify-content: space-between; gap: 16px; }
      .soc-power .stat-value { font-size: 23px; }
      .soc-power .pw-avail { font-size: 11px; margin-top: 6px; text-align: center; }

      /* chips */
      .chip { display: inline-flex; align-items: center; gap: 5px; padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; border: 1px solid var(--line); background: var(--bg-2); color: var(--ink-mid); }
      .chip-good { color: var(--accent-text); border-color: var(--accent-line); background: var(--accent-soft); }
      .chip-warn { color: var(--warn-text); border-color: oklch(0.82 0.14 75 / 0.35); background: oklch(0.82 0.14 75 / 0.12); }
      .chip-bad { color: var(--bad-text); border-color: oklch(0.7 0.18 25 / 0.4); background: oklch(0.7 0.18 25 / 0.12); }

      /* daily bars */
      .socbar { height: 8px; border-radius: 999px; background: var(--bg-2); overflow: hidden; }
      .socbar > span { display: block; height: 100%; border-radius: 999px; background: var(--battery); transition: width 0.8s cubic-bezier(.4,0,.2,1); }
      .daily-body { display: flex; flex-direction: column; gap: 10px; }
      .savings-card[hidden], .chart-card[hidden] { display: none !important; }
      .sav-body { display: flex; flex-direction: column; gap: 12px; }
      .sav-top { display: flex; flex-wrap: wrap; gap: 8px 28px; }
      .sav-fig { display: flex; flex-direction: column; gap: 2px; }
      .sav-fig .num { font-size: 14px; }
      .sav-gain { color: var(--accent-text); }
      .sav-cost { display: flex; flex-direction: column; gap: 6px; font-size: 13px; padding-top: 10px; border-top: 1px solid var(--line); }
      .sav-blocks { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 12px 28px; }
      .sav-block { display: flex; flex-direction: column; gap: 4px; }
      .sav-block-h { display: flex; flex-direction: column; gap: 2px; }
      .sav-lines { margin-top: 8px; }
      .sav-block-h .num { font-size: 20px; }
      /* Battery, panels and the day's total share the card's width in one row:
         never wider, never a second row; without panels the battery takes it all. */
      .sav-heads { grid-template-columns: none; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); gap: 12px 16px;
        align-items: end; /* figures level when only some labels take two lines */ }
      .sav-fig[hidden], .sav-block[hidden] { display: none; }
      .sav-block-h.clickable { cursor: pointer; }
      .sav-line { display: flex; justify-content: space-between; gap: 12px; font-size: 13px; }
      .sav-foot { display: flex; flex-direction: column; gap: 2px; font-size: 13px; padding-top: 10px; border-top: 1px solid var(--line); }
      .sav-note { font-size: 11px; }
      .sav-history[hidden] { display: none; }
      .sav-history > summary { cursor: pointer; font-size: 13px; color: var(--ink-mid); }
      .sav-months { display: grid; gap: 4px 20px; margin-top: 8px; font-size: 13px; }
      .sav-months .num { text-align: right; }
      .daily-row { display: flex; flex-direction: column; gap: 4px; }
      .daily-row-forecast { margin-top: 4px; padding-top: 10px; border-top: 1px solid var(--line); }
      .daily-row-forecast .socbar > span,
      .daily-row-remaining .socbar > span,
      .daily-row-expected .socbar > span { opacity: .62; }
      .daily-head { display: flex; justify-content: space-between; font-size: 13px; font-weight: 600; }

      .mini-spark { margin-top: 2px; flex: 1 1 auto; min-height: 96px; }
      .mini-axis { display: flex; justify-content: space-between; margin-top: 6px; padding-left: 48px; font-size: 11px; }

      .ev-row { display: flex; justify-content: space-between; gap: 12px; padding: 6px 0; border-bottom: 1px solid var(--line); }
      .ev-row b { font-weight: 600; text-align: right; }
      .ev-plan-empty { color: var(--ink-mid); padding: 6px 0; }
      .ev-slots-sect { border-top: 1px solid var(--line); padding-top: 12px; }
      .ev-slots-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
      .ev-slot-add-btn { display: inline-flex; align-items: center; gap: 5px; padding: 4px 10px; border-radius: 999px; border: 1px solid var(--accent-line); background: var(--accent-soft); color: var(--accent-text); font-family: var(--font-ui); font-size: 12px; font-weight: 600; cursor: pointer; --mdc-icon-size: 14px; }
      .ev-slot-add-btn:disabled { opacity: 0.45; cursor: not-allowed; }
      .ev-slots-list { display: flex; flex-direction: column; gap: 8px; }
      .ev-slot-item { display: flex; align-items: center; gap: 10px; padding: 9px 10px; border: 1px solid var(--line); border-radius: 10px; background: var(--bg-2); }
      .ev-slot-item.is-active { border-color: var(--accent-line); }
      .ev-slot-item.is-disabled { opacity: 0.58; }
      .ev-slot-main { flex: 1 1 auto; min-width: 0; display: flex; flex-direction: column; gap: 3px; }
      .ev-slot-top { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; font-size: 13px; }
      .ev-slot-top b { font-family: var(--font-display); font-variant-numeric: tabular-nums; font-weight: 600; }
      .ev-slot-top span { color: var(--ink-mid); font-size: 12.5px; }
      .ev-slot-active-chip { padding: 1px 7px; font-size: 10.5px; }
      .ev-slot-days { font-size: 11.5px; color: var(--ink-dim); }
      .ev-slot-btns { display: flex; align-items: center; gap: 4px; flex-shrink: 0; }
      .ev-slot-icon-btn { display: grid; place-items: center; width: 28px; height: 28px; border-radius: 8px; border: 1px solid var(--line); background: var(--bg-1); color: var(--ink-mid); cursor: pointer; --mdc-icon-size: 15px; }
      .ev-slot-icon-btn:hover { color: var(--ink); border-color: var(--line-strong); }
      .ev-slot-icon-btn.ev-slot-del:hover { color: var(--bad-text); border-color: oklch(0.7 0.18 25 / 0.4); }
      .ev-slot-err { padding: 7px 10px; border-radius: 9px; border: 1px solid oklch(0.7 0.18 25 / 0.45); background: oklch(0.7 0.18 25 / 0.12); color: var(--bad-text); font-size: 12px; }
      .ev-slot-form { display: flex; flex-direction: column; gap: 10px; padding: 11px; border: 1px solid var(--line-strong); border-radius: 10px; background: var(--bg-2); }
      .ev-slot-form[hidden], .ev-slot-err[hidden] { display: none; }
      .ev-slot-field { display: flex; flex-direction: column; gap: 5px; min-width: 0; }
      .ev-slot-lbl { font-size: 11.5px; font-weight: 600; color: var(--ink-mid); }
      .ev-day-pills { display: flex; flex-wrap: wrap; gap: 5px; }
      .ev-day-pill { padding: 4px 8px; border-radius: 999px; border: 1px solid var(--line-strong); background: var(--bg-1); color: var(--ink-mid); font-family: var(--font-ui); font-size: 11.5px; font-weight: 600; cursor: pointer; }
      .ev-day-pill.on { border-color: var(--accent-line); background: var(--accent-soft); color: var(--accent-text); }
      .ev-slot-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
      .ev-slot-input { width: 100%; box-sizing: border-box; font-family: var(--font-ui); font-size: 13px; color: var(--ink); background: var(--bg-1); border: 1px solid var(--line-strong); border-radius: 9px; padding: 5px 8px; }
      .ev-slot-limit-wrap { display: flex; align-items: center; gap: 6px; }
      .ev-slot-limit-wrap .ev-slot-input { flex: 1 1 auto; min-width: 0; }
      .ev-slot-form-foot { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding-top: 4px; }
      .ev-slot-enable-row { display: inline-flex; align-items: center; gap: 8px; font-size: 12.5px; color: var(--ink-mid); }
      .ev-slot-actions { display: flex; align-items: center; gap: 8px; margin-left: auto; }
      .ev-slot-btn { padding: 6px 12px; border-radius: 9px; border: 1px solid var(--line-strong); background: var(--bg-1); color: var(--ink-mid); font-family: var(--font-ui); font-size: 12.5px; font-weight: 600; cursor: pointer; }
      .ev-slot-btn:hover { color: var(--ink); }
      .ev-slot-btn-primary { border-color: var(--accent-line); background: var(--accent-soft); color: var(--accent-text); }
      .ev-slot-btn:disabled { opacity: 0.45; cursor: not-allowed; }
      .placeholder { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 12px; text-align: center; padding: 80px 20px; color: var(--ink-mid); --mdc-icon-size: 48px; }
      .placeholder ha-icon { color: var(--ink-dim); }
      .placeholder h3 { font-family: var(--font-display); font-size: 22px; color: var(--ink); }
      .placeholder p { max-width: 360px; font-size: 14px; }

      /* ===== Baterías tab ===== */
      .bat-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(400px, 100%), 1fr)); gap: var(--gap); align-items: start; }
      .bat-card, .bat-card > .card-body { display: flex; flex-direction: column; gap: 16px; min-width: 0; }
      .bat-head { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
      .bat-title { display: flex; align-items: center; gap: 9px; min-width: 0; flex: 1 1 auto; --mdc-icon-size: 18px; }
      .bat-title .ic { color: var(--ink-dim); display: grid; place-items: center; flex-shrink: 0; }
      .bat-name { font-family: var(--font-display); font-size: 15px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
      .bat-head .chip { flex-shrink: 0; }
      .bat-chips { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; flex-shrink: 0; max-width: 100%; }
      .bat-retry { font-family: var(--font-ui); cursor: pointer; --mdc-icon-size: 14px; }
      .bat-retry:hover { background: var(--bg-hover); color: var(--ink); }
      .bat-top { display: flex; align-items: center; gap: 18px; }
      .bat-ring { flex: 0 0 auto; }
      .bat-ring .ring-val { font-size: 30px; font-weight: 600; line-height: 1; }
      .bat-power { flex: 1 1 auto; min-width: 0; position: relative; }
      .bat-pwr { display: flex; align-items: baseline; gap: 1px; }
      .bat-pwr-val { font-family: var(--font-display); font-weight: 600; font-size: 26px; line-height: 1; letter-spacing: -0.02em; }
      .bat-pwr-unit { font-size: 13px; }
      .bat-pwr-lbl { font-size: 12px; margin-top: 3px; }
      .bat-pwr-track { width: 100%; }
      .bat-pwr-avail { font-size: 11px; margin-top: 4px; }
      .bat-cap { font-size: 12px; margin-top: 6px; }
      /* always takes its line, so the card keeps its height when the text comes and goes */
      .bat-eta { font-size: 12px; margin-top: 2px; line-height: 16px; min-height: 16px; }
      .bat-mppt-flows { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 9px; }
      .bat-flow { min-width: 0; padding: 9px 10px; border: 1px solid var(--line); border-radius: 10px; background: var(--bg-2); }
      .bat-flow-label { font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em; }
      .bat-flow-value { font-family: var(--font-display); font-size: 21px; font-weight: 600; line-height: 1.25; }
      .bat-flow-unit { font-size: 12px; }
      .bat-flow-sub { font-size: 11px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
      .bat-mppt-total { grid-column: 1 / -1; display: flex; align-items: baseline; justify-content: space-between; gap: 8px; padding: 0 2px; font-size: 12px; }
      .bat-mppt-total-val { font-size: 13px; }
      .bat-power.has-mppt .bat-cap { margin-top: 8px; }
      /* off-grid power: right edge, aligned with the AC-power line */
      .bat-offgrid { position: absolute; top: 0; right: 0; text-align: right; }
      .bat-offgrid .bat-pwr { justify-content: flex-end; }
      .bat-og-val { font-size: 20px; color: var(--orange-text); }
      .bat-og-unit { font-size: 12px; }
      .bat-og-lbl { font-size: 11px; margin-top: 3px; }
      .bat-power.has-mppt .bat-offgrid { position: static; margin-top: 8px; text-align: left; }
      .bat-power.has-mppt .bat-offgrid .bat-pwr { justify-content: flex-start; }
      .bat-sect { display: flex; flex-direction: column; gap: 9px; }
      .bat-sect-t { font-size: 11px; font-weight: 600; letter-spacing: 0.06em; text-transform: uppercase; color: var(--ink-mid); }
      .bat-metrics { display: grid; grid-template-columns: 1fr 1fr; gap: 0 18px; }
      .metric { display: flex; align-items: center; justify-content: space-between; gap: 8px; min-width: 0; padding: 7px 0; border-bottom: 1px solid var(--line); font-size: 13px; }
      .metric .m-k { color: var(--ink-mid); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
      .metric .m-v { flex-shrink: 0; font-size: 14px; }
      /* clickable values open HA more-info (history graph) */
      .clickable { cursor: pointer; }
      .metric.clickable:hover .m-v { color: var(--accent-text); }
      .bat-pwr.clickable:hover .bat-pwr-val { color: var(--accent-text); }
      .bat-flow.clickable:hover .bat-flow-value, .bat-mppt-total.clickable:hover .bat-mppt-total-val { color: var(--accent-text); }
      .bat-cap.clickable:hover { color: var(--ink); }
      .ctl-val.ctl-sensor.clickable:hover { color: var(--accent-text); }
      .daily-row.clickable:hover .daily-head .muted { color: var(--ink); }
      .ring.clickable:hover { filter: brightness(1.08); }
      .ring-sub.clickable:hover { color: var(--ink); }
      .statblock.clickable:hover .stat-value { filter: brightness(1.12); }
      .scene-lbl.clickable { pointer-events: auto; }
      .scene-lbl.clickable:hover .lbl-val { filter: brightness(1.15); }
      .diag-cell.clickable:hover .diag-cell-label { color: var(--ink); }
      .bat-mppt-chips { display: flex; flex-wrap: wrap; gap: 7px; }
      .mppt-chip { font-size: 11.5px; }
      .bat-info { border-top: 1px solid var(--line); padding-top: 10px; }
      .bat-info > summary { cursor: pointer; font-size: 12px; color: var(--ink-mid); font-weight: 600; list-style: none; display: flex; align-items: center; gap: 7px; }
      .bat-info > summary::-webkit-details-marker { display: none; }
      .bat-info > summary::before { content: "▸"; color: var(--ink-dim); transition: transform 0.2s; }
      .bat-info[open] > summary::before { transform: rotate(90deg); }
      .bat-info-grid { display: flex; flex-direction: column; gap: 5px; margin-top: 10px; }
      .info-row { display: flex; justify-content: space-between; gap: 12px; font-size: 12.5px; }
      .info-row span:first-child { white-space: nowrap; }
      .info-row span:last-child { font-variant-numeric: tabular-nums; color: var(--ink); text-align: right; word-break: break-all; }
      .bat-info > summary ha-icon { color: var(--ink-dim); --mdc-icon-size: 16px; }
      .m-tag { font-size: 9px; font-weight: 600; letter-spacing: 0.04em; text-transform: uppercase; color: var(--ink-dim); background: var(--bg-2); border: 1px solid var(--line); border-radius: 5px; padding: 1px 4px; margin-left: 5px; vertical-align: middle; font-family: var(--font-ui); }

      /* per-battery controls — 2-col grid so labels and controls align across
         rows and every slider/select gets the same width */
      .bat-ctl-grid { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 12px 14px; align-items: center; margin-top: 12px; }
      .ctl-k { display: inline-flex; align-items: center; gap: 7px; color: var(--ink-mid); font-size: 13px; --mdc-icon-size: 16px; white-space: nowrap; }
      .ctl-k ha-icon { color: var(--ink-dim); flex-shrink: 0; }
      .ctl-empty { grid-column: 1 / -1; font-size: 12px; line-height: 1.45; }
      .ctl-status { grid-column: 1 / -1; margin-top: -6px; font-size: 12px; line-height: 1.45; }
      .ctl-status[hidden] { display: none; }
      .ctl-status.warn { color: var(--warn-text); }
      .ctl-toggle { justify-self: start; position: relative; width: 40px; height: 22px; border-radius: 999px; border: 1px solid var(--line-strong); background: var(--bg-2); cursor: pointer; padding: 0; transition: background 0.2s, border-color 0.2s; }
      .ctl-toggle .ctl-knob { position: absolute; top: 2px; left: 2px; width: 16px; height: 16px; border-radius: 50%; background: var(--ink-dim); transition: transform 0.2s, background 0.2s; }
      .ctl-toggle.on { background: var(--accent-soft); border-color: var(--accent-line); }
      .ctl-toggle.on .ctl-knob { transform: translateX(18px); background: var(--accent); }
      .ctl-select { width: 100%; font-family: var(--font-ui); font-size: 13px; color: var(--ink); background: var(--bg-2); border: 1px solid var(--line-strong); border-radius: 9px; padding: 5px 8px; cursor: pointer; }
      .accent-row { display: flex; flex-wrap: wrap; gap: 10px; }
      .accent-dot { position: relative; display: flex; align-items: center; justify-content: center; width: 28px; height: 28px; padding: 0; border: 2px solid transparent; border-radius: 50%; background: oklch(0.78 0.15 var(--dot-h)) content-box; cursor: pointer; }
      .accent-dot:is([aria-pressed="true"], .on) { border-color: var(--ink); padding: 2px; }
      .accent-dot:focus-visible, .accent-dot:focus-within { outline: 2px solid var(--accent-line); outline-offset: 2px; }
      .accent-custom { background: conic-gradient(oklch(0.78 0.15 0), oklch(0.78 0.15 60), oklch(0.78 0.15 120), oklch(0.78 0.15 180), oklch(0.78 0.15 240), oklch(0.78 0.15 300), oklch(0.78 0.15 360)) content-box; color: oklch(0.22 0 0); --mdc-icon-size: 14px; }
      .accent-custom input { position: absolute; inset: 0; width: 100%; height: 100%; padding: 0; border: 0; opacity: 0; cursor: pointer; }
      .ctl-num { display: flex; align-items: center; gap: 10px; width: 100%; min-width: 0; }
      .ctl-num input[type="range"] { flex: 1 1 auto; accent-color: var(--accent); cursor: pointer; min-width: 0; }
      .ctl-num .ctl-val { font-family: var(--font-display); font-variant-numeric: tabular-nums; font-size: 13px; color: var(--ink); white-space: nowrap; min-width: 56px; text-align: right; }
      .ctl-num .ctl-default { font-size: 11px; color: var(--ink-dim); white-space: nowrap; }
      .ctl-num .ctl-reset { font: inherit; font-size: 11px; color: var(--accent-text); background: none; border: 1px solid var(--accent-line); border-radius: 6px; padding: 2px 6px; cursor: pointer; white-space: nowrap; }
      .ctl-k .ctl-type { margin-left: 6px; font-size: 11px; color: var(--ink-dim); white-space: nowrap; }
      .ctl-num .ctl-val-edit { cursor: text; text-decoration: underline dotted var(--ink-dim); text-underline-offset: 3px; }
      .ctl-num .ctl-val-input { width: 72px; font-family: var(--font-display); font-size: 13px; color: var(--ink); background: var(--bg-2); border: 1px solid var(--accent-line); border-radius: 6px; padding: 2px 6px; text-align: right; }
      .ctl-btn { grid-column: 1 / -1; display: inline-flex; align-items: center; justify-content: center; gap: 7px; width: 100%; padding: 8px 12px; border-radius: 11px; border: 1px solid var(--line-strong); background: var(--bg-2); color: var(--ink-mid); font-family: var(--font-ui); font-weight: 600; font-size: 13px; cursor: pointer; --mdc-icon-size: 16px; transition: background 0.15s, color 0.15s; }
      .ctl-btn:hover { background: var(--bg-hover); color: var(--ink); }
      .ctl-btn:disabled { opacity: 0.6; cursor: progress; }
      .ctl-btn:disabled ha-icon:first-child { animation: mv-spin 1s linear infinite; }
      @keyframes mv-spin { to { transform: rotate(360deg); } }
      @media (prefers-reduced-motion: reduce) { .ctl-btn:disabled ha-icon:first-child { animation: none; } }
      .ctl-btn .ctl-btn-info { --mdc-icon-size: 15px; color: var(--ink-dim); margin-left: 2px; }
      .ctl-btn .ctl-btn-info:hover { color: var(--ink); }
      @media (max-width: 480px) { .bat-grid { grid-template-columns: 1fr; } }

      /* ===== Control tab ===== */
      /* Canvas: every feature card is an independent box with its own width and
         height, placed by _layoutCanvas (each card falls until it rests on the
         one above it). Moved and resized in arrange mode; saved in localStorage. */
      .ctl-root { display: flex; flex-direction: column; gap: var(--gap); }
      .ctl-bar { display: flex; align-items: center; gap: 10px;
        position: sticky; z-index: 5;
        /* sticky stops at .main's padding edge, leaving a see-through strip under the
           tabs; pull the bar over .main's top/side padding so it spans edge to edge. */
        top: calc(-1 * var(--main-pt));
        margin: calc(-1 * var(--main-pt)) calc(-1 * var(--main-px)) 0;
        padding: calc(var(--main-pt) + 8px) var(--main-px) 8px;
        /* same glow as .app, mapped to app coordinates (the bar's top always sits
           at the appbar's bottom) so the bar blends into the page background. */
        background: var(--app-glow) 0 calc(-1 * var(--appbar-h)) / 100% 100dvh no-repeat, var(--bg-0); }
      .ctl-root:not(.arranging) > .ctl-bar { display: none; }
      .ctl-hint { margin-right: auto; color: var(--ink-dim); font-size: 12px; }
      .ctl-arrange-btn { display: inline-flex; align-items: center; gap: 6px; padding: 6px 12px;
        border: 1px solid var(--line); border-radius: var(--radius-sm); background: var(--bg-1);
        color: var(--ink-mid); cursor: pointer; font-size: 13px; --mdc-icon-size: 16px; }
      .ctl-arrange-btn:hover { color: var(--ink); }
      .ctl-arrange-btn.active { color: var(--accent-text); border-color: var(--accent); }
      .ctl-root.sliders-locked :is(.ctl-num input[type="range"], .ctl-val-edit, .ctl-btn, .ctl-toggle, .ctl-select, .accent-dot) { pointer-events: none; opacity: 0.5; }
      .sys-stack { display: grid; gap: var(--gap); align-items: start;
        grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
        grid-auto-flow: row dense; }
      /* let cards shrink to their track (the old .sys-col grid item carried this);
         without it long-label cards (PD/Common) stay at min-content and the inner
         2-col grid collapses the slider column to just the thumb. Each card is
         also a size container: its controls respond to the width the auto grid
         actually gives it (including HA's sidebar), not to the viewport. */
      :is(.sys-stack, .bat-grid) .card { min-width: 0; container: sys-control-card / inline-size; }
      .sys-stack > .placeholder { grid-column: 1 / -1; }
      .sys-stack .card-head { margin-bottom: 0; }
      /* arrange mode: cards become grabbable, inner controls are locked so a drag
         never grabs a slider; the card being dragged dims */
      :is(.sys-stack, .bat-grid, .res-stack).arranging .card { cursor: grab; border-style: dashed; }
      :is(.sys-stack, .bat-grid, .res-stack).arranging .card:active { cursor: grabbing; }
      .sys-stack.arranging .card .bat-ctl-grid, .bat-grid.arranging .card-body,
      .res-stack.arranging .card > :not(.ctl-resize) { pointer-events: none; }
      :is(.sys-stack, .bat-grid, .res-stack) .card.dragging { opacity: 0.4; }
      .ctl-canvas > .card.carried { transition: none; z-index: 1; } /* follows the finger, over the others */
      /* the canvas: _layoutCanvas sets each card's width, height, left and top,
         and the canvas height. A card given a height shorter than its controls
         scrolls them under its header. While a card is dragged, the dimmed card
         itself shows where it will land and the others make room. */
      :is(.sys-stack, .bat-grid, .res-stack).ctl-canvas { display: block; position: relative; }
      .ctl-canvas > .card { position: absolute; display: flex; flex-direction: column;
        transition: left 0.18s ease, top 0.18s ease; }
      /* every card's controls reserve the scrollbar's room, so they wrap the
         same whether they scroll or not (and the height they need doesn't
         change when they start to); only a card with a set height shrinks them */
      .ctl-canvas > .card > :is(.bat-ctl-grid, .card-body) { flex-shrink: 0; overflow-x: hidden; overflow-y: auto;
        scrollbar-gutter: stable; scrollbar-width: thin; scrollbar-color: var(--line-strong) transparent; }
      .ctl-canvas > .card.fixed-h > :is(.bat-ctl-grid, .card-body) { flex-shrink: 1; min-height: 0; }
      /* a finger moves a card by this handle; on the rest of the card it scrolls the page */
      .ctl-move { display: none; place-items: center; flex-shrink: 0; width: 36px; height: 36px; margin: -10px -6px -10px -10px;
        color: var(--ink-dim); touch-action: none; user-select: none; -webkit-user-select: none; --mdc-icon-size: 20px;
        pointer-events: auto; /* Overview locks the whole card while arranging */ }
      @media (any-pointer: coarse) { .ctl-root.arranging .ctl-canvas .ctl-move { display: grid; } }
      .ctl-size { position: absolute; right: 36px; bottom: 8px; padding: 2px 8px; border-radius: 999px;
        background: var(--bg-2); border: 1px solid var(--accent-line); color: var(--ink);
        font-size: 12px; font-variant-numeric: tabular-nums; pointer-events: none; }
      .ctl-resize { display: none; position: absolute; right: 6px; bottom: 6px; width: 24px; height: 24px;
        place-items: center; color: var(--ink-dim); cursor: nwse-resize; touch-action: none;
        --mdc-icon-size: 18px; }
      .ctl-resize:hover { color: var(--accent-text); }
      .ctl-root.arranging .ctl-canvas .ctl-resize { display: grid; }
      @media (prefers-reduced-motion: reduce) { .ctl-canvas > .card { transition: none; } }
      /* hide/show eye toggle: only shown while arranging */
      .ctl-hide-btn { display: none; margin-left: auto; padding: 0; border: 0; background: none;
        pointer-events: auto; /* Overview locks the whole card while arranging */
        cursor: pointer; color: var(--ink-dim); place-items: center; --mdc-icon-size: 16px; }
      .ctl-hide-btn:hover { color: var(--ink); }
      /* per-card advanced-settings toggle (always visible on cards that own
         adv items); active = that card's advanced rows are shown */
      .ctl-adv-btn { margin-left: auto; padding: 0; border: 0; background: none;
        cursor: pointer; color: var(--ink-dim); display: grid; place-items: center;
        --mdc-icon-size: 16px; }
      .ctl-adv-btn:hover { color: var(--ink); }
      .ctl-adv-btn.active { color: var(--accent-text); }
      .card.adv-off .adv-row { display: none; }
      .card .sub-off { display: none; }
      .card-head .ctl-adv-btn + .card-info, .card-head .ctl-adv-btn + .ctl-hide-btn { margin-left: 8px; }
      .ctl-root.arranging .ctl-hide-btn { display: grid; }
      .card-head > :not(h2) + .ctl-hide-btn, .card-head .ctl-hide-btn + .card-info { margin-left: 8px; }
      /* hidden-cards section: only visible while arranging; cards are parked
         (dimmed, controls locked) until the eye toggle restores them */
      .ctl-hidden { display: none; }
      .ctl-root.arranging .ctl-hidden { display: flex; flex-direction: column; gap: 10px; }
      .ctl-hidden-title { display: inline-flex; align-items: center; gap: 6px;
        color: var(--ink-dim); font-size: 12px; --mdc-icon-size: 16px; }
      .ctl-hidden-stack .card { border-style: dashed; opacity: 0.7; }
      .ctl-hidden-stack > .card > :not(.card-head) { pointer-events: none; }
      .ctl-hidden-stack > .card > .card-head + :not(.bat-ctl-grid) { margin-top: 16px; }
      /* options-flow help affordance pinned to the right of a section header */
      .card-info { margin-left: auto; padding: 0; border: 0; background: none; cursor: pointer;
        color: var(--ink-dim); display: grid; place-items: center; --mdc-icon-size: 16px; }
      .card-info:hover { color: var(--ink); }
      .ctl-k .card-info.warn, .ctl-k .card-info.warn ha-icon { margin-left: 0; color: var(--warning-color, #ff9800); }
      /* narrow paired-column cards: let the label track shrink (max-content can't)
         and wrap, so sliders/buttons never overflow the card box at ~1080p */
      .sys-grid { margin-top: 14px; grid-template-columns: minmax(0, max-content) minmax(0, 1fr); }
      .sys-sep { grid-column: 1 / -1; height: 1px; margin: 2px 0; background: var(--line); }
      /* a group's heading, or its main switch's label: what the group is about */
      .sys-grp-title { grid-column: 1 / -1; color: var(--ink); font-size: 13px; font-weight: 600; }
      .sys-grid .ctl-k-lead { color: var(--ink); font-weight: 600; }
      .sys-grid .ctl-k { white-space: normal; overflow-wrap: anywhere; }
      /* A narrow card (2 columns on the Control canvas) leaves too little room
         beside a label for a usable slider, list or value: those take the full
         line under their label. A switch is small and stays beside it, where it
         sits in a wider card (after the longest label), but its column never
         shrinks below the switch. Container queries keep this correct for
         viewport, sidebar and card size alike. */
      @container sys-control-card (max-width: 380px) {
        .sys-grid { grid-template-columns: minmax(0, max-content) auto; }
        .sys-grid > :is(.ctl-num, .ctl-select, .ctl-sensor, .accent-row) { grid-column: 1 / -1; margin-top: -6px; }
      }
      /* label with a tap/hover detail popover (e.g. time-slot details) */
      .ctl-k-info { cursor: pointer; }
      .ctl-k-info > span { text-decoration: underline dotted var(--ink-dim); text-underline-offset: 3px; }
      .info-pop { position: fixed; z-index: 60; display: none; max-width: 340px; padding: 10px 12px;
        border-radius: var(--radius-sm); background: var(--bg-2); border: 1px solid var(--line-strong);
        color: var(--ink); font-family: var(--font-ui); font-size: 12px; line-height: 1.5; white-space: pre-line;
        box-shadow: 0 8px 24px oklch(0 0 0 / 0.4); }

      @media (max-width: 720px) {
        .app { --appbar-h: 60px; }
        .appbar { padding: 0 14px; gap: 14px; }
        .brand .btext { display: none; }
        .tab { width: 42px; min-width: 28px; padding: 0; justify-content: center; }
        .tab .tab-label { display: none; }
        .bar-slot .ctl-arrange-btn { padding: 6px; }
        .kofi-top { display: none; }
        .kofi-bottom { display: flex; }
        .main { --main-pt: 18px; --main-px: 14px; padding: var(--main-pt) var(--main-px) 32px; }
      }
    `;
    return style;
  }
}

if (!customElements.get("marstek-venus-panel")) {
  customElements.define("marstek-venus-panel", MarstekVenusPanel);
}
