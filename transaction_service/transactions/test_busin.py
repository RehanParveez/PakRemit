from transactions.models import Transaction, TransactionFee, TransactionMetadata
import uuid
from decimal import Decimal
from django.test import TestCase, override_settings
from transactions.services import StateMachine, IdempotencyService, TransactionService, shard_context
from unittest.mock import patch
from django.core.cache import caches
from django.utils import timezone
import requests as req
from transactions.utils import get_transaction_shard
from parent.sharding_utils import get_current_shard
import threading
from rest_framework.test import APITestCase
from unittest.mock import patch, MagicMock
from django.utils.dateparse import parse_date

def make_transaction(**kwargs) -> Transaction:
  defaults = dict(from_wallet_id=uuid.uuid4(), to_wallet_id=uuid.uuid4(), amount=Decimal('1000.00'), currency = 'pkr', status = 'initiated',
    transaction_type = 'p2p', idempotency_key=str(uuid.uuid4()))
  defaults.update(kwargs)
  return Transaction.objects.create(**defaults)

class StateMachineTransitionTests(TestCase):
  def _txn(self, status):
    return make_transaction(status=status)

  def test_initiated_to_validating(self):
    txn = self._txn('initiated')
    result = StateMachine.transition(txn, 'validating')
    self.assertEqual(result.status, 'validating')
    txn.refresh_from_db()
    self.assertEqual(txn.status, 'validating')

  def test_validating_to_processing(self):
    txn = self._txn('validating')
    result = StateMachine.transition(txn, 'processing')
    self.assertEqual(result.status, 'processing')

  def test_processing_to_clearing(self):
    txn = self._txn('processing')
    result = StateMachine.transition(txn, 'clearing')
    self.assertEqual(result.status, 'clearing')

  def test_clearing_to_settled_sets_settled_at(self):
    txn = self._txn('clearing')
    result = StateMachine.transition(txn, 'settled')
    self.assertEqual(result.status, 'settled')
    self.assertIsNotNone(result.settled_at)

  def test_settled_to_completed_sets_completed_at(self):
    txn = self._txn('settled')
    result = StateMachine.transition(txn, 'completed')
    self.assertEqual(result.status, 'completed')
    self.assertIsNotNone(result.completed_at)

  def test_completed_to_refunded(self):
    txn = self._txn('completed')
    result = StateMachine.transition(txn, 'refunded')
    self.assertEqual(result.status, 'refunded')

  def test_initiated_to_failed(self):
    txn = self._txn('initiated')
    result = StateMachine.transition(txn, 'failed')
    self.assertEqual(result.status, 'failed')

  def test_validating_to_failed(self):
    txn = self._txn('validating')
    result = StateMachine.transition(txn, 'failed')
    self.assertEqual(result.status, 'failed')

  def test_processing_to_failed(self):
    txn = self._txn('processing')
    result = StateMachine.transition(txn, 'failed')
    self.assertEqual(result.status, 'failed')

  def test_clearing_to_failed(self):
    txn = self._txn('clearing')
    result = StateMachine.transition(txn, 'failed')
    self.assertEqual(result.status, 'failed')

  def test_settled_to_failed(self):
    txn = self._txn('settled')
    result = StateMachine.transition(txn, 'failed')
    self.assertEqual(result.status, 'failed')

  def test_completed_back_to_initiated_raises(self):
    txn = self._txn('completed')
    with self.assertRaises(ValueError) as ctx:
      StateMachine.transition(txn, 'initiated')
    self.assertIn('illegal transition', str(ctx.exception))

  def test_failed_to_any_state_raises(self):
    txn = self._txn('failed')
    for target in ['initiated', 'validating', 'processing', 'completed', 'refunded']:
      with self.subTest(target=target):
        with self.assertRaises(ValueError):
          StateMachine.transition(txn, target)

  def test_refunded_is_terminal(self):
    txn = self._txn('refunded')
    with self.assertRaises(ValueError):
      StateMachine.transition(txn, 'completed')

  def test_skipping_intermediate_state_raises(self):
    txn = self._txn('initiated')
    with self.assertRaises(ValueError):
      StateMachine.transition(txn, 'completed')

  def test_settled_at_not_set_for_non_settled_transition(self):
    txn = self._txn('initiated')
    result = StateMachine.transition(txn, 'validating')
    self.assertIsNone(result.settled_at)

  def test_completed_at_not_set_for_non_completed_transition(self):
    txn = self._txn('initiated')
    result = StateMachine.transition(txn, 'validating')
    self.assertIsNone(result.completed_at)

