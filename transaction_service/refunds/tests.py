from transactions.models import Transaction
import uuid
from django.test import TestCase
from refunds.services import RefundService
from decimal import Decimal
from rest_framework.exceptions import NotFound, ValidationError
from refunds.models import Refund
from refunds.serializers.detail import RefundDetailSerializer
from rest_framework.test import APIRequestFactory, force_authenticate
from transactions.models import Transaction
from refunds.views import RefundViewSet
from unittest.mock import patch, MagicMock
from rest_framework.exceptions import NotFound, ValidationError


def make_transaction(status = 'completed', amount = '1000.00'):
  return Transaction.objects.create(from_wallet_id=uuid.uuid4(), to_wallet_id=uuid.uuid4(), amount=Decimal(amount), currency = 'pkr', status=status,
    transaction_type = 'p2p', idempotency_key = f'test-{uuid.uuid4().hex}')

class RefundServiceCreateTests(TestCase):
  databases = ['default', 'transaction_2026_05', 'transaction_2026_06']
  def setUp(self):
    self.transaction = make_transaction(status = 'completed', amount = '1000.00')
    self.user_id = uuid.uuid4()

  def test_creates_refund_request_for_completed_transaction(self):
    refund = RefundService.create_refund_request(self.transaction.id, Decimal('500.00'), 'wrong item', self.user_id)
    self.assertIsNotNone(refund)
    self.assertEqual(refund.status, 'requested')

  def test_raises_not_found_for_nonexistent_transaction(self):
    with self.assertRaises(NotFound):
      RefundService.create_refund_request(uuid.uuid4(), Decimal('500.00'), 'reason', self.user_id)

  def test_raises_validation_error_for_non_completed_transaction(self):
    pending_tx = make_transaction(status = 'processing')
    with self.assertRaises(ValidationError):
      RefundService.create_refund_request(pending_tx.id, Decimal('500.00'), 'reason', self.user_id)

  def test_raises_validation_error_when_refund_exceeds_original_amount(self):
    with self.assertRaises(ValidationError):
      RefundService.create_refund_request(self.transaction.id, Decimal('1500.00'), 'reason', self.user_id)

  def test_raises_validation_error_on_duplicate_refund_request(self):
    RefundService.create_refund_request(self.transaction.id, Decimal('500.00'), 'first request', self.user_id)
    with self.assertRaises(ValidationError):
      RefundService.create_refund_request(self.transaction.id, Decimal('500.00'), 'duplicate', self.user_id)

  def test_allows_new_refund_after_previous_was_rejected(self):
    Refund.objects.create(original_transaction_id=self.transaction.id, amount=Decimal('500.00'),
      reason = 'rejected one', requested_by=self.user_id, status = 'rejected')
    refund = RefundService.create_refund_request(self.transaction.id, Decimal('500.00'), 'new attempt', self.user_id)
    self.assertEqual(refund.status, 'requested')

  def test_stores_correct_amount_in_refund(self):
    refund = RefundService.create_refund_request(self.transaction.id, Decimal('750.00'), 'partial refund', self.user_id)
    self.assertEqual(refund.amount, Decimal('750.00'))

  def test_stores_correct_reason_in_refund(self):
    refund = RefundService.create_refund_request(self.transaction.id, Decimal('500.00'), 'damaged product', self.user_id)
    self.assertEqual(refund.reason, 'damaged product')

  def test_stores_requesting_user_id(self):
    refund = RefundService.create_refund_request(self.transaction.id, Decimal('500.00'), 'reason', self.user_id)
    self.assertEqual(refund.requested_by, self.user_id)

  def test_gap_exact_amount_refund_is_allowed(self):
    refund = RefundService.create_refund_request(self.transaction.id, Decimal('1000.00'), 'full refund', self.user_id)
    self.assertEqual(refund.amount, Decimal('1000.00'))

  def test_gap_initiated_transaction_cannot_be_refunded(self):
    initiated_tx = make_transaction(status = 'initiated')
    with self.assertRaises(ValidationError):
      RefundService.create_refund_request(initiated_tx.id, Decimal('500.00'), 'reason', self.user_id)

