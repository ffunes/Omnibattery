"""Shared Modbus register infrastructure for all Marstek Venus battery versions.

Contains: REGISTER_MAP, MESSAGE_WAIT_MS, and
calculated-sensor definition lists (cycle, solar power, battery cell power).
"""

# Version-specific register map for control operations
# Maps logical register names to physical addresses per battery version
REGISTER_MAP = {
    "v2": {
        "rs485_control": 42000,
        "force_mode": 42010,
        "set_charge_power": 42020,
        "set_discharge_power": 42021,
        "charging_cutoff_capacity": 44000,      # Hardware cutoff
        "discharging_cutoff_capacity": 44001,   # Hardware cutoff
        "max_charge_power": 44002,
        "max_discharge_power": 44003,
        "battery_soc": 32104,
        "battery_power": 32102,
        "user_work_mode": 43000,
        "backup_function": 41200,
    },
    "v3": {
        "rs485_control": 42000,
        "force_mode": 42010,
        "set_charge_power": 42020,
        "set_discharge_power": 42021,
        "charging_cutoff_capacity": None,       # NOT AVAILABLE - software enforcement
        "discharging_cutoff_capacity": None,    # NOT AVAILABLE - software enforcement
        "max_charge_power": 44002,
        "max_discharge_power": 44003,
        "battery_soc": 37005,
        "battery_power": 30001,
        "user_work_mode": 43000,
        "backup_function": 41200,
    },
    "vEMax": {
        "rs485_control": 42000,
        "force_mode": 42010,
        "set_charge_power": 42020,
        "set_discharge_power": 42021,
        "charging_cutoff_capacity": None,       # NOT AVAILABLE - software enforcement
        "discharging_cutoff_capacity": None,    # NOT AVAILABLE - software enforcement
        "max_charge_power": 44002,
        "max_discharge_power": 44003,
        "battery_soc": 37005,
        "battery_power": 30001,
        "user_work_mode": 43000,
        "backup_function": 41200,
    },
    "vA": {
        "rs485_control": 42000,
        "force_mode": 42010,
        "set_charge_power": 42020,
        "set_discharge_power": 42021,
        "charging_cutoff_capacity": None,       # NOT AVAILABLE - software enforcement
        "discharging_cutoff_capacity": None,    # NOT AVAILABLE - software enforcement
        "max_charge_power": 44002,
        "max_discharge_power": 44003,
        "battery_soc": 32104,
        "battery_power": 30001,
        "user_work_mode": 43000,
        "backup_function": 41200,
    },
    "vD": {
        "rs485_control": 42000,
        "force_mode": 42010,
        "set_charge_power": 42020,
        "set_discharge_power": 42021,
        "charging_cutoff_capacity": None,       # NOT AVAILABLE - software enforcement
        "discharging_cutoff_capacity": None,    # NOT AVAILABLE - software enforcement
        "max_charge_power": 44002,
        "max_discharge_power": 44003,
        "battery_soc": 32104,
        "battery_power": 30001,
        "user_work_mode": 43000,
        "backup_function": 41200,
    },
}

# Version-specific Modbus timing (ms between messages)
MESSAGE_WAIT_MS = {
    "v2": 50,
    "v3": 150,  # Firmware v3 requires minimum 150ms between messages
    "vEMax": 150,
    "vA": 150,
    "vD": 150,
}

# The waits above live in the battery's Modbus *TCP* server task, not in its
# RS485 one (firmware disassembly of a v3, issue #411): reached through an
# RS485 gateway (Elfin EW11, USB-RS485 adapter, ...) that delay buys nothing
# and costs ~1 s of every v3 poll cycle. Opt-in per battery via
# CONF_RS485_GATEWAY, and it replaces the wait for every firmware version.
# Each battery paces its own socket, so N batteries daisy-chained on one
# gateway put N times the frames on the shared bus; only a single-battery
# gateway is field-tested (#411).
MESSAGE_WAIT_MS_RS485_GATEWAY = 30