class IdempotencyServiceTests(TestCase):
  def setUp(self):
    self.cache = caches['default']
    self.cache.clear()
    self.key = 'check-idem-key-23'

  def test_check_duplicate_returns_none_when_no_cache(self):
    result = IdempotencyService.check_duplicate(self.key)
    self.assertIsNone(result)

  def test_cache_response_then_check_returns_same_data(self):
    data = {'transaction_id': str(uuid.uuid4()), 'status': 'initiated'}
    IdempotencyService.cache_response(self.key, data)
    result = IdempotencyService.check_duplicate(self.key)
    self.assertEqual(result['transaction_id'], data['transaction_id'])
    self.assertEqual(result['status'], data['status'])

  def test_cache_key_format_is_namespaced(self):
    raw_key = IdempotencyService.get_key(self.key)
    self.assertTrue(raw_key.startswith('idempotency:'))

  def test_different_idempotency_keys_are_independent(self):
    key_a = 'idem-key-A'
    key_b = 'idem-key-B'
    IdempotencyService.cache_response(key_a, {'status': 'initiated'})
    self.assertIsNone(IdempotencyService.check_duplicate(key_b))

  def test_overwriting_same_key_returns_latest_data(self):
    IdempotencyService.cache_response(self.key, {'status': 'initiated'})
    IdempotencyService.cache_response(self.key, {'status': 'completed'})
    result = IdempotencyService.check_duplicate(self.key)
    self.assertEqual(result['status'], 'completed')

class ValidateTransactionDataTests(TestCase):
  def test_same_wallet_raises(self):
    wallet = uuid.uuid4()
    with self.assertRaises(ValueError) as ctx:
      TransactionService._validate_transaction_data(wallet, wallet, Decimal('100'), 'p2p')
    self.assertIn('same wallet', str(ctx.exception))

  def test_negative_amount_raises(self):
    with self.assertRaises(ValueError) as ctx:
      TransactionService._validate_transaction_data(uuid.uuid4(), uuid.uuid4(), Decimal('-50'), 'p2p')
    self.assertIn('greater than zero', str(ctx.exception))

  def test_zero_amount_raises(self):
    with self.assertRaises(ValueError) as ctx:
      TransactionService._validate_transaction_data(uuid.uuid4(), uuid.uuid4(), Decimal('0'), 'p2p')
    self.assertIn('greater than zero', str(ctx.exception))

  def test_invalid_transaction_type_raises(self):
    with self.assertRaises(ValueError) as ctx:
      TransactionService._validate_transaction_data(uuid.uuid4(), uuid.uuid4(), Decimal('100'), 'unknown_type')
    self.assertIn('wrong transa type', str(ctx.exception))

  def test_valid_data_does_not_raise(self):
    for txn_type in ['p2p', 'merchant', 'bill', 'remittance', 'refund']:
      with self.subTest(txn_type=txn_type):
        TransactionService._validate_transaction_data(uuid.uuid4(), uuid.uuid4(), Decimal('100'), txn_type)

class CalculateFeeTests(TestCase):
  def test_p2p_fee_is_zero(self):
    percentage_fee, total_fee = TransactionService._calculate_fee(Decimal('1000'), 'p2p')
    self.assertEqual(total_fee, Decimal('0.00'))
    self.assertEqual(percentage_fee, Decimal('0.00'))

  def test_merchant_fee_is_1_5_percent(self):
    percentage_fee, total_fee = TransactionService._calculate_fee(Decimal('1000'), 'merchant')
    self.assertEqual(total_fee, Decimal('15.00'))
    self.assertEqual(percentage_fee, Decimal('1.5')) 

  def test_remittance_fee_is_0_5_percent(self):
    _, total_fee = TransactionService._calculate_fee(Decimal('2000'), 'remittance')
    self.assertEqual(total_fee, Decimal('10.00'))

  def test_bill_fee_is_1_percent(self):
    _, total_fee = TransactionService._calculate_fee(Decimal('500'), 'bill')
    self.assertEqual(total_fee, Decimal('5.00'))

  def test_refund_fee_is_zero(self):
    _, total_fee = TransactionService._calculate_fee(Decimal('1000'), 'refund')
    self.assertEqual(total_fee, Decimal('0.00'))

  def test_unknown_type_defaults_to_zero_fee(self):
    _, total_fee = TransactionService._calculate_fee(Decimal('1000'), 'nonexistent')
    self.assertEqual(total_fee, Decimal('0.00'))

