"""The core's Home Assistant stubs, and both packages on the path.

Run apart from the core's tests (`pytest addons/<domain>/tests`): this file and theirs are both `conftest`.
"""
import importlib.util
import sys
from pathlib import Path

ADDON = Path(__file__).resolve().parents[1]
REPO = ADDON.parents[1]

# By file path under another name: "conftest" is already this file.
_spec = importlib.util.spec_from_file_location("sextant_test_stubs", REPO / "tests/conftest.py")
_stubs = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _stubs
_spec.loader.exec_module(_stubs)  # installs the stubs and puts the core's custom_components on the path
sys.path.insert(0, str(ADDON / "custom_components"))

make_hass = _stubs.make_hass
