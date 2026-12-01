def printable(value):
    """Text safe to print in a terminal: control characters appear as escapes."""
    return ''.join(char if char.isprintable() else char.encode('unicode_escape').decode() for char in str(value))
