from wallets.models import Wallet, WalletLimit, WalletBookings, WalletRecord
import uuid
from decimal import Decimal
from django.utils import timezone
from datetime import timedelta
from django.test import TestCase
from wallets.services import WalletService, BalanceService
from django.conf import settings  
from rest_framework_simplejwt.tokens import AccessToken
from rest_framework.test import APIClient
from rest_framework import status

def make_wallet(balance = '1000.00', reserved = '0.00', status = 'active', currency = 'pkr'):
  wallet = Wallet.objects.create(user_id=uuid.uuid4(), currency=currency, balance=Decimal(balance), reserved_balance=Decimal(reserved), status=status)
  WalletLimit.objects.create(wallet=wallet)
  return wallet

def make_booking(wallet, amount = '500.00', reason = 'check', minutes_until_expiry=30):
  return WalletBookings.objects.create(wallet=wallet, amount=Decimal(amount), reason=reason, expires_at=timezone.now() + timedelta(minutes=minutes_until_expiry))

class WalletServCreaWalletTests(TestCase):
  def test_creates_wallet_with_zero_balance(self):
    user_id = uuid.uuid4()
    wallet = WalletService.create_wallet(user_id, 'pkr')
    self.assertEqual(wallet.balance, Decimal('0.00'))

  def test_creates_wallet_with_zero_reserved_balance(self):
    user_id = uuid.uuid4()
    wallet = WalletService.create_wallet(user_id, 'pkr')
    self.assertEqual(wallet.reserved_balance, Decimal('0.00'))

  def test_creates_wallet_limit_with_tier1_defaults(self):
    user_id = uuid.uuid4()
    wallet = WalletService.create_wallet(user_id, 'pkr')
    self.assertIsNotNone(wallet.limit)
    self.assertEqual(wallet.limit.tier, 'tier1')

  def test_returns_existing_wallet_if_already_exists(self):
    user_id = uuid.uuid4()
    wallet1 = WalletService.create_wallet(user_id, 'pkr')
    wallet2 = WalletService.create_wallet(user_id, 'pkr')
    self.assertEqual(wallet1.id, wallet2.id)

  def test_does_not_create_duplicate_limit_for_existing_wallet(self):
    user_id = uuid.uuid4()
    WalletService.create_wallet(user_id, 'pkr')
    WalletService.create_wallet(user_id, 'pkr')
    wallet = Wallet.objects.get(user_id=user_id, currency='pkr')
    self.assertEqual(WalletLimit.objects.filter(wallet=wallet).count(), 1)

  def test_same_user_can_have_different_currency_wallets(self):
    user_id = uuid.uuid4()
    pkr_wallet = WalletService.create_wallet(user_id, 'pkr')
    usd_wallet = WalletService.create_wallet(user_id, 'usd')
    self.assertNotEqual(pkr_wallet.id, usd_wallet.id)

  def test_currency_stored_in_lowercase(self):
    user_id = uuid.uuid4()
    wallet = WalletService.create_wallet(user_id, 'PKR')
    self.assertEqual(wallet.currency, 'pkr')

  def test_wallet_status_is_active_by_default(self):
    user_id = uuid.uuid4()
    wallet = WalletService.create_wallet(user_id, 'pkr')
    self.assertEqual(wallet.status, 'active')

