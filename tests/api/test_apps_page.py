"""#478: the app picker names apps in plain words; linking by address is for developers.

Runs ``apps.js`` in node (skipped without node).
"""

import json
import shutil
import subprocess

import pytest

from ppma.api.gui import ASSETS

SCRIPT = """
globalThis.window = { location: { search: "" } };
const { plainDescription } = await import(__APPS__);
console.log(JSON.stringify([
  plainDescription("calendar.event_added, calendar.reminder_fired"),
  plainDescription("Meals and calorie targets (health suite)."),
]));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_list_of_event_types_reads_as_plain_words() -> None:
    script = SCRIPT.replace("__APPS__", json.dumps((ASSETS / "js" / "apps.js").as_uri()))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [
        "Tells PPMA when: event added, reminder fired.",
        "Meals and calorie targets (health suite).",
    ]
