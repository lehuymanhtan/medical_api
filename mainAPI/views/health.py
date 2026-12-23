"""
Health check and utility views
"""
import logging

import redis
from django.conf import settings
from django.db import connection
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

logger = logging.getLogger(__name__)


class HealthCheckView(APIView):
    """
    Public health check endpoint for monitoring
    Checks database and Redis connectivity
    """
    permission_classes = [AllowAny]

    @extend_schema(
        exclude=True,  # Exclude from API documentation as it's a monitoring endpoint
    )
    def get(self, request):
        """
        Returns health status of the application
        """
        health_status = {
            'status': 'healthy',
            'database': 'unknown',
            'redis': 'unknown',
        }

        # Check database connectivity
        try:
            connection.ensure_connection()
            health_status['database'] = 'connected'
        except Exception as e:
            logger.error("Health check database connection failed: %s", e)
            health_status['database'] = f'error: {str(e)}' if settings.DEBUG else 'disconnected'
            health_status['status'] = 'unhealthy'

        # Check Redis connectivity
        redis_client = None
        try:
            redis_client = redis.Redis.from_url(
                settings.CELERY_BROKER_URL,
                socket_connect_timeout=2,
                socket_timeout=2,
            )
            if redis_client.ping():
                health_status['redis'] = 'connected'
            else:
                health_status['redis'] = 'disconnected'
                health_status['status'] = 'unhealthy'
        except Exception as e:
            logger.error("Health check Redis connection failed: %s", e)
            health_status['redis'] = f'error: {str(e)}' if settings.DEBUG else 'disconnected'
            health_status['status'] = 'unhealthy'
        finally:
            if redis_client is not None:
                try:
                    redis_client.close()
                except Exception:
                    pass

        # Return appropriate status code
        if health_status['status'] == 'healthy':
            return Response(health_status, status=status.HTTP_200_OK)
        else:
            return Response(health_status, status=status.HTTP_503_SERVICE_UNAVAILABLE)
