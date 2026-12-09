"""Reference FastAPI/SMTP backend matching the frontend's /api/inboxes API.
Deploy only after confirming the production mail server uses this stack.
"""
import os, sqlite3, secrets, hashlib, time, json, base64
from contextlib import contextmanager, asynccontextmanager
from urllib.parse import quote
from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from mail_formats import parse_mail

DOMAIN = os.getenv('MAIL_DOMAIN', 'phrygix.xyz').lower()
DB = os.getenv('DB_PATH', 'phrygix.sqlite3')
TTL = int(os.getenv('MAILBOX_TTL_SECONDS', '3600'))
MAX_BYTES = int(os.getenv('MAX_MESSAGE_BYTES', '524288'))
MAX_MESSAGES = 100
SMTP_HOST = os.getenv('SMTP_HOST', '127.0.0.1')
SMTP_PORT = int(os.getenv('SMTP_PORT', '2525'))
ORIGINS = [x.strip() for x in os.getenv('ALLOWED_ORIGINS', 'https://phrygix.xyz').split(',')]

@contextmanager
def db():
    c = sqlite3.connect(DB, timeout=15)
    c.row_factory = sqlite3.Row
    try:
        c.execute('PRAGMA foreign_keys=ON')
        yield c
        c.commit()
    finally:
        c.close()

