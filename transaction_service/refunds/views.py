from rest_framework import viewsets
from refunds.models import Refund
from parent.permissions import PakRemitPermission
from refunds.serializers.basic import RefundBasicSerializer
from refunds.serializers.detail import RefundRequestSerializer, RefundDetailSerializer
from rest_framework.decorators import action
from refunds.services import RefundService
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError, NotFound
from drf_spectacular.utils import extend_schema, extend_schema_view, OpenApiResponse

@extend_schema_view(
  list=extend_schema(summary = 'List Refund Requests', description = 'Retrieves system-tracked refunds. Admins see all logs, while standard users see their own submissions.'),
  retrieve=extend_schema(summary = 'Get Refund Details', description = 'Fetches metadata, approval footprints, and linked execution IDs for a specific refund case.'),
  create=extend_schema(exclude=True),
  update=extend_schema(exclude=True),
  partial_update=extend_schema(exclude=True),
  destroy=extend_schema(exclude=True))
class RefundViewSet(viewsets.ModelViewSet):
  queryset = Refund.objects.all()
  permission_classes = [PakRemitPermission]
    
  def get_serializer_class(self):
    if self.action == 'list':
      return RefundBasicSerializer    
    if self.action == 'request_refund':
      return RefundRequestSerializer  
    return RefundDetailSerializer

  def get_queryset(self):
    user_auth = self.request.auth
    user_id = user_auth.get('user_id')
    user_control = user_auth.get('control')
    if user_control == 'admin':
      return Refund.objects.all().order_by('-created_at')    
    return Refund.objects.filter(requested_by=user_id).order_by('-created_at')
  
  @extend_schema(
    summary = 'Request a Refund',
    description = 'Initiates a lifecycle record for a refund request against a previously completed transaction.',
    request={'application/json': {'type': 'object', 'properties': {'transaction_id': {'type': 'string', 'format': 'uuid'}, 'amount': {'type': 'string'}, 'reason': {'type': 'string'}}, 'required': ['transaction_id', 'amount', 'reason']}},
    responses={201: RefundDetailSerializer})
  @action(detail=False, methods=['post'], url_path='request')
  def request_refund(self, request):
    serializer = RefundRequestSerializer(data=request.data)
    serializer.is_valid(raise_exception=True) 
    user_id = request.auth.get('user_id')
    try:   
      refund_obj = RefundService.create_refund_request(transaction_id=serializer.validated_data['transaction_id'],
       amount=serializer.validated_data['amount'], reason=serializer.validated_data['reason'], user_id=user_id)
    except Refund.DoesNotExist:
      return Response({'err': 'the transaction is not pres.'}, status=404)
    except ValidationError as e:
      return Response({'err': str(e.detail)}, status=400)
    response_data = RefundDetailSerializer(refund_obj).data
    return Response(response_data, status=201)
  
  @extend_schema(
    summary = 'Approve Refund Request (Admin)',
    description = 'Elevated operation allowing admins or authorized staff to transition a request to approved status and provision backing reversal objects.',
    responses={200: RefundDetailSerializer})
  @action(detail=True, methods=['post'], url_path='approve')
  def approve(self, request, pk=None):
    user_auth = request.auth
    user_control = user_auth.get('control')
    is_staff = user_auth.get('is_staff')

    if user_control != 'admin':
      if not is_staff:
        return Response({'err': 'the admin access is need.'}, status=403)
    admin_id = user_auth.get('user_id')
    try:
      refund_obj = RefundService.approve_refund(refund_id=pk, admin_id=admin_id) 
    except Refund.DoesNotExist:
      return Response({'err': 'the refund is not pres.'}, status=404)
    except ValidationError as e:
      return Response({'err': str(e.detail)}, status=400)
    response_data = RefundDetailSerializer(refund_obj).data
    return Response(response_data)
  
  @extend_schema(
    summary = 'Process Approved Refund (Admin)',
    description = 'Triggers execution parameters to complete the reverse financial movement across distributed ledger balances.',
    responses={200: RefundDetailSerializer})
  @action(detail=True, methods=['post'])
  def process(self, request, pk=None):
    user_auth = request.auth
    user_control = user_auth.get('control')
    is_staff = user_auth.get('is_staff')
    if user_control != 'admin':
      if not is_staff:
        return Response({'err': 'the access to system is need.'}, status=403)
    try:
      refund_obj = RefundService.process_refund(refund_id=pk)
    except Refund.DoesNotExist:
      return Response({'err': 'the refund is not pres.'}, status=404)
    except NotFound as e:
      return Response({'err': str(e.detail)}, status=404)
    except ValidationError as e:
      return Response({'err': str(e.detail)}, status=400)
    serializer = RefundDetailSerializer(refund_obj)
    return Response(serializer.data)