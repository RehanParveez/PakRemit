from rest_framework import viewsets, permissions
from rates.services import ForexService
from parent.permissions import PakRemitPermission 
from rest_framework.decorators import action
from rates.models import CurrencyPair, ExchangeRate
from rest_framework.response import Response
from rates.serializers.basic import CurrencyConversionSerializer, RateUpdateSerializer
from django.utils import timezone
from drf_spectacular.utils import extend_schema, OpenApiParameter

class ForexViewSet(viewsets.ViewSet):
  def __init__(self, **kwargs):
    super().__init__(**kwargs)
    self.forex_service = ForexService()

  def get_permissions(self):
    if self.action in['rates', 'convert']:
      return [permissions.AllowAny()]
    if self.action == 'update_rate':
      return [PakRemitPermission()] 
    return [PakRemitPermission()]
  
  @extend_schema(
    summary = 'Get Active Exchange Rates',
    description = 'Retrieves a dictionary of current exchange rates for all active currency pairs. Hits the Redis cache for maximum read throughput.',
    responses={200: {'type': 'object', 'additionalProperties': {'type': 'number'}}})
  @action(detail=False, methods=['get'])
  def rates(self, request):
    active_pairs = CurrencyPair.objects.filter(is_active=True)
    results = {}
    for pair in active_pairs:
      rate = self.forex_service.get_current_rate(pair.base_currency, pair.quote_currency)
      key = f'{pair.base_currency.upper()}_{pair.quote_currency.upper()}'
      results[key] = float(rate) if rate else None
            
    return Response(results)

  @extend_schema(
    summary = 'Convert Currency',
    description = 'Calculates the conversion of an amount between a base and quote currency using the latest cached exchange rates.',
    parameters=[OpenApiParameter(name = 'amount', type=float, location=OpenApiParameter.QUERY, required=True), OpenApiParameter(name='from_currency', type=str, location=OpenApiParameter.QUERY, required=True),
      OpenApiParameter(name = 'to_currency', type=str, location=OpenApiParameter.QUERY, required=True)],
    responses={200: {'type': 'object', 'properties': {'converted_amount': {'type': 'number'}, 'rate': {'type': 'number'}}}})
  @action(detail=False, methods=['get'])
  def convert(self, request):
    serializer = CurrencyConversionSerializer(data=request.query_params)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    try:
      converted_amount = self.forex_service.convert_amount(amount=data['amount'], from_currency=data['from_currency'], to_currency=data['to_currency'])
      rate = self.forex_service.get_current_rate(data['from_currency'], data['to_currency'])
      return Response({'converted_amount': float(converted_amount), 'rate': float(rate)})
    except ValueError as e:
      return Response({'detail': str(e)}, status=400)
  
  @extend_schema(
    summary = 'only admin can update Exchange Rate',
    description = 'Manual override for exchange rates. Writing here automatically invalidates the Redis cache for the specific currency pair and cascades the event.',
    request={'application/json': {'type': 'object', 'properties': {'from_currency': {'type': 'string'}, 'to_currency': {'type': 'string'}, 'rate': {'type': 'number'}, 'source': {'type': 'string', 'default': 'manual'}},
      'required': ['from_currency', 'to_currency', 'rate']}},
    responses={201: {'type': 'object', 'properties': {'message': {'type': 'string'}}}})
  @action(detail=False, methods=['post'])
  def update_rate(self, request):     
    serializer = RateUpdateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    ExchangeRate.objects.create(from_currency=serializer.validated_data['from_currency'].lower(), to_currency=serializer.validated_data['to_currency'].lower(),
      rate=serializer.validated_data['rate'], source=serializer.validated_data.get('source', 'manual'), effective_from=timezone.now())
    return Response({"message": 'the rate is updated'}, status=201)