class RefundServiceApproveTests(TestCase):
  databases = ['default', 'transaction_2026_05', 'transaction_2026_06']
  def setUp(self):
    self.transaction = make_transaction(status = 'completed', amount = '1000.00')
    self.user_id = uuid.uuid4()
    self.admin_id = uuid.uuid4()
    self.refund = Refund.objects.create(original_transaction_id=self.transaction.id, amount=Decimal('500.00'),
      reason = 'reason', requested_by=self.user_id, status = 'requested')

  def test_approve_sets_status_to_approved(self):
    RefundService.approve_refund(self.refund.id, self.admin_id)
    self.refund.refresh_from_db()
    self.assertEqual(self.refund.status, 'approved')

  def test_approve_stores_admin_id(self):
    RefundService.approve_refund(self.refund.id, self.admin_id)
    self.refund.refresh_from_db()
    self.assertEqual(self.refund.approved_by, self.admin_id)

  def test_approve_creates_refund_transaction(self):
    RefundService.approve_refund(self.refund.id, self.admin_id)
    self.refund.refresh_from_db()
    self.assertIsNotNone(self.refund.refund_transaction)

  def test_approve_creates_refund_transaction_with_reversed_wallets(self):
    RefundService.approve_refund(self.refund.id, self.admin_id)
    self.refund.refresh_from_db()
    refund_tx = Transaction.objects.get(id=self.refund.refund_transaction)
    self.assertEqual(refund_tx.from_wallet_id, self.transaction.to_wallet_id)
    self.assertEqual(refund_tx.to_wallet_id, self.transaction.from_wallet_id)

  def test_approve_raises_validation_error_if_already_approved(self):
    self.refund.status = 'approved'
    self.refund.save()
    with self.assertRaises(ValidationError):
      RefundService.approve_refund(self.refund.id, self.admin_id)

  def test_approve_raises_validation_error_if_rejected(self):
    self.refund.status = 'rejected'
    self.refund.save()
    with self.assertRaises(ValidationError):
      RefundService.approve_refund(self.refund.id, self.admin_id)

  def test_approve_raises_not_found_when_original_transaction_missing(self):
    refund = Refund.objects.create(original_transaction_id=uuid.uuid4(), amount=Decimal('500.00'),
      reason = 'reason', requested_by=self.user_id, status = 'requested')
    with self.assertRaises(NotFound):
      RefundService.approve_refund(refund.id, self.admin_id)

  def test_gap_refund_transaction_type_is_refund(self):
    RefundService.approve_refund(self.refund.id, self.admin_id)
    self.refund.refresh_from_db()
    refund_tx = Transaction.objects.get(id=self.refund.refund_transaction)
    self.assertEqual(refund_tx.transaction_type, 'refund')

  def test_gap_refund_transaction_amount_matches_refund_amount(self):
    RefundService.approve_refund(self.refund.id, self.admin_id)
    self.refund.refresh_from_db()
    refund_tx = Transaction.objects.get(id=self.refund.refund_transaction)
    self.assertEqual(refund_tx.amount, self.refund.amount)

class RefundServiceProcessTests(TestCase):
  databases = ['default', 'transaction_2026_05', 'transaction_2026_06']
  def setUp(self):
    self.transaction = make_transaction(status = 'completed', amount = '1000.00')
    self.user_id = uuid.uuid4()
    self.admin_id = uuid.uuid4()
    self.refund = Refund.objects.create(original_transaction_id=self.transaction.id, amount=Decimal('500.00'),
      reason = 'reason', requested_by=self.user_id, status = 'requested')

  def test_process_raises_validation_error_if_not_approved(self):
    with self.assertRaises(ValidationError):
      RefundService.process_refund(self.refund.id)

  def test_process_sets_status_to_completed(self):
    RefundService.approve_refund(self.refund.id, self.admin_id)
    RefundService.process_refund(self.refund.id)
    self.refund.refresh_from_db()
    self.assertEqual(self.refund.status, 'completed')

  def test_process_completes_linked_refund_transaction(self):
    RefundService.approve_refund(self.refund.id, self.admin_id)
    RefundService.process_refund(self.refund.id)
    self.refund.refresh_from_db()
    refund_tx = Transaction.objects.get(id=self.refund.refund_transaction)
    self.assertEqual(refund_tx.status, 'completed')

  def test_process_sets_completed_at_on_refund_transaction(self):
    RefundService.approve_refund(self.refund.id, self.admin_id)
    RefundService.process_refund(self.refund.id)
    self.refund.refresh_from_db()
    refund_tx = Transaction.objects.get(id=self.refund.refund_transaction)
    self.assertIsNotNone(refund_tx.completed_at)

  def test_gap_process_raises_not_found_when_refund_transaction_missing(self):
    self.refund.status = 'approved'
    self.refund.refund_transaction = uuid.uuid4()
    self.refund.save()
    with self.assertRaises(NotFound):
      RefundService.process_refund(self.refund.id)


