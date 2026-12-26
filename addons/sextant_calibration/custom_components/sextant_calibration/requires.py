"""Is the integration this one builds on installed and new enough? If not, say so in Repairs.

Each add-on carries a byte-identical copy, so this imports nothing from the package.
"""
import json
import re


def parse_version(text):
    """Dotted integers, a leading "v" allowed, as a tuple that compares by number; else None."""
    match = re.fullmatch(r"v?([0-9]+(?:\.[0-9]+)*)", text or "")
    return tuple(map(int, match[1].split("."))) if match else None


def verdict(present, installed, minimum):
    """"missing", "too_old" or "ok"."""
    if not present:
        return "missing"
    have = parse_version(installed)
    # A version that does not parse is a development build: let it run.
    return "too_old" if have is not None and have < parse_version(minimum) else "ok"


def read_manifest_version(path):
    """The version in a manifest.json, None when unreadable. Blocking: run it in the executor."""
    try:
        with open(path, encoding="utf-8") as file:
            return json.load(file).get("version")
    except (OSError, ValueError, AttributeError):
        return None


def report(hass, *, domain, needs, name, url, state, installed, minimum):
    """Make or clear the Repairs issue for a verdict; True when the parent will do."""
    from homeassistant.helpers import issue_registry as ir

    issue_id = f"needs_{needs}"
    if state == "ok":
        ir.async_delete_issue(hass, domain, issue_id)
        return True
    ir.async_create_issue(
        hass, domain, issue_id, is_fixable=False,
        severity=ir.IssueSeverity.ERROR if state == "missing" else ir.IssueSeverity.WARNING,
        translation_key=f"needs_{state}",
        translation_placeholders={"name": name, "installed": installed or "", "minimum": minimum, "url": url},
    )
    return False