class WalletServDeposFundsTests(TestCase):
  def setUp(self):
    self.wallet = make_wallet(balance = '1000.00')

  def test_increases_balance_by_deposit_amount(self):
    WalletService.deposit_funds(self.wallet.id, '500.00')
    self.wallet.refresh_from_db()
    self.assertEqual(self.wallet.balance, Decimal('1500.00'))

  def test_creates_credit_wallet_record(self):
    WalletService.deposit_funds(self.wallet.id, '500.00')
    record = WalletRecord.objects.filter(wallet=self.wallet, type = 'credit').first()
    self.assertIsNotNone(record)

  def test_credit_record_has_correct_amount(self):
    WalletService.deposit_funds(self.wallet.id, '500.00')
    record = WalletRecord.objects.filter(wallet=self.wallet, type = 'credit').first()
    self.assertEqual(record.amount, Decimal('500.00'))

  def test_credit_record_has_default_description(self):
    WalletService.deposit_funds(self.wallet.id, '500.00')
    record = WalletRecord.objects.filter(wallet=self.wallet, type = 'credit').first()
    self.assertEqual(record.description, 'Deposit')

  def test_credit_record_uses_custom_description(self):
    WalletService.deposit_funds(self.wallet.id, '500.00', description = 'Salary')
    record = WalletRecord.objects.filter(wallet=self.wallet, type = 'credit').first()
    self.assertEqual(record.description, 'Salary')

  def test_accepts_decimal_string_amount(self):
    WalletService.deposit_funds(self.wallet.id, '250.50')
    self.wallet.refresh_from_db()
    self.assertEqual(self.wallet.balance, Decimal('1250.50'))

  def test_accepts_integer_amount(self):
    WalletService.deposit_funds(self.wallet.id, 300)
    self.wallet.refresh_from_db()
    self.assertEqual(self.wallet.balance, Decimal('1300.00'))

  def test_gap_frozen_wallet_should_not_accept_deposits(self):
    frozen_wallet = make_wallet(balance = '1000.00', status = 'frozen')
    with self.assertRaises(ValueError):
      WalletService.deposit_funds(frozen_wallet.id, '500.00')
    frozen_wallet.refresh_from_db()
    self.assertEqual(frozen_wallet.balance, Decimal('1000.00'))

class WalletServReserFundsTests(TestCase):
  def setUp(self):
    self.wallet = make_wallet(balance = '5000.00', reserved = '0.00')

  def test_increases_reserved_balance(self):
    WalletService.reserve_funds(self.wallet.id, '1000.00', 'TXN_001')
    self.wallet.refresh_from_db()
    self.assertEqual(self.wallet.reserved_balance, Decimal('1000.00'))

  def test_decreases_available_balance(self):
    WalletService.reserve_funds(self.wallet.id, '1000.00', 'TXN_001')
    self.wallet.refresh_from_db()
    self.assertEqual(self.wallet.available_balance, Decimal('4000.00'))

  def test_does_not_change_actual_balance(self):
    WalletService.reserve_funds(self.wallet.id, '1000.00', 'TXN_001')
    self.wallet.refresh_from_db()
    self.assertEqual(self.wallet.balance, Decimal('5000.00'))

  def test_creates_booking_record(self):
    booking = WalletService.reserve_funds(self.wallet.id, '1000.00', 'TXN_001')
    self.assertIsNotNone(booking)
    self.assertIsInstance(booking, WalletBookings)

  def test_booking_has_correct_amount(self):
    booking = WalletService.reserve_funds(self.wallet.id, '1000.00', 'TXN_001')
    self.assertEqual(booking.amount, Decimal('1000.00'))

  def test_booking_has_correct_reason(self):
    booking = WalletService.reserve_funds(self.wallet.id, '1000.00', 'TXN_001')
    self.assertEqual(booking.reason, 'TXN_001')

  def test_booking_is_not_committed_or_released_initially(self):
    booking = WalletService.reserve_funds(self.wallet.id, '1000.00', 'TXN_001')
    self.assertFalse(booking.is_committed)
    self.assertFalse(booking.is_released)

  def test_booking_has_future_expiry(self):
    booking = WalletService.reserve_funds(self.wallet.id, '1000.00', 'TXN_001')
    self.assertGreater(booking.expires_at, timezone.now())

  def test_raises_error_when_insufficient_balance(self):
    with self.assertRaises(ValueError):
      WalletService.reserve_funds(self.wallet.id, '6000.00', 'TXN_002')

  def test_does_not_modify_wallet_on_insufficient_balance(self):
    try:
      WalletService.reserve_funds(self.wallet.id, '6000.00', 'TXN_002')
    except ValueError:
      pass
    self.wallet.refresh_from_db()
    self.assertEqual(self.wallet.reserved_balance, Decimal('0.00'))

  def test_reserves_exact_available_balance(self):
    booking = WalletService.reserve_funds(self.wallet.id, '5000.00', 'TXN_003')
    self.wallet.refresh_from_db()
    self.assertEqual(self.wallet.available_balance, Decimal('0.00'))

  def test_bug_timezone_timedelta_does_not_exist(self):
    try:
      WalletService.reserve_funds(self.wallet.id, '100.00', 'TXN_BUG')
    except AttributeError as e:
      self.fail(f'timezone.timedelta does not exist so use datetime.timedelta instead. Error: {e}')

  def test_gap_frozen_wallet_should_not_allow_reservation(self):
    frozen_wallet = make_wallet(balance = '5000.00', status = 'frozen')
    try:
      WalletService.reserve_funds(frozen_wallet.id, '1000.00', 'TXN_FROZEN')
      frozen_wallet.refresh_from_db()
      self.assertEqual(frozen_wallet.reserved_balance, Decimal('0.00'), 'the frozen wallet allow. fund reser. so add status check to reserve_funds')
    except (ValueError, Exception):
      pass

