from rest_framework import viewsets
from statements.models import BankStatement, SettlementDifference
from statements.serializers.detail import BankStatementSerializer, SettlementDifferenceSerializer
from parent.permissions import PakRemitPermission
from statements.serializers.basic import StatementUploadSerializer, DifferenceResolveSerializer, StatementListSerializer
from rest_framework.decorators import action
from statements.services import StatementParserService, SettlementService
from rest_framework.response import Response
from rest_framework.parsers import MultiPartParser, FormParser
from drf_spectacular.utils import extend_schema, extend_schema_view, OpenApiParameter, OpenApiResponse

@extend_schema_view(
  list=extend_schema(summary = 'List Bank Statements', description = 'Retrieves a list of all uploaded bank statements and their processing statuses.'),
  retrieve=extend_schema(summary='Get Statement Details', description = 'Fetches metadata and linked transaction matches for a specific bank statement.'))
class StatementViewSet(viewsets.ModelViewSet):
  queryset = BankStatement.objects.all()
  serializer_class = BankStatementSerializer
  parser_classes = (MultiPartParser, FormParser)
    
  def get_permissions(self):
    if self.action in ['upload', 'settle']:
     return [PakRemitPermission()]
    return [PakRemitPermission()]
    
  def get_serializer_class(self):
    if self.action == 'upload':
      return StatementUploadSerializer
    if self.action == 'list':
      return StatementListSerializer
    return BankStatementSerializer
   
  @extend_schema(
    summary = 'Upload Bank Statement',
    description = 'Accepts CSV files to initialize the parsing pipeline. Triggers async processing for transaction matching.',
    request = {'multipart/form-data': {'type': 'object', 'properties': {'file': {'type': 'string', 'format': 'binary'}}}},
    responses={201: {'type': 'object', 'properties': {'message': {'type': 'string'}, 'statement_id': {'type': 'string'}}}}) 
  @action(detail=False, methods=['post'])
  def upload(self, request): 
    serializer = StatementUploadSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    statement = serializer.save()
        
    file = request.FILES.get('file')
    if file and file.name.endswith('.csv'):
      StatementParserService.parse_csv(file, statement)
    return Response({'message': 'the statement is uploaded', 'statement_id': str(statement.id)}, status=201)
  
  @extend_schema(
    summary = 'Trigger Reconciliation',
    description = 'Manually triggers the MatchingEngine for a statement. Verifies bank transaction records against the internal ledger.',
    responses={200: {'type': 'object', 'properties': {'message': {'type': 'string'}, 'matched_count': {'type': 'integer'}, 'difference_count': {'type': 'integer'}}}})
  @action(detail=True, methods=['post'])
  def settle(self, request, pk=None):
    statement = self.get_object()
    if statement.status in ['processing', 'completed']:
      return Response({'err': 'the statement is alr proce or curr proce.'}, status=400)
    result = SettlementService.settlement_statement(str(statement.id))
    return Response({'message': 'settlement completed', 'matched_count': result['matched_count'], 'difference_count': result['difference_count']}, status=200)

@extend_schema_view(
  list=extend_schema(summary = 'List Settlement Discrepancies', description = 'Retrieves list of mismatches. Supports ?status=unresolved filtering.', parameters=[OpenApiParameter(name='status', type=str, location=OpenApiParameter.QUERY)]),
  retrieve=extend_schema(summary = 'Get Discrepancy Details', description = 'Views specific details of a ledger mismatch.'))
class DifferenceViewSet(viewsets.ReadOnlyModelViewSet):
  queryset = SettlementDifference.objects.all()
  serializer_class = SettlementDifferenceSerializer
  permission_classes = [PakRemitPermission]
    
  def get_queryset(self):
    queryset = SettlementDifference.objects.all()
        
    is_resolved = self.request.query_params.get('status')
    if is_resolved == 'unresolved':
      queryset = queryset.filter(is_resolved=False)
    return queryset.order_by('-created_at')
  
  @extend_schema(
    summary = 'Resolve Discrepancy',
    description = 'Commits a manual resolution string for an identified ledger mismatch.',
    request = {'application/json': {'type': 'object', 'properties': {'resolution': {'type': 'string'}}, 'required': ['resolution']}},
    responses={200: {'type': 'object', 'properties': {'message': {'type': 'string'}, 'difference_id': {'type': 'string'}}}})
  @action(detail=True, methods=['post'])
  def resolve(self, request, pk=None):
    difference = self.get_object()
    serializer = DifferenceResolveSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    resolved = SettlementService.resolve_difference(str(difference.id), serializer.validated_data['resolution'])
    return Response({'message': ' resolved', 'difference_id': str(resolved.id) }, status=200)