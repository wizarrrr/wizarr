"""
Tests for the Sortable.js configuration of the wizard step editor
(static/js/pages/wizard-admin.js).

A class token with whitespace (for example 'opacity-50 bg-gray') causes a
DOMException in Sortable.js. Each class option must be one class name.
"""

import re
from pathlib import Path

ROOT = Path(__file__).parent.parent / "app"


def test_sortable_config_uses_single_class_names():
    """Test that Sortable.js configuration uses single CSS class names."""
    js_file = ROOT / "static" / "js" / "pages" / "wizard-admin.js"
    content = js_file.read_text()

    # Expected single-token class names. The step lists style them
    # (templates/settings/wizard/_macros.html).
    expected_classes = {
        "ghostClass": "step-ghost",
        "chosenClass": "step-chosen",
        "dragClass": "step-drag",
    }

    for config_key, expected_class in expected_classes.items():
        pattern = rf"{config_key}:\s*['\"]([^'\"]+)['\"]"
        matches = re.findall(pattern, content)

        # Should find at least one match
        assert matches, f"Could not find {config_key} in sortableConfig"

        # All matches should use the expected single-token class name
        for match in matches:
            assert match == expected_class, (
                f"{config_key} should be '{expected_class}', but found '{match}'"
            )


def test_step_lists_style_the_sortable_classes():
    """The lists give the ghost and the chosen step a visible state."""
    macros = (ROOT / "templates" / "settings" / "wizard" / "_macros.html").read_text()

    assert "[&>.step-ghost]:" in macros
    assert "[&>.step-chosen]:" in macros