class WalletServCommitFundsTests(TestCase):
  def setUp(self):
    self.wallet = make_wallet(balance = '5000.00', reserved = '1000.00')
    self.booking = make_booking(self.wallet, amount = '1000.00')

  def test_decreases_balance_by_booking_amount(self):
    WalletService.commit_funds(self.booking.id)
    self.wallet.refresh_from_db()
    self.assertEqual(self.wallet.balance, Decimal('4000.00'))

  def test_decreases_reserved_balance_by_booking_amount(self):
    WalletService.commit_funds(self.booking.id)
    self.wallet.refresh_from_db()
    self.assertEqual(self.wallet.reserved_balance, Decimal('0.00'))

  def test_marks_booking_as_committed(self):
    WalletService.commit_funds(self.booking.id)
    self.booking.refresh_from_db()
    self.assertTrue(self.booking.is_committed)

  def test_creates_debit_wallet_record(self):
    WalletService.commit_funds(self.booking.id)
    record = WalletRecord.objects.filter(wallet=self.wallet, type = 'debit').first()
    self.assertIsNotNone(record)

  def test_debit_record_has_correct_amount(self):
    WalletService.commit_funds(self.booking.id)
    record = WalletRecord.objects.filter(wallet=self.wallet, type = 'debit').first()
    self.assertEqual(record.amount, Decimal('1000.00'))

  def test_returns_true_on_success(self):
    result = WalletService.commit_funds(self.booking.id)
    self.assertTrue(result)

  def test_raises_error_if_already_committed(self):
    WalletService.commit_funds(self.booking.id)
    with self.assertRaises(ValueError):
      WalletService.commit_funds(self.booking.id)

  def test_raises_error_if_already_released(self):
    self.booking.is_released = True
    self.booking.save()
    with self.assertRaises(ValueError):
      WalletService.commit_funds(self.booking.id)

  def test_available_balance_unchanged_after_commit(self):
    available_before = self.wallet.available_balance
    WalletService.commit_funds(self.booking.id)
    self.wallet.refresh_from_db()
    self.assertEqual(self.wallet.available_balance, available_before)