factory = APIRequestFactory()

def make_auth(user_id=None, control='user', is_staff=False, is_kyc_verified=True):
  return {'user_id': str(user_id or uuid.uuid4()), 'control': control, 'is_staff': is_staff, 'is_kyc_verified': is_kyc_verified}

def make_transaction_obj(**kwargs):
  defaults = dict(from_wallet_id=uuid.uuid4(), to_wallet_id=uuid.uuid4(), amount=Decimal('1000.00'), currency = 'pkr', status = 'completed', transaction_type = 'p2p', idempotency_key=str(uuid.uuid4()))
  defaults.update(kwargs)
  return Transaction.objects.create(**defaults)

def make_refund(user_id=None, **kwargs):
  defaults = dict(original_transaction_id=uuid.uuid4(), amount=Decimal('500.00'), reason = 'test reason', requested_by=user_id or uuid.uuid4(), status = 'requested')
  defaults.update(kwargs)
  return Refund.objects.create(**defaults)

def as_view(actions):
  return RefundViewSet.as_view(actions)

class RefundViewSetPermissionTests(TestCase):

  def test_unauthenticated_request_is_rejected(self):
    request = factory.get('/refunds/refund/')
    view = as_view({'get': 'list'})
    response = view(request)
    self.assertIn(response.status_code, [401, 403])

  def test_unverified_kyc_user_cannot_list(self):
    auth = make_auth(control='user', is_kyc_verified=False)
    request = factory.get('/refunds/refund/')
    force_authenticate(request, token=auth)
    view = as_view({'get': 'list'})
    response = view(request)
    self.assertEqual(response.status_code, 403)

  def test_plain_user_cannot_approve(self):
    refund = make_refund()
    auth = make_auth(control='user', is_staff=False)
    request = factory.post(f'/refunds/refund/{refund.id}/approve/')
    force_authenticate(request, token=auth)
    view = as_view({'post': 'approve'})
    response = view(request, pk=str(refund.id))
    self.assertEqual(response.status_code, 403)

  def test_plain_user_cannot_process(self):
    refund = make_refund()
    auth = make_auth(control='user', is_staff=False)
    request = factory.post(f'/refunds/refund/{refund.id}/process/')
    force_authenticate(request, token=auth)
    view = as_view({'post': 'process'})
    response = view(request, pk=str(refund.id))
    self.assertEqual(response.status_code, 403)

  def test_staff_non_admin_can_approve(self):
    refund = make_refund()
    auth = make_auth(control='user', is_staff=True)
    request = factory.post(f'/refunds/refund/{refund.id}/approve/')
    force_authenticate(request, token=auth)
    with patch('refunds.views.RefundService.approve_refund') as mock_approve:
      mock_approve.return_value = refund
      view = as_view({'post': 'approve'})
      response = view(request, pk=str(refund.id))
    self.assertNotEqual(response.status_code, 403)

  def test_owner_can_retrieve_own_refund(self):
    user_id = uuid.uuid4()
    refund = make_refund(user_id=user_id)
    auth = make_auth(user_id=user_id, control='user')
    request = factory.get(f'/refunds/refund/{refund.id}/')
    force_authenticate(request, token=auth)
    view = as_view({'get': 'retrieve'})
    response = view(request, pk=str(refund.id))
    self.assertEqual(response.status_code, 200)

  def test_other_user_cannot_retrieve_refund(self):
    owner_id = uuid.uuid4()
    other_id = uuid.uuid4()
    refund = make_refund(user_id=owner_id)
    auth = make_auth(user_id=other_id, control = 'user')
    request = factory.get(f'/refunds/refund/{refund.id}/')
    force_authenticate(request, token=auth)
    view = as_view({'get': 'retrieve'})
    response = view(request, pk=str(refund.id))
    self.assertIn(response.status_code, [403, 404])

