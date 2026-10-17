"""Match app-owned resource URIs against ``{app}://`` templates (docs/contract.md §5).

A manifest declares resources as URI templates such as ``diet://photo/{id}``; a command carries a
concrete ``uri``. ``match_uri_template`` answers whether a template matches and with what
bindings, so the runtime can route ``resources.read`` to the reader registered for that template.
"""

import re

_BRACE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
_SEGMENT = re.compile(r"\{[a-zA-Z_][a-zA-Z0-9_]*\}")


def template_pattern(template: str) -> re.Pattern[str]:
    """Compile a ``{name}`` URI template into an anchored pattern capturing each placeholder.

    Each placeholder matches one path segment (no ``/``); everything else is matched literally.
    """
    parts: list[str] = []
    cursor = 0
    for match in _SEGMENT.finditer(template):
        parts.append(re.escape(template[cursor : match.start()]))
        name = match.group()[1:-1]
        parts.append(f"(?P<{name}>[^/]+)")
        cursor = match.end()
    parts.append(re.escape(template[cursor:]))
    return re.compile("".join(parts) + r"\Z")


def match_uri_template(template: str, uri: str) -> dict[str, str] | None:
    """Return the placeholder bindings if ``uri`` matches ``template``, else ``None``."""
    match = template_pattern(template).fullmatch(uri)
    if match is None:
        return None
    return {name: value for name, value in match.groupdict().items() if value is not None}
