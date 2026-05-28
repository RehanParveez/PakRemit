from rest_framework.pagination import PageNumberPagination
from rest_framework import viewsets
from transactions.models import Transaction
from transactions.serializers.detail import TransactionSerializer
from rest_framework.decorators import action
from parent.permissions import PakRemitPermission
from django.utils.dateparse import parse_date
from django.db.models import Q
from rest_framework.response import Response
from transactions.services import TransactionService, shard_context, IdempotencyService
from transactions.permissions import InternalServiceGuard
from transactions.serializers.basic import TransactionSerializer1
from drf_spectacular.utils import extend_schema, extend_schema_view, OpenApiParameter, OpenApiResponse

class TransactionPagination(PageNumberPagination):
    page_size = 40

@extend_schema_view(
  list=extend_schema(summary = 'Get Transaction History', description = 'Retrieves a paginated list of transactions involving the user. Supports filtering by status and start_date for shard routing.', parameters=[OpenApiParameter(name='status', type=str, location=OpenApiParameter.QUERY), OpenApiParameter(name='start_date', type=str, location=OpenApiParameter.QUERY, description='YYYY-MM-DD formatting for time-based shard routing.')]),
  retrieve=extend_schema(summary = 'Get Transaction Details', description = 'Fetches the full history and state transitions of a specific transaction.'))
class TransactionViewSet(viewsets.ReadOnlyModelViewSet):
  queryset = Transaction.objects.all()
  serializer_class = TransactionSerializer
  pagination_class = TransactionPagination
  permission_classes = [PakRemitPermission]

  def get_queryset(self):
    user_auth = self.request.auth
    user_id = user_auth.get('user_id')
    txn_status = self.request.query_params.get('status')
    start_date = self.request.query_params.get('start_date')
    query_timestamp = None
    if start_date:
      query_timestamp = parse_date(start_date)
        
    with shard_context(timestamp=query_timestamp):
      queryset = Transaction.objects.filter(Q(from_wallet_id=user_id) | Q(to_wallet_id=user_id))
      if txn_status:
        queryset = queryset.filter(status=txn_status)
      if start_date:
        queryset = queryset.filter(created_at__gte=start_date)
      return queryset.order_by('-created_at')
  
  @extend_schema(
    summary = 'Initiate P2P Transfer',
    description = 'Executes a peer-to-peer money transfer. Requires Idempotency-Key header to prevent duplicate charges.',
    parameters = [OpenApiParameter(name = 'Idempotency-Key', type=str, location=OpenApiParameter.HEADER, required=True)],
    request={'application/json': {'type': 'object', 'properties': {'from_wallet_id': {'type': 'integer'}, 'to_wallet_id': {'type': 'integer'}, 'amount': {'type': 'string'}, 'currency': {'type': 'string', 'default': 'pkr'}}, 'required': ['from_wallet_id', 'to_wallet_id', 'amount']}},
    responses={201: OpenApiResponse(description = 'Transaction initiated with status and estimated completion.')})
  @action(detail=False, methods=['post'], url_path='p2p', permission_classes=[PakRemitPermission])
  def p2p_transfer(self, request):
    idempotency_key = request.META.get('HTTP_IDEMPOTENCY_KEY')
    if not idempotency_key:
      return Response({'err': 'Idempotency-Key header is need'}, status=400)
    cached_response = IdempotencyService.check_duplicate(idempotency_key)
    if cached_response:
      return Response(cached_response, status=200)
    from_wallet_id = request.data.get('from_wallet_id')
    amount = request.data.get('amount')
    is_valid, error_msg, status_code = TransactionService.verify_wallet_balance(from_wallet_id, amount)
    if not is_valid:
      return Response({'err': error_msg}, status=status_code)
    txn = TransactionService.initiate_transaction(from_wallet_id=request.data.get('from_wallet_id'), to_wallet_id=request.data.get('to_wallet_id'), amount=request.data.get('amount'), 
      currency=request.data.get('currency', 'pkr'), idempotency_key=idempotency_key, txn_type = 'p2p')
    response_data = {'transaction_id': str(txn.id), 'status': txn.status, 'estimated_completion': 'Immediate'}
    IdempotencyService.cache_response(idempotency_key, response_data)
    return Response(response_data, status=201)
  
  @extend_schema(
    summary = 'Initiate Merchant Payment',
    description = 'Executes a payment to a merchant. Creates a transaction with metadata including merchant name and invoice ID.',
    parameters=[OpenApiParameter(name = 'Idempotency-Key', type=str, location=OpenApiParameter.HEADER, required=True)],
    request={'application/json': {'type': 'object', 'properties': {'wallet_id': {'type': 'integer'}, 'merchant_id': {'type': 'integer'}, 'amount': {'type': 'string'}, 'currency': {'type': 'string', 'default': 'pkr'}, 'merchant_name': {'type': 'string'}, 'invoice_id': {'type': 'string'}}, 'required': ['wallet_id', 'merchant_id', 'amount', 'invoice_id']}})
  @action(detail=False, methods=['post'], permission_classes=[PakRemitPermission])
  def merchant_payment(self, request):
    idempotency_key = request.META.get('HTTP_IDEMPOTENCY_KEY')
    if not idempotency_key:
      return Response({'err': 'Idempotency-Key header is need.'}, status=400) 
    cached_response = IdempotencyService.check_duplicate(idempotency_key)
    if cached_response:
      return Response(cached_response, status=200)
    wallet_id = request.data.get('wallet_id')
    amount = request.data.get('amount')
    is_valid, error_msg, status_code = TransactionService.verify_wallet_balance(wallet_id, amount)
    if not is_valid:
      return Response({'err': error_msg}, status=status_code)
    metadata = {'merchant_name': request.data.get('merchant_name'), 'invoice_id': request.data.get('invoice_id')}
    txn = TransactionService.initiate_transaction(from_wallet_id=request.data.get('wallet_id'), to_wallet_id=request.data.get('merchant_id'),
      amount=request.data.get('amount'), currency=request.data.get('currency', 'pkr'), idempotency_key=idempotency_key, txn_type = 'merchant', metadata=metadata)  
    serializer = self.get_serializer(txn)
    response_data = serializer.data
    IdempotencyService.cache_response(idempotency_key, response_data)
    return Response(response_data, status=201)
  
  @extend_schema(
    summary = 'Internal Transaction Lookup',
    description = 'Internal service hook to query a transaction directly from a specific time-based shard.',
    parameters=[OpenApiParameter(name = 'X-Internal-Token', type=str, location=OpenApiParameter.HEADER, required=True), OpenApiParameter(name='id', type=str, location=OpenApiParameter.QUERY, required=True), OpenApiParameter(name='date', type=str, location=OpenApiParameter.QUERY, description = 'YYYY-MM-DD formatting to route to the correct monthly shard.')])
  @action(detail=False, methods=['get'], url_path='internal-lookup', permission_classes=[InternalServiceGuard])
  def internal_lookup(self, request):
    txn_id = request.query_params.get('id')
    txn_date = request.query_params.get('date')
    if not txn_id:
      return Response({'err': 'the rransaction id parameter is need.'}, status=400)     
    query_timestamp = parse_date(txn_date) if txn_date else None
        
    with shard_context(timestamp=query_timestamp):
      try:
        txn = Transaction.objects.get(id=txn_id)
        serializer = TransactionSerializer1(txn)
        return Response(serializer.data, status=200)
      except Transaction.DoesNotExist:
        return Response({'err': 'the transaction is not pres. in specified shard'}, status=404)