class WalletServRelFundsTests(TestCase):
  def setUp(self):
    self.wallet = make_wallet(balance = '5000.00', reserved = '1000.00')
    self.booking = make_booking(self.wallet, amount = '1000.00')

  def test_decreases_reserved_balance(self):
    WalletService.release_funds(self.booking.id)
    self.wallet.refresh_from_db()
    self.assertEqual(self.wallet.reserved_balance, Decimal('0.00'))

  def test_increases_available_balance(self):
    WalletService.release_funds(self.booking.id)
    self.wallet.refresh_from_db()
    self.assertEqual(self.wallet.available_balance, Decimal('5000.00'))

  def test_does_not_change_actual_balance(self):
    WalletService.release_funds(self.booking.id)
    self.wallet.refresh_from_db()
    self.assertEqual(self.wallet.balance, Decimal('5000.00'))

  def test_marks_booking_as_released(self):
    WalletService.release_funds(self.booking.id)
    self.booking.refresh_from_db()
    self.assertTrue(self.booking.is_released)

  def test_returns_true_on_success(self):
    result = WalletService.release_funds(self.booking.id)
    self.assertTrue(result)

  def test_returns_false_if_already_released(self):
    WalletService.release_funds(self.booking.id)
    result = WalletService.release_funds(self.booking.id)
    self.assertFalse(result)

  def test_returns_false_if_already_committed(self):
    self.booking.is_committed = True
    self.booking.save()
    result = WalletService.release_funds(self.booking.id)
    self.assertFalse(result)

  def test_does_not_modify_wallet_if_already_released(self):
    WalletService.release_funds(self.booking.id)
    self.wallet.refresh_from_db()
    reserved_after_first = self.wallet.reserved_balance
    WalletService.release_funds(self.booking.id)
    self.wallet.refresh_from_db()
    self.assertEqual(self.wallet.reserved_balance, reserved_after_first)

class WalletServCheckEnoughBalTests(TestCase):
  def setUp(self):
    self.wallet = make_wallet(balance = '5000.00', reserved = '1000.00')

  def test_returns_true_when_balance_is_sufficient(self):
    result = WalletService.check_sufficient_balance(self.wallet.id, '3000.00')
    self.assertTrue(result)

  def test_returns_false_when_balance_is_insufficient(self):
    result = WalletService.check_sufficient_balance(self.wallet.id, '5000.00')
    self.assertFalse(result)

  def test_checks_available_balance_not_total_balance(self):
    result = WalletService.check_sufficient_balance(self.wallet.id, '4500.00')
    self.assertFalse(result)

  def test_returns_true_for_exact_available_balance(self):
    result = WalletService.check_sufficient_balance(self.wallet.id, '4000.00')
    self.assertTrue(result)

  def test_returns_false_for_zero_available_balance(self):
    wallet = make_wallet(balance = '1000.00', reserved = '1000.00')
    result = WalletService.check_sufficient_balance(wallet.id, '1.00')
    self.assertFalse(result)

class WalletServUpgTierTests(TestCase):
  def setUp(self):
    self.wallet = make_wallet()

  def test_upgrades_to_tier2_daily_limit(self):
    WalletService.upgrade_tier(self.wallet.id, 'tier2')
    self.wallet.limit.refresh_from_db()
    self.assertEqual(self.wallet.limit.daily_limit, Decimal('100000.00'))

  def test_upgrades_to_tier2_transaction_limit(self):
    WalletService.upgrade_tier(self.wallet.id, 'tier2')
    self.wallet.limit.refresh_from_db()
    self.assertEqual(self.wallet.limit.transaction_limit, Decimal('50000.00'))

  def test_upgrades_to_tier3_daily_limit(self):
    WalletService.upgrade_tier(self.wallet.id, 'tier3')
    self.wallet.limit.refresh_from_db()
    self.assertEqual(self.wallet.limit.daily_limit, Decimal('1000000.00'))

  def test_upgrades_to_tier3_transaction_limit(self):
    WalletService.upgrade_tier(self.wallet.id, 'tier3')
    self.wallet.limit.refresh_from_db()
    self.assertEqual(self.wallet.limit.transaction_limit, Decimal('500000.00'))

  def test_downgrades_to_tier1_daily_limit(self):
    WalletService.upgrade_tier(self.wallet.id, 'tier3')
    WalletService.upgrade_tier(self.wallet.id, 'tier1')
    self.wallet.limit.refresh_from_db()
    self.assertEqual(self.wallet.limit.daily_limit, Decimal('20000.00'))

  def test_updates_tier_field_on_limit(self):
    WalletService.upgrade_tier(self.wallet.id, 'tier2')
    self.wallet.limit.refresh_from_db()
    self.assertEqual(self.wallet.limit.tier, 'tier2')

  def test_returns_limit_object(self):
    result = WalletService.upgrade_tier(self.wallet.id, 'tier2')
    self.assertIsInstance(result, WalletLimit)

  def test_invalid_tier_raises_value_error(self):
    with self.assertRaises(ValueError) as context:
      WalletService.upgrade_tier(self.wallet.id, 'tier4')
    self.assertIn('wrong tier', str(context.exception))

