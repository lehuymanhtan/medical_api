"""
Custom DRF throttle classes using trusted-proxy-aware client IP extraction.
"""
from rest_framework.throttling import (
    AnonRateThrottle,
    SimpleRateThrottle,
    UserRateThrottle,
)

from mainAPI.utils.request import get_client_ip


class ClientIPIdentMixin:
    """Resolve client identity via get_client_ip(), falling back to DRF's default get_ident()."""

    def get_ident(self, request):
        client_ip = get_client_ip(request)
        if client_ip:
            return client_ip
        return super().get_ident(request)


class ClientIPAnonRateThrottle(ClientIPIdentMixin, AnonRateThrottle):
    scope = 'anon'


class ClientIPUserRateThrottle(ClientIPIdentMixin, UserRateThrottle):
    scope = 'user'


class BaseIPRateThrottle(ClientIPIdentMixin, SimpleRateThrottle):
    """Throttle strictly by client IP regardless of authentication headers."""

    def get_cache_key(self, request, view):
        return self.cache_format % {
            'scope': self.scope,
            'ident': self.get_ident(request),
        }


class LoginRateThrottle(BaseIPRateThrottle):
    scope = 'login'


class ForgotPasswordRateThrottle(BaseIPRateThrottle):
    scope = 'forgot_password'


class ResetPasswordRateThrottle(BaseIPRateThrottle):
    scope = 'reset_password'


class TokenRefreshRateThrottle(BaseIPRateThrottle):
    scope = 'token_refresh'