class InitiateTransactionTests(TestCase):
  def _initiate(self, **overrides):
    defaults = dict(from_wallet_id=uuid.uuid4(), to_wallet_id=uuid.uuid4(), amount=Decimal('500.00'), currency = 'PKR', idempotency_key=str(uuid.uuid4()),
      txn_type = 'p2p')
    defaults.update(overrides)
    return TransactionService.initiate_transaction(**defaults)

  def test_creates_transaction_with_status_initiated(self):
    txn = self._initiate()
    self.assertEqual(txn.status, 'initiated')

  def test_currency_is_lowercased(self):
    txn = self._initiate(currency = 'PKR')
    self.assertEqual(txn.currency, 'pkr')

  def test_transaction_fee_record_created(self):
    txn = self._initiate(txn_type = 'merchant', amount=Decimal('1000'))
    fee = TransactionFee.objects.get(transaction=txn)
    self.assertEqual(fee.total_fee, Decimal('15.00'))

  def test_p2p_fee_record_is_zero(self):
    txn = self._initiate(txn_type = 'p2p', amount=Decimal('1000'))
    fee = TransactionFee.objects.get(transaction=txn)
    self.assertEqual(fee.total_fee, Decimal('0.00'))

  def test_fee_currency_matches_transaction_currency(self):
    txn = self._initiate(currency = 'usd')
    fee = TransactionFee.objects.get(transaction=txn)
    self.assertEqual(fee.currency, txn.currency)

  def test_metadata_created_when_provided(self):
    txn = self._initiate(metadata={'description': 'test payment', 'invoice_id': 'INV-001'})
    meta = TransactionMetadata.objects.get(transaction=txn)
    self.assertEqual(meta.description, 'test payment')
    self.assertEqual(meta.invoice_id, 'INV-001')

  def test_no_metadata_record_when_not_provided(self):
    txn = self._initiate()
    self.assertFalse(TransactionMetadata.objects.filter(transaction=txn).exists())

  def test_duplicate_idempotency_key_raises_integrity_error(self):
    key = str(uuid.uuid4())
    self._initiate(idempotency_key=key)
    with self.assertRaises(Exception):
      self._initiate(idempotency_key=key)

  def test_same_wallet_raises_before_db_write(self):
    wallet = uuid.uuid4()
    with self.assertRaises(ValueError):
      self._initiate(from_wallet_id=wallet, to_wallet_id=wallet)
    self.assertEqual(Transaction.objects.count(), 0)

  def test_negative_amount_raises_before_db_write(self):
    with self.assertRaises(ValueError):
      self._initiate(amount=Decimal('-100'))
    self.assertEqual(Transaction.objects.count(), 0)

  def test_amount_stored_as_decimal_not_float(self):
    txn = self._initiate(amount=Decimal('123.45'))
    txn.refresh_from_db()
    self.assertIsInstance(txn.amount, Decimal)
    self.assertEqual(txn.amount, Decimal('123.45'))

class ValidateTransactionTests(TestCase):
  def _make_initiated_txn(self):
    return make_transaction(status='initiated')

  @patch('transactions.services.TransactionService._call_wallet_service')
  def test_successful_balance_check_transitions_to_validating(self, mock_wallet):
    mock_wallet.return_value = {'status': 'ok'}
    txn = self._make_initiated_txn()
    result = TransactionService.validate_transaction(txn.id)
    self.assertEqual(result.status, 'validating')

  @patch('transactions.services.TransactionService._call_wallet_service')
  def test_wallet_service_called_with_correct_payload(self, mock_wallet):
    mock_wallet.return_value = {'status': 'ok'}
    txn = self._make_initiated_txn()
    TransactionService.validate_transaction(txn.id)
    mock_wallet.assert_called_once_with('check-balance', {'wallet_id': str(txn.from_wallet_id), 'amount': str(txn.amount)})

  @patch('transactions.services.TransactionService._call_wallet_service')
  def test_wallet_service_failure_transitions_txn_to_failed(self, mock_wallet):
    mock_wallet.side_effect = ValueError('Insufficient balance')
    txn = self._make_initiated_txn()
    with self.assertRaises(ValueError):
      TransactionService.validate_transaction(txn.id)
    txn.refresh_from_db()
    self.assertEqual(txn.status, 'failed')

  @patch('transactions.services.TransactionService._call_wallet_service')
  def test_network_timeout_transitions_txn_to_failed(self, mock_wallet):
    mock_wallet.side_effect = req.exceptions.Timeout()
    txn = self._make_initiated_txn()
    with self.assertRaises(ValueError):
      TransactionService.validate_transaction(txn.id)
    txn.refresh_from_db()
    self.assertEqual(txn.status, 'failed')

  def test_validating_already_failed_txn_raises_state_machine_error(self):
    txn = make_transaction(status = 'failed')
    with self.assertRaises(Exception):
      TransactionService.validate_transaction(txn.id)