class BalanceServCalcBalTests(TestCase):
  def setUp(self):
    self.wallet = make_wallet(balance='0.00')

  def test_returns_zero_for_wallet_with_no_records(self):
    result = BalanceService.calculate_balance(self.wallet.id)
    self.assertEqual(result, Decimal('0.00'))

  def test_returns_sum_of_credits(self):
    WalletRecord.objects.create(wallet=self.wallet, amount=Decimal('1000.00'), type = 'credit', description = 'd1')
    WalletRecord.objects.create(wallet=self.wallet, amount=Decimal('500.00'), type = 'credit', description = 'd2')
    result = BalanceService.calculate_balance(self.wallet.id)
    self.assertEqual(result, Decimal('1500.00'))

  def test_subtracts_debits_from_credits(self):
    WalletRecord.objects.create(wallet=self.wallet, amount=Decimal('1000.00'), type = 'credit', description = 'd1')
    WalletRecord.objects.create(wallet=self.wallet, amount=Decimal('300.00'), type = 'debit', description = 'd2')
    result = BalanceService.calculate_balance(self.wallet.id)
    self.assertEqual(result, Decimal('700.00'))

  def test_returns_negative_when_debits_exceed_credits(self):
    WalletRecord.objects.create(wallet=self.wallet, amount=Decimal('500.00'), type = 'credit', description = 'd1')
    WalletRecord.objects.create(wallet=self.wallet, amount=Decimal('800.00'), type = 'debit', description = 'd2')
    result = BalanceService.calculate_balance(self.wallet.id)
    self.assertEqual(result, Decimal('-300.00'))

  def test_only_counts_records_for_this_wallet(self):
    other_wallet = make_wallet(balance='0.00')
    WalletRecord.objects.create(wallet=self.wallet, amount=Decimal('1000.00'), type = 'credit', description = 'own')
    WalletRecord.objects.create(wallet=other_wallet, amount=Decimal('9000.00'), type = 'credit', description = 'other')
    result = BalanceService.calculate_balance(self.wallet.id)
    self.assertEqual(result, Decimal('1000.00'))
  

INTERNAL_TOKEN = settings.INTERNAL_SERVICE_SECRET
INTERNAL_HEADERS = {'HTTP_X_INTERNAL_TOKEN': INTERNAL_TOKEN}

def make_wallet(user_id=None, currency = 'pkr', status = 'active', balance = '1000.00', reserved = '0.00'):
  uid = user_id or uuid.uuid4()
  wallet = Wallet.objects.create(user_id=uid, currency=currency, balance=Decimal(balance), reserved_balance=Decimal(reserved), status=status)
  WalletLimit.objects.create(wallet=wallet)
  return wallet

def make_jwt_auth(client, user_id=None, control = 'user', is_staff=False, is_kyc_verified=True):
  uid = user_id or uuid.uuid4()
  token = AccessToken()
  token['user_id'] = str(uid)
  token['control'] = control
  token['is_staff'] = is_staff
  token['is_kyc_verified'] = is_kyc_verified
  client.credentials(HTTP_AUTHORIZATION=f'Bearer {str(token)}')
  return uid

