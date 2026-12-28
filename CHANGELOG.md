# Changelog

## [2.1.0b8] - Unreleased

### Added

- **The car in the *Power* chart**: it has its own line, apart from the home, and the grid line counts a car outside the grid sensor.
- **Arrange *Overview*** (D#1114): the *Arrange* button is in the top bar. Move and resize the cards like in *Control*; for example, drag *Daily operation* to the end to have *Energy flow* back near the top. Each browser keeps its own layout, and nothing changes until you move a card. Thanks to @reacherke-ai.
- **Hide cards in *Overview***: while arranging, the eye of each card hides it, like in *Control*. Hidden cards wait at the end of the page to be shown again.
- **Savings: *of which tax* for Dutch installations**: under the battery's and the panels' saving, the part that is energy tax not paid. Automatic with Zonneplan (from its forecast's tax-excluded price); for other suppliers set the new *Energy Tax per kWh (NL)*, which shows only when Home Assistant's country is the Netherlands. It matters most for sun you keep from 2027, when export is paid without energy tax.
- **Savings: *Still in the battery***: under the totals, what the energy inside cost and has not been used yet, so a night charge is visible before the next day books it.
- **Zonneplan: a notice when no export price sensor is set**: without it the Dynamic Pricing plan values export at 0 and the savings value it at the import price, which only fits net metering, and that ends on 1 January 2027.

### Changed

- **The *SOC · today* chart is always there**: it used to give way to *Savings today*; now it goes under *Weekly energy*. If you do not want it, hide it.
- **More room for the cards**: the padlock and *Arrange* of *Batteries*, *Car* and *Control* are now in the top bar, so there is no gap above the cards.
- **What comes next, under the state**: in *System status*, the *Next* line now goes right under the state, before the batteries.
- **Home without the car in *Energy today*** (D#688): the *Home* row now leaves the car out, like *Energy flow* and *Expected consumption* do. The sensor behind it does not change. Thanks to @sanderlv.
- **Clearer English** (D#1113): the status *Holding Charge for Dearer Hours* is now *Holding Charge for More Expensive Hours*, and the help texts say it the same way. Its value for automations does not change. Thanks to @stefanduiker88.
- **The log always says why the plan was recalculated** (D#1105): also after the *Re-evaluate* button, turning on *Predictive Charging* or turning off *Off-grid Meter Mode*. Thanks to @tomtom1204.

### Fixed

- **Battery saving too high after a pause**: a charge while there was no price, no meter reading or Home Assistant was stopped was never paid for, so the next discharge spread the old cost over more kWh. The money inside now follows the energy at the cost per kWh of what was inside.
- **Battery saving jumping when a battery briefly had no SOC**: one discharge took all the money inside as its cost. The last known stored energy is used instead, and a fleet with one battery missing its SOC no longer counts as smaller than it is.
- **Savings priced at the previous hour for up to 15 minutes**: when the price sensor turned a little after the quarter began, the old price stayed for the whole quarter. The prices are now read again during a quarter's first two minutes.
- **Savings on the daylight-saving days**: on the spring day the card no longer shows an hour without data that was not missing, and on the autumn day a real gap is no longer hidden. With Hourly Net Balance the repeated hour in October is settled on its own instead of with the first one.
- **Daily savings counted twice in long-term statistics just after midnight**: the daily figures read 0 from midnight until the first count of the new day, instead of yesterday's figure under today's reset.
- **A nearly full battery charging at 50 W**: with several batteries charging, each now gets at least 200 W, or its own limit if lower. Below that, most of the power was lost in the inverter and the battery never filled.
- **Marstek charge still jumping between 200 W and full power near 100%** (#1100): the slow charge of *100% Charge Voltage Taper* now stays until the battery discharges (cell below 3.34 V, instead of 3.38 V). The last few percent can take longer.
- **Weekly Full Charge buying for a battery it skips**: with only one battery left to fill, the last purchase also charged another one that was full a few days ago. It now buys only what the pending battery needs, plus what pays for itself.
- **AlphaESS Modbus errors** (#1110, PR#1112): the log now names AlphaESS instead of Anker. Thanks to @mvanhorn, and to @stefanduiker88 for the report.
- **The car was missing in *Daily operation***: its line, measured and planned, never reached the chart. The details of each quarter hour show it too.
- **Grid imported and exported today with a car outside the grid sensor**: both daily figures now count the car, and any excluded device the sensor does not see, like *Savings today* and the energy flow do.
- ***% self-sufficient* with the car charging**: in *Energy flow*, the energy the car or another excluded device takes from the grid no longer counts against the home, so it does not drop to 0 % when the battery is carrying the home.
- **Zonneplan export price with the older sensor**: with *Current electricity tariff* as the export sensor, export is now valued at the bare EPEX price from 1 January 2027, and gets the export bonus if you turned it on, like with the newer sensors.
- **Energy counted while a battery is out of reach**: the energy totals of batteries without their own counters (for example Zendure, Dyness or Zonneplan Nexus) kept growing with the last power read. They now stop until the battery answers again.
- **SolarFlow 2400 Pro stuck at 25 W at min SOC** (#1087): with more sun available, the power passed to the house now goes up with it. A short 0 W panel reading no longer stops the output. Thanks to @MarcusHo93 for the measurements.
- **Three-phase protection status jumping between *Limiting Batteries* and *Active*** (PR#1111): it now stays on *Limiting Batteries* while the reduced order is running. The protection itself always kept limiting. Thanks to @Arnoudd.
- **Empty *By month* in *Savings today***: the list of months no longer stays empty after you visit another tab of the dashboard (PR#1108). Thanks to @anorakophobia.

## [2.1.0b7] - 2026-12-26

### Changed

- **What the system is doing, at a glance**: *Overview* now starts with the state, one line per battery with its charge level and why it is stopped when it is full or at its minimum, and what the plan does next. With a single battery, its line shows only when it adds something. Under it you only see the status rows with something to say; the rest are in *All features*.
- **Two columns of cards on a laptop**: *Batteries*, *Car* and *Control* no longer leave half of the screen empty. Cards you resized keep their size.
- **Modes left on are easier to notice**: *Manual Mode* is amber in the system status, and *Vacation Mode* and *Off-grid Meter Mode* have a row there while they are on.
- **Clearer figures in *Savings today***: each cost says whether you *paid* or *earned* that money, and a note says why the battery saving is not the difference between the costs.
- **The plan is higher up in *Overview***: *Daily operation* comes right after the system status, and *Savings today* fills the empty space under *Energy flow*.
- **Control starts with what you use most**: *Manual Mode* comes first and *Vacation Mode* has its own card next to it; the regulator settings, three-phase protection and off-grid come last. If you moved your cards, your order stays and the new card goes at the end.
- **Unplugged car on a phone**: it takes one line in the system status instead of an empty ring.
- **The dashboard remembers the tab**: reloading keeps you where you were, and you can link to a tab, for example `/omnibattery#control`.
- **Screen readers and keyboard**: every control has a name and every switch says if it is on. The *Daily operation* chart is one Tab stop instead of 192; move inside with the arrows.
- **Lighter house images**: about 0.5 MB instead of 7 MB.
- **Fonts included**: the dashboard no longer asks Google for its fonts, so it looks the same without internet.

### Fixed

- **False alarms in *PD Control Quality***: *Oscillating* and *Sluggish* now need 3 minutes in a row, and *Oscillating* an average error of 100 W. A hob or a kettle, and a battery that waits because of the direction hysteresis or the minimum power, no longer count as bad tuning.
- **Daily operation line colours**: the lines of the chart now keep the colour of their legend over the coloured blocks.
- **Grid colour in *Power***: purple, like in the energy charts. Blue is the battery discharge.
- **Force Mode in your language**: the dashboard showed *None*, *Charge* and *Discharge* in English.
- **Command delay on its own**: with the *No PD* switch disabled in Home Assistant, *Control* no longer shows its card with only the delay.
- **Numbers in *Control***: decimals and thousands are now written the way of your language, like in the rest of the dashboard.
- **Energy flow on a phone**: *self-sufficiency* no longer covers the battery's label.
- **Figures of *Savings today* on a phone**: they stay level when only some of their labels take two lines.
- **Light theme**: the green, blue, amber and red texts and the consumption line are now dark enough to read. Small grey texts have more contrast in both themes.

## [2.1.0b6] - 2026-12-26

### Added

- **Grid charging planned with the power each battery really holds** (#1021, PR#1040): after 3 grid charges, a battery that charges at least 10 % below its configured power, because of the cold or its temperature limit, gets the extra time it needs in the plan. `learned_charge_power` in *Predictive Charging Active* shows the power per battery. Thanks to @anorakophobia and @cmseasy.
- **Marstek Venus E Max** (D#1076): choose *E Max* as the battery model to charge and discharge at up to 3600 W. It works like the Venus E v3. Thanks to @daniellieuw, who confirmed 3600 W on a real battery.

### Changed

- ***Re-evaluate now* shows that it is working**: the button in the dashboard spins until the re-evaluation ends and, with Dynamic Pricing, a short message says *No new plan* when the hours of the plan stay the same.
- **When the plan was last checked** (D#1105): with Dynamic Pricing, the *Daily operation* card shows the time, the plan notification says when that plan was calculated, and `evaluation_time` in *Predictive Charging Active* is now there even when the plan has no charge. Thanks to @tomtom1204.

### Fixed

- **Battery left out for 5 minutes after *Manual Mode***: a battery that takes several seconds to start, such as the Zendure, could be marked as non-responsive when *Manual Mode* was turned off, or when *None* and then the same direction were chosen inside it. It now gets the normal time to start.
- **SolarFlow 2400 Pro relay at min SOC, second part** (#1087): a small dip in the sun no longer stops and restarts the panel power passed to the house. It now starts from about 45 W of sun.
- **Three-phase protection no longer says *Active* when it protects nothing** (#1101): with the switch on but no phase set up, or no battery assigned to a phase that is, *Three-Phase Protection Status* now says *Not configured*. Thanks to @stefanduiker88.
- **AlphaESS SMILE-G3 voltages and currents** (#1094): *Battery Voltage* and both cutoff voltages no longer read 10 times too high, *Battery Current* and both BMS current limits no longer read 10 times too low, and a negative *Grid Current* no longer shows as about 6550 A. Thanks to @stefanduiker88.
- **AlphaESS shown as discharging while idle** (#1102): *Inverter State* now says *Standby* when the battery is at 0 W, even if the inverter still reports some AC power. Thanks to @stefanduiker88.
- **A battery could keep its last power order after a reload or removal**: when its last reading had just failed, Omnibattery skipped the final stop. It now tries it once, for up to 10 seconds, and says in the log if the battery did not confirm.
- **Marstek charge no longer jumps between 200 W and full power near 100%** (#1100): once *100% Charge Voltage Taper* slows the charge down, it stays at 200 W until the cell drops below 3.38 V, instead of 3.44 V. The last few percent can take longer. Thanks to @Floriszz.
- **Excluded devices named after their entity ID** (D#636): after a Home Assistant restart, a device whose sensor loaded later than Omnibattery showed its entity ID instead of its name. Thanks to @Floriszz.

## [2.1.0b5] - 2026-12-23

### Added

- **`omnibattery.set_extra_consumption` action**: tell Omnibattery that one day will use more than usual, for example when guests are coming: the date, the additional kWh and, if you know them, the hours. The charging plan is recalculated with it; the learned consumption keeps using the real one.
- **Grid sale has its own color in *Daily Operation*** (#702): the quarters in which battery energy is sold on purpose (*High-Price Sale*, *Smart Pre-Discharge*) are orange, both planned and measured.
- **Add a battery** (#677): *Configure → Batteries → Add a battery* asks only for the new one and leaves the configured ones as they are.
- **EV charger energy in *Energy today*** (#688): a new row under Home, with its own daily sensor, shows how many kWh the EV charger used today.
- **Time left while charging** (#596): each battery's card says how long until it reaches its *Maximum SOC*, or 100% during a weekly full charge, at the current charging power. The car's card says it too, until its target.
- **The status says when temperature limits the power** (#444): the integration status in the dashboard adds *Limited by temperature* while the temperature limit is really holding back a battery.

### Fixed

- **Home percentage renamed to self-sufficiency** (#582): the figure in the energy-flow diagram is the share of the consumption not bought from the grid, so it no longer says self-consumption.
- **Anker handed back to its app** (#1085): turning on *Read-only*, or disabling or removing Omnibattery, now takes the battery out of *Third-Party Control* and leaves it in *Self Consumption*. Before, the Anker app stayed locked.
- **Home Assistant warning with a read-only battery** (#1085): turning on *Read-only* no longer logs that Omnibattery uses a function Home Assistant removes in 2027.8.
- **Tomorrow compared with its own average price** (PR#1091): the automatic discharge threshold used today's average for the hours of tomorrow too, so the plan could buy too much, too little or at a worse hour. Also in *Smart Pre-Discharge*. Thanks to @Arnoudd.

## [2.1.0b4] - 2026-12-23

### Added

- **Read-only battery** (#1085): a new *Read-only* switch on each battery's card, also a tick in the setup form, for every brand. Omnibattery shows the battery and counts it in the home consumption, but never sends it a command: its own app or integration keeps running it.
- **Dashboard accent color**: the palette button at the top switches between green, turquoise, blue, purple, pink and orange. The choice is saved in each browser; charge, discharge, solar and grid colors do not change.
- **Measured efficiency per power level in the diagnostics download**: for the Marstek Venus (also through ESPHome), Zendure, AlphaESS, Indevolt, APsystems EZHI, Hoymiles and Anker with solar panels, how much is lost at each charge and discharge power, collected from normal use. Values that cannot be true are marked. Nothing in the control uses it yet.
- **Response times in the diagnostics download**: how long each battery takes to start, to reverse and to reach a new power, collected from normal use. Nothing in the control uses it yet.
- **Battery readings in the diagnostics download**: SOC, cell voltages, power and the rest of the last known values, next to the time each one was read. Serial numbers, MAC, IP and WiFi name are hidden.
- **Long status text scrolls in the dashboard**: a system status badge whose text does not fit moves it from side to side instead of cutting it off.

### Fixed

- ***Charge priority with observed batteries* no longer left as unavailable**: the selector is removed once no battery is only observed, and comes back with its value when one is again.
- **Smaller import spikes when a slow battery starts charging next to another one**: the battery already charging keeps taking the surplus until the other one starts, and then hands over its share. A short import of 2-3 s at the hand-over remains.
- **Order no longer cut for a battery that has already started**: the start limit added in 2.1.0b3 could also lower the power of a running battery whose readings arrive late.
- **No "blocking call" warning at startup with an OCPP charger**: the OCPP library now loads without holding up Home Assistant.
- **SolarFlow 2400 Pro relay no longer clicks every few seconds at min SOC** (#1087): the panel power passed to the house stays steady instead of stepping down to 0 W and starting again.

## [2.1.0b3] - 2026-12-22

### Fixed

- **Single-phase car on a three-phase charger** (#1080, PR#1081): each car has its own *Phases* setting, and power and planned charging use the lower of car and charger. Thanks to @Arnoudd.
- **Battery no longer swings between 0 W and full discharge with a slow grid meter** (#1083): each meter reading now moves the discharge limit once, not every 2 s until the next one. Applies when Omnibattery controls every battery.
- **No brief charge or discharge against the meter** (#633): with discharge blocked, a load switching off no longer starts a charge while the house imports; with charge blocked, a surplus dropping no longer starts a discharge while it exports.
- **No import or export spike from a battery slow to start**: while a battery such as the Zendure 2400 AC+ takes its 10-18 s to start, the order no longer grows past what the house needs.
- **No rejected stop or resume on a Zaptec** (#1077): a power reading from before a pause no longer triggers a second stop, and a car already charging gets no resume.

## [2.1.0b2] - 2026-12-20

### Added

- **Directional battery energy and power sensors for Home Assistant's Energy dashboard**: eight cumulative kWh and live W system sensors split battery flows into grid-to-battery, solar-to-battery, battery-to-home, and battery-to-grid (#994). Optional: the existing charge and discharge sensors keep working. The new ones start at 0, and the Energy dashboard only shows the sensors configured now, so after replacing the old ones earlier days show no battery data; put the old ones back to see it again. Do not use both at once, or energy is counted twice. No solar connected to the battery is needed: the split comes from the grid meter and battery power. Solar connected directly to the battery reads low in solar-to-battery.
- **EnerPrice as export price provider**: pick it for the export curve with its Export price for external integrations sensor (EnerPrice 2.7.10 or later) (#1073).
- **evcc's own charging plan** (#976): with ha-evcc's plan end, the planned load copies evcc's slots instead of estimating them; see the new *evcc* docs page.
- **No-response battery shown on its card, with a retry button**: the battery card shows a *No response* chip with the minutes left while the battery is left out, and a *Retry* button next to it that puts it back at once. Also a `reset_non_responsive` button entity per controlled battery.

### Fixed

- **No discharge between two grid charges at the same price** (#1075): a charging slot that reaches its target before it ends now keeps the battery for the rest of that slot instead of covering the house until the next one starts.
- **Contracted power during a grid charge**: when stopping the charge is not enough, the battery now discharges the excess from 50 W over the limit (it took 200 W with the peak shaving reserve off), and a grid meter slower than 2 s no longer keeps that protection from starting.
- **EV charger paused and resumed in a quarter planned at the minimum current** (#1077): with the mains above the charger's nominal voltage, Cheapest hours and the departure guarantee now keep the planned current.
- **EV charger waits 60 s before resuming a charge it paused** (#1077): in every mode, so a car is never stopped and started in quick succession; the status shows *Waiting before resuming*. Pauses still happen at once.
- **No rejected stop for an EV charger that is not charging**: a charge switch that already reads off gets no new stop while the car draws nothing. Zaptec rejected it, and five rejections in a row raised the *charger commands failing* Repair.

## [2.1.0b1] - 2026-12-15

### Added

- **Use without batteries, for the EV charger**: the number of batteries can be 0, in the setup wizard and in Options → Batteries. The integration then keeps the grid meter, the prices (Dynamic Pricing providers only, the fixed tariff included) and the charger: Solar from the meter's export, Cheapest hours, Fast and Scheduled under the maximum grid import. No battery entities, plan, notices or panel parts are created. Going from batteries to 0 removes them and switches the battery features off.
- **Fixed tariff by time bands price provider**: Dynamic Pricing for contracts with fixed prices by time of day (day/night, Economy 7, Octopus Go, dal/normaal, Italy's F1/F2/F3), with no price sensor. Type up to four bands with their days and price, plus the price of the rest of the day, in Home Assistant's currency; the surplus price and the Workday entity (holidays priced as Sundays) are optional. The Time Slot screen points to it.
- **Grid-forming battery charges first in off-grid meter mode**: Options → Sensors → *Grid-forming battery*. While the off-grid switch is on, the other batteries only take the surplus it leaves and only discharge while it carries the house; new sensor *Off-grid Solar Ceiling* to copy to an external solar limiter.
- **EnerPrice (Netherlands) import-price provider** (PR#1042): added directly in the Dynamic Pricing selector, reusing the ENTSO-e format. Thanks to @LenFaki.
- **Planned load of an excluded device** (#976, #620, #653): a device that picks its own cheapest hours, such as a car charged by evcc, can give the time it plans to be done and its maximum charging power. Predictive charging estimates when it will draw, keeps that share of the grid import limit free in those quarter hours, charges the battery around them, re-plans when the device's plan moves and draws it on the daily chart. A device allowed to use solar surplus takes the forecast sun first, and only the rest is kept free from the grid.
- **EV charger coordinated with the batteries** (beta, control off by default): Options → EV chargers adds one wallbox, through the entities of its own integration or Omnibattery's built-in OCPP 1.6J server (`ws://<HA>:9000/<id>`). Modes Off, Fast, Solar, Solar + minimum, Cheapest hours (to a kWh or SOC target by the departure time, under a maximum price) and Scheduled; surplus priority car first, battery first or battery up to X %. A discharging battery never counts as solar for the car, the battery only feeds the car when allowed and above a house reserve, the car is cut first at the import and phase limits, its energy stays out of the learned consumption, and its booked hours take import room from the battery's grid charge. Up to 3 cars per charger (EV chargers → Cars), each with its name, SOC sensor, battery capacity, SOC target and a 'connected' sensor: a car's SOC counts only while the charger and that car both say it is plugged in; with none or several, the charge runs on the kWh target alone, and **Car on the charger** on the card names the car by hand until it is unplugged. New Car tab in the panel; System status on the main tab shows the car next to the batteries, in the same design: the SOC ring of the car on the charger (empty with no car plugged in), its charging power and bar.
- **Ko-fi link in the panel**: a small grey coffee cup, top right on a computer and at the end of each tab on a phone.
- **Charge priority between an observed battery and the controlled ones**: new *Charge priority with observed batteries* selector (Priority between batteries card), shown when a battery Omnibattery only reads sits next to ones it controls: no priority (default, as before), observed first, controlled first, or lowest state of charge first. Charging only.
- **Discharge last**: selector in the Priority between batteries card naming one battery that discharges after the others, joining only when they are near their limit; with Charge priority on it too, a backup battery charges first and discharges last.
- **Dyness AquaVolt driver** (#1061): local Modbus TCP through an RS485 gateway on the battery's EMS port. Automatic control with software SOC limits. Not yet verified on hardware.

### Changed

- **Panel shows the Omnibattery logo** in the top bar instead of the letter O.
- **Mixed fleet card renamed Priority between batteries, and hidden when it has nothing to decide**: it now says whom it is for, and it only appears when the batteries differ in brand, model or power, or one of its settings is off its default. The entities are unchanged.
- **Zonneplan export prices read in one pass** (#1057, PR#1058): the forecast is parsed once per update, and a missing or empty Zonneplan sensor reports the same price status as Nord Pool. Thanks to @TvdBrink.
- **Price sensor error names what Zonneplan needs**: an unsupported sensor now says to pick a Zonneplan tariff sensor with a `forecast` list.
- **Zendure full standby enabled for all models** (#633): PV-equipped models now enter full standby (`smartMode=0`) after 15 minutes idle too, waking their MPPT on their own at dawn.
- **Notification switches split by case**: nine switches instead of four. New ones: Plan Warnings (waiting for prices, no slots, safe mode, postponed), Slot Confirmed, Predictive Charging Off, Weekly Full Charge and EV Charging Plan. *Notifications: Execution* is now *Charging Started* and *Notifications: Modes* is now *Manual Mode*, with the same entity ids. Each new switch starts with the value of the one it was split from.
- **EV charging plan notification like the battery plan's**: a table of hours, price, energy and cost with a total, in the language of Home Assistant, and why a target cannot be reached.
- **Battery saving booked when the energy is used** (#1043): a charge no longer lowers the day; a discharge books its value minus what that energy cost to store. `in_battery` on *Total Battery Savings* shows what is still inside.
- **Re-plans from an excluded device's solar claim**: the limit of 4 a day is gone. After one, the next waits 15 minutes, then 30, then an hour while they keep coming; a claim that shrinks always waits 15 minutes.
- **A battery that regulates on its own goes to Manual while the car charges**: a battery with an operating-mode entity no longer feeds the managed charger's car, unless *Battery can feed the car* is on. Its status reads *NOM suspended: car charging*.
- **Battery and Car cards can be arranged like the Control cards**: the Batteries and Car tabs have the same Arrange mode (drag a card to move it, its corner to resize it) and padlock, saved per browser for each tab. A card starts 4 grid columns wide; in a narrow card the controls go under their labels.

### Fixed

- **Zonneplan Nexus works on firmware without the RC timeout register** (#1050): setpoints no longer fail; a warning says commands then have no inverter-side expiry. Thanks to @TjappieW.
- **Weekly Full Charge status resets on a change of day** (PR#1059): a skipped or completed run returns to `idle` at once, and a restart that same day no longer skips the new day's charge. Thanks to @anorakophobia.
- **Weekly Full Charge status sensor always created** (PR#1053): exists whether the feature was on or off at startup and reflects the live switch (`disabled` / `idle`). Thanks to @anorakophobia.
- **Weekly Full Charge shares power to 100 % across all batteries** (PR#1049): a battery already at its Maximum SOC now keeps its share of charge instead of getting 0 W until the others catch up. Thanks to @anorakophobia.
- **Hourly Net Balance no longer discharges the battery for an excluded device**: the device's grid import was exported back within the hour, so the battery fed a load it was told to leave alone. Import by the rest of the home is still corrected.
- **No charge or discharge pulse when an excluded device switches** (#1048): a device power sensor that updates just after the grid sensor, such as a template built from it, is no longer read at its old value; one polled more slowly than the meter can still cause a pulse. Thanks to @cperer.
- **Venus E v3 counts charge through its backup port**: a grid former charging from its island was missing from Total and daily Charging Energy (the firmware counter skips that port); the integration now adds it, as it already did for backup discharge. Counts from the update on.
- **Off-grid Meter Mode means no grid**: the off-grid meter no longer books grid import, export, savings or grid at min SOC; Predictive Charging (with Smart Pre-discharge) and Net Balance pause while it is on; power through a battery's backup port counts as battery power on the panel and the system power sensors.
- **EV charger: Omnibattery no longer stops once the departure-time entity loads**: that platform hid the time type the control loop uses, so every cycle failed and setup failed after a restart.
- **Hoymiles power limits follow the S-Miles output setting** (#1062): no longer stuck at the value seen at setup. Thanks to @melmager.
- **Below the Peak Shaving SOC threshold, the daily chart stays flat** (#1067): after sunrise it ran the battery down to the minimum SOC, and the plan counted that reserve as energy for normal load. Thanks to @EDplusED.
- **Venus E v3 BMS dropouts and energy counter glitches filtered** (PR#1066): while the BMS stops answering, its zeroed SOC, voltages and capacity keep their last value for up to 5 minutes; energy counters drop impossible readings (negative, huge or a sudden jump) and accept a real reset after three matching reads. Thanks to @taurgis.

## [2.0.1] - 2026-12-13

### Added

- **Zendure SolarFlow 800 Pro 2 supported** (#995): it works with the existing Zendure driver, with the 800 Pro limits (1,000 W charge, 800 W discharge). Thanks to @casperb71.
- **Marstek Venus E v3: individual cell voltages** (#1013): Cell 1–16 Voltage entities for pack 1, disabled by default and read only when enabled. Thanks to @herc6.
- **Hoymiles HiBattery 4020: a paired system charges and discharges up to 5,000 W** (#1024): the master's published limit is used above 2,500 W, with charge following the output power set in the S-Miles app. An existing battery keeps its limit until Max Charge Power and Max Discharge Power are raised. Thanks to @tomtom1204.
- **EnerPrice (Netherlands) documented as a Dynamic Pricing source** (PR#1034): it works with the ENTSO-e type, without an ENTSO-e account. Thanks to @LenFaki.

### Fixed

- **Anker: Lifetime Efficiency is measured at the AC port** (#706, #1010): it no longer shows the battery-side counters (Max AC, XE AC) or a fixed 100 % (models with their own solar), and reads unknown until enough energy has been measured. Max AC and XE AC read AC Power, which does not see the standby draw. The measurement starts over after the update. Thanks to @Rene-63 and @hans-2022.
- **Lifetime Efficiency no longer reads 100 % from a few watt-hours** (#1020): on batteries with their own solar, a charge or discharge leg counts only after 1 kWh and if it is at most 100 %; until then the other leg stands in. Thanks to @adonix31.
- **Hoymiles: the Max Charge/Discharge Power entities can raise the limit** (#1017): a battery set up with a lower limit kept charging and discharging at that value after the entities were raised. Thanks to @hbl2bk.
- **Peak Shaving below the SOC threshold stops a battery that is still discharging** (#1030): a battery still discharging when the status turned to Conserving Capacity could be left running; the stop is now repeated until it takes, and a short solar surplus can no longer start a discharge there. Thanks to @Haf-Linger.
- **APsystems EZHI: a slow start no longer excludes the battery** (PR#1026): the driver declares the inverter's ~140 s start-up from idle, so a charge or discharge is not judged before it begins. Thanks to @funonwheels.
- **No "No battery coordinators with valid data" error while every battery is in Manual Control** (#1031): it repeated on every predictive charging evaluation. Thanks to @duffers11.
- **Dynamic Pricing without solar panels: the plan no longer stops at tomorrow's solar noon** (#1038): with no solar forecast sensor, no measured production and at least 7 days of learned home consumption, a plan made after tomorrow's prices are published runs to their end and also buys for tomorrow's evening peak. Thanks to @cperer.
- **Other battery via Home Assistant entities: swapping an energy counter for a much larger one no longer adds the difference to today's energy** (#621): a daily counter replaced by the lifetime one booked the whole lifetime value as charged or discharged that day. A single step above twice the battery's capacity is now ignored. Thanks to @Passerati.
- **Export price help corrected** (#1043): with no export price the Dynamic Pricing plan values export at 0, not at the import price as the help said. With net metering, pick your import sensor as the export source too (not possible with Tibber or the official Nord Pool integration).

## [2.0.0] - 2026-12-07

> [!WARNING]
> **Read before upgrading: you may have to change things**
> - **Peak Shaving Limit is gone** (#506): **Max contracted power** is now **Maximum Grid Import** (same entity), always on (500 W minimum) and it also caps grid charging. On upgrade it takes the lower of the two values if Peak Shaving was on: **check it**. A "peaks only" setup (limit below the contracted power, #523, #843) must now set the cap itself to that value. **Re-import the Peak Shaving Limit Sync blueprint.**
> - **Removed entities, update automations, scripts and dashboards that use them**: Peak Shaving Limit, Discharge Reserve (switch) and Discharge Reserve Minimum Saving (#888), Backup Offgrid Threshold (#660), Peak Shaving for Excluded Devices (#949). `number.omnibattery_predictive_safety_margin_kwh` is now `number.omnibattery_predictive_safety_margin_pct` (#828): a stored 0 stays 0 %, any other value gives way to the learned margin.
> - **SOC levels have a new minimum**: see the breaking change below.
> - **Notifications**: titles now read "Area: state"; automations that match the old English titles must be updated (IDs do not change, so the blueprints keep working). The plan notification folds its table in `<details>`/`<summary>` tags: **update the Telegram blueprint**.
> - **Predictive Charging attributes in Dynamic Pricing**: `decision_reason` says what the plan buys, and the deadline and shortfall attributes are empty (see Changed). Automations reading them must be updated.
> - **Backup port** (#660, #540): a load on it no longer takes the battery out of automatic control. To run the whole house from the backup port, turn on the battery's **Manual Control**.
> - **No way back to 1.6.x without a backup**: the configuration is migrated (version 16 → 22) and 1.6.x cannot load it. Make a Home Assistant backup first.

> [!IMPORTANT]
> **The battery will behave differently**
> - **Above Maximum Grid Import the battery discharges** even when price control, the plan, a no-discharge time slot, a weekly charge hold or an EV charger pause would keep it idle (#506).
> - **Dynamic Pricing has a new planner**: charge, hold, sale, negative-price charge, pre-discharge and charge delay are decided in one plan; expect different slots than in 1.6.
> - **Dynamic Pricing holds the battery for dearer hours, for everyone** (#888): no switch any more.
> - **Minimum Arbitrage Margin at 0 now means "losses only"** (#858): a slot is charged only if it pays for the round-trip losses, so expect fewer charges.
> - **Guaranteed Minimum SOC is a level to have at sunrise** (#1001): without a Charge Price Ceiling the missing energy is bought in the cheapest hours before the sun, not at once at any price.
> - **Belgium: Grid Import 15-min Window is on by default** (#506): the cap limits each quarter's mean import, not the instant power.
> - **Time Slot with several windows** charges for the load up to the next window, not up to midnight (#611).
> - **Weekly Full Charge skips a battery that was full in the last 3 days**.
> - **Zendure AC models go to full standby after 15 minutes idle** (#633).
> - **An excluded device's activity sensor must read an exact word** (#975): *on*, *Charging*, *Cargando*, *Laden*...; anything else, like *Charging (solar)*, reads as not charging.

### ⚠️ Breaking Change — SOC levels start 5 points above the batteries' minimum SOC

Guaranteed Minimum SOC, Peak Shaving SOC Threshold and Charge Delay SOC Setpoint no longer start at a fixed 20, 20 and 12 %: their minimum is now the highest minimum SOC set on your batteries plus 5 points. Guaranteed Minimum SOC and Charge Delay SOC Setpoint now move in 1 % steps.

**Check your automations and scripts.** One that sets these levels below the new minimum now fails with an "outside valid range" error, and the level keeps its previous value. A value already stored below the minimum keeps working until you change it.

### Added

- ⚠️ **15-minute window for the grid import cap** (#506): with **Grid Import 15-min Window** on (default in Belgium), Maximum Grid Import limits each local quarter's mean import, as capacity tariffs bill it, measured from your grid sensor (it must be the billing meter); a short spike passes while the quarter has budget left. **Peak Shaving Active** shows `window_valid`, `window_import_kwh` and `window_cap_w`.
- **AlphaESS SMILE / Zinvolt driver** (PR#1003): local Modbus TCP control, including Zinvolt-branded units, without the vendor cloud. Thanks to @bochelork.
- **APsystems EZHI driver** (PR#936): over the EZHI's local HTTP API (enable Local Mode in the AP EasyPower app). Thanks to @funonwheels.
- **Anker SOLIX Solarbank Max** (PR#952): the DC-coupled Max with PV input is recognised and gets its solar power sensor; it used to show up as a Max AC. Thanks to @funonwheels.
- **Zonneplan Nexus (Solis) driver** (PR#1004): local Modbus TCP control of the Solis S6-EH3P10K-H-ZP inside the Nexus; the Zonneplan dongle must be physically removed. Thanks to @Arnoudd.
- **Read-only batteries through Home Assistant entities** (#823, PR#915): new brand *Other battery via Home Assistant entities*, for a battery another integration already reports. Its power counts in the home consumption and its SOC and capacity in the system totals; Omnibattery never commands it and leaves it out of the plans and the savings, and the other batteries charge from the real sun only, not from its discharge. It cannot be paused, so it may discharge into a grid charge of the others. Thanks to @benediktarnold and @michailVS22.
- **NOM / Manual for a battery that regulates on its own**: give a read-only battery an operating mode entity and it gets an **Operating Mode** select; NOM covers the house first and Omnibattery the rest, and it rests during grid charges and while an excluded device runs. Starts in Manual.
- **Tarifa 2.0TD (Spain) price provider**: Dynamic Pricing for fixed three-period contracts with no price sensor; enter the punta, llano and valle prices and, optionally, the surplus price. Install Home Assistant's Workday integration (country Spain, no province, *Viernes Santo* removed) so national holidays count as valle.
- **Cost of the day with and without the battery**: with a price source, a *Savings today* card in the Overview (in place of *SOC · today*) shows what the day cost, what it would have cost with no battery and with no panels, and what each saved, by day and by calendar month; with a solar production sensor, also what they saved together. With Hourly Net Balance on, each hour is settled on its net energy. A negative battery saving says when stored sun is the reason. Not a bill.
- **Weekly Full Charge says whether today's sun can reach 100 %** (#876): its sensor carries `solar_sufficient` with the kWh still needed and the net solar left; with Predictive Charging off, a notification warns once when the sun falls short, and the new **Weekly Full Charge Grid Boost** blueprint can then charge from the grid until the run ends.
- **Remove a single special device** (#975): each device's form in the options has a *Remove this device* switch. Thanks to @bertsmelik.
- **Temperature Charge Limit Status**: new entity and card row, on while a battery's charge power is throttled by temperature (PR#924). Thanks to @anorakophobia.
- **Status per excluded device**: new entity and card row saying what Omnibattery does with each excluded device (PR#927). Thanks to @anorakophobia.

### Changed

- ⚠️ **Dynamic Pricing: one planner decides it all**: grid charge, holds, High-Price Sale (*surplus + arbitrage*, with export prices), negative-price charge, Smart Pre-Discharge (with an export price sensor), Surplus Price Hold and Charge Delay. It weighs each slot's price against what the stored energy saves later, with the round-trip losses both ways, books exactly what the batteries stop at, sizes each slot by what fits when it starts, and runs in the background. On a Weekly Full Charge day it reaches 100 % once by the window's end at the lowest cost.
- ⚠️ **Dynamic Pricing holds the battery when using it later is cheaper** (#888): a normal decision of the plan, for everyone (each new hold costs the planner 1 c, so it does not flip). The Discharge Reserve switch and its minimum saving are gone; Discharge Reserve Status shows the plan's hold, and the ones still ahead in `upcoming_holds`.
- ⚠️ **The round-trip losses always count** (#858): with **Minimum Arbitrage Margin** at 0 or empty (the default), a slot is charged only when the energy is worth more later than it costs now after the losses; a margin above 0 adds profit on top. Weekly Full Charge, Guaranteed Minimum SOC and slots at or below 0 are not affected.
- **Guaranteed Minimum SOC is a level to have at sunrise** (#1001, #957, #834): without a Charge Price Ceiling the plan buys what is missing in the cheapest hours before the sun and no longer holds the battery at it all night; with a ceiling it discharges under the floor in hours dearer than buying that energy back at the ceiling. A battery below it no longer loses it in the evening plan. Thanks to @MichielVM88 and @trolli-ch.
- **Fewer charger stops** (#899, #571, #858): each grid charge start costs the planner 1 c (never shown in the cost) and slots at one price are booked back to back, so a charge runs in one block; on nine days of real 15-minute prices, 4.4 starts per plan down to 1.7.
- **Re-plans follow the battery, not every 5 points**: the SOC-drop re-evaluation fires when the SOC falls 3 points below what the plan projected (it could re-plan 18 times in an evening), and 3 points above re-plan too, at most hourly and never during a charge slot. The late-day re-evaluation rebuilds the plan like every other one (#409, #472); its own notification and 0.3 kWh minimum are gone.
- ⚠️ **One grid import cap, all day, above price and schedule** (#506, #483): **Maximum Grid Import** applies at any SOC, with or without Peak Shaving. Grid charging stays under it (a manual charge too, except on a Marstek driven by its own registers), and above it the battery discharges even while price control, a hold of the plan, a no-discharge time slot, a weekly charge hold or an EV charger pause would keep it idle; minimum SOC, temperature, an offline battery, phase limits, **Allow Discharge** and the Smart Pre-Discharge reserve still win. Peak Shaving keeps its switch and SOC threshold as a reserve for the load above the cap. **Peak Shaving Active** gains `grid_import_cap_active`, `cap_requested_w` and `cap_delivered_w`, and a warning is logged when the meter stays above the cap for 30 s. The **Peak Shaving Limit Sync** blueprint writes into Maximum Grid Import, never below a minimum peak (2500 W by default).
- **Excluded devices always count against Maximum Grid Import** (#949): the *Peak Shaving for Excluded Devices* switch is gone; with Peak Shaving on, a planned grid charge counts them too. Thanks to @Wimpie-ccc.
- ⚠️ **Backup Function no longer takes a battery out of automatic control** (#660, #540), on any brand; Backup Offgrid Threshold is removed. Only a Huawei inverter that reports going off-grid is still left out during the outage.
- ⚠️ **Solar Forecast Safety Margin is a % of the forecast sun, learned from its misses** (#828): 0–50 %; with no value set it follows the 80th percentile of how far the day's first forecast fell short over the last 7 usable days (10 % until there are 7, first looked for in the Recorder). A set value stays; "Use measured" in the panel goes back to the learned one. Each day gives up its own margin, and High-Price Sale's own kWh cushion is gone. The room kept before negative-price hours uses the set value or 10 %, never the learned one.
- ⚠️ **Time Slot plans up to the next cheap window** (#611): with several windows, a window's charge covers the load until the next one starts, never past the next sunrise, counting only the sun expected before then. A single window keeps the midnight horizon.
- **Real-Time Price plans up to sunrise**: a cheap afternoon or evening period now also covers the night.
- **Predictive charging on a new install assumes a daily use of 80 % of the fleet's capacity** until a week of consumption has been learned (it was 5 kWh whatever the home).
- **Changing a battery's max charge power re-plans** (#978): grid-charge slots are sized with the new limit at once.
- **Dynamic Pricing setup in two screens**: the import and (optional) export price providers first, then only what they need; the Zonneplan export bonus shows only for a Zonneplan export curve.
- **Predictive Charging status attributes follow the plan in Dynamic Pricing**: `decision_reason` says what the plan buys and why (e.g. *Plan: 1.70 kWh from the grid (ok)*); `deadline_required_kwh`, `flexible_required_kwh`, `deadline_shortfall_kwh`, `total_shortfall_kwh` and `energy_deadlines` are empty; what the plan buys is `planned_grid_charge_kwh`.
- **Integration Status shows the sale into a price peak**: *Selling to Grid at High Price* (`high_price_discharge`) instead of *Discharging*.
- **Notifications by category, in Home Assistant's language**: **Charge plan** (the old Predictive Charging Notifications switch, now only for plans with a charge), **Plan info**, **Execution** and **Modes** switches in a new Notifications card in the Control tab; alarms, faults and cell alerts cannot be muted. Titles read "Area: state" (e.g. *Manual Mode: active*). Languages: en, es, ca, de, fr, nl.
- **The plan notification is easier to read** (#971, #690, #1002): charges, holds and the hours the battery is empty in one table in time order, folded under *Plan by slot*, with icons, a cost column and a total; battery, sun, house, sales, room for the sun and power limits in tables, with a column per day when the plan reaches tomorrow; an estimate of what the plan saves; "Min SOC floor" in the title when the floor booked a charge. It is sent again only when the plan changes. Thanks to @vdiele and @hans-2022.
- **Daily Operation draws the Dynamic Pricing plan itself** (#1002, PR#964): the plan's battery level and charges, quarter by quarter up to its last price, from the live SOC. Dotted *Solar with margin* and *SOC with solar margin* lines show the sun the plan counts on, a grid charge the plain forecast would not need is hatched *Grid charge if the sun falls short*, a planned sale counts in *Energy from battery*, and the hours the plan holds the battery are hatched *Battery held in reserve*. Thanks to @anorakophobia and @hans-2022.
- ⚠️ **Weekly Full Charge skips a battery that was full in the last 3 days**: the others still charge to 100 %; when every battery was full the sensor reads *Skipped*.
- **Zendure AC models go to full standby after 15 minutes idle** (#633), as the Gielz zenSDK package does to cut the inverter's idle draw; the next charge or discharge wakes it. Thanks to @kastanjepoffer.
- **Round-Trip Efficiency shows the measured value in use**, tagged "measured", until you set one; "Use measured" or `omnibattery.use_measured_round_trip_efficiency` goes back to it (PR#926). Thanks to @anorakophobia.
- **Entity names follow the panel's labels** (PR#925): e.g. Charge Price Ceiling (was Max Price Threshold (Charge)); entity IDs do not change. Thanks to @anorakophobia.
- **Panel: settings grouped per feature and per device**, every tooltip states its default, and clearer tooltips (PR#925). Thanks to @anorakophobia.
- **Control tab is a free canvas**: each card takes whole grid columns and rows and sits right under the card above it; in Arrange mode, drag a card to move it and its corner to resize it. Replaces the Columns/Rows grid.
- **Battery brands in alphabetical order** in the setup wizard and the docs, with "Other battery via Home Assistant entities" last.
- **Smaller Home Assistant database** (#990): the status, three-phase protection, consumption profile, home consumption and other diagnostic sensors no longer store their fast-changing attributes in the history; states and live attributes are unchanged. Thanks to @Nieass.
- **Target Grid Power help warns about grid charging** (#875): a positive value charges from the grid at any price, and the Charge Price Ceiling doesn't limit it.
- **Less work per control cycle**: the planner is about 2.5 times faster, the price sensor is parsed once per horizon until the prices or the quarter change, Real-Time Price reuses its decision while nothing it reads moves, and the per-cycle predictive log lines are DEBUG.
- **Works without solar panels, now in the docs**: the battery charges in cheap hours and covers the home in expensive ones.

### Fixed

- **The plan respects the system discharge power limit** (#1005): with the system limit below the batteries' sum, the plan, High-Price Sale and Smart Pre-Discharge counted on the full sum and bought too much from the grid. Thanks to @aljenk.
- **Zonneplan: the sun bonus pays battery export too** (#326, #997, PR#986), worked out on bare EPEX; from 1 January 2027 export is valued at bare EPEX plus the bonus in daylight. Thanks to @TvdBrink, @devries104-rgb and @OggVorbis.
- **High-Price Sale no longer sells on its own right after a reload** (#1000), before the startup plan is ready. Thanks to @FutureCow.
- **Time Slot keeps what a weekly charge window bought** (#1006) instead of spending it in the same window; once the weekly charge completes, the window re-plans its usual floor.
- **Time Slot holds the energy for after the window from the moment it opens** (#938); Integration Status shows *Holding Energy for After the Cheap Slot*.
- **Predictive charging plans at the batteries' configured charge power** (#984): a battery warm or in its top-of-charge taper when the plan was made no longer shrinks later slots, and a full battery counts with the room it will have once drained. Thanks to @ssorgatem.
- **Grid charges no longer bought too early or undone** (#958): Net Balance counts what the plan buys, sells or holds towards the hour's target (new `deliberate_wh` attribute); equal-price hours charge at the end of the run; when the battery is ahead of the plan in the hour before a grid charge, the plan is rebuilt so the charge shrinks or is dropped. Thanks to @ssorgatem.
- **The *Predictive Charging: STARTED* notice no longer outlives its slot** (#955): it gives way to the plan whenever the slot ends, and shows the slot's energy (*Charging 0.10 kWh in this slot*) instead of the contracted power. Thanks to @ssorgatem.
- **A night charge for the morning before the sun is no longer dropped an hour before it starts** by a check that weighed the whole day's sun.
- **Dynamic Pricing: a night re-evaluation no longer drops the charge for the morning peak** (#834): back-to-back night slots pay the drain before the peak once, as a group. Thanks to @Varashi for the analysis and approach.
- **Dynamic Pricing: the plan sees tomorrow morning without a dated solar forecast** (#834): tomorrow's sun comes from a mature learned solar profile; without one, the plan runs to tomorrow's solar noon counting no sun.
- **Dynamic Pricing at midnight**: with tomorrow's prices already known the 00:05 plan also looks past tomorrow's sunrise, the new day is reset before any re-evaluation, the plan's holds no longer lapse from 00:00 to 00:05, and "Solar forecast · 00:05" is today's forecast only. Thanks to @anorakophobia.
- **Dynamic Pricing: a night charge no longer books more than the battery holds**, and a charge capped by the room or the charger no longer stops short.
- **Dynamic Pricing: a charge with sun in the same quarter is no longer judged dear**: the arbitrage margin counts only the energy bought from the grid.
- **Dynamic Pricing: an energy balance that looks sufficient no longer vetoes the plan** when the battery runs empty before sunrise.
- **Dynamic Pricing: the daily average price covers the whole day** (#569), so the automatic discharge threshold no longer moves with the evaluation time or a restart.
- **Predictive charging re-plans after three more changes**: the discharge price threshold, price-based discharge control and a fleet-wide No-Discharge Time Slot.
- **A failing charge planner is no longer silent** (#365, #678): it raises a Repair and logs the error once; the Repair clears itself when the planner works again.
- **A small solar forecast revision re-plans**: with dated periods, 0.1 kWh of movement in the rest of today and tomorrow re-plans, at most every 30 minutes (it took 1.5 kWh of today, at most 4 times a day).
- **A grid-charge slot no longer raises the import peak it regulates** (#683): it starts with the headroom the house leaves, waits for the meter before steering, hands over to peak shaving sooner and drops its minimum charge to 0 W while the grid is above the limit.
- **Peak Shaving: a "peaks only" threshold also holds a full battery** (#913, PR#916). Thanks to @Couponslegrand.
- **A Weekly Full Charge that can't reach 100 % no longer holds the battery** (#880, PR#973) while the house runs on the grid; it charges what it can and waits for the next run. Thanks to @syphernl.
- **Weekly Full Charge plans for a battery under the Temperature Charge Limit**, at the power the limit allows. Thanks to @anorakophobia.
- **Weekly Full Charge slots show `weekly_full`, not `deficit`** (PR#969), in `selected_hours` and the diagnostics. Thanks to @anorakophobia.
- **Weekly Full Charge: reserved slots no longer vanish** when Smart Pre-Discharge finds a curtailment risk window.
- **Plan card on a day the sun covers**: it says no grid charge is needed instead of *nothing can be stored now*.
- **Negative-price charging**: a moment with no battery available no longer drops the plan, and on a Weekly Full Charge day it plans to 100 %.
- **High-Price Sale (*Surplus only*) sells the part of the surplus the sun can refill** (#943) instead of nothing. Thanks to @TvdBrink.
- **High-Price Sale no longer sells energy the house needs before sunrise**: each hour gets only its own share of today's sun, and the sale reads the charge plan's solar projection, excluded devices and safety margin included.
- **Charge Delay, Surplus Hold and Smart Pre-Discharge read the house and the sun better**: the sun an excluded device takes no longer counts towards filling the battery, and the daytime and night load follow the learned profile.
- **Real-Time Price**: a load above the battery's discharge power no longer zeroes the planned charge (PR#845, thanks to @pocketware), the charge stops when the price threshold disappears, and it charges again later in the same cheap period.
- **Daily Operation**: a quarter is coloured only when its action moves at least 2.5 Wh, with no blank quarter inside a planned stretch (#853, PR#894); a past quarter with no measurement no longer shows the plan (#853); the house forecast no longer drops to 0 while the battery is held; it stops at the Peak Shaving SOC threshold (#941); a Time Slot window is drawn as the battery behaves in it; the solar forecast is drawn without the safety margin; *Until setpoint* marks only the quarters where the battery charges; and the Summary tab redraws the chart only when it changes. Thanks to @Sjoedzj and @Varashi.
- **Daily energy sensors no longer step back after a restart** (#956): the totals are saved when Home Assistant stops. **Consumption Profile Capture** no longer has a state class; its old statistics can be deleted in Developer Tools → Statistics. Thanks to @cmseasy.
- **"Today", prices and schedules follow Home Assistant's time zone** (#898, PR#932), not the host's. Thanks to @anorakophobia.
- **A switched-off Venus A or D no longer reloads the whole entry every ~50 s** (#934). Thanks to @vdiele and @anorakophobia.
- **No false "not delivering" Repair after a short write glitch** (#945). Thanks to @Misterzeh.
- **A battery tapering on cell voltage below 99 % is no longer marked non-responsive** (PR#871). Thanks to @anorakophobia.
- **A Repair raised before a restart is cleared once the fault is gone** (PR#851). Thanks to @sphings79.
- **Relay cooldown no longer loops on a small leftover load** (#909): it holds at most the power already flowing. Thanks to @jvanschie.
- **PD no longer stays idle while importing just above the Direction Hysteresis** (#849).
- **Manual battery control can be turned off with RS485 control off** (#895).
- **A battery under manual control or observed**: the others no longer feed its charge when the sun goes or an excluded device runs, Maximum Grid Import counts it, and its solar charging no longer makes them charge from the grid.
- **The options form keeps the limits set with the sliders** instead of reopening with old ones.
- **A battery that is not a Marstek no longer follows a stored Marstek version** (SOC decimals, DC PV input, balance cutoff, IP tracking, Time Slot slider range).
- **Excluded devices** (#975): the activity sensor reads the whole state (*Ready to Charge* counted as charging and held the battery all night), and emptying a sensor in the options no longer puts the old one back. Thanks to @bertsmelik.
- **Removing an excluded device no longer leaves orphaned entities behind** (PR#927). Thanks to @anorakophobia.
- **Zendure 4000 Mix Pro MPPT inputs count as solar** (#942). Thanks to @xzaz.
- **Zendure 3000/4000 Mix AC+: PV on the PV-IN AC port counts as solar** (#529), with `pvacSwitch` on. If your Solar Production sensor already includes that inverter, take it out or it counts twice.
- **Zendure: the charge no longer stops at mid SOC because of one high cell** (#884): a Zendure's own BMS decides the top.
- **Zendure: grid charging works with a load on the off-grid port** (#882). Thanks to @gew55.
- **Zendure status LEDs stay on**: Omnibattery re-asserts them every 20 minutes.
- **A SolarFlow 2400 Pro at its minimum SOC gives its panels to the house** (#848) instead of charging from them while the house imports.
- **Anker: combined units on one IP can use their full power** (#646): Max charge/discharge power goes up to what the system reports (at most 14000 W); the default stays 3500 W.
- **Anker: the app's backup reserve is a discharge floor** (#939); new **Backup Power SOC** diagnostic sensor. Thanks to @Rene-63.
- **Huawei: the backup power SOC (47102) is a discharge floor** (PR#852); new **Backup Power SOC** diagnostic sensor. Thanks to @sphings79.
- **Efficiency**: Hoymiles measures the battery's DC side from voltage × current (#625), Anker's battery-side counters no longer feed the arbitrage efficiency (#706), and the sensor shows unknown instead of 100 % when the lifetime counters don't add up (#613).
- **Forecast.Solar periods keep their full hour** (#855, PR#856).
- **Summary: status rows of a switched-off feature read "Disabled"** (PR#930), and the German Weekly Full Charge and Charge Delay status read "Inaktiv" while idle (PR#929). Thanks to @anorakophobia.
- **Panel: two tooltips were wrong or missing**: the excluded devices' Enabled switch and "Re-evaluate now". Thanks to @anorakophobia.
- **Docs links**: the site's own URLs used `/omnibattery/` instead of `/Omnibattery/` and led to a 404.

### Internal

- Battery drivers are registered in one place: a new brand is added in `drivers/registry.py` with its own setup module, and the shared code, config flow included, no longer branches on brand or model.
- The pricing engine reads the time from one injectable clock, and reported nights run as data-file regression scenarios (`tests/scenarios/`).
- The inputs of the chronological charge planner (consumption shape, solar timeline, idle intervals, Time Slot windows, fleet state, weekly reservation, guaranteed floor) are pure functions in `pricing/plan_inputs.py`.
- An invariant sweep holds the Dynamic Pricing planner to rules over a grid of generic nights (more load never books less, the published charge matches the slots, a re-evaluation keeps the plan, nothing is booked without room): `pytest -m sweep -n auto`, run by the `.githooks/pre-merge-commit` hook when a merge touches the predictive code (`git config core.hooksPath .githooks`). Known findings, with their reason, live in `tests/sweep_known.json`.
- Tests: a hung test fails after 5 minutes (`timeout = 300`), and the pre-merge hook runs one sweep case in eleven (`OMNI_SWEEP_SAMPLE=11`, under a minute); `pytest -m sweep -n auto` still runs them all.

## [1.6.1] - 2026-11-17

### Changed

- **Time Slot: no charging and discharging inside the same window**: inside a configured window the battery discharges only down to the energy needed after the window, the grid covers the house for the rest of it, and the window charges at least what is needed after it, up to max_soc. Energy is no longer bought and spent in the same window. A window that needs no charge still lets the battery discharge its spare energy.
- **Panel: shorter Daily operation card**: the subtitle is gone, the 15-min interval sits in the Real / Forecast chip and the legend keeps areas and lines on one row when they fit.

### Fixed

- **Daily operation timeline no longer fills the recorder** (#850): from Home Assistant 2024.7 its attributes are no longer recorded (the panel reads the live state), and the card updates as soon as an interval closes. Thanks to @mhjansen79.
- **Predictive charging no longer charges to 100% with the Peak Shaving SOC threshold at max SOC** (#843): a threshold at max SOC now means "cover peaks only" and the plan counts the energy down to min SOC; lower thresholds still reserve their band (#627). Thanks to @ssorgatem.
- **Dynamic Pricing: no night charge for a morning peak with the Discharge Reserve off** (#834): a night slot that ends before an hour left to the grid now also stores what those hours drain and is booked when the peak repays it. Thanks to @locmer and @Sk1dmaster.
- **Dynamic Pricing: the night charge came up short when the night is cheaper to import** (#662): the house load of hours left to the grid no longer comes off the energy booked for the dear hours after them. Thanks to @anorakophobia.
- **Predictive charging booked too few slots for batteries with unequal room**: slots are sized with the power the fleet averages over the charge (a full battery stops charging), shown as `battery_charge_power_w`. Thanks to @anorakophobia.
- **Dynamic Pricing: the night charge no longer overfills a battery with a low discharge limit**: the projected drain is capped at the fleet's discharge power, also in Real-Time Price and the Discharge Reserve. Thanks to @pocketware.
- **Discharge Reserve keeps energy for tomorrow's evening when tomorrow's sun cannot refill the battery** (#840). Thanks to @Sjoedzj.
- **Discharge Reserve no longer holds energy a cheaper night charge buys back**: a dear period claims nothing where buying the energy back before it (round-trip losses, Minimum Arbitrage Margin and Minimum Saving included) costs no more. Discharge Reserve Status shows `refill_credit_kwh`, `refills`, `refill_from` and the reason `grid_refills_cheaper`. Thanks to @anorakophobia.
- **Dynamic Pricing: tomorrow's horizon no longer drops after a failed forecast fetch** (#817): an empty Energy dashboard answer keeps the previous periods and is retried after a minute; `planning_horizon_reason` says why the horizon did or did not extend. Thanks to @Sjoedzj.
- **Time Slot / Real-Time Price: a window through midnight covers the night after it** (PR#818): it is re-evaluated for the new day from 00:05. Thanks to @pocketware.
- **Dynamic Pricing planner fixes** (PR#818, PR#821): battery room simulated in time order; slots sized by what the house leaves of the grid import cap; tomorrow's charge planned with a full battery and the planned grid charge no longer 0 kWh while slots are booked (#838); the evening re-evaluation re-plans the slots it keeps; DST nights; a slot held by Charge Delay passes its energy to later slots; a Time Slot window with no days is never planned; slot labels name the earliest deadline their energy serves. Thanks to @pocketware.
- **Dynamic Pricing: late prices and failing price services** (PR#818): late prices are retried all day, Tibber / Nord Pool / EnergyZero refreshes back off, and evaluations no longer run in parallel. Thanks to @pocketware.
- **Predictive charging notifications say why** (PR#818): "waiting for prices" instead of "cheaper to import", the reason when no slot was selected, and the energy planned in tomorrow's slots. Thanks to @pocketware.
- **Predictive charging re-plans after any setting it reads**: price thresholds, arbitrage margin, round-trip efficiency, pre-discharge, Weekly Full Charge, Discharge Reserve, peak shaving, Vacation Mode, Charge Delay, contracted power and system power limits now re-plan once settings are still for 3 s; turning off Smart Pre-Discharge, Negative-Price Charging or a weekly run drops its slots. Thanks to @anorakophobia.
- **A re-plan no longer freezes Home Assistant for seconds**: the solar forecast and profile math is about 20× faster (≈6 s on arm64 before), with identical results. Thanks to @anorakophobia.
- **Robustness** (PR#818, PR#821): a failing predictive step falls back to normal control; one failing driver no longer aborts the unload; Config Backup restores stored data before the entry loads; Huawei EMMA reconnects; a refused Indevolt write counts as failed; Anker closes a refused Modbus client; legacy-domain migration works before HA 2024.10. Thanks to @pocketware.
- **Restore previous configuration keeps learned profiles and daily counters** (PR#819). Thanks to @tkaspersNL.
- **Panel: missing price settings**: an unset Minimum Arbitrage Margin reads 0 and its slider shows; the minimum savings show the price currency; the manual charge ceiling / discharge floor rows render and get today's average price as a starting value. Thanks to @anorakophobia.
- **Venus E v2/v3 max power sliders go down to 100 W** (#815). Thanks to @effevee.
- **Integration Status price-hold states translated** (PR#825). Thanks to @syphernl.

## [1.6.0] - 2026-11-09

### Added

- **Indevolt SolidFlex / PowerFlex support** (#491): driver over the battery's local HTTP API for SolidFlex 2000, SolidFlex 3000 AC and PowerFlex 2000 (tested), plus PowerFlex 3000, SolidFlex/PowerFlex 1200 and SolidFlex 3600 (same API). Controls the battery in Realtime mode only and never changes the working mode; a per-battery request speed (Conservative 5 s by default, down to 1 s) backs off by itself when the battery answers slowly. See [Indevolt SolidFlex / PowerFlex](https://ffunes.github.io/Omnibattery/configuration/batteries/indevolt/).
- **Dynamic Pricing plans across tomorrow once its prices are published** (#710): with tomorrow's prices and a dated solar forecast (Energy dashboard), the charge planner looks up to the sunrise after tomorrow, so tonight's slots are weighed against tomorrow's solar and evening peak. Only slots before the next sunrise are scheduled.
- **New Dynamic Pricing sources**: Frank Energie (NL, PR#696, thanks to @GruttePier013), EnergyZero (NL, PR#705, thanks to @mhspelt) and BE Electricity Prices (Belgium, all contract kinds including time-of-use such as ENGIE Empower Flextime, no template sensor needed, thanks to @pulsarz).
- **Predictive Charging Notifications switch** (#141): `switch.omnibattery_predictive_charging_notifications` (on by default) mutes the predictive-charging evaluation notifications; evaluations, schedules and diagnostics are unchanged. Battery alarm, cell-balance and manual-mode notifications are not affected. Thanks to @Reinvented0.
- **Dynamic Pricing: manual/automatic switch per price threshold** (#612): `switch.omnibattery_max_price_threshold_enabled` and `..._discharge_price_threshold_enabled` turn each threshold off (back to automatic) without losing its value. Thanks to @remarkmmj.
- **Daily operation chart shows the grid price**: with Dynamic Pricing, a stepped line draws the import price over the visible range (high and low labelled) and each interval's tooltip lists it. Thanks to @anorakophobia.
- **Panel: type an exact value into any slider** (#783): tap the value next to a slider to enter a number (Enter or tap away to apply, Escape to cancel). Thanks to @BHNDNL.
- **Zendure: Energy Export select** (#631): `gridReverse` (disabled / allowed / forbidden) is now a select on each SolarFlow. It must be "allowed" for PV to bypass to the grid once the target SOC is reached. Thanks to @schlm3.
- **Repairs warning when Recorder excludes the sensors used to recover forecast history** (Home Consumption, solar production, excluded-device power). Thanks to @thomasvt1.

### Changed

- **Round-Trip Efficiency uses the measured value by default**: while the setting is left at 0.85, the arbitrage margin and High-Price Sale use the capacity-weighted efficiency measured on your batteries (once there is enough history, within 0.75-0.95); a value you set is always respected.
- **Weekly Full Charge finishes in the night after its day**: the run stays open until the next sunrise instead of ending at midnight, so the cheapest hours of that night count (also after an evening re-evaluation or restart), and with tomorrow's prices known (#710) the reservation picks them. Without a known sunrise it ends at midnight as before. Thanks to @anorakophobia.
- **Solar timing follows the forecast provider's hourly curve** (#754): the Discharge Reserve, Curtailment, Surplus Price Hold and High-Price Sale used a flat-horizon sine from sunrise; they now split each day's solar as the provider's dated periods expect it (a morning behind a hill, the low winter sun), keeping the sine where the periods do not cover the day. Thanks to @anorakophobia.
- **Consumption profile follows a recent change in use**: the forecast is scaled by how the last three days ran against the profile (median ratio, 0.8 to 1.5), so it no longer trails a change of season by about two weeks. Thanks to @anorakophobia.
- **Daily operation chart reaches as far as the plan and opens on "now"**: the part after midnight runs to the latest of the planner's horizon, the Discharge Reserve's horizon and the last published price (at least to noon, at most the whole next day). Thanks to @anorakophobia.
- **Panel: the Control bar (padlock, Arrange) stays visible while scrolling.**
- **Faster startup with several batteries** (#560): batteries on different hosts connect and configure in parallel; batteries sharing a gateway still go in turn. Thanks to @sphings79.
- **Device registry lookups use the per-entry API on HA 2026.10+**, avoiding the `async_get_device` deprecation. Thanks to @tkaspersNL.
- **Manifest no longer lists `pyserial`**: Home Assistant ships it and hassfest rejects it. Modbus RTU is unaffected.
- **Docs: the driver guide lists every file a new battery driver touches.**

### Fixed

#### Dynamic Pricing and predictive charging

- **Arbitrage margin rejected the whole deficit when one peak would have paid for part of it** (#662, #649): each stored kWh is now valued only against the later slots it actually lasts to, and energy needed at a given hour is bought only when it beats importing it then, after round-trip losses and the margin; the rest is left to the grid (`cheaper_to_import_kwh`). A deadline after the last published price waits for that price. A `price_threshold` plan names the cheapest rejected slot (`cheapest_rejected_slot`). Thanks to @RobtoCopter, @khh-dot and @anorakophobia.
- **Evening recharge booked the evening price peak** (#721, #747): the evening re-evaluation now applies the same effective ceiling (static threshold or arbitrage ceiling) as the main evaluation. Thanks to @Nieass.
- **Guaranteed Minimum SOC lifted the arbitrage margin off the whole plan** (#724): only the floor's own energy skips it (still capped by Max Price Threshold (Charge)); after the evening recharge the plan's price, cost and time now describe the merged plan. Thanks to @locmer and @Varashi.
- **Estimated cost counted every slot at full charge power** (#715): the notification's cost and average price use the energy planned per slot plus charging losses, also for an evening plan built from scratch. Thanks to @arno-millenaar, @tkaspersNL and @anorakophobia.
- **Predictive charging bought night energy the midday solar then exported** (#704): the planner charges only what the forecast says the battery can keep; Guaranteed Minimum SOC energy is exempt. Thanks to @Wassman2020.
- **Predictive charging bought the house load the grid already carries during a slot** (#785): each slot stores only what the house needs after the charge. Not applied to a pending Weekly Full Charge. Thanks to @pocketware.
- **Predictive charging counted the peak-shaving reserve as energy for normal load** (#627): the plan now stops normal load at the Peak Shaving SOC threshold. Thanks to @Varashi.
- **No night charge for the evening on a day the sun never covers the house**: with the Discharge Reserve on, a charge after midnight now serves deadlines later the same day until the sun covers the house. Thanks to @anorakophobia.
- **Slot ended when every battery dropped off Modbus** (#623): the slot is held and charging resumes when a battery is back. Thanks to @khh-dot.
- **Running slot stuck after a re-plan that selects nothing** (#642): the slot is released in the same cycle and normal control takes over. Thanks to @syphernl.
- **A slot still running at midnight never stopped**: the new-day reset now stops it (a slot continuing past 00:00 restarts). Thanks to @StalkersGlue.
- **A charge re-initialised during a slot asked for the slot's whole energy again**: the targets now ask only for what is left of the slot. Thanks to @anorakophobia.
- **A battery stopped early in a charge slot and the slot fell short**: each battery's share is capped at what it can charge in the rest of the slot; the rest goes to the others. Thanks to @anorakophobia.
- **The plan kept reserving solar for an EV that was already full** (PR#808): claim moves above the remaining forecast no longer spend the daily re-evaluations, and a falling claim always re-plans. Thanks to @syphernl.
- **An extra re-evaluation just after midnight** (PR#749): 00:00 to 00:05 is left to the daily evaluation. Thanks to @anorakophobia.
- **Guaranteed-floor grid charge overnight with price-based discharge control** (#594): hours where the price blocks discharge are no longer projected as drain. Thanks to @iFab11.
- **Official Nord Pool integration: tomorrow's prices ignored**: they are now requested once published and the plan is rebuilt. Thanks to @pocketware.
- **PVPC: tomorrow's prices ignored** (#568): the `price_next_day_*` attributes are now read. Thanks to @falberdi.
- **Chronological planning failed across the autumn DST change** (PR#679, #678): quarter-hour boundaries carry a fixed UTC offset. Thanks to @syphernl.
- **Chronological plan counted all solar as battery charge in no-discharge slots** (#616): only solar left after household load is credited. Thanks to @iwanvandaele.
- **Notification labelled a plan across tomorrow as "until midnight"** (#721): consumption and solar are now split into today and tomorrow. Thanks to @Nieass.
- **Solar Forecast Safety Margin default ignored batteries that report their own capacity**: the 5 % default now counts Modbus-read and auto-detected capacities. Thanks to @anorakophobia.

#### Weekly Full Charge

- **Grid charge never booked on a day without price spread**: weekly slots are limited by the static Max Price Threshold only, not the arbitrage gate. Thanks to @anorakophobia.
- **Too few hours booked when one battery has a much larger gap**: weekly hours are now at least what the slowest battery needs (taper included) plus a margin. Thanks to @anorakophobia.
- **Time Slot stopped short overnight**: the charge is timed from the window start, and every re-evaluation refreshes the per-battery target.
- **Batteries discharged between two charge blocks and bought the energy back later**: discharge waits while a weekly slot is ahead (`weekly_refill_hold`) unless the price beats the refill cost, and a full battery keeps still until the others are full (`weekly_full_hold`). Thanks to @anorakophobia.
- **A Zendure's Target SOC was restored from a stale value**: the run restores what the device reported before raising it to 100 %. Thanks to @anorakophobia.

#### Discharge Reserve

- **The floor slid down with the SOC, and with several batteries only some were held** (#700): claims run against stored energy plus the solar the battery can still take, and each battery keeps the same share above its own floor (`battery_reserve_soc_pct`). Thanks to @MarkB-HA and @Edidotc.
- **Horizon jumped to the next day's sunrise at midnight, and the morning lost its reserve at sunrise** (#725): between midnight and sunrise the horizon stays on this morning; the morning's horizon ends where forecast PV meets the load.
- **The plan stopped at sunrise, before tomorrow's dear morning** (#721): after the solar midpoint it runs to tomorrow morning's sun-covered slot once tomorrow's prices are known, up to noon. Thanks to @Nieass and @anorakophobia.
- **The sun took over by the forecast, not by the panels** (#750): take-over latches only once measured solar carries the measured load, and the remaining sun is scaled by measured vs expected production (`measured_solar_ratio`). Thanks to @anorakophobia.
- **Status showed `price_reserve_hold` while a battery was still discharging** (#737), and a fully reserved battery could still discharge one step through float rounding. Thanks to @anorakophobia.

#### Daily Operation timeline and panel

- **Forecast ignored the Discharge Reserve and spread slot charges over the slot**: the projection keeps what the reserve claims per slot and charges at full power from the slot start, as the controller does. Thanks to @anorakophobia.
- **The past part of the chart showed almost no forecast**: the in-progress quarter is scaled back to the full quarter. Thanks to @anorakophobia.
- **No solar forecast for tomorrow** (#574, #752): the curve comes from the Energy dashboard forecast, and next-day periods no longer cause a false `provider_gap`. Thanks to @ChuckleDucks and @Hellsing.
- **Weekly full charge day projected to Max SOC** (PR#680): the projection uses 100 % until the weekly charge completes. Thanks to @syphernl.
- **"Updating state ... took 0.9 seconds" warnings** (#600, #409): routine updates respect the publish throttle (now 60 s). Thanks to @JITNL.
- **Timeline failed to render without Charge Delay data** (#549), and the tooltip showed "Source" twice. Thanks to @thijskaspers and @tkaspersNL.
- **Overview counted Anker batteries' available power twice** (#716). Thanks to @EDplusED.
- **Net balance showed "+0.00 kWh" while hourly balance was off**: it now shows "Disabled". Thanks to @tkaspersNL.
- **Solar forecast / Solar remaining rows stayed unlinked when the panel config arrived late** (#567). Thanks to @JonavdBrink.

#### Control loop

- **PD Min Cycle Interval / No-PD Command Delay ignored by the 2 s safety timer** (#654): ticks inside the window keep the last command (safety checks still act at once), a held meter reading is not then read as unchanged, and PD Min Cycle Interval goes up to 5 s. Thanks to @principis and @tkaspersNL.
- **PD Quality misreported**: "Sluggish" while on target, while every battery was in hysteresis (now "Blocked") or right after a grid-charge slot. Thanks to @tkaspersNL.
- **Grid sensor dead: automatic control now stops**: after 5 min without a valid reading, automatic batteries go to 0 W with a Repair. Thanks to @tkaspersNL.
- **Grid charging in pulses with every battery blocked from discharging**: the PD's derivative no longer winds up.
- **Multi-battery: a battery flipped between Discharge and idle at low load**: the surplus guard needs a surplus to last a few seconds.
- **Zendure, Hoymiles, Anker: the PD charged from the grid while the house imported** (#634): delivery is read from the AC port instead of `battery_power`. Thanks to @xzaz.
- **Target Grid Power capped at the battery sum** (#597, #598): the import side reaches the contracted power. Thanks to @stefantaanman-alt.
- **Peak shaving ignored its SOC threshold when a battery stopped responding** (#803): it counts only the batteries it can control. Thanks to @IG-ABHINAV.
- **System SOC counted batteries in manual mode** (#693): it covers only batteries under automatic control (all of them if every battery is manual). Thanks to @Wimpie-ccc.
- **Three-phase protection: PD Quality flickered to Battery Limited** (#559). Thanks to @dirkvanhoutert.
- **Slow-starting battery stuck at 99 % or excluded**, and a full battery got a "not delivering power" Repair after a direction switch (the Repair no longer points HTTP/MQTT batteries at Modbus). Thanks to @tkaspersNL.
- **Smart pre-discharge judges the negative-injection risk on the export price** (#553) when an export price sensor is configured.
- **Zonneplan sun bonus follows Zonneplan's rules** (#553): solar export only, sunrise to sunset, on the tax-excluded price. Thanks to @JonavdBrink.
- **High Price Sale: `no_refill_price` with several solar arrays** (#558): tomorrow's curve sums every Energy dashboard forecast. Thanks to @JoHuTi.

#### Batteries and setup

- **Zendure flagged Non-responsive during its SOC calibration** (#799): it is held out of automatic control until calibration ends, shown as "Calibrating". Thanks to @mnederlof.
- **Zendure: a single dropped request marked the battery unavailable**: the request is retried once after half a second. Thanks to @anorakophobia.
- **Zendure: wrong Internal Temperature and pack temperatures** (#566): deci-Kelvin now converted. Thanks to @EricRx.
- **Zendure SolarFlow 800 / Plus / Pro and 2400 Pro: PV missing from System Solar Power** (#556, #630), also with an external solar sensor. Thanks to @adonix31 and @schlm3.
- **Zendure/Hoymiles: 0 kWh capacity failed to save** (#675): 0 now means automatic detection. Thanks to @thomasvt1.
- **Hoymiles HiBattery 4020: Battery Total Energy ignored expansion packs** (#794). Thanks to @Ausmith27.
- **Hoymiles: the slave of a paired system could be added as a second battery** (#779): setup asks for the master's ID instead. Thanks to @patmtp35.
- **Hoymiles: Battery Cycle Count stuck at 0** (#557): lifetime totals are integrated from power. Thanks to @adonix31.
- **Anker: targets below 100 W were sent as 0 W** (#734). Thanks to @Hellsing.
- **Anker: PD oscillated after load steps** (#522). Thanks to @wauswaus.
- **Anker Solarbank 4: System Battery Cell Power counted solar twice** (#738). Thanks to @Hellsing.
- **Marstek Venus D: no discharge after a Modbus reconnect** (#548): a 0 W max power is rewritten automatically (at most once a minute). Thanks to @mxmrlt.
- **Venus A/D with several packs: discharge stopped when the first pack reached Min SOC** (#545): the floor follows the total SOC. Thanks to @FrankieV040, @Slashir and @sphings79.
- **Battery at ≤ 20 % SOC left in Standby after a short AC interruption** (#720): it gets the standby wake before being treated as cut off. Thanks to @ShockWaveFlash.
- **Marstek: setup rewrote the battery's own settings on every start**: each setting is read first and written only when it differs. Thanks to @anorakophobia.
- **A failed or cancelled setup kept a Marstek locked out until restart**: setup releases every connection it opened, and saving the options reloads in the background so the reload always finishes. Thanks to @anorakophobia.
- **Backup Function: Bypass with load on the backup port stuck in cooldown** (#660). Thanks to @pando85.
- **Battery form capped Min SOC at 30 % and Max SOC at 80 % on v3/vA/vD** (PR#741, PR#756, #707): the form offers the same range as the SOC limit entity. Thanks to @amys94fr.
- **Configure turned off MAC tracking of an existing battery.** Thanks to @tkaspersNL.
- **Time Slot: a cleared charging window came back** (#547), and Manual mode with both charge and discharge allowed is now rejected (#614). Thanks to @schauveau and @UsiuO.

## [1.5.0] - 2026-10-04

### Added

- **High Price Sale** (#270, #237): a select (Off / Surplus only / Surplus + arbitrage) that sells stored energy into price peaks. *Surplus only* sells what the house won't need before tomorrow's solar refills the battery (needs an Energy-dashboard solar forecast, e.g. Solcast); *Surplus + arbitrage* also exports when the spread clears the **Minimum arbitrage margin**, which now governs both buying and selling.
- **Price-aware discharge reserve** (#273, #270, opt-in): keeps stored energy for the dearer hours that still need it, crediting only the PV the fleet can actually absorb, through to the next sunrise. Its status sensor lists every claim behind the reserve. Thanks to @syphernl.
- **Price-aware solar surplus absorption** (#237, #346, opt-in): lets PV surplus export while a clearly cheaper export window is still ahead, and charges in the cheapest hours instead. Adds an optional export price sensor. Thanks to @syphernl.
- **Zonneplan dynamic pricing**, with an opt-in **export bonus (zonnebonus)**: €0.02/kWh plus 10% on the export price curve. Thanks to @hprax and @JonavdBrink.
- **Mixed-fleet charging** (#335): each battery's charge share follows the room it has left, so all of them aim at one finish time. Charge order follows the day, and a new `Charge priority` select can override it. Thanks to @sphings79.
- **Primary battery and demand feedforward** (#335, opt-in): for installations where a second regulator shares the meter.
- **Excluded devices can claim part of the solar forecast** (#341): point an excluded device (e.g. an evcc charger) at a remaining-demand sensor, optionally gated by a presence entity, and predictive charging reserves that share of the sun. Thanks to @syphernl.
- **Predictive charging re-plans when the solar forecast moves** by 1.5 kWh or more (Dynamic Pricing and Time Slot), and when tomorrow's prices are published. Thanks to @syphernl.
- **Excluded devices no longer push grid import above the contracted power**: when an excluded load alone would exceed "Maximum contracted power", the battery covers the excess. Always on.
- **`omnibattery.exclude_consumption_days` action** (#427): keeps whole days (last 35) out of the learned consumption.
- **New energy-flow diagram drawn on the house's cables**, now the default; the old one is one click away. EV chargers get their own cable via the new **EV charger** option on excluded devices.
- **Per-pack cell voltage on Venus A/D** (#439): Cell Delta now follows the worst pack and names it; 14 per-pack sensors ship disabled. Thanks to @FrankieV040.
- **"Reached through an RS485 gateway" option for Marstek** (#411): drops the inter-message wait to 30 ms (v3 poll cycle 1.9 s → 0.7 s). Thanks to @ShockWaveFlash.
- **Remove any battery from the options flow** (Batteries → Remove a battery), including its device and entities.
- **Zendure SolarFlow 3000 Mix AC+** (#432, #242): own profile with a 3000 W envelope. Thanks to @HenriMatthijssen and @SnarfW.
- **Anker battery state of health (SoH)** from register 10015. Thanks to @wouterbouvy.
- **Dashboard: "Advanced settings" toggle** hides the predictive-charging fine-tuning sliders, and a **lock button** on the Control tab freezes every control so a phone scroll can't change a setting.

### Changed

- **Predictive-charging setup forms now only ask for sensors** (Dynamic Pricing: 21 fields → 5); every setting lives on the Control tab, where changing it no longer reloads the integration. The predictive-charging card is split into groups, one per feature.
- **"Predictive grid charge margin (%)" removed**; the kWh solar safety margin does that job and defaults to 5% of battery capacity on new installs. A migration deletes the entity, so update automations that used it.
- **`dp_price_discharge_control` and `rt_price_discharge_control` merged into `price_discharge_control`** (#270); the active entity keeps its `entity_id` and state.
- **"Pre-discharge export limit" slider removed**: pre-discharge uses the fleet's discharge power limit.
- **Pre-discharge reserve SOC defaults to 20%** (was 0%); a value you had set is kept.
- **Marstek block reads cover every adjacent register** (#361): Venus D fast poll 15 → 11 requests.
- **Dashboard health rows are entity-driven**: no more empty placeholders for readings a battery doesn't provide. Thanks to @wouterbouvy.
- **Hourly Balance Target and Deadband sliders move in 0.05 kWh steps** (was 0.1).

### Fixed

- **Predictive charging covers the night through to sunrise** (#410, #344): every planning layer stopped at midnight, so the battery reached the morning peak empty.
- **Time Slot windows are read again** (#447): `HH:MM:SS` windows were discarded, so Time Slot never got a chronological plan. Thanks to @tkarsk.
- **Dynamic Pricing no longer books dearer slots after a morning SOC drop** (#472). Thanks to @benediktarnold.
- **Dynamic Pricing no longer re-buys the same deficit across closely following slots** (#518).
- **A battery past its predictive target keeps absorbing solar surplus** (#470). Thanks to @RobtoCopter.
- **Predictive charging plans against the peak shaving limit** (#502). Thanks to @alainsch.
- **Peak shaving holding the battery overnight no longer triggers a phantom minimum-SOC grid charge**; fleet-wide no-discharge slots are projected the same way.
- **Guaranteed minimum SOC**: charges in one go instead of short bursts all night, and a battery already below the floor charges instead of reporting "no energy quota". Thanks to @ssorgatem.
- **The weekly full charge completes without sun** (#404, #489): the gap to 100% enters the energy balance and a cheap slot after sunset is reserved.
- **A Time Slot SOC ceiling holds during predictive charging.**
- **Predictive charging re-plans when you change max SOC, the floor or a margin**; the **Re-evaluate** button now also exists in Time Slot.
- **A forecast that publishes late no longer books a full day of grid charging or disables Charge Delay** (#457). Thanks to @schraller.
- **Charge Delay leaves enough time for the slowest battery in a mixed fleet** (#498), and no longer loads the CPU (#421, #511). Thanks to @sphings79 and @syphernl.
- **Charge Delay Status keeps `energy_needed_kwh` while holding** (PR#488). Thanks to @syphernl.
- **Overcast days no longer reset a mature solar profile.**
- **Sunrise and solar noon match the almanac** (#410, #516). Thanks to @syphernl.
- **Re-evaluate no longer fails with a template-recalculated Nordpool sensor.**
- **A Modbus dropout no longer inflates the learned consumption** (#427). Thanks to @dannyverk-byte.
- **Vacation mode no longer freezes Home Assistant** (#499).
- **A battery charging from its own panels no longer refuses to discharge or gets excluded** (#399, #366). Thanks to @TheOops and @foretbruno-design.
- **Batteries are no longer excluded as `non_delivery` for normal behaviour**: brief 0 W dips while cycling, a top-of-charge taper (#525) or a full battery's stale Repair (#524). Thanks to @sphings79.
- **A BMS that cuts off below 100% while flapping Charge ↔ Standby is recognised as full.**
- **A battery stuck not delivering, a silent grid meter or an unreadable phase sensor now raise Repairs** (#452, #451). Thanks to @mhjansen79 and @janruehle-spec.
- **Losing a phase sensor no longer raises the current on that phase** (#451). Thanks to @mhjansen79.
- **Phase-sensor events respect the control-cycle pacing**, so a fast P1 no longer floods slow bridges (#452).
- **Minimum relay time no longer holds a battery at minimum power forever.**
- **A frozen ESPHome bridge is no longer mistaken for a working one** (#452). Thanks to @mhjansen79.
- **Backup Function no longer keeps a Venus excluded while the grid is present** (#540): in Bypass a load on the backup port read as an outage; the port now counts as idle while the inverter reports Bypass. Thanks to @sphings79.
- **LilyGo/ESPHome: Backup Function releases the battery** (#534): reads AC Offgrid Power (32302); the docs give the YAML block to add. Thanks to @Reinvented0.
- **A manual forced charge/discharge survives a Modbus stall** (#477). Thanks to @Remueb.
- **A Marstek that accepts the connection but answers nothing no longer defeats the back-off** (#445). Thanks to @TheGoodHubs.
- **A Venus D no longer loses a reply every five minutes** (#503), and **v3/A/D no longer wait out a timeout on unimplemented registers**. Thanks to @sphings79.
- **A refused Marstek block read falls back to per-register reads** instead of dropping them silently (#501). Thanks to @sphings79.
- **Venus A/D multi-pack**: charge taper waits for the least full pack (#415), the discharge floor follows the first pack to empty (#350), a seventh pack slot is probed (#415), and packs added or removed at runtime are picked up without a reload (#526). Thanks to @sphings79.
- **A Marstek reporting a 0 W power ceiling after restart no longer locks itself out** (#380), and **native daily counters no longer zero the system energy totals** (#380). Thanks to @sphings79.
- **A battery switched off at start-up no longer takes the system down** (#403). Thanks to @syphernl.
- **Huawei**: "no data" markers no longer reach the control loop, the real 5% discharge floor is reachable, and the array is no longer curtailed under sun (#381). Thanks to @sphings79.
- **Anker E5000 with a CT meter no longer caps fleet discharge** (#468).
- **A Hoymiles HiBattery 4020 X reports its own solar production** (#467). Thanks to @TheOops.
- **A Zendure charging from its own panels no longer skews Home Consumption** (#453). Thanks to @adonix31.
- **System SOC no longer goes unknown on a Zendure or Sessy fleet** (#438). Thanks to @Casantos75.
- **A power limit raised in the vendor app reaches the system sliders** (#449). Thanks to @jfhautenauven.
- **Re-saving the sensors options no longer wipes a configured solar or off-grid sensor** (#419). Thanks to @sincze.
- **Configuration forms keep what you entered after a validation error.** Thanks to @JonavdBrink.
- **Guaranteed minimum SOC help text no longer promises "0 = off"** (#422).
- **Daily timeline**: respects the charge hysteresis, keeps hourly-balance history when the feature is off, explains a flat afternoon forecast, and updates faster (#409).
- **Sessy and Hoymiles battery pages show the configured capacity**, and the MAC-tracking fields are translated.

## [1.4.0] - 2026-09-04

### Added

- **Huawei SUN2000 + LUNA2000 driver**: adds native Modbus telemetry and optional service/direct-write control for Huawei hybrid inverters with LUNA2000 storage. Cascade reconfiguration verifies the selected inverter serial before pairing telemetry and commands. Thanks to @sphings79 for the contribution.
- **Off-grid meter mode**: an optional second W/kW power sensor, with its own inverted-sign setting, exposes a Home Assistant switch and dashboard control that change the active source used by PD control and derived consumption/grid statistics. The switch is software-only and never enables or changes a battery's physical off-grid/EPS port.
- **Daily Operation timeline in the dashboard**: the Summary tab shows a 24-hour, 15-minute chart with observed and projected battery actions, solar and household energy, total SOC, scheduled grid charging, price context, Charge Delay milestones and simultaneous-action overlays. The read-only projection follows the executable plan without modifying it, completes the interval around the current-time marker coherently and hides clocks, legends and causes for disabled features.
- **Vacation Mode dashboard switch**: a new common system control pauses household-consumption learning and the legacy daily average while physical metering and battery control continue normally. Predictive features use a constant baseline learned from 01:00–05:00, taking the median of up to the last three nights with at least three hours of coverage; vacation intervals remain excluded from Recorder backfill after the mode is disabled.
- **Learned direct-PV solar timeline**: bounded persistence, per-day admission diagnostics and DST-aware solar-window learning build a dated 15-minute profile for Dynamic Pricing and Time Slot. Provider, learned-profile, sinusoidal and zero fallbacks preserve the authoritative forecast total, apply the safety margin once and recover automatically from changed measurement scales or solar-capacity regimes.
- **Anker Solarbank identification and aggregate PV telemetry** (#297, #340): official product codes are resolved from `device_model` or the embedded serial number. Solarbank 4 E5000 Pro (`DN7M`/`DPM4`) exposes aggregate PV power and lifetime generation for system energy and dashboard calculations; Max AC and XE AC models keep the configured external solar sensor as their only source, and no synthetic per-MPPT entities are created.
- **Zendure SolarFlow 4000 Mix support** (#298): local HTTP detection recognizes Mix AC+ (`solarFlow4000MixAC+` / `ZDA2502`) and Mix Pro (`solarFlow4000MixPro` / `ZDA2501`), applies their 4000 W bidirectional envelope, restores that limit on existing installations and exposes DC MPPT only on Mix Pro. Legacy generic entries are promoted without raising saved user ceilings.
- **Per-pack SOC on Venus A/D** (#350): six diagnostic sensors, disabled by default and polled every 30 seconds, expose each coupled pack's SOC and learn the populated slots at start-up.
- **Venus A/D panel topology setting** (#361): battery setup now distinguishes available MPPT hardware from panels actually connected. Panel-equipped installations retain the AC+MPPT flow model; unused inputs keep AC power as the battery-flow source and do not contribute MPPT capability to solar totals. Existing entries migrate with panels enabled to preserve prior behaviour.

### Changed

- **Maximum contracted power increased to 20,000 W**: `max_contracted_power` in setup and options now accepts 1,000–20,000 W instead of stopping at 15,000 W.
- **Household-consumption learning now uses a 28-day quarter-hour profile**: 96 local intervals are learned from adjusted demand with trapezoidal integration, coverage checks, DST-aware binning and weighted weekday/day-type/global fallbacks. Learning and Recorder recovery follow the configured sources independently of the Predictive Charging switch; learned days survive options changes, source changes break only sample continuity, and Home Assistant timezone changes re-bin instead of erasing history. The profile becomes usable from matching weekday/weekend samples, excludes configured external loads by covered energy and exposes Store, source, coverage and live-capture diagnostics. Vacation Mode deliberately pauses new learning.
- **Immature consumption profiles use a bounded temporary daily curve**: the legacy daily total is distributed across a normalized household shape and reconciled with energy already consumed, adapting gradually without duplicating elapsed demand or letting one load spike erase plausible remaining consumption.
- **Remaining-today solar forecasts are now first-class inputs**: a recommended sensor field accepts production still expected before midnight and replaces the legacy whole-day field when saved. Predictive Charging, Solar Charge Delay and Smart Pre-discharge share one normalized Wh/kWh horizon, preserve dated provider periods and use a bounded midnight grace for unavailable or premature zero readings; untouched whole-day sensors remain compatible through a single conversion, and a Home Assistant Repair guides migration.
- **Predictive price and Time Slot charging schedules energy before it is needed**: a 15-minute remaining-day simulation reserves the cheapest eligible capacity before each projected depletion deadline and distributes separate kWh quotas across fixed windows. Impossible plans expose their shortfall, Guaranteed Minimum SOC can reserve energy before solar production, and no-charge evaluations retain their timeline and depletion diagnostics. Real-Time Price remains reactive because it has no future price calendar.
- **Predictive-charging diagnostics were simplified**: seven redundant attributes were removed from `binary_sensor.omnibattery_predictive_charging_active`; their canonical replacements are `household_consumption_full_day_kwh`, `daily_consumption_history`, `usable_energy_kwh`, `consumption_accumulator_source`, `solar_forecast_source`, `sensor.omnibattery_daily_solar_energy` and `planned_grid_charge_kwh`.
- **Multi-battery control now supports up to ten batteries**: configuration includes per-battery Time Slot fields and the dashboard grid remains usable for larger fleets.
- **Recorder recovery now uses bounded local-day queries under one entry-owned coordinator**: household, legacy-consumption, solar-profile and daily-counter work is serialized, observes 23/24/25-hour days, checkpoints completed coverage and bins detached high-cadence data outside the event loop. Historical reconstruction no longer blocks setup or overlaps old and reloaded runtimes.
- **Runtime polling, timeline updates and persistence have one lifecycle owner**: `DataUpdateCoordinator` is the sole battery poller; cached Daily Operation snapshots are push-only and coalesced, Store writes are debounced with immediate structural flushes, and control, pricing, notification and persistence tasks are cancelled before hardware teardown. Bounded counters expose this work in diagnostics.

### Fixed

- **Older Hoymiles MS-A2 firmware could fail MQTT onboarding or delay Home Assistant startup** (#283): numeric strings are accepted for telemetry and power envelopes while invalid/non-finite values remain rejected, and the command keepalive runs as a named lifecycle task outside the bootstrap wait.
- **Dashboard charts and controls could use the wrong clock or interrupt touch input** (#266): history boundaries, labels and hover times now use Home Assistant's timezone, DST calendar days and 12/24-hour preference; mobile sliders retain the submitted thumb position until Home Assistant confirms it.
- **Predictive notifications could mix full-day and remaining forecasts**: notifications identify each solar and consumption horizon, distinguish learned and temporary profiles and report the grid energy that determines the target.
- **Predictive consumption accounting could truncate or duplicate daily demand**: history and Recorder backfill retain all 24 hours, including predictive windows, while manual and intraday plans subtract consumption already accumulated and forecast only the remainder.
- **Grid at Min SOC could remain at zero because of a disabled manual Time Slot**: only enabled slots that allow discharge restrict the accumulator; otherwise unmet grid demand is counted all day.
- **Grid-sensor health could remain noisy or stale** (PR#280): transient `unknown`/`unavailable` states are logged once per episode at debug level while control pauses safely, and twenty consecutive fast publications clear an obsolete slow-sensor Repair without churning near the threshold. Thanks to @syphernl.
- **PD control quality could report `sluggish` while control was blocked** (PR#286): demand direction follows the grid-error sign, blocked or battery-limited states expire, and a verdict that has not advanced for five minutes returns to `collecting_data`. Thanks to @syphernl.
- **Force Mode and charge/discharge setpoints could silently do nothing under automatic control**: register-backed writes now raise an error directing the user to Manual Mode instead of being immediately overwritten. Configuration registers remain writable, and system or per-battery Manual Mode releases the guard. Thanks to @syphernl.
- **Weekly Full Charge could leave a Zendure at 100% SOC after its scheduled day**: unfinished runs restore the saved cutoff at day end, persist the restoration across Home Assistant restarts, recognize Zendure's SOC-only BMS cutoff and retry rejected writes.
- **DHCP MAC tracking could follow a bridge or powerline adapter instead of the battery** (PR#295): a candidate lease is now probed with the battery driver and stored credentials before changing the endpoint, including authenticated Sessy support; silent, ambiguous or conflicting candidates leave the existing address untouched. Thanks to @wilsto.
- **Predictive demand protection could lose control around an overload** (#299): active slots retain ownership, settle at idle and apply Peak Shaving only to measured excess after a confirmed demand spike. Fresh meter publications advance hard-limit confirmation even when values repeat, three-phase replay preserves the charging sign, and hysteresis prevents an economic discharge or repeated start/stop during recovery.
- **Home Consumption could publish false zero or unknown values during telemetry transitions**: the display holds its last coherent positive estimate briefly, the physical accumulator validates its own grid+battery+solar balance, and daily tracking and excluded-load control remain strict instead of consuming the held display value.
- **Toggling Predictive Charging could reload the integration and make every entity unavailable**: predictive diagnostics, controls, history capture and pricing timers now remain registered behind live gates; disabling releases charging ownership and enabling Dynamic Pricing rebuilds the remaining-day plan in place.
- **Cell Delta could remain stale or be contaminated by a low-voltage retry**: a confirmed BMS cutoff or charge rejection in the upper cell-voltage window starts the same 60-second settled measurement used at the configured stop, including Weekly Full Charge and Active Cell Balance, while lower-voltage rejection diagnostics stay out of formal balance history.
- **Re-saving Time Slots or excluded devices could reset runtime controls** (#307): editing the same record preserves Enabled and Exclusion % values, including when an activity-only device gains a power sensor; replacement records still start from safe defaults. Thanks to @syphernl.
- **Predictive charging could oscillate between maximum power and 0 W**: ordinary import overshoots now modulate a positive charge command, confirmed demand protection retains its three-sample stop, and recovery starts from measured grid headroom.
- **Dynamic EV control could suppress residual solar charging after the wallbox stopped**: the restart hold gives the wallbox a short re-yield window, then lets the battery absorb stable surplus while discharge remains blocked for the full safety hold.
- **Time Slot evaluation could start five minutes late or leave diagnostics unknown**: valid/no-forecast entries evaluate immediately, transient forecast failures use bounded retries and later configured windows no longer inherit the delay; the post-00:05 daily balance also runs after the final window without creating a false active calendar.
- **Combined system power caps could assume 2,500 W per battery**: charge and discharge sliders now derive their maxima independently from the sum of configured effective limits, so higher-power batteries are not artificially capped.
- **Reloading could discard pending Charge Delay or Weekly Full Charge state**: entry-owned tasks are cancelled first, then both managers synchronously flush their final coherent latch and restore data before teardown.
- **Venus D firmware below EMS 149 could reject 2,500 W limits**: setup, runtime capabilities and number entities now use a 2,200 W ceiling below EMS 149, retain 2,500 W from EMS 149 onward and start conservatively at 2,200 W when firmware is unknown.
- **Solar Charge Delay could unlock permanently at midnight or retain stale setpoint status**: the manager uses the shared normalized remaining-solar input, preserves dated periods and gives premature scalar zeroes a bounded retry grace. Obsolete balance and unlock details are cleared while charging to the configured SOC setpoint, and legacy whole-day forecasts are converted only once.
- **Dynamic Pricing could lose deadline-aware daily or evening planning**: solar boundaries preserve timezone awareness when tomorrow's prices are unavailable, Charge Delay reuses parsed prices within each quarter, and evening deficit scheduling reads the asynchronous consumption tracker without crashing.
- **Selecting an Omnibattery solar output as the external production sensor could create runaway totals**: setup and options reject aggregate, per-battery, renamed and legacy Omnibattery solar entities, while existing circular configurations are ignored at runtime.
- **Weekly Full Charge could override a predictive grid-charge target**: while Predictive Charging owns the session, its per-battery target remains authoritative and grid import stops at the planned quota; the weekly cycle can still permit later solar charging toward 100%.
- **Backup-port discharge could be omitted from energy totals and round-trip efficiency** (#321): the shared energy layer integrates supplemental discharge through semantic driver hooks. Venus E v3 counts fresh off-grid output only in Backup Mode and excludes grid passthrough, updating total/daily discharge, calculated cycles and RTE without brand logic in shared calculations.
- **Dynamic Power Control could compete with an active Solar Surplus wallbox** (#371): residual monitoring re-yields when the wallbox loses at least 200 W of solar margin, while equal wallbox and solar reductions still leave residual battery charging available.
- **Predictive charging could not go below 800 W on Marstek v2/v3**: the driver no longer treats the lowest configurable power limit as a minimum operating command, allowing predictive charging and thermal derating below 800 W without changing Peak Shaving.
- **Venus A/D multi-pack charging could stop when an early pack filled** (#350): charge limits, full detection and BMS-cutoff arming now follow the least-full populated pack, discharge follows the fullest, and a sustained accepted 200 W retry rearms detection after each pack handover. Batteries without per-pack SOC keep their previous behavior.
- **The Venus A/D register documentation misidentified pack SOC and cell-voltage layout**: `registers.md` now distinguishes aggregate from pack 1 SOC and documents the 100-register stride between packs.

## [1.3.0] - 2026-08-14

### Added
- **Optional three-phase current protection**: configure signed RMS current sensors and positive symmetric fuse/current limits in amperes for L1/L2/L3, and assign each battery to a physical phase. Automatic PD, direct tracking, predictive charging, time-slot control and rebalances share a conservative 5 W-rounded envelope based on 230 V / 0.90 power factor; partial layouts, phase removal and unassigned batteries are handled safely, invalid or stale telemetry isolates only the affected phase, and phase-capped overflow can use healthy phases. Meter bounds are intersected with battery-command limits, so phase telemetry can reduce but never raise a configured limit. Manual bypasses are surfaced through Repairs, while the grid sensor remains the global consumption source. Existing phase-protection settings must be re-entered after the schema change; leave margin below the fuse rating for latency, external loads and transients. (#240)
- **Three-phase protection status sensor**: adds `sensor.omnibattery_three_phase_protection_status` with `disabled`, `active`, `limiting` and `degraded` states, requested and assigned power, per-phase telemetry and budgets, limited and unassigned battery details, and a diagnostics view in the custom dashboard. Repairs warnings now appear only while a manual bypass route is active (#236).
- **Negative-price opportunistic charging for Dynamic Pricing**: an opt-in import-price calendar charges batteries toward their configured maximum SOC when predictive balance has no deficit and normalized import prices are negative. Hourly and 15-minute prices select the most-negative intervals first, while typed `deficit`, `negative_price` and `combined` slots keep opportunity energy separate from normal deficit targets; runtime controls and diagnostics are included.
- **Smart Pre-discharge / Anti-curtailment for Dynamic Pricing**: an opt-in planner preserves headroom for forecast PV surplus in configurable negative-injection windows, selects valuable eligible discharge blocks, adapts to actual solar production, and exposes live controls and diagnostics. Self-consumption, automatic and custom-limit modes replace the legacy export-power setting with migration support; the planner preserves SOC, power and safety blockers, holds the net grid target at `0 W` during protected windows instead of blocking all self-consumption, prevents deliberate export, and uses only the remaining space after the solar reserve for negative-price charging. Existing installations remain disabled by default.
- **Per-battery manual mode**: adds an independent manual-mode switch with persisted ownership and software charge/discharge controls, so selected batteries can be operated manually while the rest of the fleet remains automatic. Live limits cap both the sliders and direct commands, with dashboard, diagnostics, translations and documentation support.
- **Optional per-battery MAC tracking** (#254): IP-based batteries can be re-discovered through Home Assistant's DHCP integration after an address change. Tracking is opt-in, supports validated automatic or manual MAC detection, preserves entity IDs and history during migration, and ignores ambiguous shared-gateway MACs or conflicting endpoints. Thanks to @wilsto.
- **Hoymiles MQTT model profiles**: detects MS-A2, HiBattery 1920 AC, HiBattery 4020 X and HiBattery 4020 AC variants from MQTT discovery and applies their capacity, scalability and charge/discharge envelopes. Existing connections can be upgraded when discovery identifies another model, a manual override covers incorrect firmware metadata, and HiBattery 4020 systems use a symmetric 2500 W software ceiling while the device-published envelope remains authoritative.
- **LilyGo RS485 ESPHome diagnostics**: maps firmware diagnostics and 24 individual warning sensors into Omnibattery, including versions, network status, MOS/cell temperatures, cell-voltage delta and ESP WiFi data.

### Changed
- **Marstek active balancing moved to a Home Assistant blueprint**: the integrated per-battery mode, runtime state and dashboard controls are replaced by `marstek_active_balance_blueprint.yaml`, which discovers standard entities from the selected device, accepts optional overrides for renamed entities, runs one battery at a time through Battery Manual Mode, validates cleanup and migrates interrupted legacy runs. Normal voltage tapering, weekly full charge and passive monitoring remain integrated; notifications retain the battery name, status, initial-to-final delta, improvement and duration, use the persisted formal Cell Delta measurement (or `n/a` when none exists), and wait for idle, SOC restoration and manual-mode-off confirmation without duplicate cancellation notices.
- **Marstek force-mode names are now consistent**: v2, v3, Venus A, Venus D and ESPHome expose `None`, `Charge` and `Discharge`; existing ESPHome entities using the former lowercase spellings remain readable and writable during migration.
- **Venus A/D top-charge handling now completes against the BMS cutoff** (#277): tapered charging remains at 200 W until a debounced cutoff, followed by a 60-second no-charge interval and one formal cell-delta measurement. If the first cutoff is above 3.60 V while SOC is below 100%, the cell is allowed to relax to 3.57 V and one controlled 200 W retry is attempted; only a subsequent confirmed refusal finalizes the charge and measurement state. Venus E top-voltage behavior is unchanged.
- **Support diagnostics no longer need a hidden Configuration Summary sensor**: downloaded diagnostics retain the configured grid, solar-forecast, average-price and three-phase current sensor IDs while continuing to redact hosts, IPs, credentials, serial ports and MACs.
- **Peak shaving limit extended to 20 kW**: the runtime slider accepts `500 W` to `20000 W` in `100 W` steps.

### Fixed
- **Dynamic Pricing rebuilds and pre-slot checks could use full-day energy forecasts** (#263): only the scheduled 00:05 evaluation uses complete daily consumption and solar forecasts. Manual, startup, price-retry, runtime-option, evening and pre-slot reevaluations now use the remaining household consumption and solar, with a windowed excluded-load-adjusted accumulator and the larger of the unspent seven-day average or today's observed-rate projection; unnecessary slots are skipped or per-battery targets are reduced, and notifications and diagnostics distinguish remaining from full-day forecasts.
- **Solar forecasts could receive a hidden 15% reduction outside the scheduled daily evaluation**: intraday and startup reevaluations, Solar Charge Delay and Smart Pre-discharge now use the configured sensor value unchanged. Actual production is subtracted only when calculating energy remaining, while predictive conservatism is controlled explicitly by the Solar Forecast Safety Margin and Predictive Grid Charge Margin settings.
- **Incremental PD could run a full cycle on identical grid-meter publications**: sensor health and cadence use `last_reported`, while P/D and predictive control advance only for a new transformed meter value; unchanged reports no longer trigger a control cycle, fast P1 meters no longer appear slow in Repairs, and stale-safety checks remain active.
- **PD target power and fleet limits could ignore configured battery ceilings** (#252): the target slider now follows the configured fleet's charge and discharge limits, optional system caps apply independently by direction, changes take effect without a reload, and coordinators expose physical, configured and effective limits consistently through `effective_max_* = min(device_max_*, configured_max_*)`. Thanks to @waelha for the original PR.
- **Sessy authentication failures could look healthy and control writes could fail on stale HTTP sessions**: the initial probe validates the protected strategy endpoint, repeated `401` responses collapse into one actionable credential warning, and writes consume responses, rebuild stale keep-alive sessions and retry once after a disconnect.
- **Batteries could be marked non-responsive during startup or disappear from diagnostics after failed reconnection attempts** (#245): Sessy receives a 65-second startup margin, while fresh reconnection failures preserve and increment the active failure counter so unreachable batteries remain visible in diagnostics and alerts. Thanks to @wilsto.
- **Time-slot power overrides could be capped at 2500 W for non-Marstek batteries** (#241): slot selectors now use each battery's configured charge and discharge ceilings, including Anker/SOLIX limits above 2500 W.
- **Disabled excluded-device controls could corrupt the power-flow diagram**: excluded-load configuration now travels in the panel payload, so hiding or disabling the control entity no longer removes that load from the diagram.
- **Solar production sensor unit errors were misleading**: invalid external production sensors now show `W`/`kW` guidance on the Solar production field instead of the forecast sensor's `kWh`/`Wh` message.
- **Dynamic Pricing reevaluation could crash without a solar forecast sensor** (#224): the grid-charging check skips the Home Assistant state lookup when `solar_forecast_sensor` is unset, so installations without solar panels can reevaluate safely. Thanks to @brunosccosta.
- **Marstek Venus E v2/v3 power caps could be overwritten or displayed as 2500 W**: hardware writes use the app-supported 800/2500 W values while the integration preserves and displays the user's lower software limit.

## [1.2.0] - 2026-07-31

### Added
- **Zendure SolarFlow 800-series and 1600 AC+ profiles**: local HTTP onboarding now identifies SolarFlow 800, 800 Plus, 800 Pro and 1600 AC+ from the device API without a manual model selector. Each receives its correct AC control envelope; the AC-coupled 1600 AC+ also omits irrelevant DC MPPT/solar entities.
- **Hoymiles MS-A2 MQTT driver**: adds broker-native telemetry and signed external power control through Home Assistant MQTT, including a command watchdog that restores autonomous `general` mode on unload. Added complete English and Spanish setup guides covering physical commissioning, S-Miles Home MQTT configuration, Omnibattery onboarding, verification, safety and troubleshooting.
- **Sessy local API driver**: adds local HTTP support for Sessy batteries through the Sessy dongle, including battery and energy telemetry, signed power control with the required Sessy strategy selection, and integration with the standard Omnibattery setup flow, coordinator and dashboard entities.
- **Peak shaving for excluded devices** (#107): a new opt-in runtime switch inside Peak Shaving lets the battery cover only the portion of excluded-device demand that would otherwise push grid import above the configured peak limit. Normal home coverage is preserved, inverter and battery discharge limits still apply, and existing installations remain disabled by default.
- **New Home Assistant blueprints**: added optional automations to synchronize the Capacity Protection Limit with a monthly peak sensor, periodically report selected installation states to a central webhook, and automatically dismiss predictive-charging notifications. English and Spanish documentation is included.

### Changed
- **Top-cell voltage raised to 3.60 V**: both the normal 100% voltage taper and Active Cell Balance now use 3.60 V, instead of 3.58 V, for their upper stop and 60-second measurement point. Low-power charging still starts earlier and the battery BMS remains the final cutoff. SOC recalibration after a real BMS cutoff is documented and logged as best-effort because some firmware keeps the previous SOC.
- **Faster dashboard history charts**: the Power chart now reads compact five-minute Recorder statistics and Weekly Energy reads daily statistics, falling back to raw history only for entities without statistics. History refreshes are coalesced so a slow Recorder cannot overlap repeated requests, and the SOC sparkline loads after the visible charts

### Fixed
- **Top-voltage charge control used two competing hysteresis margins**: reaching 3.58 V previously armed both the configurable charge hysteresis and a separate fixed 3% `normal_balance_pause`. The fixed pause has been removed, so the configured charge hysteresis is now the sole recharge threshold after a top-voltage stop.
- **Integration could remain "initializing" with predictive charging disabled** (#217): legacy paused configurations could retain an enabled flag while their runtime override was active. Startup now treats that combination as disabled, preventing a lookup of an unset solar forecast sensor.
- **Round-Trip Efficiency could switch to daily charge/discharge data**: AC-only batteries now always calculate efficiency from their lifetime charge and discharge counters, keeping the metric on one consistent long-term basis across battery models.
- **Zendure total and stored energy could remain unknown despite a configured capacity**: Zendure now explicitly reports that nominal capacity is not available from its local API, allowing the coordinator to inject the configured kWh value. This restores the per-battery total energy, stored energy and calculated cycle sensors, and includes Zendure capacity and stored energy in the system aggregates.
- **Active Cell Balance could inject low-voltage glitches into Cell Delta history**: the discharge-to-charge transition briefly reports Standby and near-zero residual power before the 95 W charge command engages, which could be mistaken for a BMS rejection and publish a 90–100 mV reading between valid top-voltage measurements. New charge legs now receive a 10-second engage grace, and below-stop rejection diagnostics no longer feed the Cell Delta sensor, four-reading average or trend. Existing stored rejection readings are filtered when balance entities are restored.
- **Dynamic excluded loads could keep the battery discharging after solar production dropped** (#205): Dynamic Power Control now blocks battery discharge while an active excluded device has Cover Home disabled. The block is registered before the controller's deadband return, so a fast grid meter can no longer leave a stale discharge command hiding import from a self-regulating wallbox.
- **Active Cell Balance could release Solar Charge Delay for every battery**: enabling balancing on one battery now bypasses the delay only for that battery's explicit balance commands. Other batteries remain blocked from grid charging, including during the per-battery minimum-SOC floor phase.
- **System daily charge/discharge energy could briefly drop during an integration reload**: per-battery accumulators now suppress coordinator callbacks until same-day restoration finishes, and the system aggregates restore their prior value, wait for every source to report the current local date, and reject same-day decreases. This prevents false meter resets and inflated Home Assistant Energy Dashboard statistics.
- **Fast P1 meters could be reported as slow when consecutive readings were identical**: grid-sensor cadence and stale-data health now use Home Assistant's publication timestamp instead of the last value-change timestamp, so a meter reporting every 4 seconds no longer appears to update every 12–20 seconds while its power value remains unchanged.
- **Anker battery power could briefly report 0 W while actively charging or discharging**: isolated near-zero Modbus readings are now ignored while a non-zero power setpoint remains active. A genuine idle state is still published after three consecutive near-zero readings. Thanks to @wouterbouvy.
- **Marstek daily charge/discharge energy now follows one consistent reset path**: Venus E v2/v3, Venus A and Venus D derive their daily sensors from the reliable lifetime counters and reset them at local midnight. Updating mid-day preserves the greatest value already recorded for the current day.
- **Time-slot predictive-charging notifications could report an incorrect grid-charge amount**: the notification now reports the planned grid energy that actually determines the predictive SOC target. Forecast solar surplus is shown as an energy-balance estimate after expected consumption, rather than as a guaranteed battery top-up.
- **Excluded-device control labels now use the configured entity name** (#187): Enabled, Solar Surplus, Dynamic Power Control, Cover Home and Exclusion % controls now prefix their labels with the source entity's Home Assistant name instead of its `entity_id`. If the source entity is unavailable, the previous readable ID-derived label remains as a fallback.
- **Marstek User Work Mode was not written to the battery**: changing Manual, Self Consumption or AI Optimization now writes Modbus register 43000 on Venus E v2/v3, Venus A and Venus D.
- **Unusable price and solar-forecast data is now surfaced in Home Assistant Repairs** (#173): after two hours of sustained failure, Omnibattery warns when price slots cannot be parsed or a configured solar forecast is unavailable or invalid. The issue clears automatically when the feed recovers, preventing price-aware charging and solar-dependent decisions from failing silently.
- **Dashboard history charts could render before their cards existed**: Recorder requests now start only after the Summary cards are mounted, so a fast response cannot leave the Power chart blank until a later UI repaint.
- **Weekly Energy could show massively inflated daily charge/discharge values**: daily counters reset at midnight, while Recorder normalizes their cumulative sum. The chart now uses each day's final counter state instead of that normalized change, preserving the real daily total.
- **Non-responsive batteries during charging are now detected and recovered**: charge commands that are acknowledged but do not deliver power now use the same retry, wake and exclusion flow as failed discharge commands. A direction-change grace period avoids false positives while slow inverters engage, and batteries at a legitimate BMS full-charge cutoff are not flagged as unresponsive.

## [1.1.0] - 2026-07-25

### Added
- **Anker SOLIX Solarbank Max AC and Solarbank 4 E5000 Pro driver**: adds native Modbus TCP support for monitoring and controlling the Solarbank Max AC and Solarbank 4 E5000 Pro through the same Omnibattery control loop, dashboard and Home Assistant entities as the other supported batteries. Thanks to @wouterbouvy.
- **Official Home Assistant Nord Pool support for dynamic pricing**: the existing Nordpool provider detects official-integration entities, requests today's slots through `nordpool.get_prices_for_date`, selects the entity's market area, converts currency/MWh to currency/kWh and refreshes hourly. Existing HACS Nordpool sensors continue using `raw_today` / `raw_tomorrow` without configuration changes.
- **Dynamic power control for telemetry excluded devices**: a new per-device setup option and runtime switch lets flexible loads such as self-regulating wallboxes claim changing PV surplus before battery charging. A shared device-active / EV-charging state sensor closes the cold-start gap before measured demand appears and also serves new no-telemetry EV setups; legacy configurations remain compatible. Cover Home is now available in both the initial and options flows.
- **Optional minimum arbitrage margin for dynamic pricing** (#115): charging slots can be filtered by expected discharge price, round-trip efficiency and the required minimum margin, avoiding cycles whose price spread would not cover conversion losses. It is disabled by default and combines with the existing maximum charge-price threshold. Thanks to @syphernl.

### Changed
- **Backup offgrid threshold range extended to 2500 W**: setup, options and the runtime Number entity now expose the same range, so large permanent offgrid loads can be configured consistently.
- **Time-slot naming unified**: the configuration and options flows, dashboard help and documentation now call them “Time slots”, reflecting that each can independently control both charging and discharging.

### Fixed
- **Control-tab sliders could collapse in narrow automatically sized cards**: control cards now adapt their internal layout to the actual card width, placing labels above their controls when needed so sliders remain usable across screen sizes, Home Assistant sidebar states and custom grid layouts.
- **Venus E v3 daily charge/discharge energy could report incorrect values**: the unreliable daily Modbus registers are no longer polled; daily values are now derived from the reliable lifetime charge and discharge counters, matching the Anker implementation. Updating mid-day preserves the value already reported for the current local day.
- **A battery stuck in Standby could reconnect forever without reaching final non-responsive exclusion** (#26): recovery-only Standby writes now preserve the active failure episode and one-shot wake budget, so an unresponsive battery is excluded after the second threshold instead of restarting the cycle. Charging power can no longer be mistaken for delivered discharge, failed RS485 re-enables are reported as unsuccessful wake attempts, and cooldown diagnostics no longer show expired exclusions. Thanks to @engelsofta.
- **Healthy BMS reads could hide failed inverter and control telemetry** (#26): safety-critical register groups are tracked independently and trigger one fresh reconnect after three consecutive failures.
- **HACS Nordpool sensors configured to display cents were treated as major currency units**: `price_in_cents` and the energy scale (`MWh`, `kWh` or `Wh`) are normalized before scheduling, threshold checks, arbitrage calculations and diagnostics.
- **Solar Charge Delay unlocked too early when only its 30% safety cushion was missing** (#137): price-driven predictive modes now hold the delay until the cheapest feasible hour when the remaining net solar still covers the bare battery need; genuine energy deficits still unlock immediately. Thanks to @syphernl.
- **Venus A/D battery card mixed AC output with cell flow** (#93): the per-battery view now separates AC input/output from net cell charge/discharge, including MPPT contribution, and labels the inverter state explicitly. Thanks to @syphernl.
- **PD could remain unable to charge at minimum SOC with a slow or temporarily stalled grid sensor** (#117): stale safety recalculations no longer erase an armed direction-flip timer. The latest grid reading now remains authoritative for up to 65 seconds regardless of polling rate. Sensors updating every 10 seconds or more are accepted but surfaced through setup guidance and a single Home Assistant Repairs warning per integration run, without recurring log warnings. Thanks to @syphernl.
- **Slow Modbus gateways no longer block Home Assistant startup**: control cycles run as background tasks, so retrying a gateway cannot delay the rest of the boot.
- **RS485 Control Mode could get stuck in either direction on Venus v3 batteries** (#92): both transitions recreate the connection, use the RS485-specific command and confirm register 42000 instead of trusting the write acknowledgement.
- **Peak shaving could retain a small grid-charge command while conserving**: when the SOC is below the protection threshold and household demand is below the peak limit, the controller now forces the battery idle while still allowing genuine solar-surplus charging.
- **Voltage taper could falsely treat an idle battery as a BMS cutoff**: the top-of-charge cutoff now counts only when the integration actually commanded charging.
- **A battery could remain in Standby after a tapered full charge without being detected** (#26): after the discharge-engagement grace period, an ACKed command with no delivered power enters the wake/reconnect and non-responsive exclusion flow.
- **Dynamic pricing could select more charging slots than the battery could store** (discussion #87): planned grid energy is capped by each battery’s real headroom to `max_soc`, and that value now drives both scheduling and predictive SOC targets.

## [1.0.0] - 2026-07-13

> ### ⚠️ Major change — new repository, integration renamed to “Omnibattery”
> This is the continuation of *Marstek Venus Energy Manager* (`ffunes/marstek-venus-energy-manager`), now living in a **new repository** — [`ffunes/omnibattery`](https://github.com/ffunes/omnibattery) — and multi-brand (Marstek + Zendure). The HA domain also changed (`marstek_venus_energy_manager` → `omnibattery`). Because HACS cannot rename a custom integration's domain/folder in place, this is **not** an in-place update from the old repo: you install the new repo and migrate across to it. **Everything is preserved** — configuration, entity IDs (they stay `marstek_venus_*`), recorder history, long-term statistics, dashboards and automations.
>
> **How to migrate (take a Home Assistant backup first; your data is safe at every step):**
> 1. **Update the old integration to its final release first.** That build writes a recovery snapshot of your full configuration to disk, so nothing is lost even if the old integration is later removed.
> 2. In **HACS → ⋯ → Custom repositories**, add `https://github.com/ffunes/omnibattery` (type: Integration) and install it. Leave the old `marstek-venus-energy-manager` repository in place for now.
> 3. Restart Home Assistant, then go to **Settings → Devices & Services → Add Integration → Omnibattery**.
> 4. **Confirm the migration** when prompted. If your old config is still present it migrates seamlessly; if you had already removed the old integration, it offers to **restore from the snapshot** written in step 1. Either way it recreates your config on the new domain and re-links every entity, its history and stored state.
> 5. Once Omnibattery is running, remove the old `marstek-venus-energy-manager` integration and repository from HACS.
> 6. Hard-refresh the browser (**Ctrl+F5**) so the renamed sidebar panel loads.

### Added
- **Zendure SolarFlow support**: drives Zendure 2400 AC / AC Pro / AC+ over local HTTP, auto-detecting the model — same control loop, sensors, dashboard and translations as Marstek.
- **LilyGo RS485 / ESPHome driver**: Marstek batteries bridged by the [marstek-lilygo-rs485](https://github.com/whyisthisbroken/marstek-lilygo-rs485) firmware are controlled through the ESPHome device's HA entities.
- **Modbus serial / RTU support** (#350): add a Marstek battery by serial port path (e.g. `/dev/ttyUSB0`) instead of an IP; fixed at 115200 8N1.
- **Tibber price provider for dynamic pricing**: no price sensor needed — polls `tibber.get_prices` (today's slots, tomorrow's after ~13:00) and refreshes hourly.
- **No-PD direct-tracking mode** (opt-in): the battery follows the consumption sensor 1:1 in a single cycle instead of the PD control law, with a command-delay slider to debounce fast meters.
- **Feedforward on confirmed load steps** (PD mode): a kettle/oven-sized load step is covered in one deadbeat cycle (~5-7 s) instead of the ~13 s exponential approach; two-sample confirmation and pulse guards keep meter spikes and induction hobs on the stable slow path.
- **Temperature-based charge power limiting** (opt-in): linear derate of charge power as a battery's temperature crosses a configurable limit and band; optional discharge derate too. Thanks to @syphernl.
- **Diagnostics and system health platforms**: per-battery connection/driver diagnostics and a system health card. Thanks to @syphernl.
- **Separate discharge price floor** (#408, dynamic pricing): distinct charge/discharge thresholds with an idle band between them; both exposed as live `number` entities.
- **Guaranteed minimum SOC floor** (#417, predictive charging): forces an overnight grid charge to reach at least the configured SOC by the end of the window, even with no forecast deficit.
- **Up to 3 predictive charging windows** (Time Slot mode), each with its own start/end and days.
- **Per-device exclusion % slider** (0–100%): controls how much of an excluded device's demand stays off the battery, instead of all-or-nothing.
- **"Cover Home" switch per excluded device** (#42): opt-in so the battery covers the home's own load while a solar-surplus device runs, importing from grid only for the device itself.
- **Simplified onboarding**: weekly full charge, solar charge delay, temperature charge limit, capacity protection, hourly balance and PD controller removed from the setup wizard — new installs configure everything live from the dashboard. Existing installs keep their settings.
- **Many more dashboard controls**: weekly full charge switch, price-based discharge switch, hourly-balance sliders, charge-delay balance deadband, system power limits toggle, delay-weekly-full-charge toggle, re-evaluate-prices button, and help tooltips for the new features.
- **Arrangeable and hideable control cards**: an *Arrange* mode on the Control tab lets you drag feature cards into a fixed layout and hide the ones you don't use, persisted per browser.
- **Synthetic energy totals survive a delete + re-add (Zendure)**: lifetime charge/discharge kWh are backed up keyed by device serial in a delete-proof Store.

### Changed
- **Rebranded to Omnibattery**: new repo and HA domain, with a seamless migration that preserves entity IDs, recorder history, long-term statistics and stored state (see the notice above).
- **Opt-in rename of system entities to `omnibattery_*`**: trigger HA's **Recreate entity IDs** to rename `sensor.marstek_venus_system_*` in place (history preserved); new installs get the Omnibattery IDs from the start. Automations referencing old IDs must be repointed manually.
- **Charge hysteresis is now mandatory** (min 2%): the per-battery enable toggle is gone; batteries that had it off get the 2% floor.
- **Hourly net balance flagged as Spain-only** (RD 244/2019) in the setup/options flow.
- **Voltage taper power raised from 95 W to 200 W** to keep the cell stable in the CV-like taper zone.
- **Slow actuators (Zendure HTTP) skip the hot-path readback**, so they no longer block the shared control loop; the loop cadence is not slowed to the fleet's slowest battery.
- **Faster response to load bursts**: the grid-sample filter passes large steps straight through instead of smoothing them.
- **Fresher battery power feedback after a command change**: delivered power polls at 1 s for a few seconds after each new setpoint.
- **Non-responsive exclusion cooldown is now flat** (5 min): removed dead backoff code that never escalated.
- **Discharge-window chip shows the active slot number** (`Activa · Franja N`).

### Fixed
- **Discharge dropped to 0 W for 5-40 s on downward load steps**: the transient export while the discharger ramped down made the incremental PD cross zero and ping-pong with another battery; a charge↔discharge flip must now persist past the actuator settle window.
- **False `ack_mismatch` errors and 5-min pool exclusions on laggy RS485 bridges** (#77): the post-write echo is accepted within a tolerance (10%, 100 W floor); exact verification is deferred to the poll.
- **Battery reporting a 0 W power limit crashed the control cycle**: zero-limit batteries are now skipped by the load-sharing selector.
- **Lost RS485 control / battery exporting after silently dropping forced mode** (#434): recovery now re-asserts RS485 without the off-step (which handed control to the battery's internal logic), forces standby, and reconnects fresh when the re-assert doesn't take — no HA restart needed, including after a full-charge cutoff.
- **Wake nudge excluded the battery for 5 minutes even when it fixed the fault**: one grace cycle after a successful wake before excluding for real.
- **Backup Function switch had no effect (all models)**: register 41200 was missing from the register map.
- **Backup-socket load counted as battery discharge with the grid up** (#33): off-grid output now counts only when the inverter is in Backup Mode.
- **pymodbus "transaction_id mismatch, Skipping" errors + discarded late replies**: retries now run inside pymodbus (same transaction id per retry), so late answers are consumed. Requires pymodbus>=3.8.0.
- **Modbus retry backoff read a deprecated event-loop clock**. Thanks to @syphernl.
- **Directional hysteresis was one-shot**: the flip-suppression memory now persists across idle cycles.
- **Min charge/discharge power created a dead zone**: steady loads below ~minimum/kp are now covered — the controller engages at the minimum when the over-correction lands inside the deadband.
- **Min-SOC discharge ping-pong**: discharge eligibility is latched at min_soc until SOC recovers 2% above it.
- **Relay min-ON time never held**: the dwell is now timed from the moment idle is requested (not from engagement), and direction swings can no longer bypass it.
- **Charge delay unlocked early on balanced-forecast days** (#4, #13): the deficit gate now uses the scheduling haircut and a configurable deadband, and holds until the cheapest import hour. Thanks to @syphernl.
- **PV-surplus charge delay releases in the cheapest sustained price window** (#12, #18): candidate starts are scored by the duration-weighted price over the whole charge; applies only in price-driven modes and never moves the release later. Thanks to @syphernl.
- **Transient no-forecast no longer disables Solar Charge Delay for the whole day** (#11): `no_forecast` unlocks re-arm as soon as the forecast recovers. Thanks to @syphernl.
- **Solar charge delay let a higher-SOC battery overshoot the setpoint**: the SOC floor is now enforced per battery.
- **Weekly full charge stalled an imbalanced pack at 3.58 V**: the delta-V measurement steps aside during an active weekly charge so the taper reaches the real BMS cutoff.
- **Weekly full charge stopped near the top on a solar lull**: a BMS cutoff now only counts while the battery is commanded to charge yet refuses.
- **Charge hysteresis never latched when the BMS cut off below 99%** (e.g. a v2 stopping at 98%): taper-zone arming now runs outside weekly charge too.
- **Daily energy sensors could reset mid-day**, doubling reported cycling in the Energy Dashboard: a 0 reading is only trusted near local midnight.
- **Daily/predictive home consumption inflated with an inverted grid meter**: the daily total and predictive estimate now apply the `meter_inverted` correction.
- **Consumption average skewed by non-operating days** (#46): the history window is now 7 *operating* days; stale defaults are purged on startup.
- **Predictive-charging notification quoted nonsense grid/solar numbers** (#46) on floor-driven charges.
- **Slot-exit cleanup skipped on solar-sufficient days**, silencing the next day's initial evaluation and notification.
- **Dynamic pricing charged the whole cheap slot instead of the calculated deficit** (#409): charging now stops at the same `energy_deficit_kwh` the scheduler used.
- **Evening grid-charge reevaluation overcharged on short-solar days** (#409): now sizes to the projected deficit until midnight.
- **Dynamic pricing missed cheap midday slots after an overnight drain** (#411): a SOC-drop trigger re-evaluates upward, counting the day's still-to-come solar forecast pre-dawn.
- **Voltage taper oscillated between full power and taper power**: the latch now releases only after the cell drops to 3.44 V.
- **Energy-flow Solar node showed double the production on DC-coupled systems** (#407).
- **Excluded device with "Allow solar surplus" still partly charged from the battery** (#421/#415): only the real surplus (`solar − home_base_load`) is credited, shared across devices.
- **Recorder database bloat from diagnostic binary sensors**: large per-cycle attribute payloads are no longer recorded.

### Internal
- **Source reorganisation into subpackages**: 18 modules moved into `sensors/`, `control/`, `tracking/`, `infra/`; root keeps only the HA platform files.
- **Driver abstraction layer**: all hardware access goes through a brand-agnostic `BatteryDriver` — the foundation of multi-brand support. `drivers/`.

---

*History inherited from [Marstek Venus Energy Manager](https://github.com/ffunes/marstek-venus-energy-manager) (predecessor integration)*

## [2.0.6] - 2026-06-27

### Added
- **Config backup for seamless rebrand migration**: on setup and on every options change, the integration writes each config entry's data and options to a HA Store under the fixed key marstek_venus_energy_manager.config_backup. The key is domain-independent and survives a config-entry deletion, so the upcoming Omnibattery build can restore the full configuration even when the user removes the integration manually before reinstalling. config_backup.py, __init__.py.

## [2.0.5] - 2026-06-20

### Added
- **Total Solar Power sensor** (#391): a system-level `sensor.marstek_venus_system_solar_power` (W) summing the external solar sensor and every Venus vA/vD unit's MPPT inputs — the live counterpart of Daily Solar Production, usable in HA's Energy dashboard. Added only on systems with DC-coupled PV (vA/vD). `sensor.py`.

### Fixed
- **Solar node opened only the external inverter** (#391): on vA/vD systems the dashboard Solar node displayed external + MPPT but clicking it opened just the external sensor (or nothing when none was configured). It now links to the new Total Solar Power sensor, matching the displayed total. `__init__.py`, `frontend/marstek-panel.js`.
- **Charge/Discharge blocks linked to AC-only power on solar models** (#347): on vA/vD the SOC card's Charge/Discharge stats show real cell power (AC + DC MPPT), but clicking opened the AC-only System Charge/Discharge Power sensor, so the number didn't match. A new `sensor.marstek_venus_system_battery_cell_power` (signed AC + MPPT, vA/vD only) now backs those blocks; non-solar systems keep the AC-only sensors. `sensors/aggregate_sensors.py`, `sensor.py`, `frontend/marstek-panel.js`.
- **Weekly full charge completed prematurely at ~95% SOC** (#394): the weekly cycle ended as soon as a cell hit 3.58 V, even when the BMS still reported ~95% — closing it before the pack was full. It now completes only when the battery is genuinely full: reported SOC 100%, or a confirmed BMS cutoff (charge ≤10 W in Standby for 5 consecutive cycles). During the weekly charge the 3.58 V pause is lifted so charging keeps going at the tapered 95 W up to the cutoff, and that cutoff is now recognised even while the pack sits in the top taper zone (≥ 3.48 V) but mis-reports SOC (coulomb drift). On completion the configured max SOC is restored. Separately, the 100% voltage taper now also engages when `max_soc` is below 100% (previously only at exactly 100%). The **Weekly Full Charge** sensor now exposes a `batteries` attribute with per-battery SOC, BMS-cutoff cycle count and a completion snapshot (`soc_at_completion`, `max_cell_voltage_at_completion`, `completion_reason`) for diagnostics. `control/max_soc_charge.py`, `control/weekly_full_charge.py`, `sensor.py`.
- **Home Consumption sensor had duplicate "system" in entity ID** (#387): entity ID was `sensor.marstek_venus_system_system_home_consumption` (double `system`) instead of `sensor.marstek_venus_system_home_consumption`. The dashboard Energy Flow panel and consumption backfill both referenced the wrong ID, making the Home node unavailable. Migrations on upgrade rename both the `unique_id` and the registry `entity_id` (the latter is not derived from `unique_id`, so it must be renamed explicitly; skipped if the target id is already taken). `sensors/aggregate_sensors.py`, `tracking/consumption_tracker.py`, `__init__.py`.
- **Min SOC dashboard slider allowed values below 12% on v3/vA/vD**: the software SOC limit entity for batteries without hardware cutoff registers had a native minimum of 5%, letting users drag it below the 12% floor enforced everywhere else. Now clamped to 12%. `number.py`.
- **Manual Mode off could corrupt PD state mid-cycle**: `async_turn_off` reset `error_integral`, `_active_charge_batteries`, etc. without holding `_control_lock`, so a running control cycle could observe a partially-reset state. Reset now happens inside `async with _control_lock`. `switch.py`.
- **PD controller stuck after all batteries hit max_soc simultaneously** (#390): `_stop_blocked_active_batteries` called `.remove()` after an `await`, which raised `ValueError` if `switch.async_turn_off/on` reset the list during that suspension; the uncaught exception aborted `_run_control_cycle`, freezing the controller at setpoint 0 with no recovery. `__init__.py`.
- **Home Consumption wrong with inverted grid meter**: when `meter_inverted` is enabled, Home Consumption was calculated with the raw (wrong-sign) grid value instead of the negated one, causing inflated or negative readings. `aggregate_sensors.py`.
- **Predictive charging evaluated at midnight instead of 00:05**: the ±5 min polling window around 00:05 included 00:00:00–00:10:00, so the first coordinator cycle after midnight triggered the daily evaluation instead of waiting for 00:05. Replaced the polling check with `async_track_time_change(hour=0, minute=5, second=0)`. `pricing/engine.py`, `__init__.py`.
- **Energy Flow Home node hit 0 with an "additional" excluded device**: the panel subtracted every excluded device's power from the Home node, but "additional" devices (`included_in_consumption` = false) are not in the home sensor, so subtracting them drove Home to 0. Now only the `included_in_consumption` portion is subtracted. `frontend/marstek-panel.js`.

## [2.0.4] - 2026-06-17

> ⚠️ **Heads-up — entity IDs on new installs**: entity IDs are now built from the English translation key (e.g. `sensor.marstek_venus_1_ac_power`) instead of the localized display name. **Existing entity IDs are kept untouched.** If you rebuild the device (delete entities/device and re-add the integration), new IDs will be in English — update any dashboards, automations, or scripts that referenced the old localized IDs.

### Changed
- **Home consumption always derived**: the legacy `household_consumption_sensor` is fully removed from all calculations (config flow already dropped it in 2.0.1). Home consumption is always grid + battery AC + solar. A v5→v6 migration strips any stale key. "Solar produced today" now reads the measured solar+MPPT daily total instead of the household-balance accumulator. `consumption_tracker.py`, `aggregate_sensors.py`, `__init__.py`.
- **English entity IDs for new installs**: entity IDs now use the English translation key instead of the localized display name, so they no longer vary by UI language. Friendly names stay localized. Battery binary sensors (WiFi/Cloud/Balancing) also moved to `translation_key`; added missing `balancing_mode` translation in all languages. `entity_naming.py`.
- **Reduced Modbus bus traffic** (#361): control writes are skipped when the battery is already in the commanded state (discharge re-sent only if the battery stops delivering); the post-write readback now runs every 5th write; contiguous registers (cell voltages, charge/discharge power, v2 cutoff group) are read in a single Modbus request on all models (v3/vA/vD/v2). `modbus_client.py`, `coordinator.py`, `__init__.py`.

### Fixed
- **Home Consumption inflated by disconnected battery**: a unit that dropped mid-discharge kept a frozen `ac_power` still summed into Home/Solar/Charge/Discharge aggregates while the grid meter already carried the load. Aggregates now skip unavailable units. `consumption_tracker.py`, `aggregate_sensors.py`.
- **Round-Trip Efficiency on Venus A/D** (#325): fixed >100% readings (AC-side cumulative ratio blew up on partial cycles; sensor now measures real conversion loss while MPPT=0, per-direction, clamped ≤100%) and a follow-up where efficiency stayed "unknown" on DC-only-charge units (now estimates from whichever leg has been sampled, switching to the real product once both exist). Per-leg `charge_efficiency`/`discharge_efficiency` exposed as attributes. `calculated_sensors.py`.
- **Daily solar production ignored Venus-connected PV** (#354): daily total now sums external solar + each vA/vD unit's MPPT power; entity is created whenever either source exists. `consumption_tracker.py`, `sensor.py`.
- **Integration stuck on "initialising" / crash on disabled sensors** (#355): disabling any of several entities (`balance_neto`, aggregate sensors, cell-balance diagnostics) raised `RuntimeError: Attribute hass is None` inside the control cycle, stalling the PD loop or breaking the coordinator listener. All sensor pushes now guard on `hass is None`. `hourly_balance.py`, `aggregate_sensors.py`, `balance_monitor.py`.
- **Solar-surplus excluded device caused charge/discharge oscillation**: when a device with *Allow solar surplus* drew more than current solar production, the sign-conditional adjustment had no stable fixed point and the battery bounced every few seconds. Adjustment is now `max(0, device_power − solar_power)`; without a solar sensor, discharge is blocked while the device is active. Also fixes a silent ×1000 scaling error when the power sensor reports in kW. `external_loads.py`, `__init__.py`.
- **Evening/startup ignored cheaper next-day slots** (#356): after ~13:00, tomorrow's EPEX/Nordpool prices were ignored — the horizon now extends to `max(end_of_day, now + 12 h)` so overnight cheap slots are considered. `__init__.py`.
- **EV charger cut-off ignored non-English charging states** (#358): added NL/DE (laden), CA/PT (carreg), IT (caricand/carica), SV (ladd), NO/DA (lading). `external_loads.py`.
- **Predictive charging backfill ignored disabled excluded devices**: disabled devices were still subtracted when backfilling consumption history, inflating/deflating the forecast. `consumption_tracker.py`.
- **v3 batteries marked non-responsive near full / charge ping-pong**: charge pause now also latches on the BMS-cutoff signature (~0 W in standby at top zone), not only at 3.58 V; high-SOC standby treated as expected BMS-full (not a fault); SOC recalibration threshold raised 90→99 % so a stuck pack is driven to one BMS cutoff. `__init__.py`, `integration_const.py`.

### Internal
- Automated test suite (pytest) + CI on every PR. `tests/`, `tests.yml`.
- `external_loads`, `power_distribution`, `charge_delay`, `pricing`, and `max_soc_charge` modules extracted from `__init__.py`; behavior unchanged, guarded by characterization tests. `const.py` split into a `const/` package (all imports unchanged).

## [2.0.3] - 2026-06-10

### Fixed
- **v3 reconnect storm**: failed reads/writes no longer tear down and reopen the TCP connection (v3 firmware holds a single connection slot); reconnection is owned by the coordinator's health gate, and a fresh connect waits 1 s after closing so v3 can release its slot.
- **Inter-message delay was never applied**: `message_wait_milliseconds` is not a pymodbus feature, so the configured spacing (150 ms for v3/vA/vD) was silently ignored and registers were read back-to-back. The client now sleeps the configured delay after every Modbus request.
- **Battery charged/discharged at max power with slow grid sensors (~30 s)**: the PD loop scales its incremental P term by elapsed/dt, which multiplied the gain ~15× for a 30 s sensor (vs ~1× at 2 s) — an open-loop step far past the stability bound, overshooting and reversing each update into rail-to-rail oscillation. P scaling is now capped to the discrete stability bound (`kp·ratio ≤ 1`), and the stale-sensor safety recalc no longer integrates P on already-acted-on data (windup on sensors slower than the ~30 s watchdog). `__init__.py`.

## [2.0.2] - 2026-06-09

### Added
- **Telegram notification blueprint**: forwards Home Assistant persistent notifications to a Telegram chat, filtered by default to only this integration's notifications. Thanks to Adrià for the original automation. `persistent_notification_to_telegram_blueprint.yaml`.

### Changed
- **Persistent notification IDs namespaced** with a `marstek_venus_` prefix so automations can reliably target only this integration's notifications (the blueprint above filters on it). Note: breaks automations referencing the old IDs. `const.py`.
- **Venus D charge/discharge limit raised to 2500 W** (was 2200): firmware 149 supports the higher rating. The power sliders, setup/options flow, and dashboard panel now allow up to 2500 W. Existing Venus D configs keep their saved value — re-set the slider to use the new ceiling. `const.py`.

### Fixed
- **Spurious active-balance cell-delta readings below the top voltage**: the BMS charge-rejection test fired on transient ~0 W reads (charge ramp-up, current taper near 3.58 V) even when the BMS was not cutting, logging low-vmax deltas that distorted the balance history. Rejection now must persist 3 cycles before recording a measurement. `active_balance_mode.py`.
- **Control-tab cards overflowed at ~1080p**: sliders collapsed to the knob and values/buttons spilled outside the card box on narrow screens. The settings blocks now lay out in a responsive grid that adapts the column count to the window width (collapsing on narrow screens), and section labels can wrap, so nothing crushes or overflows. `marstek-panel.js`.
- **Charge taper pinned v3 cells at the top voltage, blocking discharge** (#293): the taper re-evaluated every cycle and re-paused whenever the cell touched 3.58 V, holding it there and leaving some v3 BMSs stuck in standby (ACK ok, ~7 W out) when discharge was commanded near full SOC. The pause now latches once the top voltage is reached and stays stopped — no re-trickle — releasing only after SOC drops a small margin (battery actually discharged). `const.py`, `__init__.py`, `switch.py`.
- **Round-Trip Efficiency read >100% on Venus D/A with DC solar**: the AC-side charge counter can't see DC-coupled PV charging the cells, while discharge counts everything, so the ratio overshot. On D/A units the sensor now integrates the true terminal power (`battery_cell_power` = `battery_power` + MPPT) by sign and persists the totals across restarts; AC-only models keep the accurate hardware counters. `calculated_sensors.py`.

## [2.0.1] - 2026-06-08

> **Upgrade notes** (no manual action required unless stated):
> - **Hard-refresh the browser** after updating (**Ctrl+F5**, or Cmd+Shift+R on macOS) so the new dashboard panel loads — a cached panel may otherwise persist.
> - **Config entry auto-migrates v3→v5.** PD gain defaults are lowered (see below) for installs still on the old defaults; hand-tuned gains are untouched. Min/Max Cell Voltage sensors the integration had disabled are re-enabled (user-disabled ones are left alone).
> - **PD control is now event-driven.** `pd_max_power_change` is applied per cycle, so the faster cadence raises the effective ramp rate — **lower it if the response feels abrupt**.
> - **Default PD gains lowered to Kp 0.35 / Kd 0.3** (was 0.65 / 0.5) to curb overshoot.
> - **Household consumption sensor removed from the setup/options flow.** Home consumption is now derived from grid + battery + solar; a previously configured sensor is still honoured, but only when no solar production sensor exists.
> - **Per-battery Work mode dropdown removed from the dashboard** (the integration manages work mode; the `user_work_mode` entity still exists).
> - **Max Contracted Power relocated** from each predictive-charging mode to the initial setup step / Sensors section, the "ICP" acronym was dropped from all UI labels, and it now caps grid import in **every** mode (previously only while predictive grid charging).

### Added
- **PD tuning profiles**: New `select.*_pd_tuning_profile` with one-click presets (Very Smooth/Smooth/Balanced/Aggressive) that set all four PD params at once, plus Custom for manual tuning; manual slider moves fall back to Custom automatically. `const.py`, `select.py`.
- **PD Control Quality sensor**: New `sensor.marstek_venus_system_pd_control_quality` (W, grid-error RMS) with `oscillation_per_min`, active params/profile, and a `recommendation` attribute so the effect of tuning is visible. `aggregate_sensors.py`, `__init__.py`.
- **PD Relay Cooldown**: New `number.*_pd_relay_cooldown` (s, default `0` = disabled, opt-in). Once the battery engages it stays on at least this long before returning to idle, stopping relay on/off chatter when grid hovers at the deadband edge during solar ramp-up/down. While held it runs at the configured PD min charge/discharge power, or 100 W if that is 0. Large imbalances bypass it. `const.py`, `__init__.py`.
- **PD Min Cycle Interval**: New `number.*_pd_min_cycle_interval` (s, default `1`; `0` = disabled). Caps how often the event-driven control loop runs — grid-sensor updates arriving closer together than this are dropped, so a fast-publishing meter can't flood slow Modbus bridges (e.g. Elfin EW11) with write bursts. The 2 s safety timer is never gated, so control never stalls. `const.py`, `__init__.py`.
- **Predictive Grid Charge Margin**: New `number.*_predictive_grid_charge_margin_pct` (%, default `0` = off, opt-in). Inflates the grid-charge amount over the solar-deficit to hedge optimistic solar forecasts or worse-than-expected weather — e.g. a 2 kWh grid need at 50% charges 3 kWh. Applies to the predictive target SOC and the dynamic-pricing evening re-evaluation; capped at the gap to max SOC. Also in the setup wizard and Control tab. `const.py`, `__init__.py`, `config_flow.py`, `marstek-panel.js`.
- **SOC recalibration attempt on a stuck top voltage**: when the charge tapper pauses at the top cell voltage (3.58 V) but the BMS still reports SOC below 90%, the charge keeps running at the tapered power until the BMS itself cuts off, *attempting* to make it recalibrate SOC to 100%. Best-effort — whether the cutoff actually resets the SOC depends on the BMS firmware, so it is not guaranteed to fix a drifted reading. Self-limiting: stops at the BMS cutoff and only re-arms after the battery leaves the top zone. `const.py`, `__init__.py`.
- **Non-responsive reason on the diagnostic sensor**: the Non-Responsive Batteries sensor now reports *why* a battery is flagged — `modbus_write_failed`/`modbus_exception` (write failed), `feedback_timeout` (write accepted, readback never followed), `ack_mismatch`, `standby_no_delivery` (inverter in standby) or `non_delivery` — plus `retry_attempted`/`wake_attempted` flags. Modbus/ACK failures now also count toward exclusion, not just non-delivery. `coordinator.py`, `non_responsive_tracker.py`, `__init__.py`, `sensor.py`.
- **RS485 wake nudge before excluding**: when a battery that ACKs but delivers 0 W is about to be marked non-responsive (final consecutive fail), RS485 control is toggled once — disable (0x55BB), wait 1 s, re-enable (0x55AA) — as a last-ditch attempt to force it out of standby. The toggle (not a plain re-assert) is needed so the battery actually clears its state. One shot per exclusion, not per cycle. Skipped when RS485 control is user-disabled. `__init__.py`.
- **Control tab help tooltips**: Each Control-tab section header (ⓘ button) and slider/switch (dotted label) now shows its options-flow explanation on hover and tap. `marstek-panel.js`.
- **Catalan translation**: Added `translations/ca.json` with full UI translation to Catalan.
- **Solar Power sensor (Venus D/A)**: New per-battery `sensor.*_solar_power` summing MPPT inputs into one DC-coupled PV figure (W). vA/vD only, enabled by default. `const.py`, `calculated_sensors.py`.
- **Battery Cell Power sensor (Venus D/A)**: New per-battery `sensor.*_battery_cell_power` = `battery_power + solar`, the real cell flow after adding back DC PV. vA/vD only, enabled by default.
- **Home Consumption system sensor**: New `sensor.marstek_venus_system_home_consumption` (W) exposing the flow diagram's derived home load; the **Home** node opens it when no household sensor is configured. `aggregate_sensors.py`.

### Changed
- **PD control is now event-driven (hybrid)**: The control cycle triggers on each new grid-sensor value (native cadence) instead of only the 2.0 s timer, which stays as a watchdog; overlapping triggers are serialized by a lock. **Note:** `pd_max_power_change` is per-cycle, so faster cadence raises the effective ramp rate — lower it if the response feels abrupt. `__init__.py`.
- **PD made cadence-independent and noise-robust**: The P term and rate limiter now scale with real elapsed time (so tuning no longer drifts with the variable event-driven cadence), the grid sensor and derivative are smoothed with time-constant EMAs instead of fixed-sample averages (less PWM/meter-noise injection), and a back-calculation anti-windup re-anchors the control base to measured AC power when batteries can't deliver the commanded power (prevents overshoot/export spikes on recovery). Also fixes a derivative kick when leaving the deadband. The predictive grid-charge loop received the same cadence-scaling and derivative filtering. `__init__.py`.
- **Lowered default PD gains to curb overshoot**: Defaults are now Kp 0.35 / Kd 0.3 (was 0.65 / 0.5). Existing installs still on the old defaults are migrated automatically (config entry v3→v4); hand-tuned gains are left untouched. `const.py`, `__init__.py`, `config_flow.py`.
- **Max Contracted Power moved to Sensors**: now set in the initial setup step and the Sensors options section instead of inside each predictive-charging mode — it is a property of the grid connection, not of predictive charging. Existing values are preserved; default stays `7000`. The Spain-specific "ICP" acronym was dropped from all UI labels (every language). `config_flow.py`, translations.
- **Contracted power now caps grid import in every mode**: previously it only applied while predictive grid charging. The PD loop now clamps battery charging so projected grid import never exceeds the contracted power — a positive target/offset (user setpoint or hourly net balance) can no longer push the breaker past its limit. Charging only; never forces a discharge. `__init__.py`.
- **Min/Max Cell Voltage polled at high priority**: scan interval raised from `medium` to `high` for all batteries. `const.py`.
- **Predictive charging no longer needs a dedicated household sensor**: real-time consumption accumulation, the 23:55 daily capture, and recorder backfill now use the derived home consumption (grid + battery + solar) when none is configured, replacing the cruder battery-discharge+grid estimate. The household sensor stays an optional precision override. `consumption_tracker.py`.
- **Household consumption sensor removed from setup**: the field is gone from the config and options flows. Home consumption is derived from grid + battery + solar; a previously configured sensor is still honoured, but only when no solar production sensor exists (with solar, the derived value is exact and preferred). `config_flow.py`, `const.py`, `aggregate_sensors.py`, `__init__.py`.
- **Removed the per-battery Work mode dropdown from the dashboard**: It was confusing and the integration manages the work mode itself — users should never set it. The `user_work_mode` select entity still exists, only the panel control is gone. `marstek-panel.js`.

### Fixed
- **Active balance retry now ratchets down to 3.40 V**: a BMS charge rejection below 3.58 V lowered the retry voltage but reset it to default after every escape discharge, so it never stepped down and the run ping-ponged at 3.49 V. The lowered retry now persists across cycles, dropping 0.01 V per rejection to the 3.40 V floor; it resets only on reaching 3.58 V or finishing. A cell delta measurement is now also recorded at the cut, so a run that never reaches 3.58 V no longer logs no reading. `active_balance_mode.py`.
- **Options-flow save raised `list.remove(x): x not in list`**: the control/refresh/consumption timer unsubs were cancelled twice on unload (manually for early teardown, then again via `entry.async_on_unload`), and the state-change unsub raises on a second call. Unsubs are now call-once. `__init__.py`.
- **Needed multiple reboots on startup**: if the first connect failed (e.g. EW11B hadn't released the previous TCP slot), setup logged a warning and continued with an unconnected coordinator — entities stayed unavailable but HA marked the integration loaded, forcing a second restart. Now retries with escalating delays (2/5/10 s) and raises `ConfigEntryNotReady` if still down so HA retries setup automatically. (#308) `__init__.py`.
- **Low-SOC BMS discharge cutoff flagged a battery as non-responsive**: when the pack drops below 20% the BMS can refuse discharge on its own (e.g. a weak cell) even above the configured min_soc; the battery ACK'd the command but delivered 0 W and got excluded from the PD pool. Now treated as an expected cutoff, mirroring the high-SOC handling. `const.py`, `__init__.py`.
- **Disabling a control entity stopped the batteries**: The poll skips disabled entities, so turning off Set/Max Charge/Discharge Power (or SOC cutoffs) dropped their registers from `coordinator.data` and the control loop stalled. These control registers are now always polled, regardless of whether their number entity is disabled. `coordinator.py`.
- **Cell voltage sensors stayed disabled on existing installs**: Min/Max Cell Voltage were switched to enabled-by-default, but entities the integration had already disabled kept `disabled_by=integration`. Config entry migration v4→v5 re-enables them; user-disabled entities are left untouched. `__init__.py`, `config_flow.py`.
- **Daily Home Consumption energy (kWh) didn't report without a household sensor**: `sensor.*_daily_home_energy` now instantiates and integrates the derived home load (grid + battery + solar) when no dedicated household sensor is configured, matching the Home Consumption power sensor. `sensor.py`, `consumption_tracker.py`.
- **SOC "today" sparkline had a wrong time axis**: History samples are now step-hold resampled onto a uniform midnight→now grid using real timestamps, so a flat plateau (few recorder samples) no longer compresses to the right edge and makes an hours-old peak look like "now". `marstek-panel.js`.
- **Inverted grid meter showed import as export (and vice versa)**: The `meter_inverted` flag is now applied to the daily grid import/export accumulator and forwarded to the dashboard, so the energy-flow Grid node, the power-history chart, and the imported/exported energy totals all follow the integration's +import / −export convention. `consumption_tracker.py`, `__init__.py`, `marstek-panel.js`.
- **Energy-flow diagram battery line animated backwards while charging**: Flow now animates *into* the battery image when charging, outward when discharging. `marstek-panel.js`.
- **Energy-flow diagram double-counted DC solar on Venus D/A**: Battery node now derived from `-ac_power - ac_offgrid_power + mppt` (the `battery_power` register is unreliable; the off-grid/backup port counts too) and the Solar node sums external solar plus all units' MPPT, so DC PV charging no longer renders as battery discharge with inflated home load. `marstek-panel.js`.
- **Non-printable characters in Modbus string registers broke the recorder (issue #282)**: Decoded char/string values are now filtered with `str.isprintable()`, so embedded NUL/control chars no longer reach HA state and break PostgreSQL recorders. `modbus_client.py`.
- **Energy-flow diagram "Excluded devices" leader line crowded its label**: Line now routes over the top and ends above the power value (wider gap), and its origin sits at the car's centre. `marstek-panel.js`.
- **"Active batteries" chip showed only the direction word**: Chip now appends the active battery name(s), e.g. "Discharging: Battery 1" (long lists ellipsize).
- **Dashboard control sliders disagreed with the integration (e.g. 62% vs 60%)**: Slider `min` is floored to a step boundary so the grid matches HA's number slider, and values are clamped to the entity's real `[min, max]`.
- **Grid-at-min-SOC daily counter used a hardcoded cycle step**: `_daily_grid_at_min_soc_kwh` now integrates over real elapsed time (was a fixed 2.5 s, over-counting ~25%) and resets across gaps >10 s. `__init__.py`.
- **Daily solar/home/grid energy totals used left-Riemann integration**: Now trapezoidal, and the grid total splits at the import↔export zero-crossing so a sign flip between samples is no longer misclassified onto one side. `consumption_tracker.py`.
- **Solar Charge Delay permanently unlocked by a transient forecast blip**: A momentarily unavailable forecast now holds the delay through a 300 s grace window instead of unlocking for the day; toggling the switch off→on re-evaluates from scratch. `__init__.py`.
- **TCP keepalive caused v3 batteries to permanently lose connection**: On keepalive timeout the OS closes the socket locally without sending FIN/RST to the peer, leaving the battery's single TCP slot occupied by a zombie — new connections were refused until manual restart. Keepalive removed; the existing `async_connect()` close-before-reconnect already handles dead-socket recovery. `modbus_client.py`.
- **Cycle-count timers drifted under event-driven cadence**: The hourly-balance external-sensor detection window and the throttled state saves (hourly balance, grid-at-min-SOC) counted control cycles assuming a fixed 2.5 s step; with the event-driven loop (~1 s) the detection window shrank (risking an early give-up at startup) and saves fired ~2.5× more often. All three now use elapsed monotonic time. `hourly_balance.py`, `consumption_tracker.py`.

## [2.0.0] - 2026-05-29

### ⚠️ Breaking Change — Config entry version bumped to 3 (automatic migration)
Time slots (`no_discharge_time_slots`) gained a richer per-direction schema. `async_migrate_entry` converts every existing slot on first start, preserving legacy whitelist behavior — no manual action required. Legacy `apply_to_charge=False` → `allow_discharge=True, allow_charge=False`; `apply_to_charge=True` → both directions enabled. Scope defaults to `all`, mode to `pd`, no SOC/power overrides.

### Added
- **Built-in control dashboard (sidebar panel)**: Auto-installs as a HA sidebar panel — no HACS, no YAML. Registers a `marstek-venus-panel` web component, cache-busted per version, follows the active HA theme, and matches entities by `translation_key` (works regardless of UI language or renames). Three tabs: **Overview** (animated SOC ring, Grid↔Home↔Battery↔Solar energy-flow diagram, diagnostics, 2×2 chart grid), **Batteries** (per-battery SOC/power, health & cells, daily energy, optional MPPT, firmware info, controls), and **Control** (system-wide settings grouped by feature, each with its switch + config parameters).
- **Balancing Mode binary sensor (v3 only)**: Diagnostic sensor reading holding register `34009` (`4` = balancing, `0` = idle) as a `running` device-class entity showing **Running / Not running**. Exposed as `binary_sensor.*_balancing_mode`, enabled by default; v3-only (`BINARY_SENSOR_DEFINITIONS_V3`).
- **Per-battery, per-direction time slots**: Each slot exposes independent `allow_charge` / `allow_discharge` ticks instead of a single `apply_to_charge`. Charge and discharge whitelists are evaluated independently; a direction is restricted only when at least one slot opts in, otherwise it stays unrestricted.
- **Slot SOC override**: Optional per-slot replacement of the battery's max/min SOC inside its window (clamped `[12, 100]`), reported as `slot_soc_override` in the blockers.
- **Slot power override**: Optional per-slot cap on `max_charge_power` / `max_discharge_power`, narrowing the PD envelope without touching global limits.
- **Manual-power slot mode**: `mode = manual` forces a fixed charge or discharge power for the slot, bypassing the PD algorithm. Requires the power tick and exactly one direction enabled. Safety blockers (min/max SOC, EV pause, active balance) still apply.
- **Per-battery slot scope**: `battery_scope` targets `all` or a specific `battery_N`; overlap validation only fires when both slots target the same battery.
- **Midnight crossing supported natively**: Slot evaluation handles `start_time > end_time` ranges (e.g. 22:00–06:00) without two separate slots.
- **Slot diagnostic attributes**: `binary_sensor.predictive_charging_active` exposes `active_slot_per_battery` and `manual_slot_owned`.
- **New integration status states**: `sensor.*_integration_status` gained `time_slot_manual` and `no_charge_slot` (alongside `no_discharge_slot`). The manual state is checked first to avoid misreporting a manual discharge slot. Translations added across `strings.json` and the 5 locales.
- **Configuration Summary exposes the full slot schema**: Dumps every persisted field per slot (`mode`, `battery_scope`, `allow_charge`, `allow_discharge`, override flags, `battery_limits`) instead of the legacy fields. The `Discharge Window` sensor's per-slot attributes were updated to match.

### Changed
- **TCP keepalive on the Modbus connection**: `SO_KEEPALIVE` enabled on every socket (`TCP_KEEPIDLE=60`, `TCP_KEEPINTVL=10`, `TCP_KEEPCNT=3` where available), so a stale socket is detected and torn down within ~90 s and the next poll reconnects. `async_close()` now also nulls `self.client` so the next `async_connect()` builds a clean client. Best-effort, debug-logged.
- **System aggregate entities now created for single-battery setups**: Removed the `len(coordinators) > 1` gating that left System SOC/Power/Energy and `Active Batteries` permanently `unavailable` on one-battery installs. Each aggregate now mirrors the single battery's value (calculations already summed/weighted across coordinators); orphaned entries rebind to the same `unique_id` on restart. `System Alarm` (gated by version, not count) is unchanged.
- **Time slot blockers are per-battery**: `_refresh_time_slot_blocks` sets `time_slot_charge` / `time_slot_discharge` per coordinator instead of globally, so a slot targeting one battery no longer affects the rest.
- **Time slot limit raised from 4 to 8** in the config and options flows.
- **Config flow split into two slot steps**: Step A captures times/days/scope/ticks/mode; Step B (override values) is shown only when SOC or power overrides are enabled.
- **Documentation updated**: `site-docs/configuration/time-slots.md` and `.es.md` describe the new model, scope, modes, migration mapping, and diagnostics.
- **Cell balance notifications condensed and rate-limited**: The three separate top-charge notifications (imbalance, degraded-cell, rising-trend) are merged into one bullet-list message per battery, throttled to one per battery every 7 days (`BALANCE_NOTIFY_COOLDOWN_DAYS`). Severe alerts flip the title icon to 🔴 instead of firing a second notification. The cooldown timestamp persists across restarts.
- **Cell-imbalance thresholds raised to match factory baseline**: Marstek cells ship with a ~170–180 mV top-of-charge spread that is normal on the steep LiFePO4 curve, so the old 50/100/150 mV bands flagged new packs as unhealthy. Thresholds are now 200/230/250 mV (yellow/orange/red); a `BALANCE_BASELINE_OFFSET_MV = 180` correction is subtracted only in the rising-trend gate. Status/notifications still use the raw absolute delta, which is stored and shown unchanged. No migration needed.
- **Sustained-imbalance notification reworded to point at the fix**: The consecutive-red alert now names the **Active Balance Mode** switch to rebalance the cells instead of implying hardware failure.
- **Active Balance Mode start/finish notifications simplified**: Start shows just the initial delta vs target and the PD-exclusion note; finish shows the result, initial→final delta with improvement, and duration. Dropped per-line clutter (source labels, per-cell voltages, SOC at cutoff, measurement timestamp). Numeric values unchanged.
- **Active balance discharge power raised from 25 W to 200 W** (`ACTIVE_BALANCE_DISCHARGE_POWER_W`): each charge→discharge micro-cycle completes faster, closing the cell delta in fewer, shorter cycles. Charge leg stays 95 W; voltage thresholds unchanged.
- **Active balance phase labels renamed**: `CHARGE_50W` / `DISCHARGE_25W` / `FINAL_DISCHARGE_25W` → `CHARGE` / `DISCHARGE` / `FINAL_DISCHARGE` (the wattage moved/changed). Persisted `*_50W` / `*_25W` (and older `HOLD`) labels are mapped on load, so an in-progress run survives the upgrade.

### Fixed
- **Active balance stuck in PRE_TOP_CHARGE at full charge power on a near-full pack**: When enabled at ~100% SOC with resting `max_cell_voltage` just below `ACTIVE_BALANCE_CHARGE_RESUME_CELL_VOLTAGE` (3.49 V), `PRE_TOP_CHARGE` commanded `max_charge_power`, which the BMS refused on the full pack (~0 W), so `vmax` never reached the trigger and it hammered max power indefinitely. `top_reached` now also flips at `battery_soc ≥ 99%` or when charge is rejected at `battery_soc ≥ 95%`, handing off to the low-power CHARGE phase (95 W) the BMS accepts. The `vmax ≥ 3.49 V` trigger is unchanged.
- **Active balance escape discharge never ran when the BMS rejected charge at a low resting voltage**: The discharge target sat at or above `vmax` during an SOC-100 full lockout (vmax ~3.48 V), so no discharge ran and the run ping-ponged CHARGE↔DISCHARGE forever. `_lower_active_balance_charge_resume_target` now bounds the retry voltage strictly below the rejection `vmax` (floored at `ACTIVE_BALANCE_ADAPTIVE_MIN_RESUME_CELL_VOLTAGE` = 3.40 V), so the 200 W escape discharge runs and walks SOC off the lockout 10 mV per cycle. The high-`vmax` OVP case is unchanged.
- **Daily energy sensors stepped backwards after a reload (`total_increasing` warnings)**: The five `TOTAL_INCREASING` system energy totals are only flushed to their `Store` on a ~5 min throttle, and `async_unload_entry` never forced a final save — so a reload reverted each to its last snapshot, below the recorder's pre-reload state, producing noisy warnings (Energy dashboard was not corrupted). The unload path now awaits a new `ConsumptionTracker.async_save_all()` that flushes all three stores before teardown; throttled writers were split into fire-and-forget wrappers plus awaitable `async_save_accumulators` / `async_save_daily_energy` variants. A hard crash can still lose the unsaved interval, bounded by the ~5 min throttle.
- **Battery still received PD commands after the user disabled RS485 control**: `rs485_user_disabled` was only consulted at setup/reconnect to skip *re-enabling* RS485, so the PD loop kept issuing power writes the battery silently ignored. The flag is now checked at the three power chokepoints — `_get_available_batteries`, `_set_battery_power`, and the manual time-slot writer loop — so the battery is fully excluded; re-enabling the switch re-arms it next cycle.
- **Active balance completion notification used instant voltage when disabled mid-run**: When the switch was turned off before any WAIT_MEASURE completed, the "final delta" fell back to instantaneous cell voltages, distorting the comparison. It now falls back to the last official 3.58 V measurement (or shows n/a if none exists).
- **Charge hysteresis not activating without charge tapper at max SOC = 100%**: The 1.8.4 fix only applied when the software charge tapper was enabled, so `max_soc = 100%` with the tapper off had the BMS cut at 3.58 V while hysteresis never engaged. The check now directly compares `max_cell_voltage ≥ 3.58 V` against `NORMAL_BALANCE_PAUSE_CELL_VOLTAGE` when `effective_max_soc ≥ 100%`, independent of the tapper. Same fix applied inside `_get_available_batteries`.
- **Top-voltage hysteresis ignored slot/predictive SOC overrides in `_get_available_batteries`**: The availability path gated on the raw configured `max_soc ≥ 100` while its sibling used `effective_max_soc ≥ 100`, so a slot/predictive override to 100% (with `max_soc < 100`) never armed the 3.58 V trigger. Both now use `effective_max_soc`, computed once and reused.
- **Active balance stuck in CHARGE_50W when the BMS has a latched OVP cut**: Two failure modes prevented `_active_balance_charge_rejected_detected` from firing and transitioning to a DISCHARGE cycle: the BMS kept `inverter_state = 2` while delivering 0 W (so the `inv_state == 1` guard failed), and on some BMS the OVP reverts `force_mode` / `set_charge_power` to 0 (so `charge_was_requested` was False). The guard now accepts `inv_state ∈ {1, 2}`, and a `_ab_charge_cmd_active` flag preserves the prior-cycle charge intent across register reversion.
- **Unavailable device blocks config entry deletion**: `async_unload_entry` wrote shutdown registers to each battery (~40 s per unreachable battery at `timeout=10 s` × 4 registers), making the entry appear undeletable. Shutdown writes are now skipped when `_is_connected` is `False`; the disconnect call still runs to clean up any open socket.
- **No reconfigure path when the device IP changes**: `async_step_reconfigure` / `async_step_reconfigure_battery` are now implemented — the **Reconfigure** button prompts for new IP/port/model (pre-filled), tests the connection, preserves all power/SOC limits, and reloads. Entity unique IDs (`{host}_{port}_{key}`) and the device identifier are rewritten in place via the registries, so statistics, history, and Energy dashboard data survive with no loss.
- **Stale battery devices could not be removed from the HA UI**: `async_remove_config_entry_device` is now implemented, allowing removal when a device's identifiers no longer match any configured battery; the system-level device (`(DOMAIN, "marstek_venus_system")`) is always protected.
- **PD control starved by polling on slow batteries (v3)**: The poll loop never yielded the event loop between register reads, so on v3 (~3 s/cycle) the PD writer waiting on the lock was repeatedly bypassed. Added `await asyncio.sleep(0)` after each read so asyncio can hand the lock to the PD coroutine.

## [1.8.4] - 2026-05-27

### Changed
- **Weekly full charge completion decoupled from delta-V measurement**: Weekly full charge now declares completion as soon as every battery has reached the pause voltage (`max_cell_voltage ≥ 3.58 V`), restoring registers and arming hysteresis immediately. Previously, completion required the 60-second diagnostic delta-V measurement to finish first, which could fail if voltage sagged below 3.58 V under the reduced 95 W taper load before the timer elapsed. The 60-second measurement still runs as a best-effort diagnostic; if it did not finish before completion, a one-shot snapshot is captured at completion time under phase `top_charge_taper_complete`.

### Fixed
- **Charge hysteresis not activating when max SOC = 100% with voltage taper**: When the charge tapper blocked charging at 3.58 V, the BMS never reported 100% SOC, so the hysteresis activation condition (`current_soc ≥ max_soc`) was never met and the tapper cycled indefinitely without engaging hysteresis. Hysteresis now also activates when the tapper is paused at top voltage and the charge target is 100% (either configured `max_soc = 100%` or weekly full charge active). Active cell balance mode is explicitly excluded.

## [1.8.3] - 2026-05-26

### Added
- **Active balance mode**: Added a per-battery active balancing mode that charges at 95 W to 3.58 V, waits 60 s to measure `delta_V`, cycles with 25 W discharge to 3.48 V, repeats until `delta_V <= 0.03 V`, persists its phase across restarts, and performs a final 25 W discharge to 3.42 V before completing.
- **Dynamic Pricing: EPEX Spot support (e.g. aWATTar)**: New price integration option for sensors that expose hourly prices under a `data` attribute as a list of `{start_time, end_time, price_per_kwh}` entries (€/kWh). Reuses the same cheap-hour scheduling and price-based discharge gating as the existing Nordpool/PVPC/CKW integrations.
- **Dynamic Pricing: ENTSO-e Transparency Platform support**: New price integration option for sensors that expose prices under `prices_today` / `prices_tomorrow` attributes as a list of `{time, price}` entries (€/kWh, ISO 8601 timestamps with timezone). Supports both hourly and 15-minute slots — slot end times are inferred from the next entry's start. Reuses the same cheap-hour scheduling and price-based discharge gating as the other price integrations.

### Changed
- **Charge 100% revamped**: Normal 100% charging now uses a voltage-only profile. It throttles to 95 W from `max_cell_voltage >= 3.48 V`, then stops charging at 3.58 V and waits 60 s to record the `delta_V` reading. Charging is left stopped at that voltage and the normal SOC/charge logic decides when charging is allowed again — no forced discharge in this path.
- **Dynamic Pricing: integration selector switched to dropdown**: The price integration picker in the setup and options flows now renders as a compact dropdown instead of a vertical radio list, keeping the form short as more providers are added.
- **Balance sensor names regrouped under a `Balance - …` prefix**: The five cell-balance diagnostic sensors (`Cell Delta`, `Balance Status`, `Balance Trend`, `Last Balance Reading`, `Delta Average (4 readings)`) were renamed across all six translation files so they sort together in the HA UI: `Balance - Cell Delta (at 100%)`, `Balance - Status`, `Balance - Trend`, `Balance - Last Reading`, and `Balance - Delta Average (4 readings)`. `Cell Delta` also gained the `(at 100%)` qualifier to make explicit that the reading is captured at full charge. Translation keys and `entity_id`s are unchanged.

### Fixed
- **Venus A manual-mode power entities still capped at 1200 W**: `MAX_POWER_BY_VERSION["vA"]` was already raised to 1500 W for the config flow and PD calculations, but the `set_charge_power`, `set_discharge_power`, `max_charge_power`, and `max_discharge_power` number entities in `NUMBER_DEFINITIONS_VA` were still hard-capped at 1200 W. Raised to 1500 W so the manual-mode sliders match the configured hardware limit.
- **System SOC weighted by battery capacity**: The `System SOC` aggregate sensor now weights each battery's SOC by its `battery_total_energy`, so mixed-capacity systems report the real stored-energy percentage instead of a simple average across batteries.
- **Disconnected batteries reported in manual mode**: The Non-responsive Batteries diagnostic sensor now also reports batteries that become unreachable through Modbus polling failures, so unplugging a battery's Ethernet/Modbus adapter is surfaced even while Manual Mode skips automatic power commands.
- **Multi-battery split-load hold uses wall-clock time**: The split-load minimum runtime now expires after 120 seconds of real time instead of 48 PD write cycles. If the PD controller remains inside deadband when the hold expires, it now performs a one-time rebalance to release the extra battery instead of leaving it latched until the next correction outside deadband.
- **Single-battery idle state after zero-power selection**: The load-sharing selector now clears active battery state and split-load hold counters before the single-battery fast path when requested power is 0 W. This prevents one-battery systems from retaining load-sharing state intended for multi-battery split holds while the controller is intentionally idle.

## [1.8.2] - 2026-05-15

### Added
- **High-SOC charge taper (Still under testing)**: During any charge, the controller now caps each battery's charge allocation to 500 W from 95% SOC and 100 W from 98% SOC, while still respecting the existing per-battery and system power limits.

### Changed
- **Cleaner debug logging for polling and Modbus reads**: Normal debug logs no longer emit one line per skipped sensor, disabled entity, raw Modbus register read, or unchanged aggregate power calculation. Coordinator polling now produces compact per-cycle summaries, while maintainer-level raw Modbus and per-sensor detail remain available behind internal debug switches.
- **More useful power-control debug summaries**: The PD controller now logs a single `Power plan` line with the control mode, grid reading, target, error, previous/requested/allocated power, selected batteries, allocation, active charge/discharge blockers, and active setpoint offsets/overrides. Per-battery writes now include explicit requested-vs-readback ACK details for force mode, charge power, discharge power, and reported battery power.
- **Reduced repeated rate-limiter noise**: The PD rate-limiter message is now emitted only when limiting first becomes active, changes direction, or the requested change materially changes, instead of repeating every stable control cycle under sustained surplus or demand.

## [1.8.1] - 2026-05-12

### ⚠️ Breaking Change — Dynamic Pricing discharge threshold priority
When price-based discharge control is enabled, a configured `max_price_threshold` now acts as the discharge threshold. If it is empty, Dynamic Pricing falls back to the automatically calculated daily average. The setup/options help text and documentation were updated to describe this priority clearly.

### Added
- **Solar forecast reserve discharge blueprint**: Added an optional blueprint that controls the per-battery Allow Discharge switches so the system keeps a configurable night reserve (for example 50 % SOC) unless the remaining solar forecast is high enough to recharge from minimum SOC back to that reserve. This lets users dump energy in the morning when solar production is expected while preserving backup capacity and a healthier overnight SOC when the forecast is weak.

### Fixed
- **Peak shaving conserving-mode discharge loop**: Peak shaving now evaluates conserving decisions against the base PD target without reusing its previous capacity-protection override. This prevents below-limit household load from being misclassified as solar surplus and causing short discharge/stop cycles.
- **Charge delay SOC setpoint latch survives integration reloads**: The charge-delay setpoint hysteresis state is now persisted and restored for the same day. Reloading the integration no longer resets `_delay_setpoint_reached` to `False` and re-enters "Charging to setpoint" when SOC is still above the hysteresis resume threshold. The Charge Delay diagnostic sensor also restores its same-day latch/unlock state as a fallback.

## [1.8.0] - 2026-05-11

### Added
- **Unified charge/discharge blocker registry**: The PD controller now uses explicit runtime blocker registries for charge and discharge decisions. Blockers can be global (system-wide) or scoped to an individual battery, and are exposed on the **Integration Status** diagnostic sensor via `charge_blockers`, `discharge_blockers`, `battery_charge_blockers`, and `battery_discharge_blockers`. Existing restrictions such as charge delay, time slots, price-based discharge control, EV charger no-telemetry handling, and per-battery user blocks now share the same decision path.
- **Per-battery Allow Charge / Allow Discharge switches**: Each battery now exposes two software controls to include or exclude it from automatic PD charging or discharging independently. The switches persist in the config entry as `allow_charge` and `allow_discharge`, default to enabled for existing installations, and do not write Modbus registers directly. Disabling a direction stops that battery if it is currently active and lets the next PD cycle reallocate power to the remaining eligible batteries.
- **System-wide charge/discharge power caps**: Advanced PD Controller settings now include an `Enable system power limits` checkbox plus optional `System Max Charge Power` and `System Max Discharge Power` sliders. With the checkbox off, the previous behavior is kept and the runtime slider entities are not created; with it on, any positive cap limits the combined power across active batteries while still allowing an individual battery to use its own full limit when the rest of the system is idle. The Configuration Summary sensor reports whether the feature is enabled plus both configured totals and effective capped totals for support diagnostics.

### Changed
- **Peak shaving peak limit range extended**: The peak limit selector in setup/options and the runtime number entity now accepts `500 W` to `10000 W` in `100 W` steps.
- **PD blocker enforcement before deadband and stale-sensor early returns**: Active charge/discharge commands are now stopped immediately when a matching global or per-battery blocker appears, even if the grid sensor is inside deadband or has not updated. This prevents stale commands from continuing after a feature or user switch has blocked that direction.
- **SOC limits and charge hysteresis are now visible in the blocker registry**: Per-battery charge blocking caused by configured maximum SOC or active charge hysteresis is now recorded in `battery_charge_blockers`, and discharge blocking caused by minimum SOC is recorded in `battery_discharge_blockers`. The top-level `charge_blocked` and `discharge_blocked` attributes on Integration Status report the effective system state, so they become `true` when every known battery is blocked in that direction, even if the reason is per-battery rather than global.
- **Hourly net balance uses the charge blocker registry for block reasons**: Positive hourly-balance compensation now reads the unified charge blockers for reasons such as solar charge delay, charge time-slot restriction, or EV pause, while keeping its existing local checks for charge hysteresis and max SOC.

### Fixed
- **Peak shaving conserving mode no longer sends discharge commands below the peak limit**: When SOC is below the peak-shaving threshold but the estimated house load is still below the configured peak limit, the controller now targets the current grid level and immediately stops any existing discharge command. This prevents the battery from trying to discharge during normal consumption and being incorrectly marked as non-responsive.
- **Dynamic-price unit guidance and CKW parser compatibility**: Setup/options help text now asks for thresholds in the real sensor scale (`€/kWh` for Nordpool/PVPC, `CHF/kWh` for CKW), avoiding the old cent/Rappen guidance. The CKW slot parser also accepts CKW-derived entries that expose the total price as `value` or `integrated` in addition to `price`, without converting from Rappen.
- **CKW price-based discharge block in Dynamic Pricing**: The discharge blocker no longer reads CKW's all-prices sensor state as the current price. That sensor may expose the number of slots (for example `96`) as its state and the real 15-minute prices in the `prices` attribute, so the blocker now derives the active slot price from `prices`. Dynamic Pricing uses the configured max price threshold for discharge blocking when present, otherwise it uses the daily slot average.

## [1.7.6] - 2026-05-09

### Changed
- **Integration Status diagnostic sensor refreshed**: The status sensor now surfaces newer runtime features and blockers instead of falling back only to generic charging/discharging states. It can now report price-based discharge blocking, hourly net balance compensation/caps/blocks, peak-shaving actions, EV charger no-telemetry pauses, cell-balance holds, and backup/offgrid cooldowns. Diagnostic attributes were expanded with the active setpoint, price mode state, hourly balance snapshot, capacity-protection details, EV pause state, backup cooldowns, and non-responsive batteries.
- **Configuration Summary diagnostic sensor refreshed**: The hidden support sensor now omits battery IP addresses and ports, and adds the configuration that matters for issue triage: household consumption sensor, manual/predictive override state, total configured battery power, backup off-grid thresholds, predictive safety margin, balance monitor, charge-delay SOC setpoint, hourly balance parameters, PD target grid power, and EV charger no-telemetry flags on excluded devices.
- **Dynamic pricing: discharge block evaluated reactively per cycle, like real-time price mode**: `_apply_price_discharge_block()` no longer uses the pre-scheduled `selected_slots` to decide whether to block discharge. The slot list still governs grid charging (when to actively pull energy from the grid), but the discharge decision now compares `current_price` against the threshold (`average_price_sensor` if configured, otherwise `max_price_threshold`) on every control cycle, identical to real-time price mode. This eliminates two blind windows where the previous slot short-circuit could not fire because `_dynamic_pricing_schedule` was `None`: the ~15 s gap after a Home Assistant restart inside a cheap slot (the schedule lives only in memory and is rebuilt by the startup evaluation), and the 5-minute gap each midnight between Phase 3 daily reset and the 00:05 evaluation. In both gaps the slot-based block silently went unset and a transient sensor reading above `max_price_threshold` (slot-boundary lag, float precision) was enough to let the PD controller initiate discharge against an actually-cheap price. With the change, DP and RT now share the exact same per-cycle discharge logic; the only behavioural difference between the two modes is how they decide when to grid-charge (DP: pre-scheduled cheap slots; RT: reactive price crossing).
- **Hourly net balance: added smart meter requirement notice**: The feature description now includes a warning that hourly net balance control is only beneficial when using electricity contracts with smart meters that perform hourly net balance calculation. Without hourly netting at the meter level, battery setpoint adjustments do not translate to cost savings. Notice added to all language translations (EN, ES, DE, FR, NL).
- **PD Target Grid Power range extended to ±2500 W**: The slider in the setup and options flows (Advanced PD Controller) and the number entity limits now accept values from −2500 W to +2500 W (previously −500 W to +500 W).

### Fixed
- **Charge delay estimated unlock time drifted minute by minute**: The Charge Delay sensor's estimated unlock time used a legacy consumption projection based on daylight hours, while the real unlock condition used the configured consumption window. When the estimate fell into the past but the real condition still kept the delay active, the displayed time followed the current clock minute by minute (e.g. 12:52, 12:53, 12:54) until the actual unlock. The estimator now uses the same consumption-window proration as the live delay logic, and stale "unlock now" estimates are ignored unless the real energy-balance condition is also met.
- **Multi-battery split-load minimum runtime added**: The symmetric activation/deactivation deadband prevented threshold chatter, but the PD controller could still react strongly immediately after another battery joined and push the next requested power below the deactivation side of the band. That made the extra battery bounce between idle and a large share of the load under high, bursty household demand. When the selector decides that more than one battery should participate, the whole split is now held for ~2 minutes and the timer is refreshed whenever the split-load condition is met again. The hold is cleared only when the requested power goes to 0 W or the controller switches direction.
- **Multi-battery selection oscillates near the activation threshold**: The previous hysteresis logic only guarded deactivation (removing the last added battery if power dropped slightly below threshold), but had no guard on activation. In practice this caused batteries to rapidly turn on and off when load hovered near the crossover point. Replaced with a symmetric deadband: **Case A** (deactivation) — a previously-active battery dropped by the greedy loop is re-added unless power has fallen clearly below `activation_threshold − hysteresis_gap`; **Case B** (activation) — a newly-added battery is removed again unless power has risen clearly above `activation_threshold + hysteresis_gap`. Both cases cover all batteries in `previous_active`, not just the last one selected.
- **Charge delay SOC setpoint oscillation**: When the SOC setpoint was enabled and the delay was active, any brief drop below the setpoint (due to home consumption) caused the system to immediately re-enable charging back to the setpoint, creating a charge/block oscillation loop. Fixed by adding a 3 % hysteresis band: once the setpoint has been reached and the delay becomes active, charging to the setpoint only resumes if the SOC falls at least 3 % below the configured setpoint threshold (`_delay_setpoint_reached` flag, reset daily).
- **Hourly net balance: remove closed-hour history**: The Balance Neto sensor no longer exposes the `history` attribute and the manager no longer persists closed-hour entries. Only the current-hour accumulator is kept across restarts.
- **Hourly net balance: clear offset state when disabled**: Turning off the Hourly Net Balance switch now clears both the controller setpoint offset and the manager's internal visible offset state (`offset_w`, `theoretical_offset_w`, and block reason). The same cleanup is used when the feature is disabled through options, manual mode, or outside active slots.
- **Peak shaving takes priority over hourly net balance**: The PD controller now refreshes hourly net balance and peak shaving setpoint overrides before deadband and first-execution handling. This prevents an hourly net balance discharge command from being kept alive after peak shaving becomes SOC-limited; stale consumption readings also force a recalculation instead of maintaining an existing discharge while peak shaving is active.
- **Hourly net balance: restore import compensation discharge**: Net import above the hourly target now produces a negative setpoint offset again, allowing the battery to discharge/export during the remaining minutes of the hour to bring the net balance back toward target. This fixes the regression where the offset was clamped to zero and the PD controller could keep charging despite accumulated hourly import.

## [1.7.5] - 2026-05-08

### Added
- **Hourly Net Balance** (`feature/hourly-net-balance`): New feature that tracks grid import and export within each civil hour and adjusts the PD setpoint offset in real time to drive the net energy toward a configurable target (default 0 Wh). The offset is calculated as `-(deficit_Wh / remaining_h)`, saturated at a configurable maximum, with optional ramp-in during the first minutes of each hour and a hysteresis band to prevent micro-adjustments every cycle. Applies only within configured discharge time slots (or 24/7 when none are defined); the offset is cleared automatically outside slots and in manual mode. Capacity Protection overrides take priority automatically via the existing setpoint registry (priority=10). State is persisted to Home Assistant storage and restored after a restart (mid-hour accumulator restored only if still in the same civil hour). When the feature is enabled a single diagnostic sensor **Balance Neto** is added (see below). Configuration is available in both the initial setup flow and the options flow under the new "Hourly net balance" section.
- **Balance Neto sensor**: Single diagnostic sensor that consolidates all hourly balance information. Its state is the net energy for the current hour in kWh (positive = net export to grid, negative = net import). Attributes: `status` (compensating_import / compensating_export / capped / compensation_stopped / out_of_slot / idle), `offset_w` (active setpoint correction), `imp_wh` / `exp_wh` (import and export breakdown), `target_net_wh`, `remaining_min`, `source` (see below), `hour_iso`, and `charge_block_reason` when compensation is blocked.
- **External net balance sensor autodiscovery**: On startup the integration looks for `sensor.balance_neto` (configurable list in `const.py → EXTERNAL_NET_BALANCE_CANDIDATES`). If found, it uses that sensor as the source for hourly net tracking instead of the built-in trapezoidal integration of the grid power sensor, which is subject to polling gaps. The sensor type is detected automatically from its `unit_of_measurement` and `state_class`: cumulative sensors (`total` / `total_increasing`) use a snapshot-at-hour-start approach; measurement sensors are read directly; power sensors (W/kW) fall back to trapezoidal integration. If the external sensor is not present or goes unavailable, the integration falls back to the trapezoidal method transparently. The active source is visible in the `source` attribute of the Balance Neto sensor. Sign convention: positive external sensor value = net export to grid.
- **Setpoint offset registry**: New two-layer system for dynamic PD target control with a fixed reference of 0 W (zero grid flow). Features that need to adjust the PD target can now register either **additive offsets** (summed together to form the default target) or **absolute overrides** (highest priority wins, replaces the additive sum entirely). The user's `target_grid_power` preference is registered as an additive offset (`user_target`), and capacity protection uses an absolute override with priority 10. Public API: `set_setpoint_offset()`, `remove_setpoint_offset()`, `set_setpoint_override()`, `remove_setpoint_override()`, `compute_active_target()`. This provides a clean extension point for future features like hourly net balance or price-based arbitrage.
- **Setpoint diagnostics on Integration Status sensor**: The `Integration Status` sensor now exposes `setpoint_active`, `setpoint_offsets`, and `setpoint_overrides` as extra state attributes, showing the effective PD target and which features are contributing to it.

### Changed
- **Capacity protection migrated to setpoint overrides**: Capacity protection no longer directly modifies the internal `active_target` variable. It registers an absolute override via the new setpoint registry, allowing proper composition with other features. Behaviour is unchanged — when capacity protection is active, its override (priority 10) takes full control of the PD target.

### Fixed
- **Dynamic pricing: discharge blocked unconditionally inside selected cheap slots**: Previously `_apply_price_discharge_block()` compared `current_price` (from the sensor entity state) against `_dp_daily_avg_price` (averaged from the `prices` attribute). When the provider only exposes end-of-day slots all at the same price (e.g. CKW at 23:00 with 4 × 0.2167 CHF/kWh slots), these two values are nominally equal but can diverge due to float precision differences between the sensor state string and the attribute entries, making `current_price > threshold` True and leaving the block unset. Fixed by short-circuiting the price comparison when `_is_in_dynamic_pricing_slot()` is True: the slot was already identified as cheap during evaluation, so discharge is blocked unconditionally (unless override is active).
- **Dynamic pricing: discharge threshold outside cheap slots ignored `average_price_sensor`**: Outside selected cheap slots, `_apply_price_discharge_block()` used `max_price_threshold` directly, while real-time price mode used `average_price_sensor` (if configured) and fell back to `max_price_threshold`. This made the effective discharge threshold differ between modes even though the intended behaviour is identical — both should allow discharge only when the current price exceeds the threshold. Fixed by applying the same threshold resolution in DP outside-slot path: `average_price_sensor` value if available, otherwise `max_price_threshold`.
- **CKW price unit in notifications showed "Rp/kWh" instead of "CHF/kWh"**: `_get_price_unit()` returned `"Rp/kWh"` for the CKW integration but prices are stored in CHF/kWh. Corrected to `"CHF/kWh"` so slot prices and costs in persistent notifications display the correct unit.
- **Maximum price threshold cannot be cleared in the options flow**: The `max_price_threshold` field in both the dynamic pricing and real-time price options steps used `vol.Optional(key, default=old_value)`. When a user cleared the field and submitted, the HA frontend omitted the key and voluptuous restored the old value via its `default`, making the field impossible to blank. Fixed by switching to `description={"suggested_value": old_value}`, which pre-fills the field visually without affecting validation when the field is cleared.
- **Battery falsely excluded as non-responsive at min-SOC**: When the polling SOC reported a value just above `min_soc` (e.g. 30.1 % with min_soc = 30 %), the battery passed the `_get_available_batteries()` filter and received a discharge command. The internal BMS, however, had already reached its discharge cutoff and blocked power delivery (0 W). The feedback check interpreted this as a non-delivery and, after 3 consecutive cycles, excluded the battery. Fixed by adding a guard before `record_non_delivery`: if `current_soc ≤ min_soc + 1 %`, the 0 W output is treated as expected BMS protection behaviour rather than a fault, and the non-delivery counter is not incremented.

## [1.7.4] - 2026-05-02

### Added
- **Live charge hysteresis control per battery**: A new number entity (`Charge Hysteresis Percent`) is now exposed for each battery that has charge hysteresis enabled. The value can be changed at runtime from the battery's configuration menu without reloading the integration. Range expanded from 5-20% to **5-50%**.

### Changed
- **Charge hysteresis maximum increased to 50%**: The config flow slider now allows values up to 50% (previously 20%), giving more flexibility for batteries with aggressive BMS cutoff behavior.
- **Centralized price-based discharge block computation**: The `_price_based_discharge_blocked` flag is now computed once per cycle in a dedicated `_apply_price_discharge_block()` method before mode dispatch, instead of being set inside each price handler (dynamic pricing and real-time price). This guarantees the flag is always set even when a handler returns early (override active, cheap-slot active, max_soc transition), preventing PD discharge under cheap prices in those edge cases.
- **More specific blocking reason in logs**: When charging is not allowed, the log message now distinguishes between "charge delay active" and "time slot configuration" so users can immediately understand why charging was blocked.
- **Venus A maximum charge/discharge power updated to 1500 W**: `MAX_POWER_BY_VERSION["vA"]` was set to 1200 W, which underestimated the hardware limit. Updated to 1500 W so the config flow slider and all power calculations reflect the correct physical maximum.

## [1.7.3] - 2026-04-29

### Fixed
- **Real-time price mode charges outside the configured charge time slot**: `_handle_realtime_price_predictive_charging` activated grid charging based solely on price, ignoring `apply_to_charge` slot restrictions. Fixed by checking `_is_operation_allowed(is_charging=True)` before starting a session and every cycle while charging is active.
- **Real-time price mode discharges during cheap-price periods after grid charging completes**: When predictive grid charging finished it set `first_execution=True`, causing the PD controller's first-execution path to start discharging without checking `_price_based_discharge_blocked`. Fixed by adding the price-based discharge block check to the first-execution path.
- **BMS cuts off charging at 99 % during weekly full charge (or with max_soc = 100 %)**: Some cells stop accepting charge before the SOC register reaches 100 %, leaving the integration in forced-charge mode indefinitely. Fixed by detecting BMS cutoff via `battery_power ≤ 10 W` and `inverter_state == Standby` at SOC ≥ 99 %. After five consecutive cycles (~10 s) the battery is treated as full, triggering normal completion (register restore, hysteresis re-enable, state persist). The same check also prevents useless charge allocations in `_get_available_batteries()` for the general max_soc = 100 % case.
- **Charge delay sensor showed `target_soc: null` when charging was already allowed**: `_is_charge_delayed()` computed `target_soc` after several early-return paths, so the attribute was never set when the delay was skipped. Moved the computation before the early returns so the value is always present.
- **No indication in the charge delay sensor that the delay was intentionally skipped on the weekly full charge day**: When the balance monitor bypasses the delay on the full charge day, the sensor showed `"Charging allowed"` — indistinguishable from a normal unlock. A new state `skipped_full_charge_day` has been added with translations for EN, ES, DE, FR and NL.
- **Weekly full charge does not complete after HA restart or integration update**: On restart, `async_setup_entry` writes `max_soc` back to the hardware cutoff register before the persisted state is loaded, so `handle_registers()` incorrectly assumed the 100 % register was already in place and skipped the write. Fixed by using the in-memory `_weekly_charge_saved_max_soc` dict as a session proxy — empty on every restart — to force a re-apply of the 100 % cutoff. The status field is now also persisted and restored so the sensor shows the correct state immediately after restart.

### Changed
- **Multi-battery activation threshold is now dynamic based on configured power**: The second battery was always activated at 60 % of the configured capacity, which was only correct at the 2500 W default. The threshold is now derived from efficiency crossover points (1500 W discharge / 1750 W charge) expressed as a fraction of the configured max, clamped to [50 %, 95 %]. Users at the 2500 W default see no change in discharge and a slightly later charge activation (70 % instead of 60 %). Five new constants added to `const.py`.

## [1.7.2] - 2026-04-28

### ⚠️ Breaking Change — Target Grid Power

**The per-timeslot "Target Grid Power" field has been removed.**

Previously each discharge time slot had its own independent *Target Grid Power* offset (the watt setpoint the PD controller regulated the grid to during that slot). That per-slot field no longer exists.

It has been replaced by a **single global "PD Target Grid Power"** setting that applies for the entire integration, regardless of which slot is active. The new control is:

- Configurable in the **Options → Advanced PD Controller** flow.
- Exposed as a live **number entity** (`number.marstek_venus_system_pd_target_grid_power`) that can be changed at runtime without reloading the integration.
- Default: **0 W** (net-zero grid regulation, same as the previous default).

**Action required on upgrade:** If any of your timeslots had a non-zero Target Grid Power, the value has been reset to 0 W. Open Options → Advanced PD Controller and set the new global value to your desired setpoint.

### Fixed
- **Total Charging/Discharging Energy sensor periodically resets to near-zero**: The battery firmware occasionally returns a corrupt partial value when a Modbus read of the 32-bit energy counter coincides with an internal firmware update of that register. The read technically succeeds (no error logged), but the decoded value can be a fraction of the real counter (e.g. ~50 kWh instead of ~491 kWh). Because the sensor has `state_class: total_increasing`, Home Assistant interprets the drop as a meter reset and permanently corrupts Energy Dashboard statistics. Fixed by adding a monotonic guard in the coordinator: for any `total_increasing` sensor, a new reading that is positive but less than 90 % of the last known value is silently discarded. Drops to exactly 0 (daily counter midnight reset, factory reset) are still accepted. Applies to `total_charging_energy`, `total_discharging_energy`, `total_daily_charging_energy`, and `total_daily_discharging_energy`.
### Changed
- **Entity unique IDs and device identifiers now include the Modbus port**: Until now entity unique IDs followed the pattern `{host}_{key}` and device identifiers were `(DOMAIN, host)`. This made it impossible to register two batteries reachable at the same IP on different Modbus ports — a setup that exists when several Venus units share a single bridge or NAT mapping. Both the unique ID and device identifier now include the port: `{host}_{port}_{key}` and `(DOMAIN, "{host}_{port}")`. The change is applied across `sensor`, `binary_sensor`, `switch`, `number`, `select`, `button`, `balance_sensors` and `calculated_sensors`.
- **Config entry version bumped to 2 with automatic migration**: An `async_migrate_entry` handler renames existing entity unique IDs from `{host}_{key}` to `{host}_{port}_{key}` and updates the device identifier in the device registry. Home Assistant automatically populates the `previous_unique_id` field on each migrated entity, so long-term statistics (energy dashboard, history graphs) keep linking to the same entity without interruption. The migration is idempotent and runs once per config entry on first load with the new version.

## [1.7.1] - 2026-04-26

### Added
- **Live max/min SOC controls for v3/vA/vD batteries**: Batteries on firmware v3, vA and vD do not expose a Modbus register for the charging/discharging cutoff capacity, so until now `max_soc` and `min_soc` could only be edited through the options flow (with an integration reload). Each affected battery now gets two number entities — `Charging Cutoff Capacity` and `Discharging Cutoff Capacity` — that update the software-enforced limits read by the PD controller in real time and persist the new value in the config entry. v2 batteries are unaffected: they keep using the existing hardware-backed entities. The translation keys and unique IDs match the v2 ones, so the entity names and entity IDs remain consistent across hardware variants.

### Fixed
- **Charge delay unlocked prematurely by `energy_balance` due to consumption being prorated against daylight hours**: The energy-balance check in `_should_delay_charge` computed `remaining_consumption_kwh = (avg_consumption / daylight_hours) * hours_to_t_end`, dividing the daily total by `t_end − t_start`. This implicitly assumed the entire day's consumption happens during daylight, which inflated the projected midday consumption by roughly 24 / daylight_hours (≈1.7× in summer) and made `net_solar_for_battery` look much smaller than it really is. With a high household consumption (~38 kWh/day in the reported case), the inflated estimate pushed `net_solar` below the safety threshold (`energy_needed × DELAY_SAFETY_FACTOR`) even when the remaining solar production was clearly enough to top off the battery — triggering a spurious unlock at midday and allowing grid charging the rest of the day. The `avg_consumption` value is in fact already scoped to the *consumption window* for both data sources: when `household_consumption_sensor` is configured, `accumulate_household_consumption` only integrates while `is_in_consumption_window()` is true (24h if no `charging_time_slot` is set, otherwise the hours outside the slot, only on slot days); without that sensor, the captured value is `total_daily_discharging_energy + _daily_grid_at_min_soc_kwh`, both of which only grow during the same window. Fixed by prorating against the actual consumption-window duration: two new helpers `get_consumption_window_hours_per_day()` and `consumption_window_hours_in_range(from_h, to_h)` were added to `ConsumptionTracker`, and the formula is now `avg_consumption × remaining_window_hours / window_hours_per_day`. With no slot configured this collapses to a uniform 24h distribution; with a slot it correctly excludes the grid-charging window from both numerator and denominator. The displayed `remaining_consumption_kwh` attribute is consequently lower and more realistic, and the energy-balance unlock now triggers only when the remaining solar genuinely cannot cover the gap.
- **Spurious warning on v3 weekly full charge**: Each time a weekly full charge activated on a v3 battery, a `WARNING`-level log entry appeared stating that software enforcement would be used (instead of the hardware cutoff register). This is expected behaviour for v3 hardware and does not indicate a problem. The message has been downgraded to `DEBUG` so it only appears when debug logging is explicitly enabled.
- **Alarming `WARNING` when the daily consumption capture had nothing to record**: On days not covered by `charging_time_slot.days` the household accumulator legitimately stays at 0 — the integration only accumulates outside the charging slot, and skips entire days that aren't in the slot's day list. The 23:55 capture would then log `WARNING: household accumulator too low (0.00 kWh), skipping`, which sounded like data loss. In reality `get_dynamic_base_consumption()` already self-heals: on the next predictive-charging cycle it runs an opportunistic recorder backfill that replaces the day's default sentinel (`DEFAULT_BASE_CONSUMPTION_KWH = 5.0`) with the real value from the household sensor history. The message has been downgraded to `INFO` and reworded to make the self-healing behaviour explicit, so the log entry no longer suggests something is broken.

### Changed (internal)
- **`__init__.py` and `coordinator.py` split into focused modules**: Pure code-movement refactor with no behavioural change. Roughly 1,500 lines were extracted from `__init__.py` (which had grown to ~5,660 LOC) and ~95 lines from `coordinator.py`, replicating the existing `balance_monitor.py` extraction template — the controller still owns the public attributes that sensors and switches read, while the new modules own the logic, persistent `Store`s, and lifecycle. New files:
  - `non_responsive_tracker.py` — non-responsive battery detection and 5-minute exclusion windows.
  - `alarm_notifier.py` — alarm/fault bit-delta detection and HA persistent-notification formatting (extracted from the coordinator; the previous-bitmask state lives with the notifier now).
  - `weekly_full_charge.py` — weekly full charge state, persistence and register-write orchestration; bundled persistence format (weekly + delay_unlocked + solar_t_start) preserved for backward compatibility.
  - `consumption_tracker.py` — consumption history, daily energy accumulators (household + solar production), solar-timing detection (`t_start`/`t_end`/solar-noon), recorder backfill, and the 23:55 local-time daily capture. The `DEFAULT_BASE_CONSUMPTION_KWH` sentinel, timezone-aware recorder queries, and the rule that `_capture_from_history` *replaces* default entries instead of appending are all preserved.

## [1.7.0] - 2026-04-25

### Added
- **Per-device enable/disable switch for excluded devices**: Each excluded device now gets a dedicated `{Device} – Enabled` switch entity. Turning it off removes the device from all power calculations (charge offset, adjustment, and EV-charger state checks) without deleting it from the configuration. The state is persisted in config entry data and survives HA restarts. Useful for temporarily pausing a device (e.g. a car charger that is unplugged for days) without having to re-enter the options flow.
- **Cell balance monitor**: New optional feature (enabled in the weekly full charge configuration step) that tracks the voltage spread between the strongest and weakest cell after each weekly full charge. When enabled, the battery is held at rest for 15 minutes after reaching 100 % SOC so the cell voltages can settle to their true open-circuit values; then a formal reading is taken. Thresholds are fixed at 50 / 100 / 150 mV (green / yellow → orange / red). An orange reading triggers an additional 2.5-hour passive balancing hold before a follow-up reading; red on two consecutive full charges fires a "possible degraded cell" alert.
- **Opportunistic readings**: Outside the weekly full charge day, if the battery reaches 100 % SOC and power is already below 50 W, a lightweight reading is taken without holding discharge — useful on days with heavy solar generation. Limited to once every 24 hours.
- **Five new sensor entities per battery**: `Cell Voltage Delta (mV)`, `Balance Status` (green / yellow / orange / red), `Delta Trend` (rising / stable / falling), `Last Balance Read` (timestamp), and `4-Week Average Delta (mV)`. Values are restored from persistent storage on HA restart.
- **Rising-trend notification**: If the 4-week rolling average of formal readings exceeds 75 mV and the trend is rising, a persistent notification is sent to prompt the user to monitor battery health.
- **Discharge blocking during OCV wait**: While waiting for the cell voltages to settle, the battery is prevented from discharging so that the reading reflects true open-circuit conditions. Discharge resumes automatically once the reading is complete (or after the 2.5-hour orange hold).
- **Balance history persistence**: All readings (formal, follow-up, opportunistic) are stored in a per-entry JSON store and survive HA restarts and reloads.
- **WiFi Signal Strength sensor**: New diagnostic sensor (register 30303, dBm) available for all battery versions. Disabled by default.
- **User Work Mode select**: New select entity (register 43000) available for all battery versions, with options `Manual`, `Self Consumption` (anti feed-in), and `AI Optimization` (trade mode). Disabled by default. Fully translated into EN, ES, DE, FR, and NL.

### Removed
- **Excluded Devices diagnostic sensor**: The `Excluded Devices` sensor (which reported the count and details of excluded devices as attributes) has been removed. The same information is now directly visible through the per-device `{Device} – Enabled` and `{Device} – Solar Surplus` switch entities added in this release.

### Changed
- **Predictive charging: grid-only SOC target**: When predictive charging activates, the battery is no longer charged all the way to `max_soc` from the grid. Instead, the integration calculates how much solar will remain after covering expected household consumption (*solar surplus*) and charges from the grid only the portion solar cannot cover:

  ```
  solar_surplus = max(0, solar_forecast − estimated_consumption)
  grid_charge   = max(0, gap_to_max − solar_surplus)
  target_soc    = current_soc + grid_charge / capacity × 100
  ```

  where `gap_to_max` is the kWh distance from the current SOC to `max_soc`. Solar output in excess of household demand charges the battery the rest of the way during the day. If solar surplus equals or exceeds the gap, no grid charging is needed and the trigger condition (`energy_deficit > 0`) already prevents it. Applies to all three modes (time slot, dynamic pricing, real-time price).

  In systems with multiple batteries at different SOC levels, the grid charge is distributed **proportionally to each battery's individual gap to max_soc**. A battery further from full receives a larger share of the grid charge; a battery already close to full relies mostly on solar for its remainder. This avoids overloading any single battery from the grid and minimises total grid import.

- **Options menu label: "No-discharge time slots" → "Discharge time slots"**: The menu entry in the options flow was misleading — it read as a window where the battery is *prevented* from discharging, but the feature actually defines the only windows where discharging *is allowed*. The label now matches the step title and description already used inside the step. Updated in all six translation files (`en`, `es`, `de`, `fr`, `nl`, `strings`).
- **WiFi Status and Cloud Status moved to diagnostic category**: Both binary sensors now appear under Diagnostics in the HA device page. The `category: diagnostic` field was already present in their definitions but was not being read by the binary sensor platform — fixed by applying the same pattern already used for regular sensors.
- **Version and connectivity sensors disabled by default**: Software Version, BMS Version, EMS Version, Comm Module Firmware, WiFi Signal Strength, WiFi Status, and Cloud Status are now disabled by default across all hardware variants. They can be enabled individually from the entity registry if needed.
- **Charge Hysteresis binary sensor now translated**: The sensor was previously named `{Battery} Charge Hysteresis Active` in hard-coded English. It now uses a translation key (`charge_hysteresis`) and `has_entity_name`, so the name is rendered in the user's language without redundant "Active" suffix. Updated in all six translation files.
- **Backup Offgrid Threshold moved from Configuration to Controls**: The number entity is no longer grouped under Configuration in the HA device page and appears directly in the main controls section.
- **Cell voltage sensors always display 3 decimal places**: Max Cell Voltage and Min Cell Voltage previously dropped trailing zeros (e.g. `3.2 V` instead of `3.200 V`). The display precision is now set to 3 decimal places, matching the measurement resolution.
- **Several per-battery sensors moved to diagnostic category**: The following sensors are now grouped under Diagnostics in the HA device page: Fault Status, Alarm Status, Round-Trip Efficiency, Battery Cycle Count, Cell Delta, Delta Average (4-week), Balance Status, Delta Trend, and Last Balance Read.
- **Integration Status sensor moved to diagnostic category**: The sensor is now grouped under the Diagnostic section in the HA device page, keeping the main entity list focused on operational entities.
- **Time Slot switch now translated**: The switch was previously named `Time Slot {N}` in hard-coded English. It now uses a translation key (`time_slot`) with a `{slot_number}` placeholder, so the name is rendered in the user's language. Updated in all six translation files (`en`, `es`, `de`, `fr`, `nl`, `strings`).
- **Solar Surplus switch renamed and translated**: The switch was previously named `Solar Surplus – {device}` (hard-coded English). It is now `{device} – Solar Surplus`, using a translation key (`excluded_device_solar_surplus`) with a device placeholder. The name inversion ensures all switches for the same excluded device sort together in the HA entity list — `{device} – Enabled` immediately followed by `{device} – Solar Surplus` — instead of all Solar Surplus switches grouping away from the Enabled ones. All six translation files (`en`, `es`, `de`, `fr`, `nl`, `strings`) have been updated.
- **Number entity names aligned with feature prefixes**: Several number entities were renamed so that related entities sort together in the HA entity list, examples:
  - `delay_safety_margin_min`: `Charge Delay Margin` → `Charge Delay Safety Margin`
  - `delay_soc_setpoint`: `Charge Delay SOC` → `Charge Delay SOC Setpoint`

### Fixed
- **Price-based discharge control ignored while battery is in steady-state discharge**: Even after the handler correctly set `_price_based_discharge_blocked`, the enforcement at line 5121 could be skipped by the deadband or stale-sensor early-returns in the main control loop. When the system was in equilibrium (grid ≈ 0 W, battery actively discharging) and the price dropped below the daily average, the flag was set but the function exited through the deadband path before applying it — leaving the battery discharging until the load changed enough to exit the deadband. Fixed by inserting a dedicated enforcement block immediately after the predictive-charging dispatcher, before any sensor-dependent early-returns.
- **AC Offgrid Power wraps to ~65000 W when solar panels are connected to the backup port**: On firmware 148+, the battery reports negative values on the AC Offgrid Power register when solar panels feed power through the backup port. The register was decoded as `uint16`, causing a 16-bit wraparound (e.g. −100 W → 65436 W). This falsely triggered the backup-active guard, stopping PD control entirely. Fixed by decoding the register as `int16` for v2 and v3 hardware variants.
- **Price-based discharge control bypassed in dynamic pricing mode**: When the system was inside a cheap-slot window but decided not to activate grid charging (informational schedule with no deficit, charge delay active, or pre-evaluation skip), the handler returned early before setting `_price_based_discharge_blocked`. The battery would then discharge even with *"Discharge only when price exceeds daily average"* enabled. Fixed by converting the three early-return paths into fall-through branches so the discharge control block always runs.
- **`enabled_by_default: false` was ignored**: Modbus register entities (sensor, select, binary sensor, switch, number, button) did not propagate the `enabled_by_default` flag from their definition to the HA entity registry. All Modbus entity classes now set `_attr_entity_registry_enabled_default` from the definition, so entities marked `enabled_by_default: false` are correctly disabled in the registry for new installations.
- **User Work Mode displayed wrong option due to battery firmware bug**: The battery's Modbus register for user work mode returns an incorrect value on readback. The integration now uses a persistent shadow state — the last value written is stored in config entry data and used for display instead of the polled register value. The shadow survives HA restarts. The register is still written correctly so the battery operates in the selected mode.
- **Predictive charging starts despite switch being off (time slot mode)**: When the predictive charging switch was turned off during an active time slot, charging stopped correctly. However, when the slot ended, the override flag was silently reset to `False` in memory — so on the next slot cycle the switch appeared on again and charging started. The auto-reset on slot exit has been removed; the override now persists until the user explicitly turns the switch back on.
- **Predictive charging starts despite switch being off (real-time price mode)**: The real-time price handler never consulted `predictive_charging_overridden` before activating charging. If the price dropped below the threshold while the switch was off, charging would start regardless. The handler now checks the override at the top of every cycle and stops any active charging immediately if it is set.
- **v3 batteries: weekly full charge interrupted after HA restart when charge delay was enabled**: After a Home Assistant restart on the weekly full charge day, `_charge_delay_unlocked` was correctly restored from persistent storage but was then immediately overwritten to `False` by the daily-reset block, because `_charge_delay_last_date` is an in-memory variable that always starts as `None` after a restart. For v2 batteries this had no visible effect (the hardware cutoff register at 100 % remained set regardless of software state), but for v3 batteries the software-enforced `effective_max_soc` dropped back to the user's configured limit, stopping the charge mid-way. Fixed by only resetting `_charge_delay_unlocked` on a genuine day change (`_charge_delay_last_date is not None`); on the first cycle after a restart the restored value from storage is preserved.
- **Dynamic pricing: Nordpool prices off by factor 100**: The Nordpool price parser was dividing sensor values by 100, based on a wrong assumption that the integration reports in ct/kWh. The Nordpool integration reports directly in €/kWh (e.g. 0.072), so the stored slot prices were 100× too small (0.00072). This caused cheapest-slot selection to be correct (relative order unchanged) but made the `max_price_threshold` filter never trigger, and broke the price-based discharge control — which compares the live sensor price (€/kWh scale) against the daily average computed from slots (was ct/kWh scale). Fixed by removing the division.
- **Excluded devices not subtracted from household consumption history**: The daily household energy accumulator (used by predictive grid charging to estimate typical consumption) integrated the raw household consumption sensor reading without accounting for excluded devices. Devices marked as *included in consumption sensor* (i.e. the home sensor sees them, but the battery is configured to ignore them) were counted toward the consumption the battery was expected to cover, causing predictive charging to overestimate demand and charge from the grid unnecessarily. Fixed by applying the same per-device correction at accumulation time: power from `included_in_consumption=True` devices is subtracted from the reading and power from `included_in_consumption=False` devices (not visible to the home sensor but covered by the battery) is added. The same correction is now applied in the historical backfill path (`_backfill_household_from_history`), which queries each excluded device's recorder history for past days and adjusts the integrated value accordingly — so consumption history populated after a restart is also accurate.

## [1.6.6] - 2026-04-16

### Added
- **PD controller advanced step in initial config flow**: The setup wizard now includes a final step for advanced PD controller tuning, matching what was already available in the options flow. After the peak shaving step, users are asked whether they want to configure the PD parameters (Kp, Kd, deadband, max power change, direction hysteresis, minimum charge/discharge power). Choosing "No" applies the defaults automatically; choosing "Yes" opens the parameter form. This ensures expert users can tune the controller at first installation without needing to re-enter the options flow afterwards.
- **Options flow menu**: The options flow now uses a menu instead of a linear wizard, allowing users to jump directly to any section — sensors, batteries, time slots, excluded devices, predictive charging, weekly full charge, solar charge delay, peak shaving, or PD controller — without stepping through unrelated screens.
- **Solar forecast safety margin**: A configurable kWh buffer can now be added to the consumption forecast when deciding whether to charge from the grid. Useful when your solar forecast integration (e.g. forecast.solar with multiple string arrays) tends to be optimistic. Set in the predictive charging config step for all three modes (time slot, dynamic pricing, real-time price) and also adjustable at runtime via the new **Solar Forecast Safety Margin** number entity under Marstek Venus System — changes take effect immediately without restarting. Defaults to 0 kWh (no change to existing behaviour). Capped at total battery capacity as a guardrail.

### Changed
- **Peak shaving SOC threshold minimum lowered to 20 %**: The minimum selectable value for the peak shaving SOC threshold has been reduced from 30 % to 20 %, both in the setup/options flow slider and in the corresponding number entity (`number.marstek_venus_system_capacity_protection_soc_threshold`). This allows configuring peak shaving to activate at lower SOC levels than previously permitted.

### Fixed
- **Weekly full charge mid-charge abort restored 100% instead of original max SOC**: When the user changed the weekly full charge day (or disabled the feature) while a v2 battery's cutoff register was already set to 100 %, the hardware restore wrote 100 % back instead of the user's configured limit. Root cause: each coordinator data refresh reads back the `charging_cutoff_capacity` register and updates `coordinator.max_soc` from it — so once the register was set to 100 %, `max_soc` became 100 % and the restore code read that same 100 % value. Fixed by saving each coordinator's original `max_soc` into `_weekly_charge_saved_max_soc` immediately before writing the 100 % register, and using that saved value (with a fallback to `coordinator.max_soc`) in both the mid-charge abort path and the normal completion restore path.
- **Weekly full charge day change via options flow had no immediate effect**: Changing the weekly full charge day (or enabling/disabling it) in the options flow updated the stored config but not the in-memory controller variables (`weekly_full_charge_day`, `weekly_full_charge_enabled`), because those were only read at startup. The hot-reload listener (`update_pd_parameters`) was missing these fields. As a result, `_is_weekly_full_charge_active()` kept checking against the old day and never returned True until HA restarted — meaning charge hysteresis was not overridden and batteries would not start charging. Fixed by adding `weekly_full_charge_enabled` and `weekly_full_charge_day` to the hot-reload path. When the day changes, the completion flags are also reset so the new day starts fresh.
- **Weekly full charge not stopped when day changed mid-charge**: If the weekly full charge was already running (hardware cutoff register written to 100 % for v2 batteries) and the user changed the charge day (or disabled the feature) via the options flow, the hardware register was never restored. The battery would continue charging toward 100 % via hardware even though the software no longer considered a weekly charge active. Fixed by setting a `_weekly_charge_needs_restore` flag when a mid-charge abort is detected (registers written, charge not yet complete, day changed or feature disabled). On the next controller cycle `_handle_weekly_full_charge_registers()` detects the flag, restores the cutoff register to `max_soc` on v2 batteries, and clears the flag. Additionally, `_save_weekly_charge_state()` is now called immediately after the registers are set to 100 %, so that an HA restart mid-charge still exposes `registers_written = True` from storage, allowing the abort logic to trigger correctly when the day is subsequently changed.
- **Charge hysteresis threshold still incorrect after weekly full charge (regression from 1.6.1 fix)**: The 1.6.1 fix introduced `_hysteresis_base_soc` to track the actual SOC that triggered hysteresis, but the weekly-charge completion handler re-enabled hysteresis (`_hysteresis_active = True`) without setting `_hysteresis_base_soc`. If the battery SOC had already dropped below `max_soc` by the time the next controller cycle ran, the normal capture logic (`if current_soc >= max_soc`) did not fire, leaving `_hysteresis_base_soc = None` and falling back to `max_soc` as the base — reproducing the original bug (threshold = 70 % instead of 90 %). Fixed by setting `_hysteresis_base_soc` to the current SOC (~100 % after a full charge) at the same point the completion handler re-enables hysteresis.
- **Clearing optional entity selector fields in options flow had no effect**: Clicking the × button to remove a configured sensor (e.g. *Daily average price sensor*, *Solar forecast sensor*, *Household consumption sensor*) and saving appeared to clear the field in the UI, but the old value was silently restored. Root cause: HA validates `user_input` against `data_schema` using voluptuous, and `vol.Optional(key, default=current_value)` refills any absent key with the default — so a cleared entity selector (which sends the key as absent) was treated as "unchanged". Fixed by replacing `default=` with `description={"suggested_value": ...}` for all clearable entity selector fields in the options flow. The UI still pre-fills with the existing value, but clearing it now correctly persists `None` to the config.

## [1.6.5] - 2026-04-15

### Fixed
- **Predictive charging slot blocked normal battery discharge**: When the predictive grid charging time slot overlapped with the normal discharge window, the integration sent conflicting commands to batteries every cycle — first idle (0 W) from the predictive handler, then discharge from the PD controller. Batteries could not ramp up, triggering the non-responsive detection after 3 consecutive failures and excluding them from the pool for 5 minutes. This affected three scenarios: (1) the 5-minute entry wait before evaluation, (2) the user override, and (3) after all batteries reached max\_soc. Fixed by never sending idle commands from the predictive charging handler when `grid_charging_active` is False — PD control handles normal operation instead. When charging completes (max\_soc reached) or the user overrides, `grid_charging_active` is deactivated and PD re-initializes cleanly on the same cycle with no idle gap. The same fix was applied to the dynamic pricing override path.

## [1.6.4] - 2026-04-14

### Added
- **Integration Status sensor**: New sensor (`sensor.marstek_venus_system_integration_status`) showing at a glance what the integration is currently doing. It reflects the highest-priority active mode and updates every poll cycle. Possible states: `Charging from Grid` (predictive grid charging active), `Weekly Full Charge` (charging to 100 %), `Charge Delayed`, `Waiting for Solar`, `Charging to Setpoint`, `Capacity Protection`, `No-Discharge Window` (inside a configured time slot), `Charging`, `Discharging`, `Standby` (within deadband, no action needed), `Manual Mode`, and `Initializing`. Fully translated into EN, ES, DE, FR, and NL.

- **Dynamic pricing — evening re-evaluation**: A new late-day check activates once per day when solar production is winding down (1.5 h before the estimated T_end, or at 16:00 on days with no detected solar start). If the batteries have not reached their target SOC and the remaining solar is insufficient to cover the gap, the integration searches for cheap price slots between now and midnight and schedules them for grid charging. New slots are merged into the existing morning schedule if one exists, or a new schedule is created. A dedicated persistent notification ("Predictive Charging: Evening re-evaluation") is sent listing the slots added and the estimated deficit. This catches the common scenario where the morning forecast was optimistic (more clouds or more household consumption than expected) and the batteries end up under-charged by end of day.

- **Solar production accumulator**: When the household consumption sensor is configured, the integration now integrates real-time solar production throughout the day (`Solar_W = House_W + Battery_Net_W − Grid_W`). The accumulated value (`solar_production_today_kwh`) is exposed as a diagnostic attribute on `binary_sensor.marstek_venus_system_predictive_charging_active` and is used by the charge delay logic to compute remaining solar more accurately: instead of the sinusoidal fraction-of-day estimate, it subtracts actual production from the forecast (`remaining = forecast − produced_so_far`). The accumulator survives restarts and reloads via the same persistent storage used by the household consumption accumulator.

- **Household consumption sensor**: New optional power sensor (W or kW) that can be configured at the main sensor step. When set, the integration integrates the sensor's power reading over time to compute daily household energy consumption (kWh) during the solar+battery window (i.e. outside the configured charging time slot). This replaces the previous estimation method — which derived consumption from battery discharge + grid import at min SOC — with real measured data. The improvement is most visible in weeks with high solar production, where the old method systematically underestimated demand and could skip necessary grid charging.

  - **Predictive charging** and **charge delay** automatically use the real consumption data when the sensor is configured. No additional setup is needed — the switch between sources is transparent.
  - **New diagnostic attributes** on `binary_sensor.marstek_venus_system_predictive_charging_active`: `consumption_source` (`household_sensor` or `battery_discharge`), `household_consumption_sensor` (entity ID), `household_consumption_battery_window_kwh`, and `household_accumulator_date`.
  - The accumulator survives HA restarts and reloads via persistent storage (previously used binary sensor attributes, which were lost on config entry reload).
  - Backfill on startup queries the recorder for the configured sensor's history to fill in consumption data for past days, using the same time-window filter.
  - Documentation updated with a step-by-step guide on how to create the household consumption sensor as a Template helper (combining grid, solar, and battery power readings).

### Fixed
- **Dynamic pricing notification showed wrong "needed" value**: When no grid charging was required, the "Available ≥ X kWh needed" line always displayed the same value on both sides due to a broken formula (`abs(deficit) + consumption` algebraically equals `total_available` when no deficit exists). Fixed to show the actual average consumption. A second notification path (no price slots found) also omitted the numeric consumption value entirely ("≥ needed"); fixed to include it.

## [1.6.3] - 2026-04-12

### Fixed
- **Peak shaving ignored excluded devices with "included in consumption"**: When a special device was configured with "consumption is included in the household consumption sensor", its power was subtracted from the grid reading before peak shaving evaluated the house load. This meant peak shaving never saw the device's consumption and would not discharge the battery to shave peaks caused by it. Peak shaving now calculates the estimated house load using the real grid reading (including excluded devices) and overrides the device exclusion when actively shaving or conserving, so the battery discharges to keep total grid import below the configured limit regardless of device exclusion settings.
- **Max price threshold "expected str" error on reconfigure**: Reopening the predictive charging config (dynamic pricing or real-time price) after a threshold was already saved failed with "expected str". The stored value was a `float`, but the `TextSelector` schema expected a `str` default. Fixed by converting the stored value to `str()` before passing it as the schema default.

## [1.6.2] - 2026-04-10

### Fixed
- **Max price threshold rejected small decimal values**: The `NumberSelector` input for the max price threshold silently rounded values like `0.0008` to `0` due to browser-level precision loss in the HTML number input. Replaced with a `TextSelector` (free-text field) that preserves the exact value entered. Applies to both dynamic pricing and real-time price modes in the setup and options flows. Existing installations that stored a rounded value will need to re-enter the correct threshold in the options flow. Note: HA's attribute display in entity cards may round the value visually (e.g. `0.008` shown as `0.01`), but the full-precision value is stored correctly and can be verified in Developer Tools → States.
- **Dynamic pricing config flow did not advance**: The config flow for dynamic pricing mode failed to proceed past the pricing step because the `NumberSelector` could not handle comma-separated decimals used in European locales. The `TextSelector` replacement accepts both comma and dot as decimal separators.

## [1.6.1] - 2026-04-10

### Changed
- **Peak shaving renamed from "Capacity Protection"**: The peak shaving feature has been renamed across all UI strings and translations (EN, ES, DE, FR, NL) to better reflect its actual function — limiting grid import peaks by discharging the battery only when consumption exceeds a configured threshold. The previous name "Capacity Protection" was misleading, suggesting the feature protects the battery's physical capacity. Internal configuration keys are unchanged, so existing installations are not affected.

### Fixed
- **Charge hysteresis threshold incorrect after weekly full charge**: After a weekly full charge day completed (battery reaching 100 %), the hysteresis logic switched back to the configured max SOC (e.g. 80 %) as its reference instead of the 100 % target actually reached. This caused the re-charge threshold to be set at 70 % (80 % − 10 % hysteresis) rather than the expected 90 % (100 % − 10 %), blocking the battery from recharging even when well below the intended threshold. Fixed by tracking the SOC level that activated the hysteresis (`_hysteresis_base_soc`) and using it — rather than `max_soc` — as the base for the threshold calculation. The tracked value is cleared when the hysteresis deactivates, so normal charging days are unaffected.
- **Excessive state updates in HA database** ([#96](https://github.com/ffunes/Marstek-Venus-Energy-Manager/issues/96)): Removed `force_update: True` from `battery_power` and `ac_power` sensor definitions across all battery versions (v2, v3, vA, vD). With this flag enabled, HA recorded a new database entry on every poll cycle (~every 2 seconds) even when the value hadn't changed, generating ~43,000 state entries per sensor per day and causing significant database growth. Now HA only records a state change when the value actually differs from the previous one.
- **Aggregate sensors double-triggering state writes**: Aggregate sensors (multi-battery setups) had both `should_poll = True` and coordinator listener callbacks, causing redundant state writes on every poll cycle. Changed to `should_poll = False` since the listener callbacks are sufficient.

## [1.6.0] - 2026-04-07

> [!IMPORTANT]
> **Breaking change — solar forecast sensor**: The integration now uses **today's** solar forecast instead of tomorrow's. If you have the *Solar Charge Delay* or *Predictive Grid Charging* features configured, you must update the forecast sensor field to point to your integration's **today** sensor (e.g. `sensor.solcast_pv_forecast_forecast_today`) instead of the tomorrow sensor. The stored overnight forecast is no longer used and will be ignored on upgrade.

### Added
- **Solar charge delay SOC setpoint**: New optional feature that splits the morning charge into two phases. A dedicated checkbox enables it; when enabled, a slider (12–90 %, default 50 %) sets the target SOC. Below the setpoint the battery charges freely without any delay applied; once all batteries reach the setpoint the solar delay logic activates as usual. This guarantees a minimum charge level on deeply discharged batteries before the solar energy decision is made, while still maximising self-consumption for the remaining charge. The minimum is 12 % — the Venus battery minimum discharge SOC. Configurable during setup and from the options flow; the setpoint value is also exposed as a number entity (*Charge Delay SOC Setpoint*) on the system device card for runtime adjustment.

### Changed
- **Solar forecast now uses today's live value**: The integration no longer captures and stores tomorrow's forecast at 23:00. Instead, it reads the configured sensor live on every evaluation. Today's forecast is updated multiple times throughout the day by most solar forecast integrations (Solcast, Forecast.Solar, etc.), becoming progressively more accurate as actual weather conditions develop. This removes the 23:00 nightly capture task and eliminates the stale-forecast problem that occurred after an HA restart or when the nightly window was missed.
- **Charge delay threshold is now a dynamic energy balance**: The previous fixed threshold (forecast < 1.5 × battery capacity → unlock) has been replaced with the same energy-balance calculation used by predictive charging: `(usable_energy + forecast) < avg_daily_consumption`. This takes the current battery SOC into account — on a partly-charged morning the threshold is effectively lower — and uses real historical consumption data instead of an arbitrary capacity multiplier. The balance is only recalculated when the forecast value changes by more than 0.05 kWh, avoiding unnecessary computation on every controller cycle.
- **Charge delay re-evaluates forecast changes in real time**: Because the forecast sensor is now read live, any intra-day update is automatically picked up. If the forecast degrades to the point where the energy balance turns negative (grid charging needed), the delay unlocks immediately and morning charging starts. If the forecast improves while the delay is still active, the system keeps waiting for solar. Once the delay is unlocked, it stays unlocked for the day.
- **Predictive charging (Time Slot mode) — initial evaluation delayed 5 minutes**: The energy balance evaluation no longer runs at the exact instant the slot boundary is crossed. Instead the controller waits 5 minutes with the battery in idle before evaluating. This avoids a race condition when the slot starts at 00:00: at that moment the forecast sensor may still be reporting yesterday's final value before the integration resets it for the new day. The 5-minute hold ensures the sensor has updated before the charging decision is made.
- **Predictive charging (Time Slot mode) — pre-evaluation notification removed**: The notification sent 1 hour before the slot start has been removed. A single notification is now sent at the moment the evaluation fires (5 minutes into the slot), reporting the actual decision: charge or no charge needed.

## [1.5.4] - 2026-04-06

### Added
- **Configurable backup offgrid load threshold**: Each battery now has a user-configurable threshold (0–500 W, default 50 W) that determines when an offgrid load is treated as an active backup event. Batteries with small permanent loads on the offgrid port (e.g. a PoE switch, router, or cameras) were previously excluded from PD control indefinitely because any non-zero offgrid reading triggered backup mode. The threshold can be set during initial setup (per-battery limits page in the config flow) and adjusted at any time via a **Backup Offgrid Threshold** number entity on the battery device card — no reconfiguration required. Changes take effect immediately and survive restarts.
- **EV charger without power telemetry** (new excluded-device option): A new checkbox — *EV charger without power telemetry* — is available when configuring an excluded device. When checked, the selected sensor is treated as a **state sensor** rather than a power sensor. The controller monitors it and reacts when the state changes to any recognised charging string (`Charging`, `Cargando`, `Cargando VE`, `Cargando Vehículo`, and case-insensitive variants). On detection, the battery enters a **5-minute full pause** (both charge and discharge set to 0 W, PD state frozen) so the vehicle receives the maximum available current without competition. Once the pause expires the battery may still **charge from solar surplus** but will **never discharge** while the EV remains in a charging state. Normal operation resumes automatically when the sensor leaves the charging state.

### Fixed
- **`Active Batteries` sensor always showing `Idle` when only one battery is available**: `_select_batteries_for_operation` returned early for the single-battery case without updating the `_active_charge_batteries` / `_active_discharge_batteries` tracking lists, so the diagnostic sensor always saw empty lists and displayed `Idle` regardless of actual charge/discharge state.
- **Backup exclusion logic not applied consistently during shutdown**: The `async_unload_entry` shutdown handler used a hardcoded `!= 0` check for the offgrid power sensor instead of the per-battery threshold, meaning batteries with small permanent offgrid loads would incorrectly skip shutdown register writes and be left in an uncontrolled state on integration unload.

Thanks to **[@hdcasey](https://github.com/hdcasey)** for reporting and fixing the first two issues.

## [1.5.3] - 2026-04-05

### Added
- **Proactive battery alarm notifications (v2 only)**: The integration now monitors the `Alarm Status` (register 36000) and `Fault Status` (register 36100) registers every 5 seconds and sends a Home Assistant persistent notification the moment a new alarm or fault bit is set. The notification is titled **"Battery Fault/Warning: \<name\>"** and lists both the newly triggered conditions and all currently active ones. When all alarms and faults clear, the notification is automatically dismissed. Notifications are scoped per battery (separate notification ID per battery name) so multi-battery setups report each device independently. v3, vA and vD batteries do not expose these registers via Modbus and are not affected.
- **System Alarm Status sensor** (`sensor.marstek_venus_system_alarm_status`, **v2 only**): New sensor on the *Marstek Venus System* device that aggregates the alarm state across all batteries. State is `OK` when no conditions are active, `Warning` when one or more alarm bits are set but no fault bits, and `Fault` when at least one fault bit is active on any battery. The `extra_state_attributes` dictionary exposes per-battery detail — each key is the battery name and the value is a list of active condition labels (e.g. `[Fault] BAT Overvoltage`, `[Alarm] Fan Abnormal Warning`) — so the exact source and nature of each event is visible without opening individual battery sensors. The sensor is only populated for v2 batteries.
- **Shared alarm/fault bit-description constants** (`FAULT_BIT_DESCRIPTIONS`, `ALARM_BIT_DESCRIPTIONS` in `const.py`): The 32-bit description maps previously duplicated inline inside `SENSOR_DEFINITIONS` are now standalone module-level dicts. The existing per-battery `Alarm Status` and `Fault Status` sensors reference these constants, eliminating the duplication and making future updates to alarm labels a single-point change.
- **Solar Surplus switch per excluded device**: Each excluded device now gets a dedicated switch entity (`Solar Surplus – <device name>`) that toggles the `allow_solar_surplus` flag at runtime without entering the options flow. When ON, the battery yields solar surplus to that device (e.g. EV charger) instead of charging itself — solar goes to the device first and the battery will not discharge to power it either. When OFF, the battery charges normally with any available solar surplus. The switch is controllable from HA automations, enabling priority changes based on schedules, battery SOC, EV connection state, or any other condition.

### Changed
- **strings.json now in English**: The base translation file (`strings.json`) has been converted to English to serve as the proper fallback language for Home Assistant installations using a language without a dedicated translation file.

### Fixed
- **German translation fix**: Corrected `round_trip_efficiency_total` label from "Gesamte Hin- und Rückfahreffizienz" to "Gesamtwirkungsgrad".

## [1.5.2] - 2026-04-04
 
### Added
- **Configuration Summary diagnostic sensor**: New hidden sensor (`Configuration Summary`) on the Marstek Venus System device that exposes the complete integration configuration as entity attributes. Intended for support purposes — enable it from the entity registry, then share the state card to provide a full picture of the system setup at a glance. Attributes are organised in sections: general (grid sensor, meter inversion, solar forecast sensor), per-battery settings (name, IP, version, power limits, SOC thresholds, hysteresis), time slots, predictive charging (mode, time slot, contracted power, price sensor and thresholds), weekly full charge, charge delay, capacity protection, PD controller parameters, and excluded devices. The sensor is disabled by default and categorised as diagnostic.
- **Backup function exclusion from PD control**: When the **Backup Function** switch is enabled on a battery **and** the **AC Offgrid Power** sensor reports a non-zero value, that battery is automatically excluded from PD controller writes. Having the switch on alone is not sufficient — the battery must actually be providing offgrid power. No power commands, force mode changes, or configuration register writes are sent while both conditions are met. A **5-minute cooldown** is applied after the offgrid load drops back to 0 W, keeping the battery excluded until the window expires to avoid sending commands immediately after a backup event ends. Turning the switch off clears the cooldown immediately. The battery continues to be polled normally so all read-only sensors remain up to date. This applies to all write paths: normal PD control, predictive grid charging, weekly full charge register writes, and the shutdown sequence. The AC Offgrid Power sensor (register 32302) has been added to v3, vA, and vD battery definitions so that the two-condition check works across all versions.

## [1.5.1] - 2026-04-01

### Added
- **Price-based discharge control for Dynamic Pricing and Real-Time Price modes**: New optional checkbox in both pricing mode configurations that restricts battery discharge to periods when the current electricity price exceeds a configurable threshold. When enabled, the battery only discharges if the live price is strictly above the threshold (fixed `max_price_threshold` or a daily average price sensor). If discharge time slots are also configured, both conditions must be met — the price check acts as an additional gate on top of the existing time window restriction. Dynamic Pricing mode gains a new optional `dp_average_price_sensor` field (equivalent to the existing `average_price_sensor` in Real-Time Price mode) to support a dynamic discharge threshold.
- **Grid meter kW auto-detection and inverted sign support**: The controller now automatically detects if the grid meter sensor reports in kW (via its `unit_of_measurement` attribute) and converts to Watts internally — no user action required. A new **"Inverted meter sign"** toggle has been added to the initial setup and options flow for meters that use the opposite sign convention (positive = export, negative = import).

## [1.5.0] - 2026-04-01

### Added
- **New sensors for all battery versions (v2/v3/vA/vD)**: Added device information sensors (`device_name`, `sn_code`, `software_version`, `bms_version`, `vms_version`, `ems_version`, `comm_module_firmware`, `mac_address`) where supported by each battery version. Added cell voltage sensors (`max_cell_voltage`, `min_cell_voltage`) for v3/vA/vD. Added WiFi and Cloud connectivity binary sensors (`wifi_status`, `cloud_status`) for all versions.
- **Battery Cycle Count sensor (v3/vA/vD)**: Direct register-based cycle count sensor reading from the battery firmware for v3, vA, and vD batteries.
- **Calculated Battery Cycle Count sensor (all versions)**: New derived sensor (`battery_cycle_count_calc`) available for all battery versions, calculated as `(total_discharge + total_charge) / 2 / battery_capacity`. Provides cycle count estimation for v2 batteries that lack a direct register, and a cross-check for other versions.
- **Dynamic Pricing Mode for Predictive Grid Charging**: New charging mode that automatically selects the cheapest hours of the day to charge the batteries from the grid. Supports **Nordpool**, **PVPC (ESIOS REE, Spain)**, and **CKW (Switzerland)**. Configured through a new `predictive_charging_mode` step (choose between Time Slot or Dynamic Pricing) and a `dynamic_pricing_config` step (price integration type, price sensor, optional max price threshold, and ICP contracted power).
  - **Automatic cheapest-hour selection**: The controller calculates the energy deficit each day at 00:05 using the effective charge power (`min(ICP, total battery charge capacity)`), then picks the cheapest hours from the price forecast. When no deficit exists, the cheapest equivalent hours are still selected as informational reference.
  - **Max price threshold filter**: Optional ceiling that prevents charging even during cheap hours if prices exceed the configured limit. Unit matches the sensor (€/kWh for Nordpool/PVPC, CHF for CKW).
  - **Daily 00:05 evaluation with retry logic**: Evaluation runs just after midnight when price data for the day is already available. If price data is still unavailable at 00:05, the controller retries every 15 min within the first hour of the day. A `no_price_data` error is surfaced in the config flow if the selected sensor lacks the expected attributes.
  - **Startup evaluation on integration restart**: If Home Assistant restarts after the 00:05 window and no evaluation has been done yet for the current day, the controller runs a one-time evaluation automatically during startup (after a 15-second delay to allow the data coordinator to complete its first poll). This ensures the daily schedule is always built, even when HA is restarted mid-morning. The evaluation only considers slots up to 23:59 of the current day — tomorrow's slots are left to the normal 00:05 evaluation.
  - **`price_data_status` diagnostic attribute**: The `predictive_charging_active` binary sensor exposes a `price_data_status` attribute showing whether the price sensor is being read correctly: `ok (N slots)`, `sensor_unavailable`, `no_slots`, or `not_evaluated`.
  - **`predictive_charging_active` binary sensor — dynamic pricing attributes**: Always exposes the full evaluation result — `charging_needed` flag, selected hours with individual prices, average price, estimated cost, and evaluation timestamp. The schedule persists throughout the day it applies to (not cleared at midnight).
- **Real-Time Price mode for predictive grid charging**: New third charging mode that reads the current electricity price every controller cycle (~2.5 s) and activates or deactivates grid charging immediately when the price crosses a configured threshold. Unlike Dynamic Pricing (which pre-selects the cheapest hours at 00:05), this mode requires no overnight evaluation and no price forecast — it reacts purely to the live price. Supports any HA sensor that exposes the current period price as its state (PVPC, Nordpool, CKW, or any other integration). Optionally accepts a daily average price sensor as a dynamic threshold instead of a fixed value, and evaluates the same solar/battery energy balance as other modes before starting to charge.
- **Solar forecast sensor optional in predictive charging**: The solar forecast sensor field in both Time Slot and Dynamic Pricing configuration steps is now optional. Users without solar panels can leave it empty — the system will activate grid charging whenever the battery's usable energy is insufficient to cover expected daily consumption (same conservative logic already used when the sensor is unavailable or reports an error). Users with solar panels should still configure it so the system only charges when the forecast is insufficient.
- **Improved daily consumption estimate when battery reaches min SOC**: The system now tracks grid energy imported during periods when all batteries are at minimum SOC and the battery would otherwise be discharging (within a configured discharge slot, or always if no slots are defined). This unmet demand is accumulated in a new sensor (`Grid at Min SOC`, kWh, resets at midnight) and added to the battery discharge when capturing the daily consumption figure used by predictive charging. This prevents the 7-day rolling average from underestimating consumption on days where the battery ran out before midnight, which previously caused the system to charge less than needed the following day. Grid import during intentional grid charging (predictive/dynamic pricing) is excluded from the accumulator.
- **Mid-day re-evaluation for dynamic pricing slots**: When multiple cheap slots are selected at 00:05, the system now re-evaluates 1 hour before each subsequent slot whether charging is still needed. If the battery is sufficiently charged (solar + current SOC covers expected consumption), the slot is silently skipped. If charging is still needed, a notification is sent confirming the slot will activate. Re-evaluations are skipped automatically when a previous slot is still actively charging (back-to-back slots), and the per-day state is reset at midnight alongside the main schedule.

### Fixed
- **SOC and power limit sliders not persisted across restarts (complete fix)**: Changes to `Min SOC`, `Max SOC`, `Max Charge Power`, and `Max Discharge Power` sliders were written to the battery hardware registers and updated in memory, but `config_entry.data` was never updated. On every HA restart, `async_setup_entry` overwrote the hardware registers with the original setup values, discarding any runtime changes. The partial fix in 1.4.0 (syncing coordinator attributes from polled register values) was ineffective because the startup sequence writes the stale config values to hardware *before* the first poll completes. Values are now persisted to `config_entry.data` immediately when a slider is changed, using the same pattern as the RS485 switch preference.
- **RS485 switch state not persisted across restarts**: Disabling the RS485 Control Mode switch and restarting Home Assistant would re-enable it automatically. The user's preference is now saved to the config entry and restored on startup. The initial RS485 enable during integration load and the reconnection re-enable are both skipped when the user has explicitly disabled the switch.
- **v3/vA/vD batteries not accepting write commands**: Inter-register write delay in the atomic power write sequence was hardcoded to 50 ms (v2 timing). v3/vA/vD firmware requires a minimum of 150 ms between consecutive Modbus messages; writes now use the version-specific timing from `MESSAGE_WAIT_MS`, matching the delay already applied to polling reads.
- **Non-responsive battery cooldown capped at 30 min**: The exponential backoff for excluded batteries could grow to 30 minutes after repeated failures. The cap is now 5 minutes so a temporarily unresponsive battery is retried more frequently.
- **Dynamic pricing schedule cleared at midnight**: The `_dynamic_pricing_evaluated_date` was stored as the evaluation date (day N), causing the schedule to be wiped at midnight — before any of the selected slots (day N+1 morning) could activate. The evaluated date is now stored as the date the slots belong to, so the schedule persists until the end of that day.
- **Charging hours underestimated when ICP > battery charge capacity**: `_calculate_charging_hours_needed` used only `max_contracted_power` (ICP) as the effective charge power. If the total battery charge capacity is lower than the ICP, the actual charge rate is limited by the batteries, not the ICP — resulting in too few hours being selected and the battery not reaching the target SOC. The calculation now uses `min(ICP, total battery charge capacity)`. Estimated cost in the schedule and notifications is also corrected accordingly.
- **Consumption history always showing 6 days instead of 7**: The cleanup filter used a strict `>` comparison (`d > today − 7`), which excluded the entry for exactly 7 days ago. Replaced date-based cutoff with a trim to the 7 most recent entries (`[-7:]`) so the window is always exactly 7 entries.
- **Consumption history gaps filled with real-data average**: When the startup backfill cannot find recorder data for a day (HA was down, or daily discharge was below the 1.5 kWh representativeness threshold), the missing entry is now filled with the average of the real entries already in the history instead of the fixed 5.0 kWh default. This prevents artificial inflation of the consumption estimate. On first run when no real data exists yet, 5.0 kWh is still used as a conservative bootstrap.
- **Modbus read/write operations now time out on half-open sockets**: `async_read_register` and `async_write_register` now wrap their underlying pymodbus calls in `asyncio.wait_for(timeout=...)` using the client's configured timeout (default 10 s). Previously, a hung write or read on a half-open socket would block indefinitely, preventing the coordinator from recovering after a TCP connection drop. `asyncio.TimeoutError` is now treated the same as `ConnectionException`, triggering the existing reconnect-and-retry path.
- **Battery SOC hidden by efficiency sensor in device card**: The Round-Trip Efficiency sensor shared the `battery` device class with the Battery SOC sensor, causing Home Assistant to display the efficiency percentage instead of the SOC in the top-right corner of the device card. The device class has been removed from the efficiency sensor.

### Changed
- **Predictive charging notifications reformatted**: Both time-slot and dynamic pricing notifications now use a consistent emoji-based layout (🔋 battery, ☀️ solar, 📊 consumption, ⚡ deficit, ⏰ timing). All notifications show the effective charge power as `min(ICP, battery capacity)W (ICP: XW, batteries: YW)`. When dynamic pricing finds no deficit, the notification is clearly labelled as informational ("No charging will activate") and shows the cheapest reference hours without implying grid charging will occur.
- **Clarifying note on solar forecast sensor in secondary configuration steps**: In the Time Slot, Dynamic Pricing, and Charge Delay configuration steps, the solar forecast sensor field now includes a note explaining that it is not required if the sensor was already configured in the initial setup step — it will be used automatically. The German, French, and Dutch translations of the Dynamic Pricing step were also missing this field entirely; it has been added.

### Removed
- **Unused `too_low` translation error key**: Removed the orphaned `too_low` error string (previously defined in all translation files but never raised by the Python code) from EN, ES, DE, FR, and NL translations.
- **`user_work_mode` removed from vA/vD batteries**: The `user_work_mode` select entity (register 43000) is not supported on vA and vD hardware and has been removed from their definitions.

## [1.5.1] - 2026-04-01

### Added
- **Grid meter kW auto-detection and inverted sign support**: The controller now automatically detects if the grid meter sensor reports in kW (via its `unit_of_measurement` attribute) and converts to Watts internally — no user action required. A new **"Inverted meter sign"** toggle has been added to the initial setup and options flow for meters that use the opposite sign convention (positive = export, negative = import).

## [1.4.1] - 2026-03-24

### Added
- **Support for up to 6 batteries**: The battery count slider in both the initial setup and options flow now allows selecting 1–6 batteries (previously capped at 4). No architectural changes were required as the control loop and power distribution are fully dynamic.
- **Non-responsive battery detection**: The control loop now detects when a battery acknowledges a discharge command (registers written correctly) but fails to deliver power. After 3 consecutive cycles with actual output below 10% of the commanded value, the battery is excluded from the active pool with a warning log entry. It is automatically retried after a cooldown period that doubles on each repeated failure (5 → 10 → 20 → 30 min cap) and resets to 5 min after a successful delivery cycle. This prevents a single non-responsive battery from destabilising the PD controller and causing the remaining batteries to oscillate.
- **Non-Responsive Batteries diagnostic sensor**: New sensor on the Marstek Venus System device showing which batteries are currently excluded due to non-responsive behaviour. State is `None` when all batteries are healthy, or a comma-separated list of excluded battery names. Attributes expose per-battery details: exclusion status, cooldown duration, and remaining cooldown minutes. Available in EN, ES, DE, FR, NL.

## [1.4.0] - 2026-03-21

### Added
- **Unified Solar Charge Delay**: New dedicated config step (`Charge Delay`) that replaces the previous weekly-charge-specific delay flag. When enabled, the delay applies **every day**: charging is held back while solar production is forecast to cover the required energy, and unlocked automatically once the energy balance tips. The target SOC is 100% on the configured weekly full charge day, or the configured `max_soc` on all other days. Discharge in configured time slots is unaffected.
- **Unified charge delay config step**: Two new steps in both ConfigFlow and OptionsFlow — a gate step (`Configure charge delay`) and a configuration step with a `Safety margin (hours)` slider (1–5 h, step 0.5 h, default 1 h) and an optional `Solar forecast sensor` field (only shown if not already configured in the predictive charging step).
- **Charge Delay Status diagnostic sensor**: New `Charge Delay Status` sensor on the Marstek Venus System device, replacing the separate weekly and solar delay sensors. State reports `Idle`, `Waiting for solar`, `Delayed (~HH:MM est.)`, `Charging allowed`, or `Disabled`. Attributes expose `target_soc`, `safety_margin_min`, `forecast_kwh`, `solar_t_start`, `solar_t_end`, `energy_needed_kwh`, `remaining_solar_kwh`, `remaining_consumption_kwh`, `net_solar_kwh`, `charge_time_h`, `estimated_unlock_time`, and `unlock_reason`. Populated on every control cycle, not only when a charge attempt is gated.
- **Accurate estimated unlock time**: The `estimated_unlock_time` attribute is now calculated as the earliest of two triggers — the time-backup threshold (`T_end − charge_time − safety_margin`) and the energy-balance crossing point, found via a binary search (40-iteration bisection, <1 s precision) on the sinusoidal solar production model. On good solar days, this reflects the energy-balance unlock ~1–2 hours earlier than the conservative time-backup estimate.
- **Capacity Protection Mode (Peak Shaving)**: New feature that conserves battery energy when SOC drops below a configurable threshold (30–100%). Instead of discharging to cover all household consumption, the battery only discharges to offset consumption that exceeds a configurable peak limit (2500–8000W). When house load is below the limit, the battery stays idle; when it exceeds the limit, the battery discharges only the excess. Solar charging continues unaffected. Configurable in both initial setup and options flow, with a runtime toggle switch and adjustable number entities for SOC threshold and peak limit.
- **Charge Delay switch**: New `Charge Delay` switch on the Marstek Venus System device to enable/disable the charge delay feature at runtime without reconfiguring the integration. Only visible when charge delay is configured.
- **Capacity Protection switch**: New `Capacity Protection` switch on the Marstek Venus System device to enable/disable the feature at runtime without reconfiguring the integration. State persists across restarts.
- **Capacity Protection Active diagnostic sensor**: New `Capacity Protection Active` binary sensor (diagnostic) that turns ON when the protection is actively intervening (SOC below threshold). Attributes expose real-time diagnostic data: `avg_soc`, `soc_threshold`, `peak_limit_w`, `estimated_house_load_w`, `action` (`shaving`/`conserving`/`charging`/`idle`/`disabled`), `original_target_w`, and `adjusted_target_w`.
- **Capacity Protection number entities**: `Capacity Protection SOC Threshold` and `Peak Limit Protection` number entities on the system device for runtime tuning without reconfiguration. Only visible when the feature is enabled.
- **Charge Delay Margin number entity**: New `Charge Delay Margin` slider on the Marstek Venus System device to adjust the safety margin at runtime without reconfiguring the integration. Displayed in hours (1–5 h, step 0.5 h); stored internally in minutes.
- **Entity name and state translations**: All system-level entities (switches, sensors, binary sensors) now use Home Assistant's translation system. Entity names (`Manual Mode`, `Charge Delay`, `Discharge Window`, etc.) and sensor state values (`Idle`, `Disabled`, `Charging allowed`, `Waiting for solar`, `Delayed`, `Active`, `Inactive`, etc.) are now displayed in the user's configured HA language. Supported languages: English, Spanish, German, French, Dutch.

### Removed
- **Force Full Charge button removed**: The `Force Full Charge` button has been replaced by the new `Charge Delay` switch (see above).

### Changed
- **Solar T_start detection rewritten**: The mechanism that detects when solar production begins (used by the Charge Delay feature) has been replaced. The previous approach accumulated daily battery charging energy and triggered at a 0.1 kWh threshold — unreliable because grid charging energy was included in the counter. The new primary mechanism triggers when grid power ≤ 0 W and total battery power ≤ 0 W simultaneously (solar is covering at least the full house load with no battery contribution). A new astronomical fallback kicks in 30 minutes after the estimated sunrise (calculated from HA latitude, longitude, and day of year) if the primary condition has not fired, handling high-consumption days where grid power never reaches zero.
- **Solar forecast corrected by 15 % before use**: A conservative 15 % reduction is applied internally to the captured solar forecast before it is used by the Charge Delay and Predictive Charging algorithms. The raw sensor value is still shown in the `forecast_kwh` diagnostic attribute; only the internal calculation uses the adjusted value.
- **Weekly full charge config simplified**: The `weekly_full_charge_config` step now contains only the day-of-week selector. The delay toggle, safety margin, and solar forecast sensor have been moved to the new dedicated `Charge Delay` steps, which apply to both the weekly 100% charge and the daily max_soc charge.
- **Solar forecast captured every night**: The forecast capture at 23:00 now runs every night (previously only the night before the weekly charge day). The stored value is used the next morning by the delay logic, ensuring the forecast is always from the previous evening — before the sensor resets to the next day's data at midnight.
- **Delay uses stored forecast**: The charge delay algorithm no longer reads the solar forecast sensor live. It uses the value captured the previous night, which corresponds to the current day's production. Live reads would return the *next* day's forecast after midnight.

### Fixed
- **Feature entities disappearing after disabling switch**: The `Charge Delay` sensor and `Capacity Protection` switch and status sensor were only registered at startup when their respective feature was enabled. Disabling the switch persisted the disabled state to config, so after a restart those entities would no longer appear. Registration now checks whether the feature is configured (key exists in config entry) rather than whether it is currently enabled, matching the pattern already used by the `Charge Delay` switch. Affected entities: `Charge Delay` sensor, `Capacity Protection` switch, `Capacity Protection Active` binary sensor.
- **Charge Delay sensor renamed**: The `Charge Delay Status` sensor has been renamed to `Charge Delay` across all supported languages (EN, ES, DE, FR, NL) for brevity.
- **Configuration changes not surviving restart**: Changes to `Min SOC`, `Max SOC`, `Max Charge Power`, and `Max Discharge Power` via the UI were written to the battery's Modbus registers but not persisted to `config_entry.data`. After a restart, the coordinator re-initialised from the original setup values. The coordinator now syncs these attributes from the polled register values after every data refresh, treating the hardware as the source of truth. Separately, the enabled/disabled state of the `Charge Delay` and `Capacity Protection` switches was being saved correctly, but the related entities were not registered when the feature was disabled — making the saved state effectively invisible after a restart. This is resolved by the entity registration fix described above.
- **Solar forecast sensor not shown in initial setup**: The solar forecast sensor field was missing from the first configuration step. It is now included as an optional field alongside the consumption sensor, making it available to both Predictive Grid Charging and Charge Delay without requiring re-entry in each feature's step.
- **Safety Margin description and defaults incorrect in README**: The documented range (10–120 min) and default (40 min) did not match the actual implementation (30–180 min, default 180 min). The description incorrectly stated it was an extra buffer for underperformance; the correct meaning is "minutes before sunset by which charging must be complete — higher values unlock charging earlier".
- **V3 Battery SOC register reverted**: Register 34002 (scale 0.1, introduced in v1.3.0) is not supported on Venus C v3 batteries and caused incorrect readings. SOC is now read again from register 37005 (scale 1, precision 1 decimal) as in versions prior to 1.3.0.
- **Delay evaluation too infrequent**: The charge delay status was only computed when the PD controller attempted to charge the battery. On days where the battery stayed in equilibrium (deadband), the `Charge Delay Status` sensor remained stale and showed `target_soc: Unknown`. Delay evaluation now runs proactively on every 2-second control cycle regardless of charging activity.

## [1.3.4] - 2026-03-17

### Improved
- **Stale sensor detection for PD controller**: The control loop now detects when the consumption sensor hasn't updated between cycles (common with sensors reporting every 5s or slower) and skips PD recalculation to avoid acting on stale data. Sensor history is only populated with real readings, preventing duplicate values from diluting the moving average. The derivative term now uses the actual elapsed time between sensor updates instead of a fixed 2s, eliminating derivative spikes that caused oscillation with slow sensors. A safety valve forces recalculation (proportional only, derivative suppressed) if the sensor stops updating for ~30 seconds.

## [1.3.3] - 2026-03-17

### Fixed
- **Hassfest manifest validation**: Removed unsupported `icon` field from `manifest.json` and added `recorder` to `after_dependencies` to declare the integration's usage of the recorder component.

## [1.3.2] - 2026-03-17

### Changed
- **Min charge/discharge power slider range increased**: The maximum value for `Min Charge Power` and `Min Discharge Power` in both the PD Advanced options flow and the number entities has been raised from 500W to 2000W, allowing higher idle thresholds for systems with large PV Systems.

## [1.3.1] - 2026-03-12

### Fixed
- **System SOC decimal precision for v3 batteries**: The `System SOC` aggregate sensor now displays one decimal place when any battery in the system is a v3/vA/vD model, matching the higher-resolution SOC readings provided by those batteries.

## [1.3.0] - 2026-03-12

### Added
- **Venus A and Venus D battery support**: New battery models `A` (Venus A, max 1200W) and `D` (Venus D, max 2200W) for hybrid inverter setups. Both models share the same Modbus register map and include MPPT power sensors (mppt1–mppt4, enabled by default) for monitoring solar input channels.
- **Dynamic power slider limits in config flow**: The battery configuration wizard now adapts the charge/discharge power sliders to the selected model's maximum (Ev2/Ev3: 2500W, A: 1200W, D: 2200W). The battery setup step has been split into two screens: connection details (name, IP, port, model) and power limits.
- **Battery model version labels updated**: Version labels in the configuration flow now read `Ev2`, `Ev3`, `A`, and `D` for clarity.
- **Weekly Full Charge Delay (Solar-Aware)**: New optional feature that delays the weekly 100% charge until solar production is forecast to be insufficient. Instead of charging to 100% from midnight, the system evaluates the solar forecast and only unlocks the full charge when remaining solar energy won't cover household consumption plus the energy needed to reach 100%. Uses a sinusoidal solar production model with T_start detection from actual battery charging data and solar noon calculated from Home Assistant's configured longitude. Includes configurable safety margins and automatic fallback for days with no forecast data.
- **Solar forecast capture for delay feature**: When the delay feature is enabled, the integration captures the next-day solar forecast at 23:00 and persists it across restarts using HA Store, ensuring the forecast is available on the target day.
- **Weekly Full Charge diagnostic sensor**: New `Weekly Full Charge` diagnostic sensor on the Marstek Venus System device showing the current charge status (`Idle`, `Waiting for solar`, `Delayed (HH:MM est.)`, `Charging to 100%`, `Complete`). Attributes expose full calculation details: forecast kWh, solar T_start/T_end, energy needed, remaining solar/consumption, net solar, charge time estimate, estimated unlock time, and unlock reason.
- **Force Full Charge button**: New button on the Marstek Venus System device to trigger an immediate 100% charge on any day, bypassing the weekly schedule and delay logic. Resets automatically on day change.
- **Configurable safety margin for delay feature**: The delay safety margin (time buffer before estimated end of solar production) is now configurable in both config and options flow (10-120 minutes, default 40 min). Previously hardcoded at 40 minutes.

### Changed
- **System Charge/Discharge Power uses AC power**: The `System Charge Power` and `System Discharge Power` aggregate sensors now read from each battery's `AC Power` register instead of `Battery Power`, reflecting the actual AC-side power flow.
- **V3 Battery SOC register upgraded**: V3 batteries now read SOC from register 34002 (scale 0.1, precision 2 decimals) instead of 37005 (scale 1, precision 1 decimal), providing higher resolution readings.
- **Removed unused Charge to SOC entity**: The `charge_to_soc` number entity (register 42011) was not used by any integration logic and has been removed from both V2 and V3 definitions.
- **Translation files completed**: Added missing `apply_to_charge` field translations to EN, DE, FR and NL. Added missing `enable_weekly_full_charge_delay`, `solar_forecast_sensor` and `delay_safety_margin_min` translations to DE, FR and NL (both config and options flow).

### Fixed
- **RS485 control mode not re-enabled after reconnection**: When a battery's TCP connection was lost and re-established (e.g., WiFi drop, options flow reload), RS485 control mode was not re-enabled. The battery silently ignored all power commands until a manual restart. `async_reconnect_fresh()` now automatically re-enables RS485 after every successful reconnection, with a user-override flag to respect manual RS485 disabling via the switch entity.
- **First battery RS485 disabled after options flow reload**: On reload, the first battery attempted to reconnect before the V3 firmware released the previous TCP slot, causing the initial connection to fail. RS485 was only enabled on successful connection, leaving the first battery uncontrolled until health monitoring reconnected (without re-enabling RS485). Added a 1-second retry delay for failed initial connections.
- **Individual battery Stored Energy sensor not visible**: The `MarstekVenusStoredEnergySensor` entities were created but immediately discarded due to a `lambda entities: None` callback. Sensors are now properly registered through the sensor platform setup.
- **Consumption history not populated without predictive charging**: The daily consumption capture (needed for the delay feature's average calculation) was only scheduled when predictive charging was enabled. Now also scheduled when the weekly full charge delay is enabled.
- **Grid charging falsely triggering solar T_start detection**: `total_daily_charging_energy` includes grid charging energy, which could falsely indicate solar production start. T_start detection now only activates after 07:00 to avoid overnight grid charging interference.

## [1.2.1] - 2026-03-06

### Fixed

- **Max charge/discharge power changes from UI ignored by control loop**: Changing `Max Charge Power` or `Max Discharge Power` number entities wrote to the Modbus register but did not update the coordinator attributes used by the PD controller. The initial config flow values were used forever. Changes now take effect immediately.


## [1.2.0] - 2026-03-04

### Added
- **Solar surplus mode for excluded devices**: New `allow_solar_surplus` option in excluded device configuration. When the battery is **charging**, no adjustment is applied — the PD controller sees real grid power and naturally reduces charging to leave solar for the device. When the battery is **discharging**, full exclusion applies so the battery won't drain to power the device. Recommended for high-consumption devices like EV chargers.
- **Native config entities**: Exposed key configuration parameters as Home Assistant entities, eliminating the need to run the full Options Flow wizard for routine adjustments:
  - **PD controller number entities**: Kp, Kd, deadband, max power change, direction hysteresis, min charge/discharge power — all hot-reloadable without integration restart.
  - **Max Contracted Power number entity**: Editable from the UI when predictive charging is enabled.
  - **Weekly Full Charge Day select entity**: Pick the balancing day directly from the UI.
  - **Time Slot switches**: Enable/disable individual no-discharge time slots on the fly.
  - **Excluded Devices Config sensor**: Read-only diagnostic showing the number of excluded devices, with per-device details (sensor entity, included_in_consumption, allow_solar_surplus) as attributes.
- **Discharge Window diagnostic sensor**: Real-time sensor showing whether the system is currently inside an allowed discharge time slot. Displays "Active (Slot N)", "Inactive", or "No slots". Attributes include all slot configuration details (schedule, days, enabled, apply_to_charge, target_grid_power). Replaces the per-slot Time Slot Info sensors.
- **Battery load sharing**: Intelligent battery selection that uses the minimum number of batteries needed to keep each one operating in its optimal efficiency zone. Based on the Venus efficiency curve, batteries activate when total power exceeds 60% of combined capacity (peak efficiency ~91% at 1000-1500W). Features:
  - **Discharge priority**: Highest SOC first (drain fullest battery).
  - **Charge priority**: Lowest SOC first (fill emptiest battery).
  - **SOC hysteresis (5%)**: Active battery stays selected until another exceeds it by 5% SOC.
  - **Energy hysteresis (2.5 kWh)**: Tiebreaker uses lifetime energy with 2.5 kWh advantage for active battery, balancing long-term wear.
  - **Power hysteresis (±100W)**: Activates 2nd battery at 60% capacity threshold, deactivates at 50% to prevent ping-pong with fluctuating loads.
  - Applies to all modes: normal PD control, solar charging, and predictive grid charging.
  - **Active Batteries diagnostic sensor**: Real-time sensor showing which batteries are currently active in load sharing. Displays "Discharging: Venus 1", "Charging: Venus 2", or "Idle". Attributes include per-battery SOC, lifetime discharged/charged energy, and active battery counts. Only created for multi-battery setups.

### Improved
- **Modbus TCP connection management**: Overhauled the Modbus connection lifecycle to prevent permanent battery disconnection (especially on V3, which only accepts one TCP connection). Reconnection now creates a fresh pymodbus client instance every time — closing the old socket first (sending TCP FIN to release the battery's connection slot), then connecting with `reconnect_delay=0` to disable pymodbus's internal auto-reconnect which grew exponentially up to 300 seconds. Added coordinator-level connection health monitoring: after 3 consecutive failed poll cycles a fresh reconnection is triggered; after 5 failures, polling is suspended for 2 minutes to avoid flooding unreachable batteries. Normal 1.5s polling resumes automatically on recovery. The PD control loop now skips unreachable batteries via `coordinator.is_available` instead of writing to dead connections.
- **Automatic reconnection in Modbus retry loops**: When a `ConnectionException` or `ModbusIOException` occurs during a read or write operation, the client now immediately attempts to create a fresh TCP connection instead of retrying on the dead socket. If reconnection succeeds, the operation is retried once; if it fails, retries are aborted immediately. This dramatically reduces recovery time after WiFi drops — the integration reconnects on the first failed operation instead of waiting for 3 poll cycles.
- **Immediate unavailability detection**: The coordinator now marks a battery as unavailable (`_is_connected = False`) on the first poll cycle where all reads fail, instead of waiting for 5 consecutive failures. The control loop stops sending writes to unreachable batteries immediately, preventing log noise and wasted Modbus operations.
- **Connection error log reduction**: `ConnectionException` and `ModbusIOException` errors during read/write operations are now logged at DEBUG level instead of ERROR with full traceback. "Failed after N attempts" messages also downgraded to DEBUG. This eliminates the 60,000+ error log entries that occurred during a WiFi disconnection event.

### Changed
- **Minimum charge/discharge power moved to PD controller settings**: `min_charge_power` and `min_discharge_power` are now global PD controller parameters instead of per-time-slot settings. They apply uniformly regardless of the active time slot. Existing installations will use the default (0 = disabled) until reconfigured via Options → PD Advanced.
- **Predictive Charging switch logic inverted**: The switch is now ON when predictive charging is enabled (default) and OFF when overridden/paused. Previously, it was an "Override" switch with inverted semantics. New unique_id (`_predictive_charging`) — the old `_override_predictive_charging` entity should be manually deleted from HA.
- **Entity reorganization**: Restructured the Marstek Venus System device page for clearer HA UI layout:
  - **Controls**: Manual Mode, Predictive Charging (inverted logic), Time Slot switches, Weekly Full Charge Day select — all without `EntityCategory` so they appear in the Controls section.
  - **Diagnostic**: Discharge Window sensor (new), Predictive Charging Active binary sensor.
  - **Configuration**: PD controller parameters only (Kp, Kd, deadband, etc.).
- **Removed per-slot Time Slot Info sensors and Predictive Charging Config sensor**: Replaced by the single Discharge Window diagnostic sensor. Old entities (`*_time_slot_N_info`, `*_config_predictive_charging_slot`) should be manually deleted from HA.
- **Max charge/discharge power config flow selector**: Replaced the dropdown with only two options (800W / 2500W) with a slider ranging from 800W to 2500W in 50W increments, both in initial setup and options flow.

### Fixed
- **`write_register()` refresh never executed**: The `async_request_refresh()` call after a successful register write was dead code — it sat after `return True` inside the `async with self.lock` block and was never reached. Restructured the method so the refresh executes outside the lock after a successful write.
- **First execution ignores time slot restrictions**: After integration reload/reconfiguration, the first control cycle sent power to batteries without checking time slot restrictions. This caused a brief discharge pulse (~2.5s) even when the current day/time was outside any configured slot, which was then corrected to 0W on the next cycle. The first execution now checks `_is_operation_allowed()` before sending any power commands.
- **Charge/discharge power limits swapped**: The PD controller clamped charging power using `max_discharge_power` and vice versa. This caused charging to be limited to the discharge limit (e.g., 800W instead of 2500W) and discharge to use the charge limit. Both clamp conditions now use the correct limit for their direction.

## [1.1.1] - 2026-02-27

### Fixed
- **Incorrect time slot translations**: Fixed descriptions in English, German, French, and Dutch that incorrectly stated batteries "will NOT discharge" during slots. The correct behavior is the opposite — batteries are ALLOWED to discharge during configured slots and blocked outside them. Spanish translations were already correct.

## [1.1.0] - 2026-02-27

### Added
- **Configurable target grid power per time slot**: The PD controller can now regulate toward a user-defined grid power target instead of the fixed 0W. Each time slot includes a `target_grid_power` field (range: -500W to +500W, default: 0W). Negative values target slight export (e.g. -150W), positive values allow slight import. Outside of active time slots, the controller defaults to 0W. This enables economic optimization for tariff setups where feed-in is more valuable than self-consumption.
- **Minimum charge/discharge power per time slot**: Each time slot can now define `min_charge_power` and `min_discharge_power` thresholds (range: 0-500W, default: 0W = disabled). When the PD controller output is below the configured minimum, the controller stays idle instead of operating at inefficient low power levels. This reduces micro-cycling, unnecessary battery wear, and improves roundtrip efficiency.
- **Time slot overlap validation**: The config flow now rejects time slots that overlap with existing ones on shared days. Also prevents midnight-crossing slots (start >= end) to avoid day-ambiguity — users must create two separate slots for overnight periods instead.
- **Midnight-crossing slot runtime logic removed**: Simplified `_is_operation_allowed()` and `_get_active_slot()` to remove dead midnight-crossing code, since midnight-crossing slots are now rejected at configuration time.

## [1.0.4] - 2026-02-26

### Added
- **V3 battery support**: Version-specific Modbus register maps, entity definitions, and timing for V3 firmware.
- V3 packet correction: Automatically fixes malformed MBAP length bytes in V3 exception responses that caused pymodbus timeouts.
- Automatic reconnection in Modbus retry loops: Both read and write operations now reconnect if the TCP connection is lost mid-retry (skipped during shutdown to avoid occupying the single TCP slot).

### Changed
- Platform files (`button.py`, `number.py`, `select.py`, `switch.py`) now use coordinator's version-specific entity definitions instead of importing hardcoded V2 lists.
- `ManualModeSwitch` uses `coordinator.get_register()` instead of hardcoded register addresses, making it version-aware.
- Bumped `pymodbus` requirement from `>=3.0.0` to `>=3.5.0`.
- Version-specific Modbus timing: V2 uses 50ms, V3 uses 150ms between messages.
- RS485 control mode disable now writes the correct `command_off` value (`0x55BB`) instead of `0`, which V3 firmware rejects with Modbus Exception 3.

### Fixed
- **Race condition during reload**: Control loop and coordinator refresh continued running during `async_unload_entry`, causing "Not connected" write errors. Fixed by cancelling timers at the start of unload, adding a shutdown flag to suppress expected errors and skip operations, and reordering the unload sequence to: cancel timers → set shutdown flag → wait for in-flight ops → unload platforms → write shutdown registers → disconnect.
- **Reconfiguration fails randomly with connection error**: In-flight coordinator polls could survive the shutdown `disconnect()` and automatically reconnect via Modbus retry logic, occupying the battery's single TCP connection slot. The new `async_setup_entry` would then fail with `[Errno 111] Connect call failed`. Fixed by exiting Modbus read/write retries immediately during shutdown and adding an early exit check in the coordinator poll cycle.
- **Options flow connection validation**: Reconfiguration now temporarily closes the coordinator's active connection under lock, tests with a fresh connection, and reconnects the coordinator, instead of opening a second Modbus TCP connection (which the firmware rejects since it only supports one simultaneous connection).
- **V3 Modbus serialization**: Polling reads now acquire the coordinator lock, preventing interleaving with control loop writes on the same TCP connection. V3 firmware mishandled concurrent requests, causing transaction ID mismatches ("extra data") and written values not being applied. New `write_power_atomic()` method writes all power registers and reads feedback under a single lock acquisition.

## [1.0.3] - 2026-02-22

### Fixed
- Fix `KeyError` for `force_mode` when `data_type` is missing (PR #3 by @openschwall).

## [1.0.2] - 2026-02-20

### Fixed
- Remove redundant `_write_config_to_batteries()` call during options flow. The function opened a second Modbus TCP connection while the coordinator was still holding the first one, causing "Not connected" errors on V3 batteries. The reload already applies all configuration values via `async_setup_entry()`.
- Fix `async_close()` in Modbus client attempting to `await` the synchronous `close()` method, which caused "object NoneType can't be used in 'await' expression" errors on every reload.
- Fix "Unable to remove unknown job listener" error on reload by switching `homeassistant_started` listener from `async_listen_once` to `async_listen`. The one-time listener auto-removed itself after firing, causing `async_on_unload` to fail when trying to cancel it during reload.
- Run startup consumption backfill immediately on reload instead of waiting for `homeassistant_started` (which never fires again after boot).

## [1.0.1] - 2026-02-18

### Changed
- Remove V3-exclusive entity definitions to match V2 register footprint.
- Deleted 20 entity definitions from the V3 definition lists (sensors, binary sensors, selects, buttons) that had no equivalent in V2.
- This reduces V3 Modbus-polled registers from ~38 to ~22, which should significantly cut options flow reload time for V3 users.
