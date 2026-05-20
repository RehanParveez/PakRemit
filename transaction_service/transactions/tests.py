from rest_framework.test import APIRequestFactory, APITestCase 
from rest_framework.views import APIView
from unittest.mock import patch, MagicMock
from transactions.permissions import EnoughBalancePerm, RefundPermission
from rest_framework.request import Request
from rest_framework.parsers import JSONParser
from django.utils import timezone
from datetime import timedelta
from django.test import TestCase, override_settings
from transactions.router import TransactionShardRouter
from datetime import datetime
from transactions.utils import get_transaction_shard
from django.test import TransactionTestCase
from django.db import transaction
from transactions.models import Transaction
from unittest.mock import patch, MagicMock
from transactions.services import StateMachine
from django.utils import timezone
from transactions.tasks import process_transaction_async

factory = APIRequestFactory()
view = APIView()

def make_obj(**kwargs):
  class Obj:
    pass
  o = Obj()
  for k, v in kwargs.items():
    setattr(o, k, v)
  return o

def mock_response(status_code):
  r = MagicMock()
  r.status_code = status_code
  return r

class EnoughBalancePerm_Tests(APITestCase):
  def setUp(self):
    self.perm = EnoughBalancePerm()

  def _post(self, data):
    request = factory.post('/transactions/transaction/p2p/', data=data, format='json')
    drf_request = Request(request, parsers=[JSONParser()])
    return drf_request

  def test_denies_when_from_wallet_id_missing(self):
    request = self._post({'amount': '1000'})
    self.assertFalse(self.perm.has_permission(request, view))

  def test_denies_when_wallet_id_missing(self):
    request = self._post({'to_wallet_id': 'some-id', 'amount': '1000'})
    self.assertFalse(self.perm.has_permission(request, view))

  def test_denies_when_amount_missing(self):
    request = self._post({'from_wallet_id': 'wallet-uuid'})
    self.assertFalse(self.perm.has_permission(request, view))

  def test_accepts_wallet_id_as_fallback(self):
    request = self._post({'wallet_id': 'wallet-uuid', 'amount': '500'})
    with patch('transactions.permissions.breaker_call') as mock_bc:
      mock_bc.return_value = (mock_response(200), None)
      self.assertTrue(self.perm.has_permission(request, view))

  def test_allows_when_wallet_service_returns_200(self):
    request = self._post({'from_wallet_id': 'wallet-uuid', 'amount': '1000'})
    with patch('transactions.permissions.breaker_call') as mock_bc:
      mock_bc.return_value = (mock_response(200), None)
      self.assertTrue(self.perm.has_permission(request, view))

  def test_denies_when_wallet_service_returns_400(self):
    request = self._post({'from_wallet_id': 'wallet-uuid', 'amount': '9500000'})
    with patch('transactions.permissions.breaker_call') as mock_bc:
      mock_bc.return_value = (mock_response(400), None)
      self.assertFalse(self.perm.has_permission(request, view))

  def test_denies_when_wallet_service_returns_500(self):
    request = self._post({'from_wallet_id': 'wallet-uuid', 'amount': '100'})
    with patch('transactions.permissions.breaker_call') as mock_bc:
      mock_bc.return_value = (mock_response(500), None)
      self.assertFalse(self.perm.has_permission(request, view))

  def test_denies_when_circuit_breaker_open(self):
    request = self._post({'from_wallet_id': 'wallet-uuid', 'amount': '100'})
    with patch('transactions.permissions.breaker_call') as mock_bc:
      mock_bc.return_value = (None, 'Circuit breaker is OPEN')
      self.assertFalse(self.perm.has_permission(request, view))

  def test_logs_error_when_circuit_breaker_open(self):
    request = self._post({'from_wallet_id': 'wallet-uuid', 'amount': '100'})
    with patch('transactions.permissions.breaker_call') as mock_bc:
      mock_bc.return_value = (None, 'Circuit breaker is OPEN')
      with self.assertLogs('transactions.permissions', level = 'ERROR'):
        self.perm.has_permission(request, view)

  def test_payload_values_are_stringified(self):
    request = self._post({'from_wallet_id': 'wallt-023', 'amount': 750})
    with patch('transactions.permissions.breaker_call') as mock_bc:
      mock_bc.return_value = (mock_response(200), None)
      self.perm.has_permission(request, view)
      call_kwargs = mock_bc.call_args[1]
      payload = call_kwargs.get('json')
      self.assertEqual(payload['wallet_id'], 'wallt-023')
      self.assertEqual(payload['amount'], '750')

