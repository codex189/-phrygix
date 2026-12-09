"""Decode standard MIME email. No remote resources are fetched."""
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
import base64

PREVIEW_TYPES = {'text/plain', 'text/html'}
DOWNLOAD_EXTENSIONS = {'application/pdf': {'.pdf'}, 'image/png': {'.png'}, 'image/jpeg': {'.jpg', '.jpeg'}, 'image/gif': {'.gif'}, 'image/webp': {'.webp'}, 'text/plain': {'.txt'}, 'text/csv': {'.csv'}}
ENCRYPTED_TYPES = {'multipart/encrypted', 'application/pkcs7-mime', 'application/x-pkcs7-mime', 'application/pgp-encrypted'}
MAX_ATTACHMENTS = 30
MAX_BODY = 200_000


def decode_text(part):
    if part is None:
        return ''
    try:
        data = part.get_content()
        if isinstance(data, str):
            return data[:MAX_BODY]
    except (LookupError, UnicodeError, ValueError, TypeError):
        pass
    raw = part.get_payload(decode=True) or b''
    for charset in (part.get_content_charset(), 'utf-8', 'cp1252', 'latin-1'):
        if charset:
            try:
                return raw.decode(charset)[:MAX_BODY]
            except (LookupError, UnicodeError):
                continue
    return raw.decode('utf-8', errors='replace')[:MAX_BODY]


def parse_mail(raw, envelope_sender=''):
    message = BytesParser(policy=policy.default).parsebytes(raw)
    text = decode_text(message.get_body(preferencelist=('plain',)))
    html = decode_text(message.get_body(preferencelist=('html',)))
    attachments = []
    notes = []
    for part in message.walk():
        ctype = part.get_content_type().lower()
        if ctype in ENCRYPTED_TYPES and 'Encrypted or protected content may require a separate client and recipient keys.' not in notes:
            notes.append('Encrypted or protected content may require a separate client and recipient keys.')
        if part.is_multipart():
            continue
        if part.get_content_disposition() != 'attachment' and not part.get_filename() and not (part.get('Content-ID') and ctype not in PREVIEW_TYPES):
            continue
        if len(attachments) >= MAX_ATTACHMENTS:
            notes.append('Additional attachments omitted (limit reached).')
            break
        try:
            data = part.get_payload(decode=True) or b''
        except (ValueError, TypeError):
            data = b''
        filename = str(part.get_filename() or 'attachment').replace('\\', '/').split('/')[-1][:150]
        extension = '.' + filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''
        downloadable = extension in DOWNLOAD_EXTENSIONS.get(ctype, set()) and bool(data)
        # The viewer never executes or embeds attachments. Downloads are explicit.
        attachments.append({'id': len(attachments), 'name': filename, 'content_type': ctype,
                            'size': len(data), 'downloadable': downloadable,
                            'data': base64.b64encode(data).decode('ascii') if downloadable else ''})
    return {'subject': str(message.get('subject', ''))[:500],
            'sender': (parseaddr(str(message.get('from', '')))[1] or envelope_sender)[:320],
            'body_text': text, 'body_html': html,
            'attachments': attachments, 'notes': notes}
