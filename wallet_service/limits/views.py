from rest_framework import viewsets
from parent.permissions import PakRemitPermission
from limits.serializers.basic import DailySpendingSerializer, MonthlySpendingSerializer, FraudFlagSerializer1
from limits.models import DailySpending, MonthlySpending, FraudFlag
from rest_framework.decorators import action
from limits.serializers.detail import FraudFlagSerializer, FraudResolutionSerializer
from rest_framework.response import Response
from drf_spectacular.utils import extend_schema, extend_schema_view, OpenApiResponse

@extend_schema_view(
  list=extend_schema(summary = 'List Daily Spending', description = 'Fetches daily spending trackers. Admins see all, users see their own.'),
  retrieve=extend_schema(summary = 'Get Daily Spending Details', description = 'Fetches a specific daily spending record.'))
class SpendingViewSet(viewsets.ReadOnlyModelViewSet):
  permission_classes = [PakRemitPermission]
  serializer_class = DailySpendingSerializer

  def get_queryset(self):
    user_auth = self.request.auth or {}
    user_id = user_auth.get('user_id')
    if user_auth.get('control') == 'admin':
      return DailySpending.objects.all() 
    return DailySpending.objects.filter(wallet__user_id=user_id)
  
  @extend_schema(
    summary = 'Get Monthly Spending Summaries',
    description = 'Retrieves aggregated monthly spending metrics per wallet.')
  @action(detail=False, methods=['get'])
  def monthly_summary(self, request):
    user_auth = request.auth or {}
    user_id = user_auth.get('user_id')
    if user_auth.get('control') == 'admin':
      queryset = MonthlySpending.objects.all()
    else:
      queryset = MonthlySpending.objects.filter(wallet__user_id=user_id)
    serializer = MonthlySpendingSerializer(queryset, many=True)
    return Response(serializer.data)

@extend_schema_view(
  list=extend_schema(summary = 'List Fraud Flags', description = 'Retrieves system-generated fraud flags. Filtered by admin or user context.'),
  retrieve=extend_schema(summary = 'Get Fraud Flag Details', description = 'Fetches specific fraud flag metadata and status.'),
  create=extend_schema(summary = 'Create Fraud Flag', description = 'Manually generate a fraud flag.'),
  update=extend_schema(summary = 'Update Fraud Flag', description = 'Updates an existing fraud flag record.'),
  partial_update=extend_schema(summary = 'Partial Update Fraud Flag', description = 'Patches specific fields of a fraud flag.'),
  destroy=extend_schema(summary = 'Delete Fraud Flag', description = 'Removes a fraud flag from the database.'))
class FraudFlagViewSet(viewsets.ModelViewSet):
  permission_classes = [PakRemitPermission]
  
  def get_queryset(self):
    user_auth = self.request.auth or {}
    user_control = user_auth.get('control')
    if user_control == 'admin' or user_auth.get('is_staff'):
      return FraudFlag.objects.all().select_related('wallet')
    token_user_id = user_auth.get('user_id')
    return FraudFlag.objects.filter(wallet__user_id=token_user_id).select_related('wallet')

  def get_serializer_class(self):
    if self.action == 'list':
      return FraudFlagSerializer1
    if self.action == 'resolve':
      return FraudResolutionSerializer
    return FraudFlagSerializer
  
  @extend_schema(
    summary = 'Only admin can Resolve Fraud Flag',
    description = 'only admin operation to clear a fraud flag after manual review.',
    request={'application/json': {'type': 'object', 'properties': {'resolution_notes': {'type': 'string'}, 'action_taken': {'type': 'string'}}, 'required': ['resolution_notes']}},
    responses={200: OpenApiResponse(description = 'Flag is resolved.')})
  @action(detail=True, methods=['post'])
  def resolve(self, request, pk=None):
    user_auth = request.auth or {}
    user_control = user_auth.get('control')
    if user_control != 'admin' and not user_auth.get('is_staff'):
      return Response({'err': 'only the admins can resolve flags.'}, status=403)

    flag = self.get_object()
    if flag.is_resolved:
      return Response({'err': 'this flag is already resol'}, status=400)    
    serializer = FraudResolutionSerializer(flag, data=request.data, context={'request': request})
    if serializer.is_valid():
      serializer.save()
      return Response({'status': 'flag resolved'})
    return Response(serializer.errors, status=400)