# Version-specific per-attempt timeout (seconds), passed to pymodbus.
# The v3 weak MCU answers in well under a second at the 150ms cadence, but
# occasionally stalls for several seconds and then flushes queued replies in a
# burst. Each pymodbus-internal retry re-sends the SAME transaction_id (>=3.8),
# so a reply arriving after a per-attempt timeout still matches the retry and
# is consumed (issue #361 history in drivers/marstek_client.py).
#
# That is why these were kept short: let the retry land inside the stall. On a
# Venus D it does not work out that way. The stall is a regular one - every
# five minutes the battery stops answering for about four seconds, 138 times
# over eleven hours, mean 4.05 s, longest 4.46 s, measured at the Modbus proxy
# so it is the device and not the client. A three second attempt expires inside
# every one of them, the retry puts a duplicate request on the wire, and the
# battery answers both: the first reply arrives with nothing waiting for it and
# is discarded ("received pdu without a corresponding request"), or lands while
# the next request is outstanding and is discarded as a transaction id mismatch.
# Twelve times an hour, for a stall the battery always comes back from.
#
# Six seconds covers it with room to spare and the noise stops. The cost is
# that a battery that is genuinely gone is given longer before the attempt is
# abandoned - the outer safety net in drivers/marstek_client.py grows from 11 s to
# 20 s - which is the right trade for a device whose only failure mode here is
# being four seconds late.
#
# v3 and vA are left as they are: the same family, but this was measured on a
# Venus D (EMS v150) and nowhere else.
READ_TIMEOUT_S = {
    "v2": 10,
    "v3": 3,
    "vEMax": 3,
    "vA": 3,
    "vD": 6,
}

# Calculated cycle count. Sessy uses total_discharge / battery_capacity; legacy
# drivers retain (total_discharge + total_charge) / 2 / battery_capacity.
CYCLE_SENSOR_DEFINITIONS = [
    {
        "name": "Battery Cycle Count Calc",
        "key": "battery_cycle_count_calc",
        "icon": "mdi:counter",
        "state_class": "measurement",
        "dependency_keys": {
            "discharge": "total_discharging_energy",
            "charge": "total_charging_energy",
            "capacity": "battery_total_energy",
        },
    }
]

# Cell and power electronics temperatures (#105, #1150). Display only: nothing
# acts on them, so the entities ship disabled and a disabled entity is not
# polled. Address, int16 and 0.1 °C are those of ViperRNMC/marstek_venus_modbus
# (venus/components.py); not yet read on our own hardware. Each model's table
# picks the keys that hold for it:
# * v2 has no cell temperatures: their scale changes with the BMS firmware, 0.1
#   before 213 and 1 from 213 on (ViperRNMC #20, #59).
# * 35002 is left out of every other model: there it repeats 35001 (firmware
#   tables in sphings79/Marstek-Venus-Firmware-Reverse-Engineering).
EXTRA_TEMPERATURE_DEFINITIONS = {
    key: {
        "name": name,
        "register": register,
        "scale": 0.1,
        "unit": "°C",
        "device_class": "temperature",
        "state_class": "measurement",
        "category": "diagnostic",
        "key": key,
        "enabled_by_default": False,
        "data_type": "int16",
        "precision": 1,
        "scan_interval": "very_low",
    }
    for key, name, register in (
        ("internal_mos1_temperature", "Internal MOS1 Temperature", 35001),
        ("internal_mos2_temperature", "Internal MOS2 Temperature", 35002),
        ("max_cell_temperature", "Max Cell Temperature", 35010),
        ("min_cell_temperature", "Min Cell Temperature", 35011),
    )
}

# Per-battery total DC-coupled PV power (sum of MPPT inputs) — vA/vD only.
SOLAR_POWER_SENSOR_DEFINITIONS = [
    {
        "name": "Solar Power",
        "key": "solar_power",
        "unit": "W",
        "device_class": "power",
        "state_class": "measurement",
        "icon": "mdi:solar-power",
        "dependency_keys": {
            "mppt": ["mppt1_power", "mppt2_power", "mppt3_power", "mppt4_power"],
        },
    }
]

# Per-battery true battery cell power (DC terminal net of DC PV) — vA/vD only. The
# battery_power register lumps in the DC PV feeding the bus, so subtract the unit's
# MPPT to recover the battery's own charge/discharge. Sign follows battery_power
# (+ charge / - discharge).
BATTERY_CELL_POWER_SENSOR_DEFINITIONS = [
    {
        "name": "Battery Cell Power",
        "key": "battery_cell_power",
        "unit": "W",
        "device_class": "power",
        "state_class": "measurement",
        "icon": "mdi:home-battery",
        "dependency_keys": {
            "battery": "battery_power",
            "mppt": ["mppt1_power", "mppt2_power", "mppt3_power", "mppt4_power"],
        },
    }
]

# Definitions for efficiency sensors
EFFICIENCY_SENSOR_DEFINITIONS = [
    {
        "name": "Round-Trip Efficiency Total",
        "key": "round_trip_efficiency_total",
        "unit": "%",
        "state_class": "measurement",
        "dependency_keys": {
            "charge": "total_charging_energy",
            "discharge": "total_discharging_energy"
        },
    }
]

# Definitions for stored energy sensors
STORED_ENERGY_SENSOR_DEFINITIONS = [
    {
        "name": "Stored Energy",
        "key": "stored_energy",
        "unit": "kWh",
        "device_class": "energy",
        "state_class": "total",
        "dependency_keys": {
            "soc": "battery_soc",
            "capacity": "battery_total_energy"
        },
    }
]
