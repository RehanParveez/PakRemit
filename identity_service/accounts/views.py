from rest_framework import viewsets, permissions
from rest_framework.response import Response
from rest_framework.decorators import action
from rest_framework_simplejwt.views import TokenObtainPairView
from accounts.serializers.detail import UserSerializer, UserSerializer, CustomTokenObtainPairSerializer
from accounts.models import User
from accounts.serializers.detail import UpdatePasswordSerializer
from accounts.services import AuthService
from drf_spectacular.utils import extend_schema, OpenApiResponse

class AuthViewSet(viewsets.GenericViewSet):
  permission_classes = [permissions.AllowAny]
  serializer_class = UserSerializer
  
  @extend_schema(
    summary = 'Register a new user',
    description = 'Creates a default baseline user account inside the PakRemit identity system.',
    responses={201: OpenApiResponse(description='the user is created.')}
  )
  @action(detail=False, methods=['post'])
  def register(self, request):
    serializer = self.get_serializer(data=request.data)
    if serializer.is_valid():
      user = serializer.save()
      return Response({'status': 'success', 'message': 'the user is registered', 'data': {'user_id': user.id}}, status=201)  
    return Response(serializer.errors, status=400)

@extend_schema(
  summary = 'User Authentication using JWT',
  description = 'Authenticates credens. & issues access and refresh JWT tokens.'
)
class CustomTokenObtainPairView(TokenObtainPairView):
  serializer_class = CustomTokenObtainPairSerializer

class UserViewSet(viewsets.GenericViewSet):
  queryset = User.objects.all()
  permission_classes = [permissions.IsAuthenticated]
  serializer_class = UserSerializer
  
  def get_queryset(self):
    return self.queryset.filter(id=self.request.user.id)
  
  @extend_schema(
    summary = 'Get authenticated user profile',
    description = 'Fetches account data for the current authenticated token context.'
  )
  @action(detail=False, methods=['get'])
  def profile(self, request):
    serializer = self.get_serializer(request.user)
    return Response(serializer.data)
  
  @extend_schema(
    summary = 'Update account password',
    description = 'Changes the account password after checking validation parameters.',
    request=UpdatePasswordSerializer
  )
  @action(detail=False, methods=['patch'])
  def update_password(self, request):
    serializer = UpdatePasswordSerializer(data=request.data, user=request.user)
    if serializer.is_valid():
      AuthService.update_password(request.user, serializer.validated_data['new_password'])
      return Response({'message': 'the password is upd'}, status=200)
    return Response(serializer.errors, status=400)