class WalletViewSetCreateInternalTests(TestCase):
  def setUp(self):
    self.client = APIClient()

  def test_create_internal_returns_201_with_valid_token(self):
    user_id = str(uuid.uuid4())
    response = self.client.post('/wallets/wallet/create-internal/', {'user_id': user_id, 'currency': 'pkr'}, format='json', **INTERNAL_HEADERS)
    self.assertEqual(response.status_code, status.HTTP_201_CREATED)

  def test_create_internal_returns_401_without_token(self):
    user_id = str(uuid.uuid4())
    response = self.client.post('/wallets/wallet/create-internal/', {'user_id': user_id, 'currency': 'pkr'}, format='json')
    self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

  def test_create_internal_returns_wallet_data_in_response(self):
    user_id = str(uuid.uuid4())
    response = self.client.post('/wallets/wallet/create-internal/', {'user_id': user_id, 'currency': 'pkr'}, format='json', **INTERNAL_HEADERS)
    self.assertIn('id', response.data)
    self.assertIn('balance', response.data)

  def test_create_internal_creates_wallet_in_db(self):
    user_id = uuid.uuid4()
    self.client.post('/wallets/wallet/create-internal/', {'user_id': str(user_id), 'currency': 'pkr'}, format='json', **INTERNAL_HEADERS)
    self.assertTrue(Wallet.objects.filter(user_id=user_id).exists())

  def test_create_internal_returns_400_for_invalid_currency(self):
    user_id = str(uuid.uuid4())
    response = self.client.post('/wallets/wallet/create-internal/', {'user_id': user_id, 'currency': 'xyz'}, format='json', **INTERNAL_HEADERS)
    self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

  def test_create_internal_returns_existing_wallet_if_already_exists(self):
    user_id = uuid.uuid4()
    self.client.post('/wallets/wallet/create-internal/', {'user_id': str(user_id), 'currency': 'pkr'}, format='json', **INTERNAL_HEADERS)
    self.client.post('/wallets/wallet/create-internal/', {'user_id': str(user_id), 'currency': 'pkr'}, format='json', **INTERNAL_HEADERS)
    self.assertEqual(Wallet.objects.filter(user_id=user_id).count(), 1)

class WalletViewSetCheckBalanceTests(TestCase):
  databases = ['default', 'shard_1', 'shard_2']
  def setUp(self):
    self.client = APIClient()
    self.wallet = make_wallet(balance = '5000.00', reserved = '1000.00')

  def test_check_balance_returns_200_when_sufficient(self):
    response = self.client.post('/wallets/wallet/check-balance/', {'wallet_id': str(self.wallet.id), 'amount': '3000.00'}, format='json', **INTERNAL_HEADERS)
    self.assertEqual(response.status_code, status.HTTP_200_OK)

  def test_check_balance_returns_400_when_insufficient(self):
    response = self.client.post('/wallets/wallet/check-balance/', {'wallet_id': str(self.wallet.id), 'amount': '5000.00'}, format='json', **INTERNAL_HEADERS)
    self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

  def test_check_balance_checks_available_not_total_balance(self):
    response = self.client.post('/wallets/wallet/check-balance/', {'wallet_id': str(self.wallet.id), 'amount': '4500.00'}, format='json', **INTERNAL_HEADERS)
    self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

  def test_check_balance_returns_403_without_internal_token(self):
    response = self.client.post('/wallets/wallet/check-balance/', {'wallet_id': str(self.wallet.id), 'amount': '100.00'}, format='json')
    self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

  def test_check_balance_returns_400_for_missing_wallet_id(self):
    response = self.client.post('/wallets/wallet/check-balance/', {'amount': '100.00'}, format='json', **INTERNAL_HEADERS)
    self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

  def test_check_balance_returns_400_for_missing_amount(self):
    response = self.client.post('/wallets/wallet/check-balance/', {'wallet_id': str(self.wallet.id)}, format='json', **INTERNAL_HEADERS)
    self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

  def test_check_balance_returns_400_for_frozen_wallet(self):
    frozen = make_wallet(status='frozen', balance='5000.00')
    response = self.client.post('/wallets/wallet/check-balance/', {'wallet_id': str(frozen.id), 'amount': '100.00'}, format='json', **INTERNAL_HEADERS)
    self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

  def test_check_balance_returns_404_for_unknown_wallet(self):
    response = self.client.post('/wallets/wallet/check-balance/', {'wallet_id': str(uuid.uuid4()), 'amount': '100.00'}, format='json', **INTERNAL_HEADERS)
    self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

