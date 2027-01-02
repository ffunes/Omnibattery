"""Modbus register and entity definitions for Marstek Venus v3 hardware.

# ============================================================================
# V3 BATTERY DEFINITIONS
# WARNING: v3 registers are UNTESTED
# These definitions are for v3 battery hardware with different Modbus registers
# ============================================================================
"""

from .registers_common import EXTRA_TEMPERATURE_DEFINITIONS

SENSOR_DEFINITIONS_V3 = [
    {
        "name": "Battery SOC",
        "register": 37005,
        "scale": 1,
        "unit": "%",
        "device_class": "battery",
        "state_class": "measurement",
        "key": "battery_soc",
        "enabled_by_default": True,
        "data_type": "uint16",
        "precision": 1,
        "scan_interval": "medium",
    },
    {
        "name": "Battery Total Energy",
        "register": 32105,
        "scale": 0.001,
        "unit": "kWh",
        "device_class": "energy",
        "state_class": "total",
        "key": "battery_total_energy",
        "enabled_by_default": True,
        "data_type": "uint16",
        "precision": 3,
        "scan_interval": "low",
    },
    {
        "name": "Battery Voltage",
        "register": 30100,
        "scale": 0.01,
        "unit": "V",
        "device_class": "voltage",
        "state_class": "measurement",
        "key": "battery_voltage",
        "enabled_by_default": True,
        "data_type": "uint16",
        "precision": 1,
        "scan_interval": "medium",
    },
    {
        "name": "Battery Power",
        "register": 30001,
        "count": 1,
        "scale": 1,
        "unit": "W",
        "device_class": "power",
        "state_class": "measurement",
        "key": "battery_power",
        "enabled_by_default": True,
        "data_type": "int16",
        "precision": 1,
        "scan_interval": "high",
    },
    {
        "name": "AC Offgrid Power",
        "register": 32302,
        "count": 1,
        "scale": 1,
        "unit": "W",
        "device_class": "power",
        "state_class": "measurement",
        "key": "ac_offgrid_power",
        "enabled_by_default": True,
        "data_type": "int16",
        "precision": 0,
        "scan_interval": "high",
    },
    {
        "name": "Internal Temperature",
        "register": 35000,
        "scale": 0.1,
        "unit": "°C",
        "device_class": "temperature",
        "state_class": "measurement",
        "key": "internal_temperature",
        "enabled_by_default": True,
        "data_type": "int16",
        "precision": 2,
        "scan_interval": "medium",
    },
    EXTRA_TEMPERATURE_DEFINITIONS["internal_mos1_temperature"],
    EXTRA_TEMPERATURE_DEFINITIONS["max_cell_temperature"],
    EXTRA_TEMPERATURE_DEFINITIONS["min_cell_temperature"],
    {
        "name": "AC Power",
        "register": 30006,
        "count": 1,
        "scale": 1,
        "unit": "W",
        "device_class": "power",
        "state_class": "measurement",
        "key": "ac_power",
        "enabled_by_default": True,
        "data_type": "int16",
        "precision": 0,
        "scan_interval": "high",
    },
    {
        "name": "Total Charging Energy",
        "register": 33000,
        "count": 2,
        "scale": 0.01,
        "unit": "kWh",
        "device_class": "energy",
        "state_class": "total_increasing",
        "key": "total_charging_energy",
        "enabled_by_default": True,
        "data_type": "uint32",
        "precision": 2,
        "scan_interval": "low",
    },
    {
        "name": "Total Discharging Energy",
        "register": 33002,
        "count": 2,
        "scale": 0.01,
        "unit": "kWh",
        "device_class": "energy",
        "state_class": "total_increasing",
        "key": "total_discharging_energy",
        "enabled_by_default": True,
        "data_type": "int32",
        "precision": 2,
        "scan_interval": "low",
    },
    {
        "name": "Inverter State",
        "register": 35100,
        "scale": 1,
        "unit": None,
        "icon": "mdi:state-machine",
        "key": "inverter_state",
        "enabled_by_default": True,
        "data_type": "uint16",
        "precision": 0,
        "states": {
            0: "Sleep",
            1: "Standby",
            2: "Charge",
            3: "Discharge",
            4: "Backup Mode",
            5: "OTA Upgrade",
            6: "Bypass",
        },
        "scan_interval": "high",
    },
    {
        "name": "Max Cell Voltage",
        "register": 37007,
        "scale": 0.001,
        "unit": "V",
        "device_class": "voltage",
        "state_class": "measurement",
        "key": "max_cell_voltage",
        "enabled_by_default": True,
        "data_type": "int16",
        "precision": 3,
        "scan_interval": "high",
    },
    {
        "name": "Min Cell Voltage",
        "register": 37008,
        "scale": 0.001,
        "unit": "V",
        "device_class": "voltage",
        "state_class": "measurement",
        "key": "min_cell_voltage",
        "enabled_by_default": True,
        "data_type": "int16",
        "precision": 3,
        "scan_interval": "high",
    },
    {
        "name": "Battery Cycle Count",
        "register": 34003,
        "scale": 1,
        "icon": "mdi:counter",
        "state_class": "total_increasing",
        "category": "diagnostic",
        "key": "battery_cycle_count",
        "enabled_by_default": True,
        "data_type": "uint16",
        "precision": 0,
        "scan_interval": "low",
    },
    {
        "name": "Device Name",
        "register": 31000,
        "count": 10,
        "data_type": "char",
        "unit": None,
        "icon": "mdi:package-variant-closed",
        "key": "device_name",
        "enabled_by_default": True,
        "scan_interval": "very_low",
        "precision": 0,
    },
    {
        "name": "BMS Version",
        "register": 30204,
        "unit": None,
        "icon": "mdi:battery-check-outline",
        "category": "diagnostic",
        "key": "bms_version",
        "enabled_by_default": True,
        "data_type": "uint16",
        "precision": 0,
        "scan_interval": "very_low",
    },
    {
        "name": "VMS Version",
        "register": 30202,
        "unit": None,
        "icon": "mdi:battery-check-outline",
        "category": "diagnostic",
        "key": "vms_version",
        "enabled_by_default": True,
        "data_type": "uint16",
        "precision": 0,
        "scan_interval": "very_low",
    },
    {
        "name": "EMS Version",
        "register": 30200,
        "unit": None,
        "icon": "mdi:ticket-confirmation-outline",
        "category": "diagnostic",
        "key": "ems_version",
        "enabled_by_default": True,
        "data_type": "uint16",
        "scale": 1,
        "precision": 0,
        "scan_interval": "very_low",
    },
    {
        "name": "Comm Module Firmware",
        "register": 30350,
        "count": 6,
        "unit": None,
        "icon": "mdi:ticket-confirmation-outline",
        "category": "diagnostic",
        "key": "comm_module_firmware",
        "enabled_by_default": True,
        "data_type": "char",
        "precision": 0,
        "scan_interval": "very_low",
    },
    {
        "name": "MAC Address",
        "register": 30304,
        "count": 6,
        "unit": None,
        "icon": "mdi:ethernet",
        "key": "mac_address",
        "enabled_by_default": True,
        "data_type": "char",
        "precision": 0,
        "scan_interval": "very_low",
    },
    {
        "name": "WiFi Signal Strength",
        "register": 30303,
        "scale": -1,
        "unit": "dBm",
        "device_class": "signal_strength",
        "state_class": "measurement",
        "key": "wifi_signal_strength",
        "enabled_by_default": True,
        "data_type": "uint16",
        "category": "diagnostic",
        "precision": 0,
        "scan_interval": "low",
    },
]

