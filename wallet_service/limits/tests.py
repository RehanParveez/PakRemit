from wallets.models import Wallet, WalletLimit, WalletRecord
import uuid
from decimal import Decimal
from django.test import TestCase
from limits.services import LimitCheckService, FraudDetectionService
from limits.models import DailySpending, MonthlySpending, FraudFlag
from django.utils import timezone
from datetime import timedelta
from unittest.mock import patch
from rest_framework_simplejwt.tokens import AccessToken
from rest_framework.test import APIClient
from rest_framework import status

def make_wallet(balance='5000.00'):
  wallet = Wallet.objects.create(user_id=uuid.uuid4(), currency = 'pkr', balance=Decimal(balance), reserved_balance=Decimal('0.00'), status = 'active')
  WalletLimit.objects.create(wallet=wallet, daily_limit=Decimal('20000.00'), monthly_limit=Decimal('5000000.00'), transaction_limit=Decimal('10000.00'))
  return wallet

class LimitCheckServiceTests(TestCase):
  def setUp(self):
    self.wallet = make_wallet()

  def test_check_transaction_limit_returns_true_when_under_limit(self):
    result = LimitCheckService.check_transaction_limit(self.wallet, '5000.00')
    self.assertTrue(result)

  def test_check_transaction_limit_returns_false_when_over_limit(self):
    result = LimitCheckService.check_transaction_limit(self.wallet, '15000.00')
    self.assertFalse(result)

  def test_check_transaction_limit_returns_true_for_exact_limit(self):
    result = LimitCheckService.check_transaction_limit(self.wallet, '10000.00')
    self.assertTrue(result)

  def test_check_daily_limit_returns_true_when_no_spending_yet(self):
    result = LimitCheckService.check_daily_limit(self.wallet, '5000.00')
    self.assertTrue(result)

  def test_check_daily_limit_returns_false_when_limit_exceeded(self):
    DailySpending.objects.create(wallet=self.wallet, date=timezone.now().date(), total_spent=Decimal('18000.00'))
    result = LimitCheckService.check_daily_limit(self.wallet, '5000.00')
    self.assertFalse(result)

  def test_check_daily_limit_creates_spending_record_if_not_exists(self):
    LimitCheckService.check_daily_limit(self.wallet, '1000.00')
    self.assertTrue(DailySpending.objects.filter(wallet=self.wallet, date=timezone.now().date()).exists())

  def test_check_monthly_limit_returns_true_when_no_spending_yet(self):
    result = LimitCheckService.check_monthly_limit(self.wallet, '5000.00')
    self.assertTrue(result)

  def test_check_monthly_limit_returns_false_when_limit_exceeded(self):
    now = timezone.now()
    MonthlySpending.objects.create(wallet=self.wallet, year=now.year, month=now.month, total_spent=Decimal('4999000.00'))
    result = LimitCheckService.check_monthly_limit(self.wallet, '5000.00')
    self.assertFalse(result)

  def test_check_all_limits_returns_true_when_all_pass(self):
    passed, message = LimitCheckService.check_all_limits(self.wallet, '1000.00')
    self.assertTrue(passed)

  def test_check_all_limits_fails_on_transaction_limit(self):
    passed, message = LimitCheckService.check_all_limits(self.wallet, '15000.00')
    self.assertFalse(passed)

  def test_check_all_limits_fails_on_daily_limit(self):
    DailySpending.objects.create(wallet=self.wallet, date=timezone.now().date(), total_spent=Decimal('19000.00'))
    passed, message = LimitCheckService.check_all_limits(self.wallet, '5000.00')
    self.assertFalse(passed)

  def test_check_all_limits_fails_on_monthly_limit(self):
    now = timezone.now()
    MonthlySpending.objects.create(wallet=self.wallet, year=now.year, month=now.month, total_spent=Decimal('4999000.00'))
    passed, message = LimitCheckService.check_all_limits(self.wallet, '5000.00')
    self.assertFalse(passed)

  def test_update_spending_totals_creates_daily_record(self):
    LimitCheckService.update_spending_totals(self.wallet, '1000.00')
    self.assertTrue(DailySpending.objects.filter(wallet=self.wallet, date=timezone.now().date()).exists())

  def test_update_spending_totals_creates_monthly_record(self):
    now = timezone.now()
    LimitCheckService.update_spending_totals(self.wallet, '1000.00')
    self.assertTrue(MonthlySpending.objects.filter(wallet=self.wallet, year=now.year, month=now.month).exists())

  def test_update_spending_totals_accumulates_on_multiple_calls(self):
    LimitCheckService.update_spending_totals(self.wallet, '1000.00')
    LimitCheckService.update_spending_totals(self.wallet, '2000.00')
    spending = DailySpending.objects.get(wallet=self.wallet, date=timezone.now().date())
    self.assertEqual(spending.total_spent, Decimal('3000.00'))

  def test_update_spending_totals_increments_transaction_count(self):
    LimitCheckService.update_spending_totals(self.wallet, '1000.00')
    LimitCheckService.update_spending_totals(self.wallet, '1000.00')
    spending = DailySpending.objects.get(wallet=self.wallet, date=timezone.now().date())
    self.assertEqual(spending.transaction_count, 2)

  def test_gap_check_daily_limit_does_not_count_previous_day_spending(self):
    yesterday = timezone.now().date() - timedelta(days=1)
    DailySpending.objects.create(wallet=self.wallet, date=yesterday, total_spent=Decimal('19000.00'))
    result = LimitCheckService.check_daily_limit(self.wallet, '5000.00')
    self.assertTrue(result)