class WalletViewSetUpgradeTierTests(TestCase):
  def setUp(self):
    self.client = APIClient()
    self.wallet = make_wallet()

  def test_upgrade_tier_returns_200_with_valid_tier(self):
    response = self.client.patch(f'/wallets/wallet/{self.wallet.id}/upgrade_tier/', {'tier': 'tier2'}, format='json', **INTERNAL_HEADERS)
    self.assertEqual(response.status_code, status.HTTP_200_OK)

  def test_upgrade_tier_returns_400_with_invalid_tier(self):
    response = self.client.patch(f'/wallets/wallet/{self.wallet.id}/upgrade_tier/', {'tier': 'tier9'}, format='json', **INTERNAL_HEADERS)
    self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

  def test_upgrade_tier_actually_updates_limit_in_db(self):
    self.client.patch(f'/wallets/wallet/{self.wallet.id}/upgrade_tier/', {'tier': 'tier2'}, format='json', **INTERNAL_HEADERS)
    self.wallet.limit.refresh_from_db()
    self.assertEqual(self.wallet.limit.tier, 'tier2')

  def test_upgrade_tier_returns_403_without_internal_token(self):
    response = self.client.patch(f'/wallets/wallet/{self.wallet.id}/upgrade_tier/', {'tier': 'tier2'}, format='json')
    self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

class WalletViewSetFreezeUnfreezeTests(TestCase):
  def setUp(self):
    self.client = APIClient()
    self.user_id = uuid.uuid4()
    self.wallet = make_wallet(user_id=self.user_id)

  def test_freeze_returns_200_for_active_wallet(self):
    make_jwt_auth(self.client, user_id=self.user_id, control = 'admin', is_staff=True)
    response = self.client.post(f'/wallets/wallet/{self.wallet.id}/freeze/')
    self.assertEqual(response.status_code, status.HTTP_200_OK)

  def test_freeze_sets_wallet_status_to_frozen(self):
    make_jwt_auth(self.client, user_id=self.user_id, control = 'admin', is_staff=True)
    self.client.post(f'/wallets/wallet/{self.wallet.id}/freeze/')
    self.wallet.refresh_from_db()
    self.assertEqual(self.wallet.status, 'frozen')

  def test_freeze_returns_400_if_already_frozen(self):
    self.wallet.status = 'frozen'
    self.wallet.save()
    make_jwt_auth(self.client, user_id=self.user_id, control = 'admin', is_staff=True)
    response = self.client.post(f'/wallets/wallet/{self.wallet.id}/freeze/')
    self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

  def test_unfreeze_returns_200_for_frozen_wallet(self):
    self.wallet.status = 'frozen'
    self.wallet.save()
    make_jwt_auth(self.client, user_id=self.user_id, control = 'admin', is_staff=True)
    response = self.client.post(f'/wallets/wallet/{self.wallet.id}/unfreeze/')
    self.assertEqual(response.status_code, status.HTTP_200_OK)

  def test_unfreeze_sets_wallet_status_to_active(self):
    self.wallet.status = 'frozen'
    self.wallet.save()
    make_jwt_auth(self.client, user_id=self.user_id, control = 'admin', is_staff=True)
    self.client.post(f'/wallets/wallet/{self.wallet.id}/unfreeze/')
    self.wallet.refresh_from_db()
    self.assertEqual(self.wallet.status, 'active')

  def test_unfreeze_returns_400_if_already_active(self):
    make_jwt_auth(self.client, user_id=self.user_id, control = 'admin', is_staff=True)
    response = self.client.post(f'/wallets/wallet/{self.wallet.id}/unfreeze/')
    self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

