"""The dependency check: parent present and new enough, or a Repairs notice (sextant/requires.py)."""
from sextant import requires

from conftest import make_hass

KW = dict(domain="sextant", needs="bermuda", name="Bermuda", url="https://example.invalid", minimum="2026.12.18.1")


def issues(hass):
    return hass.data.get("issues", {})


def test_versions_compare_by_number_not_by_text():
    assert requires.parse_version("2026.12.9.1") < requires.parse_version("2026.12.24.2")
    assert requires.parse_version("v2026.12.24.2") == (2026, 12, 24, 2)
    assert requires.parse_version("0.8.1-beta") is None and requires.parse_version(None) is None


def test_the_verdict():
    assert requires.verdict(False, None, "2026.12.26.1") == "missing"
    assert requires.verdict(True, "2026.12.24.2", "2026.12.26.1") == "too_old"
    assert requires.verdict(True, "2026.12.26.1", "2026.12.26.1") == "ok"
    assert requires.verdict(True, "dev", "2026.12.26.1") == "ok", "a development build is not refused"


def test_report_raises_then_clears_the_issue(tmp_path):
    hass = make_hass(tmp_path)
    assert requires.report(hass, state="too_old", installed="2026.12.1.1", **KW) is False
    issue = issues(hass)[("sextant", "needs_bermuda")]
    assert issue["translation_key"] == "needs_too_old" and issue["translation_placeholders"]["installed"] == "2026.12.1.1"
    assert issue["severity"] == "warning" and issue["is_fixable"] is False
    assert requires.report(hass, state="ok", installed="2026.12.18.1", **KW) is True
    assert ("sextant", "needs_bermuda") not in issues(hass)


def test_report_of_a_missing_parent_is_an_error(tmp_path):
    hass = make_hass(tmp_path)
    assert requires.report(hass, state="missing", installed=None, **KW) is False
    issue = issues(hass)[("sextant", "needs_bermuda")]
    assert issue["translation_key"] == "needs_missing" and issue["severity"] == "error"
    assert issue["translation_placeholders"] == {
        "name": "Bermuda", "installed": "", "minimum": "2026.12.18.1", "url": "https://example.invalid"}


def test_read_manifest_version(tmp_path):
    manifest = tmp_path / "manifest.json"
    assert requires.read_manifest_version(str(manifest)) is None
    for text, version in (('{"version": "1.2.3"}', "1.2.3"), ("{}", None), ("[]", None), ("not json", None)):
        manifest.write_text(text)
        assert requires.read_manifest_version(str(manifest)) == version