class FraudDetectionServiceTests(TestCase):
  def setUp(self):
    self.wallet = make_wallet()

  def test_detect_rapid_transactions_returns_false_when_under_threshold(self):
    for _ in range(5):
      WalletRecord.objects.create(wallet=self.wallet, amount=Decimal('100.00'), type = 'debit', description = 'check')
    result = FraudDetectionService.detect_rapid_transactions(self.wallet)
    self.assertFalse(result)

  def test_detect_rapid_transactions_returns_true_when_over_threshold(self):
    for _ in range(11):
      WalletRecord.objects.create(wallet=self.wallet, amount=Decimal('100.00'), type = 'debit', description = 'check')
    result = FraudDetectionService.detect_rapid_transactions(self.wallet)
    self.assertTrue(result)

  def test_detect_rapid_transactions_creates_fraud_flag(self):
    for _ in range(11):
      WalletRecord.objects.create(wallet=self.wallet, amount=Decimal('100.00'), type = 'debit', description = 'check')
    FraudDetectionService.detect_rapid_transactions(self.wallet)
    self.assertTrue(FraudFlag.objects.filter(wallet=self.wallet, reason = 'rapid').exists())

  def test_detect_rapid_transactions_ignores_old_records(self):
    for _ in range(11):
      record = WalletRecord.objects.create(wallet=self.wallet, amount=Decimal('100.00'), type = 'debit', description = 'old')
      WalletRecord.objects.filter(pk=record.pk).update(created_at=timezone.now() - timedelta(minutes=10))
    result = FraudDetectionService.detect_rapid_transactions(self.wallet)
    self.assertFalse(result)

  def test_detect_unusual_amount_returns_false_when_no_history(self):
    result = FraudDetectionService.detect_unusual_amount(self.wallet, '5000.00')
    self.assertFalse(result)

  def test_detect_unusual_amount_returns_true_when_5x_average(self):
    for _ in range(5):
      WalletRecord.objects.create(wallet=self.wallet, amount=Decimal('100.00'), type = 'debit', description = 'normal')
    result = FraudDetectionService.detect_unusual_amount(self.wallet, '600.00')
    self.assertTrue(result)

  def test_detect_unusual_amount_creates_fraud_flag(self):
    for _ in range(5):
      WalletRecord.objects.create(wallet=self.wallet, amount=Decimal('100.00'), type = 'debit', description = 'normal')
    FraudDetectionService.detect_unusual_amount(self.wallet, '600.00')
    self.assertTrue(FraudFlag.objects.filter(wallet=self.wallet, reason = 'large').exists())

  def test_detect_unusual_amount_returns_false_when_under_5x_average(self):
    for _ in range(5):
      WalletRecord.objects.create(wallet=self.wallet, amount=Decimal('100.00'), type = 'debit', description = 'normal')
    result = FraudDetectionService.detect_unusual_amount(self.wallet, '400.00')
    self.assertFalse(result)

  def test_detect_unusual_time_creates_fraud_flag_during_late_hours(self):
    with patch('django.utils.timezone.now') as mock_now:
      mock_now.return_value = timezone.make_aware(timezone.datetime(2026, 1, 1, 3, 0, 0))
      FraudDetectionService.detect_unusual_time(self.wallet)
    self.assertTrue(FraudFlag.objects.filter(wallet=self.wallet, reason='unusual').exists())

  def test_gap_fraud_flag_is_unresolved_by_default(self):
    for _ in range(11):
      WalletRecord.objects.create(wallet=self.wallet, amount=Decimal('100.00'), type = 'debit', description = 'check')
    FraudDetectionService.detect_rapid_transactions(self.wallet)
    flag = FraudFlag.objects.get(wallet=self.wallet, reason = 'rapid')
    self.assertFalse(flag.is_resolved)
    self.assertIsNone(flag.resolved_at)

  def test_gap_update_spending_does_not_check_limits(self):
    self.wallet.limit.daily_limit = Decimal('100.00')
    self.wallet.limit.save()
    try:
      LimitCheckService.update_spending_totals(self.wallet, '5000.00')
    except Exception:
      self.fail('the update_spending_totals should not enforce limits itself')
      
