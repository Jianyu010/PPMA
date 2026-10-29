"""Which GUI strings have no translation (#946): ``uv run python -m scripts.i18n_report [code]``.

Every string the GUI writes itself goes through ``t("…")``, ``tx("…", parts)`` or
``tn(n, "…", "…")`` in
``src/ppma/api/gui_assets/js``, keyed by its English text. A catalog ``js/i18n/<code>.js`` maps
those keys to the language. This lists keys with no translation (they show in English) and
catalog entries no code uses any more (an English text changed: move the translation over).
It only reports; tests/api/test_i18n.py fails the build on a missing zh translation (#1478).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

JS = Path(__file__).resolve().parents[1] / "src" / "ppma" / "api" / "gui_assets" / "js"
_STRING = r'"((?:[^"\\]|\\.)*)"'
_T = re.compile(r"\btx?\(\s*" + _STRING)
_TN = re.compile(r"\btn\([^,]+,\s*" + _STRING + r"\s*,\s*" + _STRING)
_CONT = re.compile(r"\s*\+\s*" + _STRING)


def _decode(literal: str) -> str:
    return str(json.loads(f'"{literal}"'))


def _joined(text: str, match: re.Match[str]) -> str:
    """The one key a call passes: adjacent ``"…" + "…"`` literals are joined at run time.

    ``local.js`` wraps its longest sentences this way to stay inside the line limit, so reading
    only the first literal would report two keys the GUI never asks for and miss the one it does.
    """
    parts = [match.group(1)]
    at = match.end()
    while (cont := _CONT.match(text, at)) is not None:
        parts.append(cont.group(1))
        at = cont.end()
    return "".join(_decode(part) for part in parts)


def keys() -> set[str]:
    """Every English key the GUI's code passes to ``t``, ``tx`` or ``tn``."""
    found: set[str] = set()
    for path in sorted(JS.rglob("*.js")):
        if path.parent.name == "i18n":
            continue
        # Comment lines may show t("…") as an example; only code counts as a use.
        lines = path.read_text(encoding="utf-8").splitlines()
        text = "\n".join(line for line in lines if not line.lstrip().startswith(("//", "*", "/*")))
        found.update(_joined(text, m) for m in _T.finditer(text))
        for m in _TN.finditer(text):
            found.update((_decode(m.group(1)), _decode(m.group(2))))
    return found


def catalog(code: str) -> dict[str, str]:
    """The catalog ``js/i18n/<code>.js``: strict JSON between ``export default`` and ``;``."""
    text = (JS / "i18n" / f"{code}.js").read_text(encoding="utf-8")
    body = text[text.index("export default") + len("export default") : text.rindex(";")]
    data = json.loads(body)
    assert isinstance(data, dict)
    return {str(k): str(v) for k, v in data.items()}


def main(argv: list[str]) -> int:
    code = argv[0] if argv else "zh"
    used, translated = keys(), catalog(code)
    missing = sorted(used - translated.keys())
    stale = sorted(translated.keys() - used)
    print(f"{code}: {len(used) - len(missing)} of {len(used)} strings translated")
    for key in missing:
        print(f"  untranslated: {key}")
    for key in stale:
        print(f"  unused: {key}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
