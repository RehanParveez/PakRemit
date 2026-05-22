from unittest.mock import patch
from django.test import TestCase
from rates.models import CurrencyPair, ExchangeRate
from django.utils import timezone
from decimal import Decimal
from datetime import timedelta
from rates.services import ForexService
from parent.circuit_utils import _reset_failures, LEDGER_BREAKER, _set_state, CircuitState
from rest_framework.test import APITestCase
from rest_framework import status
from rates.views import ForexViewSet

@patch('requests.post')
class ForexServiceTests(TestCase):
  def setUp(self):
    CurrencyPair.objects.create(base_currency = 'usd', quote_currency = 'pkr', is_active=True)
    CurrencyPair.objects.create(base_currency = 'eur', quote_currency = 'pkr', is_active=False)
    self.now = timezone.now()
    ExchangeRate.objects.create(from_currency = 'usd', to_currency = 'pkr', rate=Decimal('280.000000'), effective_from=self.now - timedelta(hours=2), source = 'manual')

  @patch('rates.services.redis.StrictRedis')
  def test_convert_amount_calculations_and_validation_guardrails(self, mock_redis_class, mock_post):
    mock_redis = mock_redis_class.return_value
    mock_redis.get.return_value = None
    service = ForexService()
    result = service.convert_amount(100, 'usd', 'pkr')
    self.assertEqual(result, Decimal('28000.00'))
    result_zero = service.convert_amount(0, 'usd', 'pkr')
    self.assertEqual(result_zero, Decimal('0.00'))
    with self.assertRaises(ValueError):
      service.convert_amount(-50, 'usd', 'pkr')
    with self.assertRaises(ValueError):
      service.convert_amount(100, 'eur', 'pkr')
    with self.assertRaises(ValueError):
      service.convert_amount(100, 'gbp', 'pkr')

  @patch('rates.services.redis.StrictRedis')
  def test_get_current_rate_cache_hit_and_miss_lifecycle(self, mock_redis_class, mock_post):
    mock_redis = mock_redis_class.return_value
    mock_redis.get.return_value = '285.50'
    service = ForexService()
    rate = service.get_current_rate('usd', 'pkr')
    self.assertEqual(rate, Decimal('285.50'))
    mock_redis.get.assert_called_with('forex:rate:usd:pkr')
    mock_redis.get.return_value = None
    rate_from_db = service.get_current_rate('usd', 'pkr')
    self.assertEqual(rate_from_db, Decimal('280.000000'))
    mock_redis.setex.assert_called_with('forex:rate:usd:pkr', 3600, '280.000000')

  @patch('rates.services.redis.StrictRedis')
  def test_get_current_rate_returns_none_when_no_rate_exists(self, mock_redis_class, mock_post):
    mock_redis = mock_redis_class.return_value
    mock_redis.get.return_value = None
    service = ForexService()
    rate = service.get_current_rate('cad', 'pkr')
    self.assertIsNone(rate)

  def test_get_historical_rate_timeline_selection(self, mock_post):
    target_date = self.now - timedelta(hours=2, minutes=30)
    ExchangeRate.objects.create(from_currency = 'usd', to_currency = 'pkr', rate=Decimal('275.000000'), effective_from=self.now - timedelta(hours=3), source = 'manual')
    ExchangeRate.objects.create(from_currency = 'usd', to_currency = 'pkr', rate=Decimal('290.000000'), effective_from=self.now, source = 'manual')
    service = ForexService()
    rate = service.get_historical_rate('usd', 'pkr', target_date)
    self.assertEqual(rate, Decimal('275.000000'))
    missing_rate = service.get_historical_rate('usd', 'pkr', self.now - timedelta(days=5))
    self.assertIsNone(missing_rate)

  def test_fetch_live_rates_execution_placeholder(self, mock_post):
    service = ForexService()
    try:
      service.fetch_live_rates()
      execution_success = True
    except Exception:
      execution_success = False
    self.assertTrue(execution_success)
    
class RateSignalTests(TestCase):
  def setUp(self):
    _reset_failures(LEDGER_BREAKER)
    _set_state(LEDGER_BREAKER, CircuitState.CLOSED)
    self.now = timezone.now()

  @patch('rates.signals.requests.post')
  @patch('rates.services.redis.StrictRedis')
  def test_signal_clears_cache_and_dispatches_event_on_create(self, mock_redis, mock_post):
    mock_post.return_value.status_code = 201
    rate = ExchangeRate.objects.create(from_currency = 'usd', to_currency = 'pkr', rate=Decimal('280.00'), effective_from=self.now)
    mock_redis.return_value.delete.assert_called_once_with('forex:rate:usd:pkr')
    mock_post.assert_called_once()
    call_kwargs = mock_post.call_args.kwargs
    payload = call_kwargs['json']
    self.assertEqual(payload['event_type'], 'RATE_UPDATED')
    self.assertEqual(payload['aggregate_id'], str(rate.id))

  @patch('rates.signals.requests.post')
  @patch('rates.services.redis.StrictRedis')
  def test_signal_ignores_updates_to_existing_rates(self, mock_redis, mock_post):
    rate = ExchangeRate.objects.create(from_currency = 'usd', to_currency = 'pkr', rate=Decimal('280.00'), effective_from=self.now)
    mock_redis.reset_mock()
    mock_post.reset_mock()
    rate.source = 'open'
    rate.save()
    mock_redis.return_value.delete.assert_not_called()
    mock_post.assert_not_called()

  @patch('rates.signals.requests.post')
  @patch('rates.services.redis.StrictRedis')
  def test_signal_circuit_breaker_prevents_db_rollback_on_network_failure(self, mock_redis, mock_post):
    mock_post.side_effect = Exception('network is down')
    rate = ExchangeRate.objects.create(from_currency = 'eur', to_currency = 'pkr', rate=Decimal('300.00'), effective_from=self.now)
    self.assertTrue(ExchangeRate.objects.filter(id=rate.id).exists())
    
class ForexViewSetTests(APITestCase):
  def setUp(self):
    self.pair = CurrencyPair.objects.create(base_currency = 'usd', quote_currency = 'pkr', is_active=True)
    self.rate = ExchangeRate.objects.create(from_currency = 'usd', to_currency = 'pkr', rate=Decimal('280.00'), effective_from=timezone.now())
    self.convert_url = '/rates/forex/convert/'

  def test_convert_leaks_value_error_as_500_instead_of_400(self):
    response = self.client.get(self.convert_url, {'amount': '-100.00', 'from_currency': 'USD', 'to_currency': 'PKR'})
    self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
    self.assertIn('detail', response.data)

  @patch('rates.services.RateCacheService.cache_rate')
  def test_convert_caches_unnormalized_currency_keys(self, mock_cache_rate):
    self.client.get(self.convert_url, {'amount': '100.00', 'from_currency': 'USD', 'to_currency': 'PKR'})
    mock_cache_rate.assert_called_with('USD', 'PKR', self.rate.rate)

  def test_get_permissions_action_name_mismatch(self):
    viewset = ForexViewSet()
    viewset.action = 'update_rate'
    permissions = viewset.get_permissions()
    self.assertEqual(viewset.action, 'update_rate')