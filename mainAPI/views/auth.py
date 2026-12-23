"""
Authentication Views
"""
from django.contrib.auth import authenticate
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from drf_spectacular.utils import extend_schema, OpenApiExample
from rest_framework import status
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.token_blacklist.models import (
    BlacklistedToken,
    OutstandingToken,
)
from rest_framework_simplejwt.tokens import RefreshToken

from mainAPI.models import AuditLog, User
from mainAPI.serializers.user import (
    UserProfileSerializer,
    LoginRequestSerializer,
    LoginResponseSerializer,
    ChangePasswordRequestSerializer
)
from mainAPI.throttles import LoginRateThrottle, TokenRefreshRateThrottle
from mainAPI.utils.request import get_client_ip


def revoke_user_refresh_tokens(user):
    """Blacklist all outstanding refresh tokens for the given user."""
    for token in OutstandingToken.objects.filter(user=user):
        BlacklistedToken.objects.get_or_create(token=token)


class LoginView(APIView):
    """
    Public login endpoint
    Returns JWT tokens and user profile
    """
    permission_classes = [AllowAny]
    throttle_classes = [LoginRateThrottle]
    
    @extend_schema(
        tags=['Auth'],
        operation_id='login',
        summary='Đăng nhập vào hệ thống',
        description='Xác thực người dùng và trả về JWT token cùng thông tin hồ sơ.',
        request=LoginRequestSerializer,
        responses={
            200: LoginResponseSerializer,
            429: {'description': 'Quá nhiều yêu cầu đăng nhập. Vui lòng thử lại sau.'},
        },
        examples=[
            OpenApiExample(
                'Login Example',
                value={
                    'username': 'student001',
                    'password': 'password123'
                },
                request_only=True,
            ),
            OpenApiExample(
                'Login Response',
                value={
                    'token': 'eyJ0eXAiOiJKV1QiLCJhbGc...',
                    'refresh': 'eyJ0eXAiOiJKV1QiLCJhbGc...',
                    'user': {
                        'id': '123e4567-e89b-12d3-a456-426614174000',
                        'full_name': 'Nguyễn Văn A',
                        'role': 'STUDENT',
                        'student_id': 'SV001'
                    }
                },
                response_only=True,
            )
        ],
    )
    def post(self, request):
        """
        Authenticate user and return JWT tokens
        """
        username = request.data.get('username')
        password = request.data.get('password')
        
        if not username or not password:
            return Response(
                {'error': 'Username and password are required'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # Authenticate user
        user = authenticate(username=username, password=password)
        
        if user is None:
            return Response(
                {'error': 'Invalid credentials'},
                status=status.HTTP_401_UNAUTHORIZED
            )
        
        if not user.is_active:
            return Response(
                {'error': 'Account is inactive'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        # Generate JWT tokens
        refresh = RefreshToken.for_user(user)
        
        # Create audit log
        AuditLog.objects.create(
            user=user,
            action=AuditLog.Action.USER_LOGIN,
            model_name='User',
            object_id=user.id,
            object_repr=str(user),
            ip_address=get_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', '')[:500],
        )
        
        # Serialize user data
        user_serializer = UserProfileSerializer(user)
        
        return Response({
            'token': str(refresh.access_token),
            'refresh': str(refresh),
            'user': user_serializer.data
        }, status=status.HTTP_200_OK)


class RefreshTokenView(APIView):
    """
    Refresh access token using refresh token
    """
    permission_classes = [AllowAny]
    throttle_classes = [TokenRefreshRateThrottle]
    
    @extend_schema(
        tags=['Auth'],
        operation_id='refreshToken',
        summary='Làm mới access token',
        description='Sử dụng refresh token để lấy cặp access token và refresh token mới (xoay vòng token và thu hồi token cũ).',
        request={
            'application/json': {
                'type': 'object',
                'properties': {
                    'refresh': {
                        'type': 'string',
                        'description': 'Refresh token nhận được từ đăng nhập'
                    }
                },
                'required': ['refresh']
            }
        },
        responses={
            200: {
                'type': 'object',
                'properties': {
                    'token': {'type': 'string', 'description': 'Access token mới'},
                    'refresh': {'type': 'string', 'description': 'Refresh token mới (đã xoay vòng)'},
                }
            },
            400: {'description': 'Thiếu refresh token'},
            401: {'description': 'Refresh token không hợp lệ hoặc hết hạn'},
            429: {'description': 'Quá nhiều yêu cầu làm mới token. Vui lòng thử lại sau.'},
        },
        examples=[
            OpenApiExample(
                'Refresh Token Request',
                value={
                    'refresh': 'eyJ0eXAiOiJKV1QiLCJhbGc...'
                },
                request_only=True,
            ),
            OpenApiExample(
                'Refresh Token Response',
                value={
                    'token': 'eyJ0eXAiOiJKV1QiLCJhbGc...',
                    'refresh': 'eyJ0eXAiOiJKV1QiLCJhbGc...',
                },
                response_only=True,
            )
        ],
    )
    def post(self, request):
        """
        Generate new access and rotated refresh token from refresh token
        """
        refresh_token = request.data.get('refresh')
        
        if not refresh_token or not isinstance(refresh_token, str) or not refresh_token.strip():
            return Response(
                {'error': 'Refresh token is required'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        try:
            serializer = TokenRefreshSerializer(data={'refresh': refresh_token})
            serializer.is_valid(raise_exception=True)
            validated = serializer.validated_data
            
            return Response({
                'token': validated['access'],
                'refresh': validated.get('refresh', refresh_token),
            }, status=status.HTTP_200_OK)
        
        except (TokenError, AuthenticationFailed, User.DoesNotExist):
            return Response(
                {'error': 'Invalid or expired refresh token'},
                status=status.HTTP_401_UNAUTHORIZED
            )


class ChangePasswordView(APIView):
    """
    Change user password endpoint
    """
    permission_classes = [IsAuthenticated]
    
    @extend_schema(
        tags=['Auth'],
        operation_id='changePassword',
        summary='Đổi mật khẩu người dùng',
        description=(
            'Cho phép người dùng đã xác thực thay đổi mật khẩu của họ. '
            'Mật khẩu mới phải đáp ứng các quy tắc kiểm tra độ mạnh bảo mật và tất cả phiên đăng nhập (refresh token) hiện tại sẽ bị thu hồi.'
        ),
        request=ChangePasswordRequestSerializer,
        responses={
            200: {'description': 'Đổi mật khẩu thành công'},
            400: {'description': 'Mật khẩu cũ không chính xác, mật khẩu mới không đủ mạnh hoặc dữ liệu không hợp lệ'}
        },
        examples=[
            OpenApiExample(
                'Change Password Request',
                value={
                    'old_password': 'currentpassword123',
                    'new_password': 'newpassword123'
                },
                request_only=True,
            )
        ]
    )
    def post(self, request):
        serializer = ChangePasswordRequestSerializer(data=request.data)
        if serializer.is_valid():
            old_password = serializer.validated_data.get('old_password')
            new_password = serializer.validated_data.get('new_password')
            
            user = request.user
            if not user.check_password(old_password):
                return Response(
                    {'error': 'Mật khẩu cũ không chính xác'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            
            try:
                validate_password(new_password, user=user)
            except ValidationError as exc:
                return Response(
                    {'error': exc.messages},
                    status=status.HTTP_400_BAD_REQUEST
                )
            
            with transaction.atomic():
                # Set the new password and save the user
                user.set_password(new_password)
                user.save()
                
                # Revoke all existing refresh tokens for this user
                revoke_user_refresh_tokens(user)
                
                # Create audit log
                AuditLog.objects.create(
                    user=user,
                    action=AuditLog.Action.USER_CHANGE_PASSWORD,
                    model_name='User',
                    object_id=user.id,
                    object_repr=str(user),
                    ip_address=get_client_ip(request),
                    user_agent=request.META.get('HTTP_USER_AGENT', '')[:500],
                )
            
            return Response(
                {'message': 'Đổi mật khẩu thành công'},
                status=status.HTTP_200_OK
            )
            
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class LogoutView(APIView):
    """
    Logout user endpoint
    """
    permission_classes = [IsAuthenticated]
    
    @extend_schema(
        tags=['Auth'],
        operation_id='logout',
        summary='Đăng xuất khỏi hệ thống',
        description='Đưa refresh token vào blacklist để thu hồi quyền truy cập.',
        request={
            'application/json': {
                'type': 'object',
                'properties': {
                    'refresh': {
                        'type': 'string',
                        'description': 'Refresh token cần thu hồi'
                    }
                },
                'required': ['refresh']
            }
        },
        responses={
            200: {'description': 'Đăng xuất thành công'},
            400: {'description': 'Thiếu hoặc sai refresh token'}
        }
    )
    def post(self, request):
        try:
            refresh_token = request.data.get('refresh')
            if not refresh_token or not isinstance(refresh_token, str):
                return Response({'error': 'Refresh token is required'}, status=status.HTTP_400_BAD_REQUEST)
                
            token = RefreshToken(refresh_token)
            if str(token.get('user_id')) != str(request.user.id):
                return Response({'error': 'Invalid or expired refresh token'}, status=status.HTTP_400_BAD_REQUEST)
            token.blacklist()
            
            # Create audit log
            AuditLog.objects.create(
                user=request.user,
                action=AuditLog.Action.USER_LOGOUT,
                model_name='User',
                object_id=request.user.id,
                object_repr=str(request.user),
                ip_address=get_client_ip(request),
                user_agent=request.META.get('HTTP_USER_AGENT', '')[:500],
            )
            
            return Response({'message': 'Đăng xuất thành công'}, status=status.HTTP_200_OK)
        except TokenError:
            return Response({'error': 'Invalid or expired refresh token'}, status=status.HTTP_400_BAD_REQUEST)