class RefundPermission_Tests(APITestCase):

  def setUp(self):
    self.perm = RefundPermission()

  def _req(self):
    request = factory.post('/transactions/transaction/refund/')
    return Request(request, parsers=[JSONParser()])

  def _tx(self, status = 'completed', days_ago=None, completed_at=None):
    if completed_at is None and days_ago is not None:
      completed_at = timezone.now() - timedelta(days=days_ago)
    return make_obj(status=status, completed_at=completed_at)

  def test_allows_refund_completed_1_day_ago(self):
    self.assertTrue(self.perm.has_object_permission(self._req(), view, self._tx(days_ago=1)))

  def test_allows_refund_completed_29_days_ago(self):
    self.assertTrue(self.perm.has_object_permission(self._req(), view, self._tx(days_ago=29)))

  def test_denies_refund_completed_31_days_ago(self):
    self.assertFalse(self.perm.has_object_permission(self._req(), view, self._tx(days_ago=31)))

  def test_denies_refund_completed_365_days_ago(self):
    self.assertFalse(self.perm.has_object_permission(self._req(), view, self._tx(days_ago=365)))

  def test_denies_pending_transaction(self):
    self.assertFalse(self.perm.has_object_permission(self._req(), view, self._tx(status = 'pending', days_ago=1)))

  def test_denies_processing_transaction(self):
    self.assertFalse(self.perm.has_object_permission(self._req(), view, self._tx(status = 'processing', days_ago=1)))

  def test_denies_failed_transaction(self):
    self.assertFalse(self.perm.has_object_permission(self._req(), view, self._tx(status = 'failed', days_ago=1)))

  def test_denies_already_refunded_transaction(self):
    self.assertFalse(self.perm.has_object_permission(self._req(), view, self._tx(status = 'refunded', days_ago=1)))

  def test_denies_completed_with_no_timestamp(self):
    self.assertFalse(self.perm.has_object_permission(self._req(), view, self._tx(status = 'completed', completed_at=None)))

  def test_boundary_just_inside_30_days(self):
    just_inside = timezone.now() - timedelta(days=30) + timedelta(seconds=1)
    obj = make_obj(status = 'completed', completed_at=just_inside)
    self.assertTrue(self.perm.has_object_permission(self._req(), view, obj))
    
    
class MockTransactionModel:
  class _meta:
    app_label = 'transactions'

class MockNonTransactionModel:
  class _meta:
    app_label = 'auth'

class MockInstance:
  def __init__(self, created_at=None):
    self.created_at = created_at

class TransactionShardRouterTests(TestCase):
  def setUp(self):
    self.router = TransactionShardRouter()

  def test_db_for_read_returns_default_for_non_transaction_model(self):
    result = self.router.db_for_read(MockNonTransactionModel)
    self.assertEqual(result, 'default')

  def test_db_for_write_returns_default_for_non_transaction_model(self):
    result = self.router.db_for_write(MockNonTransactionModel)
    self.assertEqual(result, 'default')

  def test_db_for_read_uses_instance_created_at_when_available(self):
    instance = MockInstance(created_at=datetime(2026, 5, 15, tzinfo=timezone.UTC))
    result = self.router.db_for_read(MockTransactionModel, instance=instance)
    self.assertIn('2026_05', result)

  def test_db_for_read_falls_back_to_current_shard_when_no_instance(self):
    result = self.router.db_for_read(MockTransactionModel)
    current_month = timezone.now().strftime('%Y_%m')
    self.assertIn(current_month, result)

  def test_db_for_write_always_uses_current_shard(self):
    result = self.router.db_for_write(MockTransactionModel)
    current_month = timezone.now().strftime('%Y_%m')
    self.assertIn(current_month, result)

  def test_allow_relation_returns_true_for_two_transaction_models(self):
    result = self.router.allow_relation(MockTransactionModel(), MockTransactionModel())
    self.assertTrue(result)

  def test_allow_relation_returns_none_for_mixed_models(self):
    result = self.router.allow_relation(MockTransactionModel(), MockNonTransactionModel())
    self.assertIsNone(result)

  def test_allow_relation_returns_none_for_two_non_transaction_models(self):
    result = self.router.allow_relation(MockNonTransactionModel(), MockNonTransactionModel())
    self.assertIsNone(result)

  def test_allow_migrate_returns_true_for_transaction_app_on_transaction_db(self):
    result = self.router.allow_migrate('transaction_2026_05', 'transactions')
    self.assertTrue(result)

  def test_allow_migrate_returns_false_for_transaction_app_on_default_db(self):
    result = self.router.allow_migrate('default', 'transactions')
    self.assertFalse(result)

  def test_allow_migrate_returns_true_for_non_transaction_app_on_default_db(self):
    result = self.router.allow_migrate('default', 'auth')
    self.assertTrue(result)

  def test_allow_migrate_returns_false_for_non_transaction_app_on_transaction_db(self):
    result = self.router.allow_migrate('transaction_2026_05', 'auth')
    self.assertFalse(result)

  def test_gap_db_for_read_instance_with_none_created_at_falls_back_gracefully(self):
    instance = MockInstance(created_at=None)
    try:
      result = self.router.db_for_read(MockTransactionModel, instance=instance)
      self.assertIsNotNone(result)
    except Exception as e:
      self.fail(f'db_for_read crashed with instance.created_at=None: {e}')