class ProcessTransactionTests(TestCase):
  def _make_validating_txn(self):
    return make_transaction(status = 'validating')

  @patch('transactions.services.TransactionService._call_wallet_service')
  def test_successful_reserve_transitions_to_processing(self, mock_wallet):
    mock_wallet.return_value = {'booking_id': 'BK-001'}
    txn = self._make_validating_txn()
    result = TransactionService.process_transaction(txn.id)
    self.assertEqual(result.status, 'processing')

  @patch('transactions.services.TransactionService._call_wallet_service')
  def test_booking_id_saved_to_metadata_external_ref(self, mock_wallet):
    mock_wallet.return_value = {'booking_id': 'BK-XYZ-999'}
    txn = self._make_validating_txn()
    TransactionService.process_transaction(txn.id)
    meta = TransactionMetadata.objects.get(transaction=txn)
    self.assertEqual(meta.external_ref, 'BK-XYZ-999')

  @patch('transactions.services.TransactionService._call_wallet_service')
  def test_reserve_called_with_correct_wallet_and_amount(self, mock_wallet):
    mock_wallet.return_value = {'booking_id': 'BK-001'}
    txn = self._make_validating_txn()
    TransactionService.process_transaction(txn.id)
    call_args = mock_wallet.call_args
    self.assertEqual(call_args[0][0], 'reserve')
    payload = call_args[0][1]
    self.assertEqual(payload['wallet_id'], str(txn.from_wallet_id))
    self.assertEqual(payload['amount'], str(txn.amount))

  @patch('transactions.services.TransactionService._call_wallet_service')
  def test_reservation_failure_transitions_to_failed(self, mock_wallet):
    mock_wallet.side_effect = ValueError('Wallet frozen')
    txn = self._make_validating_txn()
    with self.assertRaises(ValueError) as ctx:
      TransactionService.process_transaction(txn.id)
    self.assertIn('Processing failed', str(ctx.exception))
    txn.refresh_from_db()
    self.assertEqual(txn.status, 'failed')

  @patch('transactions.services.TransactionService._call_wallet_service')
  def test_missing_booking_id_in_response_stores_none(self, mock_wallet):
    mock_wallet.return_value = {}  
    txn = self._make_validating_txn()
    TransactionService.process_transaction(txn.id)
    meta = TransactionMetadata.objects.get(transaction=txn)
    self.assertIsNone(meta.external_ref)

class SettleTransactionTests(TestCase):
  def _make_processing_txn_with_booking(self, booking_id = 'BK-SETTLE-001'):
    txn = make_transaction(status = 'clearing')
    TransactionMetadata.objects.create(transaction=txn, external_ref=booking_id)
    return txn

  @patch('transactions.services.TransactionService._call_wallet_service')
  def test_successful_commit_transitions_to_settled(self, mock_wallet):
    mock_wallet.return_value = {'status': 'committed'}
    txn = self._make_processing_txn_with_booking()
    result = TransactionService.settle_transaction(txn.id)
    self.assertEqual(result.status, 'settled')

  @patch('transactions.services.TransactionService._call_wallet_service')
  def test_commit_called_with_booking_id(self, mock_wallet):
    mock_wallet.return_value = {'status': 'committed'}
    txn = self._make_processing_txn_with_booking(booking_id = 'BK-CHECK')
    TransactionService.settle_transaction(txn.id)
    mock_wallet.assert_called_once_with('commit', {'booking_id': 'BK-CHECK'})

  @patch('transactions.services.TransactionService._call_wallet_service')
  def test_settle_without_metadata_transitions_to_failed(self, mock_wallet):
    txn = make_transaction(status = 'processing')
    with self.assertRaises(ValueError) as ctx:
      TransactionService.settle_transaction(txn.id)
    self.assertIn('Missing booking reference', str(ctx.exception))
    txn.refresh_from_db()
    self.assertEqual(txn.status, 'failed')

  @patch('transactions.services.TransactionService._call_wallet_service')
  def test_commit_failure_transitions_to_failed(self, mock_wallet):
    mock_wallet.side_effect = ValueError('Commit rejected')
    txn = self._make_processing_txn_with_booking()
    with self.assertRaises(ValueError) as ctx:
      TransactionService.settle_transaction(txn.id)
    self.assertIn('Settlement failed', str(ctx.exception))
    txn.refresh_from_db()
    self.assertEqual(txn.status, 'failed')

  @patch('transactions.services.TransactionService._call_wallet_service')
  def test_settled_at_timestamp_is_set_after_settlement(self, mock_wallet):
    mock_wallet.return_value = {'status': 'committed'}
    txn = self._make_processing_txn_with_booking()
    result = TransactionService.settle_transaction(txn.id)
    self.assertIsNotNone(result.settled_at)