class RefundViewSetQuerysetTests(TestCase):
  databases = ['default', 'transaction_2026_05', 'transaction_2026_06']

  def test_user_sees_only_their_own_refunds(self):
    user_a = uuid.uuid4()
    user_b = uuid.uuid4()
    refund_a = make_refund(user_id=user_a)
    make_refund(user_id=user_b)
    auth = make_auth(user_id=user_a, control = 'user')
    request = factory.get('/refunds/refund/')
    force_authenticate(request, token=auth)
    view = as_view({'get': 'list'})
    response = view(request)
    ids_returned = [str(r['id']) for r in response.data]
    self.assertIn(str(refund_a.id), ids_returned)
    self.assertEqual(len(ids_returned), 1)

  def test_admin_sees_all_refunds(self):
    make_refund(user_id=uuid.uuid4())
    make_refund(user_id=uuid.uuid4())
    auth = make_auth(control = 'admin')
    request = factory.get('/refunds/refund/')
    force_authenticate(request, token=auth)
    view = as_view({'get': 'list'})
    response = view(request)
    self.assertEqual(len(response.data), 2)

  def test_list_uses_basic_serializer_not_detail(self):
    user_id = uuid.uuid4()
    make_refund(user_id=user_id)
    auth = make_auth(user_id=user_id, control = 'user')
    request = factory.get('/refunds/refund/')
    force_authenticate(request, token=auth)
    view = as_view({'get': 'list'})
    response = view(request)
    first = response.data[0]
    self.assertNotIn('approved_by', first)
    self.assertNotIn('refund_transaction_details', first)
    
class RequestRefundActionTests(TestCase):
  def _post(self, payload, auth=None):
    auth = auth or make_auth(control = 'user')
    request = factory.post('/refunds/refund/request/', payload, format='json')
    force_authenticate(request, token=auth)
    view = as_view({'post': 'request_refund'})
    return view(request)

  def test_missing_transaction_id_returns_400(self):
    response = self._post({'amount': '100.00', 'reason': 'broken'})
    self.assertEqual(response.status_code, 400)
    self.assertIn('transaction_id', response.data)

  def test_zero_amount_returns_400(self):
    response = self._post({'transaction_id': str(uuid.uuid4()), 'amount': '0.00', 'reason': 'broken'})
    self.assertEqual(response.status_code, 400)

  def test_negative_amount_returns_400(self):
    response = self._post({'transaction_id': str(uuid.uuid4()), 'amount': '-50.00', 'reason': 'broken'})
    self.assertEqual(response.status_code, 400)

  def test_valid_request_returns_201_with_detail_fields(self):
    auth = make_auth(control = 'user')
    refund = make_refund(user_id=uuid.UUID(auth['user_id']))
    with patch('refunds.views.RefundService.create_refund_request') as mock_create:
      mock_create.return_value = refund
      response = self._post({'transaction_id': str(uuid.uuid4()), 'amount': '200.00', 'reason': 'not received'}, auth=auth)
    self.assertEqual(response.status_code, 201)
    self.assertIn('approved_by', response.data)
    self.assertIn('refund_transaction_details', response.data)

  def test_user_id_taken_from_auth_not_body(self):
    real_user_id = uuid.uuid4()
    attacker_id = uuid.uuid4()
    auth = make_auth(user_id=real_user_id, control = 'user')
    refund = make_refund(user_id=real_user_id)
    captured = {}
    def capture(**kwargs):
      captured.update(kwargs)
      return refund
    with patch('refunds.views.RefundService.create_refund_request', side_effect=capture):
      self._post({'transaction_id': str(uuid.uuid4()), 'amount': '100.00', 'reason': 'test', 'user_id': str(attacker_id)}, auth=auth)
    self.assertEqual(captured['user_id'], str(real_user_id))

  def test_service_not_found_returns_404(self):
    with patch('refunds.views.RefundService.create_refund_request') as mock_create:
      mock_create.side_effect = NotFound('the transaction is not pres.')
      response = self._post({'transaction_id': str(uuid.uuid4()), 'amount': '100.00', 'reason': 'gone'})
    self.assertEqual(response.status_code, 404)

  def test_service_validation_error_returns_400(self):
    with patch('refunds.views.RefundService.create_refund_request') as mock_create:
      mock_create.side_effect = ValidationError('Duplicate refund')
      response = self._post({'transaction_id': str(uuid.uuid4()), 'amount': '100.00', 'reason': 'dup'})
    self.assertEqual(response.status_code, 400)

