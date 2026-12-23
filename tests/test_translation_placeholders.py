"""Every translated entry keeps the placeholders of its msgid.

A wrong placeholder name raises KeyError at run time, so the page that shows the
message fails. Fuzzy entries are not compiled, so they are not checked.
"""

import re
from collections import Counter
from pathlib import Path

import pytest
from babel.messages.pofile import read_po

TRANSLATIONS = Path(__file__).resolve().parents[1] / "app" / "translations"
PO_FILES = sorted(TRANSLATIONS.glob("*/LC_MESSAGES/messages.po"))

PLACEHOLDER = re.compile(
    r"%\([^)]*\)[#0\- +]*\d*(?:\.\d+)?[sdifrxXeEgG]"
    r"|%[#0\- +]*\d*(?:\.\d+)?[sdifrxXeEgG]"
    r"|\{\{.*?\}\}"
    r"|\{[^{}]*\}"
    r"|%%"
)


def _placeholders(text: str) -> Counter:
    return Counter(PLACEHOLDER.findall(text))


def _as_list(value) -> list[str]:
    return list(value) if isinstance(value, (tuple, list)) else [value]


@pytest.mark.parametrize("po_file", PO_FILES, ids=lambda p: p.parent.parent.name)
def test_translations_keep_the_placeholders_of_the_msgid(po_file):
    with po_file.open("rb") as handle:
        catalog = read_po(handle)

    errors = []
    for message in catalog:
        if not message.id or message.fuzzy:
            continue
        sources = [_placeholders(text) for text in _as_list(message.id)]
        for index, text in enumerate(_as_list(message.string)):
            if text and _placeholders(text) not in sources:
                errors.append(f"{message.id!r}[{index}] -> {text!r}")

    assert not errors, "\n".join(errors)


def test_there_are_catalogs_to_check():
    assert PO_FILES