class CompleteTransactionTests(TestCase):
  def test_settled_transaction_transitions_to_completed(self):
    txn = make_transaction(status = 'settled')
    result = TransactionService.complete_transaction(txn.id)
    self.assertEqual(result.status, 'completed')

  def test_completed_at_timestamp_is_set(self):
    txn = make_transaction(status = 'settled')
    result = TransactionService.complete_transaction(txn.id)
    self.assertIsNotNone(result.completed_at)

  def test_completing_non_settled_txn_raises(self):
    for bad_status in ['initiated', 'validating', 'processing', 'clearing', 'failed']:
      with self.subTest(status=bad_status):
        txn = make_transaction(status=bad_status)
        with self.assertRaises(ValueError):
          TransactionService.complete_transaction(txn.id)

class FullTransactionPipelineTest(TestCase):
  @patch('transactions.services.TransactionService._call_wallet_service')
  def test_full_pipeline_produces_completed_transaction(self, mock_wallet):
    def wallet_side_effect(endpoint, payload):
      if endpoint == 'check-balance':
        return {'status': 'sufficient'}
      if endpoint == 'reserve':
        return {'booking_id': 'BK-FULL-001'}
      if endpoint == 'commit':
        return {'status': 'committed'}
      raise ValueError(f'unexpected endpoint: {endpoint}')

    mock_wallet.side_effect = wallet_side_effect
    from_wallet = uuid.uuid4()
    to_wallet = uuid.uuid4()
    idem_key = str(uuid.uuid4())
    txn = TransactionService.initiate_transaction(from_wallet_id=from_wallet, to_wallet_id=to_wallet, amount=Decimal('1000.00'), currency = 'pkr', idempotency_key=idem_key, txn_type = 'p2p')
    self.assertEqual(txn.status, 'initiated')
    txn = TransactionService.validate_transaction(txn.id)
    self.assertEqual(txn.status, 'validating')
    txn = TransactionService.process_transaction(txn.id)
    self.assertEqual(txn.status, 'processing')
    meta = TransactionMetadata.objects.get(transaction=txn)
    self.assertEqual(meta.external_ref, 'BK-FULL-001')
    txn = StateMachine.transition(txn, 'clearing')
    self.assertEqual(txn.status, 'clearing')
    txn = TransactionService.settle_transaction(txn.id)
    self.assertEqual(txn.status, 'settled')
    self.assertIsNotNone(txn.settled_at)
    txn = TransactionService.complete_transaction(txn.id)
    self.assertEqual(txn.status, 'completed')
    self.assertIsNotNone(txn.completed_at)
    self.assertEqual(mock_wallet.call_count, 3)
    calls = mock_wallet.call_args_list
    self.assertEqual(calls[0][0][0], 'check-balance')
    self.assertEqual(calls[1][0][0], 'reserve')
    self.assertEqual(calls[2][0][0], 'commit')