def make_wallet(user_id=None):
  uid = user_id or uuid.uuid4()
  wallet = Wallet.objects.create(user_id=uid, currency = 'pkr', balance=Decimal('5000.00'), reserved_balance=Decimal('0.00'), status = 'active')
  WalletLimit.objects.create(wallet=wallet)
  return wallet

def make_auth(client, user_id=None, control = 'user', is_staff=False, is_kyc_verified=True):
  uid = user_id or uuid.uuid4()
  token = AccessToken()
  token['user_id'] = str(uid)
  token['control'] = control
  token['is_staff'] = is_staff
  token['is_kyc_verified'] = is_kyc_verified
  client.credentials(HTTP_AUTHORIZATION=f'Bearer {str(token)}')
  return uid

class SpendingViewSetTests(TestCase):
  def setUp(self):
    self.client = APIClient()
    self.user_id = uuid.uuid4()
    self.wallet = make_wallet(user_id=self.user_id)
    DailySpending.objects.create(wallet=self.wallet, date=timezone.now().date(), total_spent=Decimal('1000.00'))

  def test_list_returns_200_for_authenticated_user(self):
    make_auth(self.client, user_id=self.user_id)
    response = self.client.get('/limits/spending/')
    self.assertEqual(response.status_code, status.HTTP_200_OK)

  def test_list_returns_401_for_unauthenticated(self):
    response = self.client.get('/limits/spending/')
    self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

  def test_user_only_sees_own_spending(self):
    other_wallet = make_wallet()
    DailySpending.objects.create(wallet=other_wallet, date=timezone.now().date(), total_spent=Decimal('500.00'))
    make_auth(self.client, user_id=self.user_id)
    response = self.client.get('/limits/spending/')
    for item in response.data:
      self.assertEqual(str(item['wallet']), str(self.wallet.id))

  def test_admin_sees_all_spending(self):
    other_wallet = make_wallet()
    DailySpending.objects.create(wallet=other_wallet, date=timezone.now().date(), total_spent=Decimal('500.00'))
    make_auth(self.client, control='admin', is_staff=True)
    response = self.client.get('/limits/spending/')
    self.assertGreaterEqual(len(response.data), 2)

  def test_gap_spending_viewset_uses_wrong_permission_class_name(self):
    make_auth(self.client, user_id=self.user_id, is_kyc_verified=False)
    response = self.client.get('/limits/spending/')
    self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN,
      'SpendingViewSet uses permission_class instead of permission_classes — unverified user should be denied but is not')

  def test_monthly_summary_returns_200(self):
    now = timezone.now()
    MonthlySpending.objects.create(wallet=self.wallet, year=now.year, month=now.month, total_spent=Decimal('3000.00'))
    make_auth(self.client, user_id=self.user_id)
    response = self.client.get('/limits/spending/monthly_summary/')
    self.assertEqual(response.status_code, status.HTTP_200_OK)

  def test_monthly_summary_user_only_sees_own_data(self):
    other_wallet = make_wallet()
    now = timezone.now()
    MonthlySpending.objects.create(wallet=self.wallet, year=now.year, month=now.month, total_spent=Decimal('3000.00'))
    MonthlySpending.objects.create(wallet=other_wallet, year=now.year, month=now.month, total_spent=Decimal('1000.00'))
    make_auth(self.client, user_id=self.user_id)
    response = self.client.get('/limits/spending/monthly_summary/')
    for item in response.data:
      self.assertEqual(str(item['wallet']), str(self.wallet.id))

