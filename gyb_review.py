"""Bounded MIME summaries for offline repair review. Never used to authorize repair."""

from dataclasses import dataclass, field
from email import policy
from email.message import EmailMessage
from email.parser import BytesHeaderParser, BytesParser
import hashlib
from typing import Optional


MAX_BYTES = 40 * 1024 * 1024
MAX_HEADER_BYTES = 256 * 1024
MAX_FIELD_BYTES = 16384
MAX_HEADERS = 512
MAX_LINES = 1000000
MAX_BOUNDARIES = 1000
MAX_PARTS = 100
DISPLAY_PARTS = 20
HEADERS = ('Subject', 'From', 'To', 'Date', 'Message-ID')


class ReviewMessage(EmailMessage):
    def set_raw(self, name, value):
        # Apply the same limits inside each MIME part before structured parsing.
        if len(self) >= MAX_HEADERS:
            raise ValueError('too many headers')
        if len(name) + len(value) > MAX_FIELD_BYTES:
            raise ValueError('oversized header')
        super().set_raw(name, value)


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


@dataclass
class Review:
    headers: Optional[dict] = None
    other: dict = field(default_factory=dict)
    parts: Optional[dict] = None
    issues: set = field(default_factory=set)


def read_headers(data, review):
    # compat32 collects raw fields without interpreting thousands of addresses.
    # Decode just the first occurrence of each important field, independently.
    prefix = data[:MAX_HEADER_BYTES]
    message = BytesHeaderParser(policy=policy.compat32).parsebytes(prefix)
    if (len(prefix) == MAX_HEADER_BYTES and not prefix.startswith((b'\n', b'\r'))
            and not any(end in prefix for end in (b'\n\n', b'\r\n\r\n', b'\r\r'))):
        review.issues.add('header preview truncated')
    fields = {name.lower(): name for name in HEADERS}
    review.headers = {}
    for key, value in message.raw_items():
        name = fields.get(key.lower())
        if not name:
            if len(review.other) < MAX_HEADERS:
                review.other.setdefault(key, []).append(value)
            continue
        if name in review.headers:
            review.issues.add('malformed headers')
            continue
        if len(value) > MAX_FIELD_BYTES:
            review.issues.add('oversized header')
            review.headers[name] = value
            continue
        try:
            header = policy.default.header_fetch_parse(name, value)
            if header.defects:
                review.issues.add('malformed headers')
            review.headers[name] = str(header)
        except Exception:
            # One malformed address must not hide the rest of the headers.
            review.issues.add('malformed headers')
            review.headers[name] = value
    if len(message) > MAX_HEADERS:
        raise ValueError('too many headers')


def read_message(info):
    review = Review()
    if info is None:
        review.issues.add('file unavailable')
        return review
    try:
        oversized = info.size > MAX_BYTES
        with info.path.open('rb') as source:
            data = source.read(MAX_HEADER_BYTES if oversized else info.size + 1)
        if not oversized and hashlib.sha256(data).hexdigest() != info.digest:
            raise ValueError('file changed during review')
        read_headers(data, review)
        if oversized:
            raise ValueError('message exceeds the MIME review size limit')
        lines = data.count(b'\n') + data.count(b'\r') - data.count(b'\r\n')
        if lines > MAX_LINES:
            raise ValueError('too many lines')
        if data.count(b'\n--') + data.count(b'\r--') > MAX_BOUNDARIES:
            raise ValueError('too many possible MIME boundaries')
        message = BytesParser(ReviewMessage, policy=policy.default).parsebytes(data)
        review.parts = read_parts(message, review.issues)
    except Exception as exc:
        # email can raise a variety of parser and codec errors on damaged EML.
        review.issues.add(brief(exc) or type(exc).__name__)
    return review


def read_parts(message, issues):
    parts = {}

    def visit(part, depth):
        if len(parts) >= MAX_PARTS:
            raise ValueError('too many MIME parts')
        if depth > 20:
            raise ValueError('deeply nested MIME parts')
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
    return parts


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
    offset, old_excerpt, new_excerpt = difference(before, after)
    print(f'    Plain text differs at character {offset + 1}')
    print(f'    - {old_excerpt}')
    print(f'    + {new_excerpt}')


def difference(before, after):
    offset = next((i for i, pair in enumerate(zip(before, after)) if pair[0] != pair[1]),
                  min(len(before), len(after)))
    start = max(0, offset - 30)
    prefix = '…' if start else ''
    return offset, prefix + brief(before[start:start + 121]), prefix + brief(after[start:start + 121])


def display_headers(left, right):
    if left.headers is None or right.headers is None:
        for label, side in [('Original', left), ('Staged', right)]:
            if side.headers is not None:
                for name, value in side.headers.items():
                    print(f'  {label} {name}: {brief(value)}')
        return False

    changed = False
    for name in HEADERS:
        before = left.headers.get(name, '(missing)')
        after = right.headers.get(name, '(missing)')
        if before == after:
            print(f'  {name}: {brief(before)}')
        else:
            _, old, new = difference(before, after)
            print(f'  {name} changed: {old} -> {new}')
            changed = True
    others = sorted(key for key in left.other.keys() | right.other.keys()
                    if left.other.get(key) != right.other.get(key))
    if others:
        names = ', '.join(brief(name, 48) for name in others[:10])
        extra = f' and {len(others) - 10} more' if len(others) > 10 else ''
        print(f'  Other headers changed: {names}{extra}')
        changed = True
    return changed


def display_parts(left, right):
    old, new = left.parts, right.parts
    if old is None or new is None:
        return False
    reordered = [key for key in old if key in new] != [key for key in new if key in old]
    # Same-name attachments can swap payloads without changing occurrence keys.
    if not reordered and old.keys() == new.keys():
        before = [part.description for part in old.values()]
        after = [part.description for part in new.values()]
        reordered = before != after and sorted(before) == sorted(after)
    if reordered:
        print('  MIME part order changed')
    keys = list(dict.fromkeys([*old, *new]))
    keys.sort(key=lambda key: old.get(key) == new.get(key))  # Show differences first.
    changed = reordered
    for key in keys[:DISPLAY_PARTS]:
        display_part(old.get(key), new.get(key))
        if old.get(key) != new.get(key):
            changed = True
    for side in (left, right):
        omitted = sum(key in side.parts for key in keys[DISPLAY_PARTS:])
        if omitted:
            side.issues.add(f'{omitted} parts omitted')
    return changed


def compare_mime(original, staged):
    print('  MIME review (original -> staged)')
    left, right = read_message(original), read_message(staged)
    headers_changed = display_headers(left, right)
    parts_changed = display_parts(left, right)
    if (original and staged and original.digest != staged.digest
            and not headers_changed and not parts_changed):
        print('  Files differ outside the compared fields.')
    for label, side in [('original', left), ('staged', right)]:
        if side.issues:
            print(f"  MIME comparison incomplete: {label} ({', '.join(sorted(side.issues))})")
