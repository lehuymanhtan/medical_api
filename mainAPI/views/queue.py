from rest_framework import viewsets, status
from rest_framework.response import Response
from rest_framework.decorators import action
from django.utils import timezone
from django.db.models import Max
from django.db import transaction, IntegrityError
from rest_framework.permissions import IsAuthenticated
from drf_spectacular.utils import extend_schema, extend_schema_view
from mainAPI.models import QueueEntry, User
from mainAPI.serializers.queue import (
    QueueEntrySerializer, 
    QueueEntryCreateSerializer, 
    QueueEntryStatusUpdateSerializer
)
from mainAPI.utils.fcm import send_fcm_notification

@extend_schema_view(
    list=extend_schema(
        tags=['Queue'],
        summary='Danh sách hàng đợi hôm nay',
        description='Lấy danh sách tất cả các số thứ tự được xếp hàng trong ngày hôm nay. Mặc định chỉ lấy các phiếu của ngày hiện tại.'
    ),
    retrieve=extend_schema(
        tags=['Queue'],
        summary='Lấy thông tin chi tiết một số thứ tự',
        description='Xem thông tin chi tiết của một số thứ tự cụ thể trong hàng đợi.'
    ),
    partial_update=extend_schema(
        tags=['Queue'],
        summary='Cập nhật trạng thái số thứ tự',
        description='Bác sĩ/Admin có thể cập nhật các trạng thái (WAITING, CALLED, COMPLETED, SKIPPED, CANCELLED).'
    )
)
class QueueEntryViewSet(viewsets.ModelViewSet):
    """
    Queue management endpoints
    """
    http_method_names = ['get', 'post', 'patch']
    
    def get_permissions(self):
        # We allow authenticated users to view the queue and join it.
        # Specific restrictions (e.g. for update or call_patient) are handled in the methods.
        return [IsAuthenticated()]
        
    def get_queryset(self):
        # Filter queue entries by today
        today = timezone.localdate()
        return QueueEntry.objects.filter(date=today).select_related('patient')
        
    def get_serializer_class(self):
        if self.action == 'create':
            return QueueEntryCreateSerializer
        elif self.action in ['partial_update', 'update']:
            return QueueEntryStatusUpdateSerializer
        return QueueEntrySerializer

    def update(self, request, *args, **kwargs):
        user = request.user

        # Only Admin and Doctor can manually update using generic patch mechanism
        if user.role not in [User.Role.DOCTOR, User.Role.ADMIN] and not user.is_superuser:
            return Response({'error': 'Chỉ nhân viên y tế mới có quyền cập nhật thủ công. Học sinh vui lòng sử dụng API Cancel nếu muốn hủy.'}, status=status.HTTP_403_FORBIDDEN)

        kwargs['partial'] = True
        return super().update(request, *args, **kwargs)

    @extend_schema(
        tags=['Queue'],
        summary='Hủy số thứ tự',
        description='Cho phép sinh viên tự hủy số thứ tự của chính mình.',
        request=None,
        responses={200: QueueEntrySerializer}
    )
    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        queue_entry = self.get_object()
        user = request.user
        
        if user.role != User.Role.STUDENT:
            return Response({'error': 'Chỉ sinh viên mới có thể sử dụng chức năng tự hủy phiếu.'}, status=status.HTTP_403_FORBIDDEN)
            
        if queue_entry.patient != user:
            return Response({'error': 'Bạn chỉ có thể hủy số thứ tự của chính mình.'}, status=status.HTTP_403_FORBIDDEN)
            
        if queue_entry.status != QueueEntry.Status.WAITING:
            return Response({'error': 'Chỉ có thể hủy khi đang chờ khám.'}, status=status.HTTP_400_BAD_REQUEST)
            
        queue_entry.status = QueueEntry.Status.CANCELLED
        queue_entry.save()
        
        return Response(QueueEntrySerializer(queue_entry).data, status=status.HTTP_200_OK)

    @extend_schema(
        tags=['Queue'],
        summary='Lấy số thứ tự',
        description='Bệnh nhân lấy số thứ tự khám bệnh xếp hàng cho ngày hôm nay.'
    )
    def create(self, request, *args, **kwargs):
        user = request.user
        if user.role != User.Role.STUDENT:
            return Response({'error': 'Only students can take a number.'}, status=status.HTTP_403_FORBIDDEN)
            
        today = timezone.localdate()

        while True:
            try:
                with transaction.atomic():
                    User.objects.select_for_update().get(pk=user.pk)
                    existing = QueueEntry.objects.filter(
                        patient=user,
                        date=today,
                        status__in=[QueueEntry.Status.WAITING, QueueEntry.Status.CALLED],
                    ).first()
                    if existing:
                        return Response(
                            {'error': 'You already have a valid number for today.', 'number': existing.number},
                            status=status.HTTP_400_BAD_REQUEST
                        )

                    max_number_entry = QueueEntry.objects.filter(date=today).aggregate(Max('number'))
                    max_number = max_number_entry['number__max'] or 0
                    new_number = max_number + 1

                    queue_entry = QueueEntry.objects.create(
                        patient=user,
                        date=today,
                        number=new_number,
                        status=QueueEntry.Status.WAITING
                    )
                break
            except IntegrityError:
                continue
        
        return Response(QueueEntrySerializer(queue_entry).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        tags=['Queue'],
        summary='Gọi bệnh nhân (Call Next)',
        description='Trạng thái số đang chờ được cập nhật thành CALLED và hệ thống tự động gửi FCM Notification tới điện thoại người dùng. Kèm theo thông báo trước cho bệnh nhân còn cách 5 số.',
        request=None,
        responses={200: QueueEntrySerializer}
    )
    @action(detail=True, methods=['post'])
    def call_patient(self, request, pk=None):
        queue_entry = self.get_object()
        
        # Check permissions for doctor
        if request.user.role not in [User.Role.DOCTOR, User.Role.ADMIN]:
            return Response({'error': 'Only staff can call next.'}, status=status.HTTP_403_FORBIDDEN)
            
        if queue_entry.status != QueueEntry.Status.WAITING:
            return Response({'error': 'Can only call waiting patients.'}, status=status.HTTP_400_BAD_REQUEST)
            
        queue_entry.status = QueueEntry.Status.CALLED
        queue_entry.save()
        
        # Send Notification to current called patient
        title = "Đến lượt của bạn!"
        body = f"Xin mời bệnh nhân {queue_entry.patient.full_name} có số thứ tự {queue_entry.number} vào phòng khám."
        send_fcm_notification(queue_entry.patient, title, body, data={'queue_id': str(queue_entry.id)})
        
        # Notification for patient 5 spots away
        today = timezone.localdate()
        upcoming_entries = list(
            QueueEntry.objects.filter(
                date=today,
                number__gt=queue_entry.number,
                status=QueueEntry.Status.WAITING,
            )
            .select_related('patient')
            .order_by('number')[4:5]
        )
        upcoming_entry = upcoming_entries[0] if upcoming_entries else None
        
        if upcoming_entry:
            upcoming_title = "Sắp đến lượt của bạn!"
            upcoming_body = f"Số thứ tự {upcoming_entry.number} sắp được gọi. Vui lòng chuẩn bị di chuyển đến phòng khám."
            send_fcm_notification(upcoming_entry.patient, upcoming_title, upcoming_body, data={'queue_id': str(upcoming_entry.id)})
        
        return Response(QueueEntrySerializer(queue_entry).data, status=status.HTTP_200_OK)

    @extend_schema(
        tags=['Queue'],
        operation_id='getCurrentQueue',
        summary='Lấy số đang được gọi (current queue)',
        description=(
            'Trả về số thứ tự đang được gọi hiện tại trong ngày hôm nay. '
            'Đây là số thứ tự có trạng thái CALLED gần nhất. '
            'Trả về null nếu chưa có số nào được gọi.'
        ),
        responses={200: QueueEntrySerializer},
        request=None,
    )
    @action(detail=False, methods=['get'], url_path='current')
    def current_queue(self, request):
        """
        GET /queues/current
        Returns the most recently called queue entry for today,
        or null if no entry has been called yet.
        """
        today = timezone.localdate()
        current_entry = (
            QueueEntry.objects
            .filter(date=today, status=QueueEntry.Status.CALLED)
            .order_by('-updated_at', '-number')
            .first()
        )

        if current_entry is None:
            return Response({'current': None}, status=status.HTTP_200_OK)

        return Response(
            {'current': QueueEntrySerializer(current_entry).data},
            status=status.HTTP_200_OK,
        )
