from rest_framework import viewsets
from statements.models import BankStatement, SettlementDifference
from statements.serializers.detail import BankStatementSerializer, SettlementDifferenceSerializer
from parent.permissions import PakRemitPermission
from statements.serializers.basic import StatementUploadSerializer, DifferenceResolveSerializer, StatementListSerializer
from rest_framework.decorators import action
from statements.services import StatementParserService, SettlementService
from rest_framework.response import Response
from rest_framework.parsers import MultiPartParser, FormParser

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
    
  @action(detail=False, methods=['post'])
  def upload(self, request):
    serializer = StatementUploadSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    statement = serializer.save()
        
    file = request.FILES.get('file')
    if file and file.name.endswith('.csv'):
      StatementParserService.parse_csv(file, statement)
    return Response({'message': 'the statement is uploaded', 'statement_id': str(statement.id)}, status=201)
    
  @action(detail=True, methods=['post'])
  def settle(self, request, pk=None):
    statement = self.get_object()
    if statement.status in ['processing', 'completed']:
      return Response({'err': 'the statement is alr proce or curr proce.'}, status=400)
    result = SettlementService.settlement_statement(str(statement.id))
    return Response({'message': 'settlement completed', 'matched_count': result['matched_count'], 'difference_count': result['difference_count']}, status=200)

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
    
  @action(detail=True, methods=['post'])
  def resolve(self, request, pk=None):
    difference = self.get_object()
    serializer = DifferenceResolveSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    resolved = SettlementService.resolve_difference(str(difference.id), serializer.validated_data['resolution'])
    return Response({'message': ' resolved', 'difference_id': str(resolved.id) }, status=200)