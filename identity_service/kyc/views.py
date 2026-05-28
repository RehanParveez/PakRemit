from rest_framework import viewsets, permissions
from kyc.models import KYCProfile
from kyc.permissions import AdminPermission
from parent.permissions import PakRemitPermission
from rest_framework.decorators import action
from kyc.serializers.basic import KYCSerializer1
from kyc.serializers.detail import KYCDetailSerializer
from kyc.services import KYCService, BiometricService
from rest_framework.response import Response
from drf_spectacular.utils import extend_schema

class KYCViewSet(viewsets.ModelViewSet):
  queryset = KYCProfile.objects.all()

  def get_permissions(self):
    if self.action == 'approve':
      return [AdminPermission()]
    if self.action == 'reject':
      return [AdminPermission()]
    if self.action == 'list':
      return [AdminPermission()]
    if self.action == 'submit':
      return [permissions.IsAuthenticated()]
    if self.action == 'verify_biometric':
      return [permissions.IsAuthenticated()]
    return [PakRemitPermission()]

  def get_serializer_class(self):
    if self.action == 'submit':
      return KYCSerializer1
    return KYCDetailSerializer

  def get_queryset(self):
    user = self.request.user
    auth_data = self.request.auth
    if user.is_staff:
      return self.queryset
    user_control = auth_data.get('control')
    if user_control == 'admin':
      return self.queryset
    return self.queryset.filter(user=user)
  
  @extend_schema(
    summary = 'Submit identity verifi. docs',
    description = 'Uploads front and back images of CNIC alongside a verification utility bill.',
    responses={201: KYCDetailSerializer}
  )
  @action(detail=False, methods=['post'])
  def submit(self, request):
    serializer = self.get_serializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    profile = KYCService.submit_kyc(user=request.user, cnic_front=serializer.validated_data.get('cnic_front_image'),
      cnic_back=serializer.validated_data.get('cnic_back_image'), utility_bill=serializer.validated_data.get('utility_bill_image'))
    response_serializer = KYCDetailSerializer(profile)
    return Response(response_serializer.data, status=201)
  
  @extend_schema(
    summary = 'Only Admin can approve KYC documentation profile',
    description = 'Evaluates a submitted profile and upgrades user capability into designated transaction tiers.',
    request={
      'application/json': {'type': 'object', 'properties': { 'tier': {'type': 'string', 'enum': ['tier1', 'tier2', 'tier3'], 'default': 'tier1'}
        }, 'required': ['tier']}})
  @action(detail=True, methods=['post'])
  def approve(self, request, pk=None):
    profile = self.get_object()
    target_tier = request.data.get('tier', 'tier1')
    valid_tiers = ['tier1', 'tier2', 'tier3']
    if target_tier not in valid_tiers:
      return Response({'err': 'wrong tier. it s/h be tier1, tier2, or tier3.'}, status=400)
    KYCService.approve_kyc(kyc_profile=profile, admin_user=request.user, tier=target_tier)
    return Response({'message': 'the KYC is approv.'})
  
  @extend_schema(
    summary = 'Only Admin can reject KYC documentation profile ',
    description = 'Marks verification profiling as rejected and stamps a validation context mismatch reason.',
    request={'application/json': {'type': 'object', 'properties': {'reason': {'type': 'string', 'default': 'unclear documents'}
      }, 'required': ['reason']}})
  @action(detail=True, methods=['post'])
  def reject(self, request, pk=None):
    profile = self.get_object()
    reason_text = request.data.get('reason', 'unclear documents')
    KYCService.reject_kyc(kyc_profile=profile, reason=reason_text, admin_user=request.user)
    return Response({'messag': 'the KYC is reject'})
  
  @extend_schema(
    summary = 'Verify biometric hash parameters with NADRA',
    description = 'Transmits raw fingerprint input matrices to external NADRA systems for remote biological auditing.',
    request={'application/json': {'type': 'object', 'properties': {'biometric_raw': {'type': 'string'}
      }, 'required': ['biometric_raw']}})
  @action(detail=False, methods=['post'])
  def verify_biometric(self, request):
    raw_input = request.data.get('biometric_raw')
    if not raw_input:
      return Response({'err': 'the data is need.'}, status=400)
    b_hash = BiometricService.hash_biometric_data(raw_input)
    is_valid = BiometricService.verify_with_nadra(b_hash)
    if not is_valid:
      return Response({'err': 'the verif has failed'}, status=400)      
    profile, created = KYCProfile.objects.get_or_create(user=request.user)
    profile.biometric_hash = b_hash
    profile.is_biometric_verified = True
    profile.save()
    return Response({'message': 'the biometric is verif'})