class FraudFlagViewSetTests(TestCase):
  def setUp(self):
    self.client = APIClient()
    self.user_id = uuid.uuid4()
    self.wallet = make_wallet(user_id=self.user_id)
    self.flag = FraudFlag.objects.create(wallet=self.wallet, reason = 'rapid', metadata={'count': 11})

  def test_list_returns_200_for_authenticated_user(self):
    make_auth(self.client, user_id=self.user_id)
    response = self.client.get('/limits/fraudflags/')
    self.assertEqual(response.status_code, status.HTTP_200_OK)

  def test_list_returns_401_for_unauthenticated(self):
    response = self.client.get('/limits/fraudflags/')
    self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

  def test_user_only_sees_own_fraud_flags(self):
    other_wallet = make_wallet()
    FraudFlag.objects.create(wallet=other_wallet, reason = 'large', metadata={})
    make_auth(self.client, user_id=self.user_id)
    response = self.client.get('/limits/fraudflags/')
    self.assertEqual(len(response.data), 1)

  def test_admin_sees_all_fraud_flags(self):
    other_wallet = make_wallet()
    FraudFlag.objects.create(wallet=other_wallet, reason = 'large', metadata={})
    make_auth(self.client, control = 'admin', is_staff=True)
    response = self.client.get('/limits/fraudflags/')
    self.assertGreaterEqual(len(response.data), 2)

  def test_resolve_returns_200_for_admin(self):
    make_auth(self.client, control = 'admin', is_staff=True)
    response = self.client.post(f'/limits/fraudflags/{self.flag.id}/resolve/', {'notes': 'false positive'}, format='json')
    self.assertEqual(response.status_code, status.HTTP_200_OK)

  def test_resolve_returns_403_for_regular_user(self):
    make_auth(self.client, user_id=self.user_id)
    response = self.client.post(f'/limits/fraudflags/{self.flag.id}/resolve/', {'notes': 'false positive'}, format='json')
    self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

  def test_resolve_marks_flag_as_resolved_in_db(self):
    make_auth(self.client, control = 'admin', is_staff=True)
    self.client.post(f'/limits/fraudflags/{self.flag.id}/resolve/', {'notes': 'false positive'}, format='json')
    self.flag.refresh_from_db()
    self.assertTrue(self.flag.is_resolved)

  def test_resolve_sets_resolved_at_timestamp(self):
    make_auth(self.client, control = 'admin', is_staff=True)
    self.client.post(f'/limits/fraudflags/{self.flag.id}/resolve/', {'notes': 'false positive'}, format='json')
    self.flag.refresh_from_db()
    self.assertIsNotNone(self.flag.resolved_at)

  def test_resolve_returns_400_if_already_resolved(self):
    self.flag.is_resolved = True
    self.flag.save()
    make_auth(self.client, control = 'admin', is_staff=True)
    response = self.client.post(f'/limits/fraudflags/{self.flag.id}/resolve/', {'notes': 'again'}, format='json')
    self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

  def test_resolve_returns_400_without_notes(self):
    make_auth(self.client, control = 'admin', is_staff=True)
    response = self.client.post(f'/limits/fraudflags/{self.flag.id}/resolve/', {}, format='json')
    self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

  def test_resolve_stores_resolution_notes_in_metadata(self):
    make_auth(self.client, control = 'admin', is_staff=True)
    self.client.post(f'/limits/fraudflags/{self.flag.id}/resolve/', {'notes': 'confirmed false positive'}, format='json')
    self.flag.refresh_from_db()
    self.assertEqual(self.flag.metadata['resolution_notes'], 'confirmed false positive')