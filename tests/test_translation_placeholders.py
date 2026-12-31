"""Every translation uses the same placeholders as English: Home Assistant drops the ones that do not."""

import json
import re
from pathlib import Path

import pytest

PACKAGE = Path(__file__).parent.parent / "custom_components" / "omnibattery"


def _placeholders(path):
    def walk(node, key=""):
        for name, value in node.items():
            if isinstance(value, dict):
                yield from walk(value, f"{key}{name}.")
            else:
                yield f"{key}{name}", set(re.findall(r"\{(\w+)\}", value))

    return dict(walk(json.loads(path.read_text(encoding="utf-8"))))


@pytest.mark.parametrize("file", ["strings", "translations/ca", "translations/de", "translations/es", "translations/fr", "translations/nl"])
def test_placeholders_match_english(file):
    english = _placeholders(PACKAGE / "translations" / "en.json")
    translated = _placeholders(PACKAGE / f"{file}.json")

    assert {k for k, v in translated.items() if k in english and v != english[k]} == set()