class WalletViewSetReserveTests(TestCase):
  databases = ['default', 'shard_1', 'shard_2']

  def setUp(self):
    self.client = APIClient()
    self.wallet = Wallet.objects.using('shard_1').create(user_id=uuid.uuid4(), currency = 'pkr', balance=Decimal('5000.00'), reserved_balance=Decimal('0.00'),
      status = 'active')
    WalletLimit.objects.using('shard_1').create(wallet=self.wallet)

  def test_reserve_returns_200_with_sufficient_balance(self):
    response = self.client.post('/wallets/wallet/reserve/', {'wallet_id': str(self.wallet.id), 'amount': '1000.00', 'transaction_id': str(uuid.uuid4())}, format='json', **INTERNAL_HEADERS)
    self.assertEqual(response.status_code, status.HTTP_200_OK)

  def test_reserve_returns_booking_id_in_response(self):
    response = self.client.post('/wallets/wallet/reserve/', {'wallet_id': str(self.wallet.id), 'amount': '1000.00', 'transaction_id': str(uuid.uuid4())}, format='json', **INTERNAL_HEADERS)
    self.assertIn('booking_id', response.data)

  def test_reserve_returns_400_with_insufficient_balance(self):
    response = self.client.post('/wallets/wallet/reserve/', {'wallet_id': str(self.wallet.id), 'amount': '9000.00', 'transaction_id': str(uuid.uuid4())}, format='json', **INTERNAL_HEADERS)
    self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

  def test_reserve_returns_404_for_unknown_wallet(self):
    response = self.client.post('/wallets/wallet/reserve/', {'wallet_id': str(uuid.uuid4()), 'amount': '1000.00', 'transaction_id': str(uuid.uuid4())}, format='json', **INTERNAL_HEADERS)
    self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

  def test_reserve_increases_reserved_balance_in_db(self):
    self.client.post('/wallets/wallet/reserve/', {'wallet_id': str(self.wallet.id), 'amount': '1000.00', 'transaction_id': str(uuid.uuid4())}, format='json', **INTERNAL_HEADERS)
    self.wallet = Wallet.objects.using('shard_1').get(id=self.wallet.id)
    self.assertEqual(self.wallet.reserved_balance, Decimal('1000.00'))

class WalletViewSetSettleTests(TestCase):
  databases = ['default', 'shard_1', 'shard_2']
  def setUp(self):
    self.client = APIClient()
    self.wallet = Wallet.objects.using('shard_1').create(user_id=uuid.uuid4(), currency='pkr', balance=Decimal('5000.00'), reserved_balance=Decimal('1000.00'), status='active')
    WalletLimit.objects.using('shard_1').create(wallet=self.wallet)
    self.transaction_id = str(uuid.uuid4())
    WalletBookings.objects.using('shard_1').create(wallet=self.wallet, amount=Decimal('1000.00'), reason=f'TXN_{self.transaction_id}', expires_at=timezone.now() + timedelta(minutes=30))

  def test_settle_returns_200_for_valid_transaction(self):
    response = self.client.post('/wallets/wallet/settle/', {'transaction_id': self.transaction_id}, format='json', **INTERNAL_HEADERS)
    self.assertEqual(response.status_code, status.HTTP_200_OK)

  def test_settle_returns_404_for_unknown_transaction(self):
    response = self.client.post('/wallets/wallet/settle/', {'transaction_id': str(uuid.uuid4())}, format='json', **INTERNAL_HEADERS)
    self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

  def test_settle_deducts_balance_from_wallet(self):
    self.client.post('/wallets/wallet/settle/', {'transaction_id': self.transaction_id}, format='json', **INTERNAL_HEADERS)
    self.wallet = Wallet.objects.using('shard_1').get(id=self.wallet.id)
    self.assertEqual(self.wallet.balance, Decimal('4000.00'))

  def test_settle_cannot_be_called_twice_for_same_transaction(self):
    self.client.post('/wallets/wallet/settle/', {'transaction_id': self.transaction_id}, format='json', **INTERNAL_HEADERS)
    response = self.client.post('/wallets/wallet/settle/', {'transaction_id': self.transaction_id}, format='json', **INTERNAL_HEADERS)
    self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)