from rest_framework import viewsets, permissions
from events.permissions import InternalServiceGuard
from parent.permissions import PakRemitPermission
from rest_framework.decorators import action
from events.services import EventStore, ProjectionBuilder
from events.serializers.detail import RecordEventSerializer
from rest_framework.response import Response
from events.serializers.basic import EventAppendSerializer, EventReplaySerializer
from rest_framework.exceptions import PermissionDenied
from drf_spectacular.utils import extend_schema, OpenApiParameter

class EventViewSet(viewsets.ViewSet):
  def get_permissions(self):
    if self.action == 'append':
      return [InternalServiceGuard()]
    if self.action in ['wallet_events', 'transaction_events', 'replay']:
      return [PakRemitPermission()]
    return [permissions.IsAuthenticated()]
  
  @extend_schema(
    summary = 'Append Ledger Event',
    description = 'Append-only write block for downstream execution metrics streamed from core distributed clusters.',
    parameters=[OpenApiParameter(name='X-Internal-Token', type=str, location=OpenApiParameter.HEADER, required=True)],
    request={'application/json': {'type': 'object', 'properties': {'event_type': {'type': 'string'}, 'aggregate_id': {'type': 'string'}, 'aggregate_type': {'type': 'string'}, 'payload': {'type': 'object'},
      'user_id': {'type': 'string'}, 'trace_id': {'type': 'string'}}, 'required': ['event_type', 'aggregate_id', 'aggregate_type', 'payload']}},
    responses={201: {'type': 'object', 'properties': {'event_id': {'type': 'string'}, 'timestamp': {'type': 'string', 'format': 'date-time'}}}})
  @action(detail=False, methods=['post'], authentication_classes=[])
  def append(self, request):
    serializer = EventAppendSerializer(data=request.data)
    if serializer.is_valid():
      event = EventStore.append_event(event_type=serializer.validated_data['event_type'], aggregate_id=serializer.validated_data['aggregate_id'],
        aggregate_type=serializer.validated_data['aggregate_type'], payload=serializer.validated_data['payload'], user_id=serializer.validated_data.get('user_id'),
        trace_id=serializer.validated_data.get('trace_id'))
      return Response({'event_id': str(event.id), 'timestamp': event.created_at}, status=201)
    return Response(serializer.errors, status=400)
  
  @extend_schema(
    summary = 'Get Wallet Event Stream',
    description = 'Retrieves chronological append logs for a given wallet block to evaluate state history or verify data audits.',
    parameters=[OpenApiParameter(name='wallet_id', type=str, location=OpenApiParameter.PATH)],
    responses={200: RecordEventSerializer(many=True)})
  @action(detail=False, methods=['get'], url_path='wallet/(?P<wallet_id>[^/.]+)')
  def wallet_events(self, request, wallet_id=None):
    events = EventStore.get_events_for_aggregate(wallet_id)
    user_control = (request.auth or {}).get('control')
    if user_control != 'admin':
      requesting_user_id = str((request.auth or {}).get('user_id'))
      if events.exclude(user_id=requesting_user_id).exists():
        raise PermissionDenied('you dont have perm to access this wallets recs.')
      events = events.filter(user_id=requesting_user_id)
            
    serializer = RecordEventSerializer(events, many=True)
    return Response(serializer.data)

  @extend_schema(
    summary = 'Get Transaction Event Stream',
    description = 'Retrieves the complete state transition stream for a specified money movement track.',
    parameters=[OpenApiParameter(name = 'transaction_id', type=str, location=OpenApiParameter.PATH)],
    responses={200: RecordEventSerializer(many=True)})
  @action(detail=False, methods=['get'], url_path='transaction/(?P<transaction_id>[^/.]+)')
  def transaction_events(self, request, transaction_id=None):
    events = EventStore.get_events_for_aggregate(transaction_id)
    user_control = (request.auth or {}).get('control')
    if user_control != 'admin':
      requesting_user_id = str((request.auth or {}).get('user_id'))
      if events.exclude(user_id=requesting_user_id).exists():
        raise PermissionDenied('you dont have perm to access this trans recs.')
      events = events.filter(user_id=requesting_user_id)
            
    serializer = RecordEventSerializer(events, many=True)
    return Response(serializer.data)
  
  @extend_schema(
    summary = 'Rebuild Event Projection (Admin)',
    description = 'Admin command to clear state drifts by replaying sequential stream events into a clean projection dictionary.',
    request={'application/json': {'type': 'object', 'properties': {'aggregate_id': {'type': 'string'}}, 'required': ['aggregate_id']}},
    responses={200: {'type': 'object', 'properties': {'status': {'type': 'string'}, 'aggregate_id': {'type': 'string'}, 'version': {'type': 'integer'}}}})
  @action(detail=False, methods=['post'])
  def replay(self, request):
    serializer = EventReplaySerializer(data=request.data)
    if serializer.is_valid():
      projection = ProjectionBuilder.rebuild_projection(serializer.validated_data['aggregate_id'])
      if projection:
        return Response({'status': 'projection rebuilt', 'aggregate_id': str(projection.aggregate_id), 'version': projection.version})
      return Response({'err': 'no events are pres for this id'}, status=404)
    return Response(serializer.errors, status=400)