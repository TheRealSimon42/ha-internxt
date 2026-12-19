"""Guards for the translation files and the translated errors the code raises.

Every error a user sees carries a translation key. Only these tests tie that key
and its placeholders to the translation files: a key without a string shows the
bare key, and a placeholder the code does not pass shows up as a literal "{error}".
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from typing import Any

import pytest
from homeassistant.components.backup import BackupAgentError
from homeassistant.core import HomeAssistant

from .common import MockConfigEntry
from .conftest import FakeClient
from .test_init_backup import _agent

PACKAGE = Path(__file__).parent.parent / "custom_components" / "internxt"
PLACEHOLDER = re.compile(r"\{(\w+)\}")


def _flat(node: dict[str, Any], prefix: str = "") -> dict[str, str]:
    result: dict[str, str] = {}
    for key, value in node.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            result.update(_flat(value, path))
        else:
            result[path] = value
    return result


def _language(code: str) -> dict[str, str]:
    path = PACKAGE / "translations" / f"{code}.json"
    return _flat(json.loads(path.read_text(encoding="utf-8")))


ENGLISH = _language("en")
OTHER_LANGUAGES = sorted(
    p.stem for p in (PACKAGE / "translations").glob("*.json") if p.stem != "en"
)
# placeholders each exception message needs, by translation key
EXCEPTIONS = {
    key.split(".")[1]: set(PLACEHOLDER.findall(text))
    for key, text in ENGLISH.items()
    if key.startswith("exceptions.")
}


@pytest.mark.parametrize("code", OTHER_LANGUAGES)
def test_language_has_the_keys_and_placeholders_of_english(code: str) -> None:
    other = _language(code)
    assert sorted(other) == sorted(ENGLISH)
    for key, text in ENGLISH.items():
        assert set(PLACEHOLDER.findall(other[key])) == set(PLACEHOLDER.findall(text)), (
            key
        )


def _translated_errors() -> list[tuple[str, str, set[str], bool]]:
    """Every error the code builds from a translation key it names itself.

    Returns (place, key, placeholders passed, more placeholders added at run
    time). `translation_key=key` is followed to the strings assigned to `key`
    in that file; a key that arrives as an argument cannot be followed here.
    """
    found: list[tuple[str, str, set[str], bool]] = []
    for path in sorted(PACKAGE.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        assigned: dict[str, set[str]] = {}
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        assigned.setdefault(target.id, set()).add(node.value.value)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            keywords = {k.arg: k.value for k in node.keywords if k.arg}
            if "translation_domain" not in keywords:
                continue  # an entity description, not an error
            key = keywords["translation_key"]
            if isinstance(key, ast.Constant):
                keys = {key.value}
            elif isinstance(key, ast.Name):
                keys = assigned.get(key.id, set())
            else:
                keys = set()
            passed: set[str] = set()
            open_ended = False
            placeholders = keywords.get("translation_placeholders")
            if isinstance(placeholders, ast.Dict):
                for name in placeholders.keys:
                    if isinstance(name, ast.Constant):
                        passed.add(name.value)
                    else:
                        open_ended = True  # {**placeholders, ...}
            elif placeholders is not None:
                open_ended = True
            place = f"{path.name}:{node.lineno}"
            found.extend((place, k, passed, open_ended) for k in sorted(keys))
    return found


def test_the_scan_finds_the_errors() -> None:
    """Guard the guard: a scan that finds nothing proves nothing."""
    keys = {key for _, key, _, _ in _translated_errors()}
    assert {"operation_failed", "quota_exceeded", "entry_not_found"} <= keys


@pytest.mark.parametrize(
    ("place", "key", "passed", "open_ended"),
    _translated_errors(),
    ids=[f"{place}-{key}" for place, key, _, _ in _translated_errors()],
)
def test_error_has_a_message_and_passes_its_placeholders(
    place: str, key: str, passed: set[str], open_ended: bool
) -> None:
    assert key in EXCEPTIONS, f"{place}: no exceptions.{key}.message in en.json"
    missing = EXCEPTIONS[key] - passed
    assert open_ended or not missing, (
        f"{place}: '{key}' needs {sorted(missing)}; without them the user reads "
        "the bare {placeholder}"
    )


def test_every_exception_message_is_used() -> None:
    strings = {
        node.value
        for path in PACKAGE.glob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    assert sorted(set(EXCEPTIONS) - strings) == []


async def test_timeout_gives_a_complete_message(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    fake_client: FakeClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A timeout outside the library reaches the user without a bare {error}."""

    async def list_files(folder_uuid: str) -> list[Any]:
        raise TimeoutError

    monkeypatch.setattr(fake_client, "list_files", list_files)
    agent = _agent(hass, loaded)
    agent._cache_expires = 0
    with pytest.raises(BackupAgentError) as raised:
        await agent.async_list_backups()
    error = raised.value
    assert error.translation_key == "operation_failed"
    assert set(error.translation_placeholders or {}) >= EXCEPTIONS["operation_failed"]
    assert str(error) == "Internxt operation failed: timeout"