class GetTransactionShardTests(TestCase):
  def test_returns_current_month_shard_when_no_timestamp(self):
    result = get_transaction_shard()
    current_month = timezone.now().strftime('%Y_%m')
    self.assertIn(current_month, result)

  def test_returns_correct_shard_for_given_timestamp(self):
    ts = datetime(2026, 5, 10, tzinfo=timezone.UTC)
    result = get_transaction_shard(ts)
    self.assertIn('2026_05', result)

  def test_returns_different_shard_for_different_months(self):
    ts_may = datetime(2026, 5, 1, tzinfo=timezone.UTC)
    ts_june = datetime(2026, 6, 1, tzinfo=timezone.UTC)
    result_may = get_transaction_shard(ts_may)
    result_june = get_transaction_shard(ts_june)
    self.assertNotEqual(result_may, result_june)

  def test_falls_back_to_default_when_shard_not_in_databases(self):
    ts = datetime(2020, 1, 1, tzinfo=timezone.UTC)
    result = get_transaction_shard(ts)
    self.assertIn(result, ['default', 'transaction_2026_05', 'transaction_2026_06'])

  def test_gap_returns_default_when_no_matching_shard_exists(self):
    ts = datetime(2020, 1, 1, tzinfo=timezone.UTC)
    with override_settings(DATABASES={'default': {}}):
      result = get_transaction_shard(ts)
      self.assertEqual(result, 'default')
      
class TransactionSignalAndTaskTests(TransactionTestCase):
  @patch('transactions.tasks.process_transaction_async.delay')
  def test_signal_fires_before_db_commit_causes_race_condition(self, mock_task_delay):
    
    with transaction.atomic():
      txn = Transaction.objects.create(from_wallet_id = 'a8b7c6d5-e4f3-a2b1-3456-675748392288', to_wallet_id = 'b9c8d7e6-f5e4-d3c2-7890-326745078342', amount=1500.00,
        currency = 'pkr', status = 'initiated', transaction_type = 'p2p', idempotency_key = 'check_race_key_023')
      mock_task_delay.assert_not_called()
    mock_task_delay.assert_called_once_with(txn.id)

  @patch('transactions.tasks.breaker_call')
  def test_task_bypasses_state_machine_validation(self, mock_breaker):
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_breaker.return_value = (mock_response, None)
    txn = Transaction.objects.create(from_wallet_id = 'a8b7c6d5-e4f3-a2b1-5657-236578954678', to_wallet_id = 'b9c8d7e6-f5e4-d3c2-5674-675843797789', amount=500.00, currency = 'pkr',
      status = 'initiated', transaction_type = 'p2p', idempotency_key = 'check_state_bypass')
    with patch.object(StateMachine, 'transition', wraps=StateMachine.transition) as mock_transition:
      process_transaction_async(txn.id)
      self.assertTrue(mock_transition.called)

  @patch('transactions.tasks.shard_context')
  def test_task_uses_wrong_shard_context_for_historical_transactions(self, mock_shard_context):
    past_date = timezone.now() - timezone.timedelta(days=45)
    txn = Transaction.objects.create(from_wallet_id = 'a8b7c6d5-e4f3-a2b1-4567-6748335789ab', to_wallet_id = 'b9c8d7e6-f5e4-d3c2-2567-762326789087', amount=2000.00, currency = 'pkr',
      status = 'initiated', transaction_type = 'p2p', idempotency_key = 'check_shard_mismatch')
    Transaction.objects.filter(id=txn.id).update(created_at=past_date)
    process_transaction_async(txn.id)
    mock_shard_context.assert_called_with(past_date)