# --- individual cell voltages (#1013) ----------------------------------------
# Pack 1's 16 cells at 34018-34033 (register table, e_v3 column; not yet read on
# hardware). Display only: nothing in Omnibattery acts on them, so the entities
# ship disabled and a disabled entity is not polled. They are adjacent and all
# "low", so _derive_register_blocks makes them one 16-register request when all
# are enabled; a partial selection falls back to one read per cell.
CELL_VOLTAGE_KEYS_V3 = tuple(f"cell_{n}_voltage" for n in range(1, 17))

SENSOR_DEFINITIONS_V3.extend(
    {
        "name": f"Cell {n} Voltage",
        "register": 34017 + n,
        "scale": 0.001,
        "unit": "V",
        "device_class": "voltage",
        "state_class": "measurement",
        "key": key,
        "enabled_by_default": False,
        "data_type": "int16",
        "precision": 3,
        "scan_interval": "low",
    }
    for n, key in enumerate(CELL_VOLTAGE_KEYS_V3, start=1)
)

BINARY_SENSOR_DEFINITIONS_V3 = [
    {
        "name": "WiFi Status",
        "register": 30300,
        "data_type": "uint16",
        "unit": None,
        "category": "diagnostic",
        "device_class": "connectivity",
        "icon": "mdi:check-network-outline",
        "key": "wifi_status",
        "enabled_by_default": True,
        "scan_interval": "low",
    },
    {
        "name": "Cloud Status",
        "register": 30302,
        "data_type": "uint16",
        "unit": None,
        "category": "diagnostic",
        "device_class": "connectivity",
        "icon": "mdi:cloud-outline",
        "key": "cloud_status",
        "enabled_by_default": False,
        "scan_interval": "low",
    },
    {
        "name": "Balancing Mode",
        "register": 34009,
        "data_type": "uint16",
        "unit": None,
        "category": "diagnostic",
        "device_class": "running",
        "icon": "mdi:scale-balance",
        "key": "balancing_mode",
        "enabled_by_default": True,
        "scan_interval": "low",
    },
]

