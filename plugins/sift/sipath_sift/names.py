"""Name patterns for ports, bits and instances."""
import fnmatch


def matches(name: str, pattern: str) -> bool:
    """``name`` is ``pattern``, or matches it as a shell pattern. Exact first: a bus bit (``gpio_oeb[13]``) or
    an escaped instance name (``u.q[0]_reg``) read as a pattern is a character class, which never matches the
    name itself."""
    return name == pattern or fnmatch.fnmatchcase(name, pattern)


def any_match(name: str, patterns) -> bool:
    return any(matches(name, p) for p in patterns)
