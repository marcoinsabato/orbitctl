"""Templates: replaces $VAR and ${VAR} only for the site's variables, like envsubst with a list.
Everything else (nginx's $uri, bash's ${HOME}...) stays as it is."""
from __future__ import annotations

import re

_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def render(text: str, values: dict[str, str]) -> str:
    def sub(m: re.Match) -> str:
        name = m.group(1) or m.group(2)
        return values[name] if name in values else m.group(0)

    return _REF.sub(sub, text)
