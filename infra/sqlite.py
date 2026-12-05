"""SQLite folds only ASCII in LIKE, so "ŻÓŁĆ" would not find "żółć"."""
import re
from functools import lru_cache


@lru_cache(maxsize=256)
def _pattern(pattern, escape):
    parts, literal = [], False
    for character in pattern.lower():
        if literal:
            parts.append(re.escape(character))
            literal = False
        elif character == escape:
            literal = True
        elif character in '%_':
            parts.append('.*' if character == '%' else '.')
        else:
            parts.append(re.escape(character))
    return re.compile(''.join(parts), re.DOTALL)


def like(pattern, value, escape=None):
    """Replaces SQLite's LIKE, which Django uses for contains, startswith and iexact."""
    if pattern is None or value is None:
        return None
    return _pattern(str(pattern), escape).fullmatch(str(value).lower()) is not None


def unicode_like(sender, connection, **kwargs):
    if connection.vendor == 'sqlite':
        for arguments in (2, 3):
            connection.connection.create_function('like', arguments, like, deterministic=True)