def init_db():
    with db() as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.execute('CREATE TABLE IF NOT EXISTS boxes (address TEXT PRIMARY KEY, token_hash TEXT NOT NULL, expires INTEGER NOT NULL)')
        c.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_boxes_token ON boxes(token_hash)')
        c.execute('CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY AUTOINCREMENT, address TEXT NOT NULL, sender TEXT, subject TEXT, text_body TEXT, received INTEGER NOT NULL, FOREIGN KEY(address) REFERENCES boxes(address))')
        c.execute('CREATE INDEX IF NOT EXISTS idx_messages_address ON messages(address)')
        cols = {r['name'] for r in c.execute('PRAGMA table_info(messages)')}
        for name in ('html_body', 'attachments_json', 'notes_json'):
            if name not in cols:
                c.execute(f"ALTER TABLE messages ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
        c.execute('CREATE TABLE IF NOT EXISTS attempts (client TEXT NOT NULL, created INTEGER NOT NULL)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_attempts ON attempts(client,created)')

def purge(c):
    now = int(time.time())
    c.execute('DELETE FROM messages WHERE address IN (SELECT address FROM boxes WHERE expires<=?)', (now,))
    c.execute('DELETE FROM boxes WHERE expires<=?', (now,))
    c.execute('DELETE FROM attempts WHERE created<=?', (now-60,))

def auth(c, authorization):
    if not authorization or not authorization.startswith('Bearer '):
        raise HTTPException(401, 'Missing inbox token')
    token = authorization[7:].strip()
    if not token or len(token)>200:
        raise HTTPException(401, 'Invalid inbox token')
    digest = hashlib.sha256(token.encode()).hexdigest()
    row = c.execute('SELECT address FROM boxes WHERE token_hash=? AND expires>?', (digest,int(time.time()))).fetchone()
    if not row:
        raise HTTPException(401, 'Invalid or expired inbox')
    return row['address']

def jsonlist(s):
    return json.loads(s) if s else []

@asynccontextmanager
async def lifespan(app):
    import asyncio
    init_db()
    def cleanup():
        with db() as c: purge(c)
    cleanup()
    async def sweep():
        while True:
            await asyncio.sleep(30)
            await asyncio.to_thread(cleanup)
    task = asyncio.create_task(sweep())
    smtp = None
    try:
        if os.getenv('RUN_SMTP','1') == '1':
            from aiosmtpd.controller import Controller
            smtp = Controller(MailHandler(), hostname=SMTP_HOST, port=SMTP_PORT, data_size_limit=MAX_BYTES)
            smtp.start()
        yield
    finally:
        task.cancel()
        if smtp: smtp.stop()

app = FastAPI(title='PHRYGIX Mail API', lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=ORIGINS, allow_methods=['GET','POST','DELETE'], allow_headers=['Authorization','Content-Type'], expose_headers=['Retry-After'])

@app.middleware('http')
async def private_responses(request, call_next):
    response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store, private'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response

@app.post('/api/inboxes', status_code=201)
def create_box(request: Request):
    now = int(time.time())
    # Configure trusted reverse-proxy forwarding at the server, not from arbitrary headers.
    client = request.client.host if request.client else 'unknown'
    token = secrets.token_urlsafe(32)
    expiry = now + TTL
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        purge(c)
        if c.execute('SELECT COUNT(*) FROM attempts WHERE client=?', (client,)).fetchone()[0] >= 5:
            raise HTTPException(429, 'Generation limit reached', headers={'Retry-After':'60'})
        address = secrets.token_hex(12) + '@' + DOMAIN
        c.execute('INSERT INTO boxes VALUES (?,?,?)', (address,hashlib.sha256(token.encode()).hexdigest(),expiry))
        c.execute('INSERT INTO attempts VALUES (?,?)', (client,now))
    return {'address':address, 'token':token, 'expires_at':expiry}

@app.get('/api/messages')
def messages(authorization: str | None = Header(default=None)):
    with db() as c:
        address = auth(c,authorization)
        rows = c.execute('SELECT id,sender,subject,received FROM messages WHERE address=? ORDER BY id DESC LIMIT ?', (address,MAX_MESSAGES)).fetchall()
        return {'messages':[{'id':r['id'],'sender':r['sender'],'subject':r['subject'],'received_at':r['received']} for r in rows]}

@app.get('/api/messages/{id}')
def message(id:int, authorization: str | None = Header(default=None)):
    with db() as c:
        address = auth(c,authorization)
        r = c.execute('SELECT * FROM messages WHERE address=? AND id=?',(address,id)).fetchone()
        if not r: raise HTTPException(404,'Message not found')
        attachments = [{k:v for k,v in a.items() if k!='data'} for a in jsonlist(r['attachments_json'])]
        return {'message':{'id':r['id'],'sender':r['sender'],'subject':r['subject'],'received_at':r['received'],'body_text':r['text_body'],'body_html':r['html_body'],'attachments':attachments,'notes':jsonlist(r['notes_json'])}}

@app.get('/api/messages/{id}/attachments/{attachment_id}')
def attachment(id:int, attachment_id:int, authorization: str | None = Header(default=None)):
    with db() as c:
        address = auth(c,authorization)
        r = c.execute('SELECT attachments_json FROM messages WHERE address=? AND id=?',(address,id)).fetchone()
        if not r: raise HTTPException(404,'Message not found')
        item = next((a for a in jsonlist(r['attachments_json']) if a['id']==attachment_id and a.get('downloadable')),None)
        if not item: raise HTTPException(404,'Attachment unavailable')
    return Response(base64.b64decode(item['data']), media_type='application/octet-stream', headers={'Content-Disposition': "attachment; filename*=UTF-8''"+quote(item['name'],safe='')})

@app.delete('/api/inboxes', status_code=204)
def delete_box(authorization: str | None = Header(default=None)):
    with db() as c:
        address = auth(c,authorization)
        c.execute('DELETE FROM messages WHERE address=?',(address,))
        c.execute('DELETE FROM boxes WHERE address=?',(address,))
    return Response(status_code=204)

@app.get('/api/health')
def health(): return {'status':'ok'}

class MailHandler:
    async def handle_RCPT(self, server, session, envelope, address, rcpt_options):
        address = address.lower()
        if not address.endswith('@'+DOMAIN): return '550 Unknown domain'
        with db() as c:
            if not c.execute('SELECT 1 FROM boxes WHERE address=? AND expires>?',(address,int(time.time()))).fetchone(): return '550 Unknown or expired inbox'
        envelope.rcpt_tos.append(address)
        return '250 OK'

    async def handle_DATA(self, server, session, envelope):
        raw = envelope.original_content
        if not isinstance(raw,bytes): raw = bytes(raw)
        if len(raw)>MAX_BYTES: return '552 Message too large'
        try:
            m = parse_mail(raw, str(envelope.mail_from))
            now = int(time.time())
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                for address in set(envelope.rcpt_tos):
                    if not c.execute('SELECT 1 FROM boxes WHERE address=? AND expires>?',(address,now)).fetchone(): continue
                    if c.execute('SELECT COUNT(*) FROM messages WHERE address=?',(address,)).fetchone()[0]>=MAX_MESSAGES: continue
                    c.execute('INSERT INTO messages(address,sender,subject,text_body,received,html_body,attachments_json,notes_json) VALUES (?,?,?,?,?,?,?,?)', (address,m['sender'],m['subject'],m['body_text'],now,m['body_html'],json.dumps(m['attachments']),json.dumps(m['notes'])))
            return '250 Message accepted'
        except Exception:
            return '451 Temporary processing failure'
