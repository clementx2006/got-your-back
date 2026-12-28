"""Bounded MIME summaries for offline repair review. Never used to authorize repair."""

from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
import hashlib
from typing import Optional


MAX_BYTES = 4 * 1024 * 1024
MAX_PARTS = 100
DISPLAY_PARTS = 20
HEADERS = ('Subject', 'From', 'To', 'Date', 'Message-ID')


class ReviewPolicy(policy.EmailPolicy):
    def header_source_parse(self, sourcelines):
        # Bound structured header parsing before the email package tries to
        # interpret long address lists, encoded words or MIME parameters.
        if sum(map(len, sourcelines)) > 16384:
            raise ValueError('oversized header')
        return super().header_source_parse(sourcelines)


def brief(value, limit=120):
    """Keep untrusted mail data on one terminal line without control sequences."""
    text = str(value)
    clean = ''.join(c if c.isprintable() else ' ' for c in text[:limit])
    return clean + ('…' if len(text) > limit else '')


@dataclass
class Part:
    description: str
    text: Optional[str]
    headers: tuple


def read_message(info):
    if info.size > MAX_BYTES:
        raise ValueError('message exceeds the MIME review size limit')
    with info.path.open('rb') as source:
        data = source.read(MAX_BYTES + 1)
    if hashlib.sha256(data).hexdigest() != info.digest:
        raise ValueError('file changed during review')
    # Bound parser work even for messages made up of tiny lines or many parts.
    if (data.count(b'\n') + data.count(b'\r') > 200000 or
            data.count(b'\n--') + data.count(b'\r--') > 2 * MAX_PARTS):
        raise ValueError('too many lines or MIME boundaries')
    message = BytesParser(policy=ReviewPolicy()).parsebytes(data)
    headers = {}
    issues = set()
    for name in HEADERS:
        values = message.get_all(name, [])
        if len(values) > 1 or any(value.defects for value in values):
            issues.add('malformed headers')
        headers[name] = ' | '.join(map(str, values)) if values else '(missing)'

    parts = {}

    def visit(part, depth):
        if len(parts) >= MAX_PARTS or depth > 20:
            raise ValueError('too many or deeply nested MIME parts')
        kind = part.get_content_type()
        filename = part.get_filename()
        attachment = filename is not None or part.is_attachment()
        label = 'Attachment' if attachment else 'Part'
        title = f'{label} {brief(kind)}'
        if filename is not None:
            title += f' "{brief(filename)}"'
        # Match like parts by occurrence, so inserting a different attachment
        # does not shift all subsequent comparisons.
        key = (kind, filename, attachment, 1)
        while key in parts:
            key = (*key[:3], key[3] + 1)
        text = None
        if part.is_multipart():
            if attachment or part.get_content_maintype() != 'multipart':
                issues.add('nested message or multipart attachment')
                title += ' (payload omitted)'
        else:
            payload = part.get_payload(decode=True)
            encoding = str(part.get('Content-Transfer-Encoding', '7bit')).strip().lower()
            if encoding not in ('7bit', '8bit', 'binary', 'quoted-printable', 'base64'):
                issues.add('unknown transfer encoding')
                title += ' (payload omitted)'
            else:
                title += f', {len(payload)} bytes, SHA-256 {hashlib.sha256(payload).hexdigest()}'
                if kind == 'text/plain' and not attachment:
                    try:
                        text = payload.decode(part.get_content_charset() or 'ascii')
                    except (LookupError, UnicodeError):
                        issues.add('undecodable plain text')
                elif kind == 'text/html':
                    title += ' (HTML omitted)'
        # Some transfer defects only appear when the payload is decoded.
        if part.defects or any(getattr(part.get(name), 'defects', ()) for name in
                               ('Content-Type', 'Content-Transfer-Encoding', 'Content-Disposition')):
            issues.add('malformed MIME')
        metadata = tuple((name.lower(), value) for name, value in part.raw_items()
                         if name.lower().startswith('content-'))
        parts[key] = Part(title, text, metadata)
        if part.is_multipart() and not attachment and part.get_content_maintype() == 'multipart':
            for child in part.iter_parts():
                visit(child, depth + 1)

    visit(message, 0)
    return headers, parts, issues


def display_part(old, new):
    if old is None:
        print(f'  Added {new.description}')
    elif new is None:
        print(f'  Removed {old.description}')
    elif old.description == new.description and old.headers != new.headers:
        print(f'  Changed MIME headers: {old.description}')
    elif old != new:
        print(f'  Changed {old.description}')
        print(f'       to {new.description}')
    else:
        print(f'  {old.description}')
        return
    before = old.text if old else ''
    after = new.text if new else ''
    if before == after or before is None or after is None:
        return
    offset = next((i for i, pair in enumerate(zip(before, after)) if pair[0] != pair[1]),
                  min(len(before), len(after)))
    start = max(0, offset - 30)
    print(f'    Plain text differs at character {offset + 1}')
    print(f'    - {brief(before[start:])}')
    print(f'    + {brief(after[start:])}')


def compare_mime(original, staged):
    print('  MIME review (original -> staged)')
    try:
        left, old, issues = read_message(original)
        right, new, more = read_message(staged)
    except Exception as exc:
        # email can raise a variety of parser and codec errors on damaged EML.
        print(f'  MIME comparison incomplete: {brief(exc) or type(exc).__name__}')
        return
    issues.update(more)
    for name in HEADERS:
        if left[name] == right[name]:
            print(f'  {name}: {brief(left[name])}')
        else:
            print(f'  {name} changed: {brief(left[name])} -> {brief(right[name])}')
    keys = list(dict.fromkeys([*old, *new]))
    keys.sort(key=lambda key: old.get(key) == new.get(key))  # Show differences first.
    for key in keys[:DISPLAY_PARTS]:
        display_part(old.get(key), new.get(key))
    if len(keys) > DISPLAY_PARTS:
        issues.add(f'{len(keys) - DISPLAY_PARTS} parts omitted')
    if issues:
        print('  MIME comparison incomplete: ' + ', '.join(sorted(issues)))
