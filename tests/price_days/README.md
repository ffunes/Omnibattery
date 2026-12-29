# Recorded price days

Real Dutch quarter-hour prices from the Zonneplan sensor, July to October 2026.
`tests/test_price_days.py` runs the optimizer on every `*.json` file here, so
adding a file adds a test case.

| Key | Meaning |
|---|---|
| `start` | Start of the first slot, local time (Europe/Amsterdam). |
| `slot_minutes` | Length of a slot. |
| `prices` | All-in import price per slot in EUR/kWh, with no gaps. |

Only the all-in price was recorded. The test works out the price without energy
tax with the 2026 rate (0.110848 EUR/kWh including VAT), and passes both through
the Zonneplan parser. A file from another year needs its own rate.

The files hold prices only: no household, solar or battery data. For a whole
reported night, use a [scenario](../scenarios/README.md).
