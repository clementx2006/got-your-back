"""Release conventions shared by GYB and the PyInstaller spec."""

import re

from packaging.version import Version


def parse_fork_version(tag):
    """Accept only this fork's numeric base + cx revision, with optional tag prefix."""
    if not isinstance(tag, str) or not re.fullmatch(
            r'[vV]?[0-9]+\.[0-9]+(?:\.[0-9]+)?\+cx\.[1-9][0-9]*', tag):
        return None
    return Version(tag)


def windows_version(version):
    """Reserve the fourth Windows WORD for the fork revision."""
    parsed = parse_fork_version(version)
    if parsed is None:
        raise ValueError(f'Invalid GYB fork version: {version}')
    numbers = (parsed.major, parsed.minor, parsed.micro, int(parsed.local.split('.')[1]))
    if max(numbers) > 65535:
        raise ValueError(f'Windows version component exceeds 65535: {version}')
    return numbers