class ShardContextTests(TestCase):
  @override_settings(DATABASES={'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}, 'transaction_2026_05': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}})
  def test_shard_cleared_after_normal_exit(self):
    with shard_context():
      pass  
    self.assertIsNone(get_current_shard())

  @override_settings(DATABASES={'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}, 'transaction_2026_05': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}})
  def test_shard_cleared_after_exception(self):
    try:
      with shard_context():
        raise RuntimeError('something went wrong')
    except RuntimeError:
      pass
    self.assertIsNone(get_current_shard())

class GetTransactionShardTests(TestCase):
  @override_settings(DATABASES={'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}, 'transaction_2026_05': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}})
  def test_returns_correct_shard_for_known_month(self):
    ts = timezone.datetime(2026, 5, 15, tzinfo=timezone.UTC)
    result = get_transaction_shard(ts)
    self.assertEqual(result, 'transaction_2026_05')

  @override_settings(DATABASES={'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}})
  def test_falls_back_to_default_when_shard_missing(self):
    ts = timezone.datetime(2020, 1, 1, tzinfo=timezone.UTC)
    result = get_transaction_shard(ts)
    self.assertEqual(result, 'default')

  @override_settings(DATABASES={'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}, 'transaction_2026_05': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}})
  def test_no_timestamp_uses_current_month(self):
    result = get_transaction_shard()
    self.assertIn(result, ['transaction_2026_05', 'default'])

class IdempotencyRaceConditionTests(TestCase):
  def test_concurrent_cache_writes_same_key_are_stable(self):
    key = 'concurrent-idem-key'
    results = []
    errors = []

    def write_and_read():
      try:
        IdempotencyService.cache_response(key, {'attempt': threading.get_ident()})
        data = IdempotencyService.check_duplicate(key)
        results.append(data)
      except Exception as e:
        errors.append(e)
    threads = [threading.Thread(target=write_and_read) for _ in range(10)]
    for t in threads:
      t.start()
    for t in threads:
      t.join()
    self.assertEqual(len(errors), 0)
    self.assertTrue(all(r is not None for r in results))
    
class TransactionViewSetTests(APITestCase):
  def setUp(self):
    self.valid_auth = {'user_id': 'c8a7b6c5-d4e3-f2a1-1234-567890abcdef', 'control': 'user', 'is_kyc_verified': True}
    mock_user = MagicMock()
    self.client.force_authenticate(user=mock_user, token=self.valid_auth)

  @patch('transactions.permissions.breaker_call')
  def test_wallet_service_outage_causes_403_forbidden_via_permission_class(self, mock_breaker):
    mock_breaker.return_value = (None, 'circuit breaker is open')
    payload = {'from_wallet_id': self.valid_auth['user_id'], 'to_wallet_id': 'b9c8d7e6-f5e4-d3c2-7890-326745078342', 'amount': '500.00'}
    headers = {'HTTP_IDEMPOTENCY_KEY': 'test_network_failure_key_001'}
    
    response = self.client.post('/transactions/transaction/p2p/', payload, **headers)
    self.assertEqual(response.status_code, 403)
    mock_breaker.assert_called_once()

  def test_missing_payload_fields_fail_permission_check_returning_403_instead_of_400(self):
    payload = {'to_wallet_id': 'b9c8d7e6-f5e4-d3c2-7890-326745078342'}
    headers = {'HTTP_IDEMPOTENCY_KEY': 'test_missing_fields_key_002'}
    response = self.client.post('/transactions/transaction/p2p/', payload, **headers)
    self.assertEqual(response.status_code, 403)
  @patch('transactions.views.IdempotencyService.check_duplicate')
  @patch('transactions.views.TransactionService.initiate_transaction')
  @patch('transactions.permissions.breaker_call')
  def test_idempotency_key_prevents_duplicate_transaction_processing(self, mock_breaker, mock_initiate, mock_check_duplicate):
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_breaker.return_value = (mock_response, None)
    cached_data = {'transaction_id': 'existing-txn-id-123', 'status': 'initiated', 'estimated_completion': 'Immediate'}
    mock_check_duplicate.return_value = cached_data
    payload = {'from_wallet_id': self.valid_auth['user_id'], 'to_wallet_id': 'b9c8d7e6-f5e4-d3c2-7890-326745078342', 'amount': '1500.00'}
    headers = {'HTTP_IDEMPOTENCY_KEY': 'test_duplicate_key_003'}
    response = self.client.post('/transactions/transaction/p2p/', payload, **headers)
    self.assertEqual(response.status_code, 200)
    self.assertEqual(response.data, cached_data)
    mock_initiate.assert_not_called()

  @patch('transactions.views.shard_context')
  def test_historical_transaction_query_routes_to_correct_database_shard(self, mock_shard_context):
    mock_shard_context.return_value.__enter__.return_value = 'historical_shard_db'
    historical_date = '2025-06-15'
    response = self.client.get(f'/transactions/transaction/?start_date={historical_date}')
    self.assertEqual(response.status_code, 200)
    expected_date = parse_date(historical_date)
    mock_shard_context.assert_called_once_with(timestamp=expected_date)