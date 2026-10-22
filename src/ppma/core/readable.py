"""Whether the user's words hold anything to read (#653, #1109 review F12).

The request box refuses a blank request, and rule 18 leaves a statement alone when a correction
would replace it with nothing: both ask the same question of the text, here.
"""

import unicodedata

BLANK_GLYPHS = frozenset("ᅟᅠㅤﾠ⠀")
"""Letters and symbols by category that draw nothing (Hangul fillers, the blank Braille cell)."""


def readable(text: str) -> bool:
    """Whether ``text`` holds a character to read: a letter, number, punctuation or symbol.

    Spaces, controls, format characters and lone combining marks are not; nor are the few
    letters and symbols that render blank.
    """
    return any(unicodedata.category(c)[0] in "LNPS" and c not in BLANK_GLYPHS for c in text)