SELECT_DEFINITIONS_V3 = [
    {
        "name": "Force Mode",
        "register": 42010,
        "key": "force_mode",
        "enabled_by_default": True,
        "scan_interval": "high",
        "data_type": "uint16",
        "options": {"None": 0, "Charge": 1, "Discharge": 2},
    },
    {
        "name": "User Work Mode",
        "register": 43000,
        "key": "user_work_mode",
        "enabled_by_default": False,
        "data_type": "uint16",
        "scan_interval": "high",
        "use_shadow_state": True,
        "options": {"manual": 0, "anti_feed": 1, "trade_mode": 2},
    },
]

SWITCH_DEFINITIONS_V3 = [
    {
        "name": "Backup Function",
        "register": 41200,
        "command_on": 0,
        "command_off": 1,
        "key": "backup_function",
        "enabled_by_default": True,
        "data_type": "uint16",
        "scan_interval": "high",
    },
    {
        # RS485 communication control mode switch
        "name": "RS485 Control Mode",
        "register": 42000,
        "command_on": 21930,  # 0x55AA in decimal
        "command_off": 21947,  # 0x55BB in decimal
        "key": "rs485_control_mode",
        "enabled_by_default": True,
        "data_type": "uint16",
        "scan_interval": "medium",
    },
]

NUMBER_DEFINITIONS_V3 = [
    {
        "name": "Set Charge Power",
        "register": 42020,
        "key": "set_charge_power",
        "enabled_by_default": True,
        "icon": "mdi:battery-arrow-up-outline",
        "min": 0,
        "max": 2500,
        "step": 50,
        "unit": "W",
        "data_type": "uint16",
        "scan_interval": "high",
    },
    {
        "name": "Set Discharge Power",
        "register": 42021,
        "key": "set_discharge_power",
        "enabled_by_default": True,
        "icon": "mdi:battery-arrow-down-outline",
        "min": 0,
        "max": 2500,
        "step": 50,
        "unit": "W",
        "data_type": "uint16",
        "scan_interval": "high",
    },
    {
        "name": "Max Charge Power",
        "register": 44002,
        "key": "max_charge_power",
        "enabled_by_default": True,
        "icon": "mdi:battery-arrow-up-outline",
        "min": 800,
        "max": 2500,
        "step": 50,
        "unit": "W",
        "data_type": "uint16",
        "scan_interval": "high",
    },
    {
        "name": "Max Discharge Power",
        "register": 44003,
        "key": "max_discharge_power",
        "enabled_by_default": True,
        "icon": "mdi:battery-arrow-down-outline",
        "min": 800,
        "max": 2500,
        "step": 50,
        "unit": "W",
        "data_type": "uint16",
        "scan_interval": "high",
    },
]

BUTTON_DEFINITIONS_V3 = [
    {
        "name": "Reset Device",
        "register": 41000,
        "command": 21930,
        "icon": "mdi:restart",
        "category": "diagnostic",
        "key": "reset_device",
        "enabled_by_default": False,
        "data_type": "uint16",
    },
]

EFFICIENCY_SENSOR_DEFINITIONS_V3 = [
    {
        "name": "Round-Trip Efficiency Total",
        "key": "round_trip_efficiency_total",
        "unit": "%",
        "state_class": "measurement",
        "dependency_keys": {
            "charge": "total_charging_energy",
            "discharge": "total_discharging_energy",
        },
    },
]

STORED_ENERGY_SENSOR_DEFINITIONS_V3 = [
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

# Contiguous register spans read in a single Modbus request instead of one
# request per register. Fewer requests give the weak v3 MCU breathing room and
# cut the chance of a timed-out request poisoning the read buffer (issue #361).
#
# Only registers that are already adjacent are grouped here (no gap padding), so
# there is no risk of an unmapped address making the whole block error. Each
# member maps a polled key to its offset within the block. Per-key metadata
# (scale, precision, ...) is still taken from the entity definition above.
#
# A block is polled at its declared scan_interval; the coordinator skips the
# per-register reads for every key listed here and decodes them from the block.
REGISTER_BLOCKS_V3 = [
    {
        "start": 37007,
        "count": 2,
        "scan_interval": "high",
        "members": [
            {"key": "max_cell_voltage", "offset": 0, "count": 1, "data_type": "int16"},
            {"key": "min_cell_voltage", "offset": 1, "count": 1, "data_type": "int16"},
        ],
    },
    {
        "start": 42020,
        "count": 2,
        "scan_interval": "high",
        "members": [
            {"key": "set_charge_power", "offset": 0, "count": 1, "data_type": "uint16"},
            {"key": "set_discharge_power", "offset": 1, "count": 1, "data_type": "uint16"},
        ],
    },
    {
        "start": 44002,
        "count": 2,
        "scan_interval": "high",
        "members": [
            {"key": "max_charge_power", "offset": 0, "count": 1, "data_type": "uint16"},
            {"key": "max_discharge_power", "offset": 1, "count": 1, "data_type": "uint16"},
        ],
    },
]
