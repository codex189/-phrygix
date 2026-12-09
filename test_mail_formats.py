import unittest
from email.message import EmailMessage
from mail_formats import parse_mail

class Formats(unittest.TestCase):
    def mail(self):
        m=EmailMessage(); m['From']='Sender <test@example.com>'; m['Subject']='Test café'; return m
    def test_plain(self):
        m=self.mail(); m.set_content('Hello world'); self.assertEqual(parse_mail(m.as_bytes())['body_text'].strip(),'Hello world')
    def test_html(self):
        m=self.mail(); m.set_content('<h1>Welcome</h1>',subtype='html'); r=parse_mail(m.as_bytes()); self.assertIn('Welcome',r['body_html']); self.assertEqual(r['body_text'],'')
    def test_alternative(self):
        m=self.mail(); m.set_content('Welcome'); m.add_alternative('<b>Welcome</b>',subtype='html'); r=parse_mail(m.as_bytes()); self.assertIn('Welcome',r['body_text']); self.assertIn('<b>',r['body_html'])
    def test_base64(self):
        m=self.mail(); m.set_content('你好 café',cte='base64'); self.assertIn('你好 café',parse_mail(m.as_bytes())['body_text'])
    def test_quoted_printable(self):
        m=self.mail(); m.set_content('café',charset='iso-8859-1',cte='quoted-printable'); self.assertIn('café',parse_mail(m.as_bytes())['body_text'])
    def test_attachment(self):
        m=self.mail(); m.set_content('hello'); m.add_attachment(b'%PDF-test',maintype='application',subtype='pdf',filename='sample.pdf'); a=parse_mail(m.as_bytes())['attachments'][0]; self.assertTrue(a['downloadable']); self.assertEqual(a['name'],'sample.pdf')
    def test_block_executable(self):
        m=self.mail(); m.set_content('hello'); m.add_attachment(b'fake',maintype='application',subtype='x-msdownload',filename='file.exe'); self.assertFalse(parse_mail(m.as_bytes())['attachments'][0]['downloadable'])
    def test_protected(self):
        m=self.mail(); m.set_content(b'opaque',maintype='application',subtype='pkcs7-mime'); self.assertTrue(parse_mail(m.as_bytes())['notes'])
    def test_inline(self):
        m=self.mail(); m.set_content('<p>hi</p>',subtype='html'); m.add_related(b'fake image',maintype='image',subtype='png',cid='<image>'); r=parse_mail(m.as_bytes()); self.assertIn('hi',r['body_html']); self.assertEqual(len(r['attachments']),1)
if __name__=='__main__': unittest.main()
