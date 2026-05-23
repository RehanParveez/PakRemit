from django.test import TestCase
import uuid
from webhooks.models import WebhookEndpoint, WebhookDelivery
from unittest.mock import patch
import requests
from webhooks.services import WebhookService
from django.utils import timezone
from datetime import timedelta
from decimal import Decimal
from rest_framework.test import APITestCase
import uuid
from rest_framework import status

class WebhookServiceTests(TestCase):
  def setUp(self):
    self.merchant_id = uuid.uuid4()
    self.endpoint = WebhookEndpoint.objects.create(merchant_id=self.merchant_id, url='https://sadapay.pk/webhooks/pak-remit/events', events=['transaction.completed'],
      is_active=True)

  @patch('requests.post')
  def test_network_timeout_schedules_retry_instead_of_crashing(self, mock_post):
    mock_post.side_effect = requests.exceptions.ConnectTimeout('the connection timed out')
    payload = {'transaction_id': 'tx_9020', 'status': 'success'}
    success = WebhookService.send_webhook(self.endpoint.id, 'transaction.completed', payload)
    self.assertFalse(success)
    delivery = WebhookDelivery.objects.get(endpoint=self.endpoint)
    self.assertEqual(delivery.status, 'failed')
    self.assertEqual(delivery.attempts, 1)
    self.assertIsNotNone(delivery.next_retry_at)
    self.assertIn('Network Exception', delivery.response_body)

  @patch('requests.post')
  def test_failed_webhooks_are_eligible_for_retry_engine(self, mock_post):
    mock_post.return_value.status_code = 500
    mock_post.return_value.text = 'internal server error'
    payload = {'id': 'event_01'}
    WebhookService.send_webhook(self.endpoint.id, 'transaction.completed', payload)
    delivery = WebhookDelivery.objects.get(endpoint=self.endpoint)
    self.assertEqual(delivery.status, 'failed')
    delivery.next_retry_at = timezone.now() - timedelta(seconds=5)
    delivery.save()
    mock_post.return_value.status_code = 200
    mock_post.return_value.text = 'OK'
    WebhookService.retry_failed_webhooks()
    delivery.refresh_from_db()
    self.assertEqual(delivery.status, 'sent')
    self.assertEqual(delivery.attempts, 2)
    self.assertIsNone(delivery.next_retry_at)

  def test_signature_generation_handles_complex_types(self):
    payload = {'amount': Decimal('1450.50'), 'timestamp': timezone.now()}
    try:
      signature = WebhookService._generate_signature(payload, self.endpoint.secret)
      self.assertTrue(isinstance(signature, str))
    except TypeError as e:
      self.fail(f'_generate_signature stopped: {str(e)}')

class WebhookViewSetTests(APITestCase):
  def setUp(self):
    self.merchant_a_id = str(uuid.uuid4())
    self.merchant_b_id = str(uuid.uuid4())
    self.endpoint_a = WebhookEndpoint.objects.create(merchant_id=self.merchant_a_id, url='https://sadapay.pk/webhooks/pak-remit/events', events=['transaction.completed'],
      is_active=True)
    self.endpoint_b = WebhookEndpoint.objects.create(merchant_id=self.merchant_b_id, url='https://callbacks.daraz.pk/v2/payments/notification',
      events=['transaction.failed'], is_active=True)

  def authenticate_as(self, role, user_id):
    mock_auth = {'control': role, 'user_id': user_id}
    self.client.force_authenticate(user=None, token=mock_auth)

  def test_merchant_isolation_cannot_see_others_endpoints(self):
    self.authenticate_as('merchant', self.merchant_a_id)
    response = self.client.get('/webhooks/webhook/')
    self.assertEqual(response.status_code, status.HTTP_200_OK)
    self.assertEqual(len(response.data), 1)
    self.assertEqual(response.data[0]['url'], 'https://sadapay.pk/webhooks/pak-remit/events')

  def test_admin_can_see_all_endpoints(self):
    self.authenticate_as('admin', str(uuid.uuid4()))
    response = self.client.get('/webhooks/webhook/')
    self.assertEqual(response.status_code, status.HTTP_200_OK)
    self.assertEqual(len(response.data), 2)

  def test_standard_create_route_assigns_correct_merchant(self):
    self.authenticate_as('merchant', self.merchant_a_id)
    payload = {'url': 'https://app.foodpanda.pk//integration/pak-remit/webhook', 'events': ['transaction.completed']}
    response = self.client.post('/webhooks/webhook/', payload, format='json')
    print("\n!!! THE EXACT VALIDATION ERROR IS !!!:", response.data)
    self.assertEqual(response.status_code, status.HTTP_201_CREATED)
    endpoint = WebhookEndpoint.objects.get(url=payload['url'])
    self.assertEqual(str(endpoint.merchant_id), self.merchant_a_id)

  def test_delivery_status_filtering(self):
    self.authenticate_as('merchant', self.merchant_a_id)
    WebhookDelivery.objects.create(endpoint=self.endpoint_a, event_type = 'transaction.completed', payload={}, status = 'sent')
    WebhookDelivery.objects.create(endpoint=self.endpoint_a, event_type = 'transaction.completed', payload={}, status = 'failed')
    response = self.client.get('/webhooks/webhookdelivery/?status=failed')
    self.assertEqual(response.status_code, status.HTTP_200_OK)
    self.assertEqual(len(response.data), 1)
    self.assertEqual(response.data[0]['status'], 'failed')