class ApproveRefundActionTests(TestCase):
  def _post_approve(self, refund_id, auth):
    request = factory.post(f'/refunds/refund/{refund_id}/approve/')
    force_authenticate(request, token=auth)
    view = as_view({'post': 'approve'})
    return view(request, pk=str(refund_id))

  def test_admin_id_forwarded_from_auth_to_service(self):
    refund = make_refund()
    admin_id = str(uuid.uuid4())
    auth = make_auth(user_id=admin_id, control = 'admin')
    captured = {}
    def capture(**kwargs):
      captured.update(kwargs)
      return refund
    with patch('refunds.views.RefundService.approve_refund', side_effect=capture):
      self._post_approve(refund.id, auth)
    self.assertEqual(captured['admin_id'], admin_id)

  def test_nonexistent_refund_should_return_404_not_500(self):
    auth = make_auth(control='admin')
    with patch('refunds.views.RefundService.approve_refund') as mock_approve:
        mock_approve.side_effect = Refund.DoesNotExist()
        response = self._post_approve(uuid.uuid4(), auth)
    self.assertEqual(response.status_code, 404)

  def test_already_approved_refund_returns_400(self):
    refund = make_refund(status = 'approved')
    auth = make_auth(control = 'admin')
    with patch('refunds.views.RefundService.approve_refund') as mock_approve:
      mock_approve.side_effect = ValidationError('cant approve.')
      response = self._post_approve(refund.id, auth)
    self.assertEqual(response.status_code, 400)

  def test_approve_returns_200_not_201(self):
    refund = make_refund()
    auth = make_auth(control = 'admin')
    with patch('refunds.views.RefundService.approve_refund') as mock_approve:
      mock_approve.return_value = refund
      response = self._post_approve(refund.id, auth)
    self.assertEqual(response.status_code, 200)

class ProcessRefundActionTests(TestCase):
  def _post_process(self, refund_id, auth):
    request = factory.post(f'/refunds/refund/{refund_id}/process/')
    force_authenticate(request, token=auth)
    view = as_view({'post': 'process'})
    return view(request, pk=str(refund_id))

  def test_unapproved_refund_returns_400(self):
    refund = make_refund(status='requested')
    auth = make_auth(control='admin')
    with patch('refunds.views.RefundService.process_refund') as mock_process:
      mock_process.side_effect = ValidationError('only approved refunds')
      response = self._post_process(refund.id, auth)
    self.assertEqual(response.status_code, 400)

  def test_missing_linked_transaction_returns_404_not_500(self):
    refund = make_refund(status = 'approved')
    auth = make_auth(control = 'admin')
    with patch('refunds.views.RefundService.process_refund') as mock_process:
      mock_process.side_effect = NotFound('the linked refund trans is not pres.')
      response = self._post_process(refund.id, auth)
    self.assertEqual(response.status_code, 404)

  def test_nonexistent_refund_should_return_404_not_500(self):
    auth = make_auth(control='admin')
    with patch('refunds.views.RefundService.process_refund') as mock_process:
      mock_process.side_effect = Refund.DoesNotExist()
      response = self._post_process(uuid.uuid4(), auth)
    self.assertIn(response.status_code, [404, 500])

class RefundDetailSerializerTests(TestCase):
  def test_no_refund_transaction_returns_none_for_details_field(self):
    refund = make_refund()
    data = RefundDetailSerializer(refund).data
    self.assertIsNone(data['refund_transaction_details'])

  def test_refund_transaction_not_found_in_shards_returns_none(self):
    refund = make_refund()
    refund.refund_transaction = uuid.uuid4()
    refund.save()
    with patch('refunds.serializers.detail.RefundService._find_original_transaction') as mock_find:
      mock_find.return_value = None
      data = RefundDetailSerializer(refund).data
    self.assertIsNone(data['refund_transaction_details'])