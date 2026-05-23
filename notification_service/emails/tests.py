from django.test import TestCase
from unittest.mock import patch
from smtplib import SMTPException
from emails.models import EmailTemplate, EmailRecord
from emails.services import EmailService

class EmailServiceTests(TestCase):
  def setUp(self):
    self.template = EmailTemplate.objects.create(name = 'welcome', subject = 'Welcome to Pak-Remit, {{ name }}', body_text = 'Hi {{ name }}, welcome aboard.',
      body_html='<p>Hi {{ name }}, welcome aboard.</p>')

  @patch('emails.services.send_mail')
  def test_send_email_logs_failure_on_smtp_error(self, mock_send_mail):
    mock_send_mail.side_effect = SMTPException('the connection timed out')
    result = EmailService.send_email('user1@test.com', 'welcome', {'name': 'Rehan'})
    self.assertFalse(result)
    record = EmailRecord.objects.last()
    self.assertIsNotNone(record, 'fialed to create an EmailRecord on stopping')
    self.assertEqual(record.status, 'failed')
    self.assertIn('the connection timed out', record.error_message)

  @patch('emails.services.send_mail')
  def test_send_bulk_emails_continues_on_partial_failure(self, mock_send_mail):
    mock_send_mail.side_effect = [SMTPException('wrong address'), None]
    recipients = ['right@test.com', 'wrong@test.com']
    sent_count = EmailService.send_bulk_emails(recipients, 'welcome', {'name': 'Dev'})
    self.assertEqual(sent_count, 1)
    self.assertEqual(EmailRecord.objects.filter(status = 'failed').count(), 1)
    self.assertEqual(EmailRecord.objects.filter(status = 'sent').count(), 1)