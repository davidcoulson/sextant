"""What every add-on shares with the core."""
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def test_every_copy_of_the_dependency_check_is_identical():
    core = (REPO / "custom_components/sextant/requires.py").read_bytes()
    copies = list(REPO.glob("addons/*/custom_components/*/requires.py"))
    assert copies, "no add-on carries a copy of requires.py"
    for copy in copies:
        assert copy.read_bytes() == core, f"{copy} has drifted from the core's requires.py"
