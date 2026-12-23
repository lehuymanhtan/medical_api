"""
Password Reset Views
Provides two public endpoints:
  POST /auth/forgot-password  – request a reset token (sent by email via Resend)
  POST /auth/reset-password   – consume the token and set a new password
"""
import logging
import secrets

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from drf_spectacular.utils import extend_schema, OpenApiExample
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from mainAPI.models import AuditLog, PasswordResetToken, User
from mainAPI.throttles import ForgotPasswordRateThrottle, ResetPasswordRateThrottle
from mainAPI.utils.email import send_password_reset_email
from mainAPI.utils.request import get_client_ip
from mainAPI.views.auth import revoke_user_refresh_tokens

logger = logging.getLogger(__name__)


class ForgotPasswordView(APIView):
    """
    Request a password reset token.
    A one-time token is generated and emailed to the user.
    Always returns 200 to prevent user enumeration.
    """
    permission_classes = [AllowAny]
    throttle_classes = [ForgotPasswordRateThrottle]

    @extend_schema(
        tags=['Auth'],
        operation_id='forgotPassword',
        summary='Yêu cầu đặt lại mật khẩu',
        description=(
            'Tạo mã OTP 8 chữ số và gửi qua email. '
            'Luôn trả về 200 để tránh lộ thông tin tài khoản tồn tại hay không.'
        ),
        request={
            'application/json': {
                'type': 'object',
                'properties': {
                    'email': {
                        'type': 'string',
                        'format': 'email',
                        'description': 'Địa chỉ email của tài khoản cần đặt lại mật khẩu'
                    }
                },
                'required': ['email']
            }
        },
        responses={
            200: {
                'type': 'object',
                'properties': {
                    'message': {'type': 'string'}
                }
            },
            400: {'description': 'Thiếu trường email'},
            429: {'description': 'Quá nhiều yêu cầu đặt lại mật khẩu. Vui lòng thử lại sau.'},
        },
        examples=[
            OpenApiExample(
                'Forgot Password Request',
                value={'email': 'user@example.com'},
                request_only=True,
            ),
            OpenApiExample(
                'Forgot Password Response',
                value={'message': 'Nếu email tồn tại, một liên kết đặt lại mật khẩu đã được gửi.'},
                response_only=True,
            ),
        ],
    )
    def post(self, request):
        raw_email = request.data.get('email', '')
        email = raw_email.strip().lower() if isinstance(raw_email, str) else ''

        if not email:
            return Response(
                {'error': 'Email là bắt buộc'},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Always return the same success response to prevent user enumeration
        generic_response = Response(
            {'message': 'Nếu email tồn tại, một mã đặt lại mật khẩu đã được gửi đến email của bạn.'},
            status=status.HTTP_200_OK
        )

        user = (
            User.objects.filter(email__iexact=email, is_active=True)
            .order_by('-created_at')
            .first()
        )
        if not user or user.email.endswith('@placeholder.local'):
            logger.info("Password reset requested for non-existent or placeholder email: %s", email)
            return generic_response

        # Invalidate any existing unused tokens for this user
        PasswordResetToken.objects.filter(user=user, is_used=False).update(is_used=True)

        # Generate a cryptographically secure 8-digit numeric code
        raw_token = f"{secrets.randbelow(100_000_000):08d}"

        PasswordResetToken.objects.create(user=user, token=raw_token)

        # Send the email
        email_sent = send_password_reset_email(
            recipient_email=user.email,
            recipient_name=user.full_name,
            reset_token=raw_token,
        )

        if not email_sent:
            logger.error("Could not dispatch reset email for user %s", user.id)

        return generic_response


class ResetPasswordView(APIView):
    """
    Consume a reset token and set a new password.
    """
    permission_classes = [AllowAny]
    throttle_classes = [ResetPasswordRateThrottle]

    @extend_schema(
        tags=['Auth'],
        operation_id='resetPassword',
        summary='Đặt lại mật khẩu bằng token',
        description=(
            'Xác thực mã OTP 8 chữ số và cập nhật mật khẩu mới cho người dùng. '
            'Mã OTP sẽ tự động bị vô hiệu hóa sau tối đa 5 lần nhập sai và thu hồi toàn bộ phiên đăng nhập cũ khi thành công.'
        ),
        request={
            'application/json': {
                'type': 'object',
                'properties': {
                    'email': {
                        'type': 'string',
                        'format': 'email',
                        'description': 'Địa chỉ email của tài khoản'
                    },
                    'token': {
                        'type': 'string',
                        'description': 'Mã OTP 8 chữ số nhận được qua email'
                    },
                    'new_password': {
                        'type': 'string',
                        'description': 'Mật khẩu mới (tối thiểu 8 ký tự)'
                    }
                },
                'required': ['email', 'token', 'new_password']
            }
        },
        responses={
            200: {
                'type': 'object',
                'properties': {
                    'message': {'type': 'string'}
                }
            },
            400: {'description': 'Token không hợp lệ, đã hết hạn (hoặc vượt quá 5 lần thử sai), hoặc mật khẩu không đủ mạnh'},
            429: {'description': 'Quá nhiều yêu cầu xác thực mã OTP. Vui lòng thử lại sau.'},
        },
        examples=[
            OpenApiExample(
                'Reset Password Request',
                value={
                    'email': 'user@example.com',
                    'token': '12345678',
                    'new_password': 'MyNewSecureP@ss1'
                },
                request_only=True,
            ),
            OpenApiExample(
                'Reset Password Response',
                value={'message': 'Đặt lại mật khẩu thành công.'},
                response_only=True,
            ),
        ],
    )
    def post(self, request):
        raw_email = request.data.get('email', '')
        raw_token = request.data.get('token', '')
        new_password = request.data.get('new_password', '')

        email = raw_email.strip().lower() if isinstance(raw_email, str) else ''
        token_str = raw_token.strip() if isinstance(raw_token, str) else ''

        if not email or not token_str or not new_password or not isinstance(new_password, str):
            return Response(
                {'error': 'Email, token và mật khẩu mới là bắt buộc'},
                status=status.HTTP_400_BAD_REQUEST
            )

        with transaction.atomic():
            reset_token = (
                PasswordResetToken.objects.select_for_update()
                .select_related('user')
                .filter(user__email__iexact=email, is_used=False)
                .order_by('-created_at')
                .first()
            )

            if not reset_token or not reset_token.is_valid():
                return Response(
                    {'error': 'Token không hợp lệ hoặc đã hết hạn'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            if not token_str.isascii() or not secrets.compare_digest(reset_token.token, token_str):
                reset_token.failed_attempts += 1
                if reset_token.failed_attempts >= PasswordResetToken.MAX_FAILED_ATTEMPTS:
                    reset_token.is_used = True
                reset_token.save(update_fields=['failed_attempts', 'is_used'])
                return Response(
                    {'error': 'Token không hợp lệ hoặc đã hết hạn'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            user = reset_token.user

            # Validate the new password against Django's validators before burning the token
            try:
                validate_password(new_password, user=user)
            except ValidationError as exc:
                return Response(
                    {'error': exc.messages},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # Mark token as used, update password, revoke sessions, and record audit log
            reset_token.is_used = True
            reset_token.save(update_fields=['is_used'])

            user.set_password(new_password)
            user.save(update_fields=['password'])

            revoke_user_refresh_tokens(user)

            AuditLog.objects.create(
                user=user,
                action=AuditLog.Action.USER_PASSWORD_RESET,
                model_name='User',
                object_id=user.id,
                object_repr=str(user),
                ip_address=get_client_ip(request),
                user_agent=request.META.get('HTTP_USER_AGENT', '')[:500],
            )

        logger.info("Password reset successful for user %s", user.id)

        return Response(
            {'message': 'Đặt lại mật khẩu thành công.'},
            status=status.HTTP_200_OK
        )
