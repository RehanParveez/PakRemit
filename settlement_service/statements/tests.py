from django.test import TestCase, TransactionTestCase
from statements.models import BankStatement, BankTransaction, SettlementMatch, SettlementDifference
from django.utils import timezone
from decimal import Decimal
from unittest.mock import patch
from statements.services import SettlementService
import uuid
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from django.core.files.uploadedfile import SimpleUploadedFile

class SettlementMatEngineTests(TestCase):
  def setUp(self):
    self.statement = BankStatement.objects.create(bank_name = 'hbl', account_number = '235678903467', statement_date=timezone.now().date(), opening_balance=Decimal('100000.00'),
      closing_balance=Decimal('200000.00'), status = 'uploaded')

  @patch('statements.services.TransactionServiceClient.get_transaction')
  def test_matching_engine_fails_to_validate_against_internal_db(self, mock_get_transaction):
    mock_get_transaction.return_value = None
    fake_ref_uuid = str(uuid.uuid4())
    bank_txn = BankTransaction.objects.create(statement=self.statement, transaction_date=timezone.now().date(), amount=Decimal('5000.00'),
      description = 'FT to Rehan', reference_number=fake_ref_uuid, transaction_type = 'credit')
    SettlementService.settlement_statement(self.statement.id)
    match_record = SettlementMatch.objects.get(bank_transaction=bank_txn)
    self.assertEqual(match_record.status, 'unmatched', 'the bank trans matched without check. the inter recs')

  @patch('statements.services.TransactionServiceClient.get_transaction')
  def test_uuid_validation_crash_on_string_reference(self, mock_get_transaction):
    mock_get_transaction.return_value = None
    BankTransaction.objects.create(statement=self.statement, transaction_date=timezone.now().date(), amount=Decimal('5000.00'),
      description = 'HBL Transfer', reference_number = 'HBL-REF-23126', transaction_type = 'credit')
    SettlementService.settlement_statement(self.statement.id)
    bad_string_match = SettlementMatch.objects.filter(internal_transaction_id__isnull=True, status = 'unmatched').exists()
    self.assertTrue(bad_string_match, 'wrong the UUID s/h be unmatched.')

  @patch('statements.services.TransactionServiceClient.get_transaction')
  def test_discrepancy_detection_ignores_amount_differences(self, mock_get_transaction):
    txn_id = uuid.uuid4()
    mock_get_transaction.return_value = {'id': str(txn_id), 'amount': '10000.00', 'status': 'completed'}
    bank_txn = BankTransaction.objects.create(statement=self.statement, transaction_date=timezone.now().date(), amount=Decimal('9950.00'), description = 'Remittance payout',
      reference_number=str(txn_id), transaction_type = 'credit')
    SettlementService.settlement_statement(self.statement.id)
    difference_exists = SettlementDifference.objects.filter(bank_transaction=bank_txn).exists()
    self.assertTrue(difference_exists, 'the system failed to detect the 50 PKR amount diff.')
    
class BankStatementSignalTests(TransactionTestCase):
  @patch('statements.signals.process_uploaded_statement.delay')
  def test_signal_triggers_task_only_on_uploaded_creation(self, mock_delay):
    statement = BankStatement.objects.create(status = 'uploaded', bank_name = 'hbl', account_number = '023567834567', statement_date = '2026-05-22',
      opening_balance=0, closing_balance=0)
    mock_delay.assert_called_once_with(str(statement.id))

  @patch('statements.signals.process_uploaded_statement.delay')
  def test_signal_ignores_creation_with_wrong_status(self, mock_delay):
    BankStatement.objects.create(status = 'pending', bank_name = 'hbl', account_number = '023567834567', statement_date = '2026-05-22',
      opening_balance=0, closing_balance=0)
    mock_delay.assert_not_called()

  @patch('statements.signals.process_uploaded_statement.delay')
  def test_signal_ignores_updates(self, mock_delay):
    statement = BankStatement.objects.create(status = 'pending', bank_name = 'hbl', account_number = '023567834567', statement_date = '2026-05-22',
      opening_balance=0, closing_balance=0)
    statement.status = 'uploaded'
    statement.save()
    mock_delay.assert_not_called()
    
User = get_user_model()
class StatementViewSetTests(TransactionTestCase):
  def setUp(self):
    self.client = APIClient()
    self.user = User.objects.create_user(username = 'user1')
    self.client.force_authenticate(user=self.user)
    self.patcher = patch('parent.permissions.PakRemitPermission.has_permission', return_value=True)
    self.patcher.start()
    self.addCleanup(self.patcher.stop)

  @patch('statements.signals.process_uploaded_statement.delay')
  def test_upload_does_not_double_trigger_celery(self, mock_delay):
    file = SimpleUploadedFile('check.csv', b'date,amount,description,reference,type\n2026-05-22,100,test,ref,credit')
    response = self.client.post('/statements/statement/upload/', {'bank_name': 'hbl', 'account_number': '023567834567', 'statement_date': '2026-05-22',
      'opening_balance': '0.00', 'closing_balance': '100.00', 'file': file}, format = 'multipart')
    self.assertEqual(response.status_code, 201)
    self.assertEqual(mock_delay.call_count, 1)

  def test_prevent_resettlement_of_completed_statements(self):
    statement = BankStatement.objects.create(bank_name = 'hbl', account_number = '023567834567', statement_date = '2026-05-22', opening_balance=0, 
      closing_balance=0, status = 'completed')
    response = self.client.post(f'/statements/statement/{statement.id}/settle/')
    self.assertEqual(response.status_code, 403)

  def test_upload_handles_missing_file_safely(self):
    response = self.client.post('/statements/statement/upload/', {'bank_name': 'hbl', 'account_number': '023567834567', 'statement_date': '2026-05-22',
      'opening_balance': '0.00', 'closing_balance': '100.00'}, format = 'multipart')
    self.assertIn(response.status_code, [201, 400])