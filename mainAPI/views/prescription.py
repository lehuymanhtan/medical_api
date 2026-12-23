"""
Prescription (medicines) Views
Nested under /examinations/{examination_pk}/medicines/
"""
from django.shortcuts import get_object_or_404
from rest_framework import viewsets, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from drf_spectacular.utils import extend_schema, extend_schema_view, OpenApiExample
from mainAPI.models import Examination, Prescription, User
from mainAPI.serializers.examination import PrescriptionSerializer, PrescriptionCreateSerializer
from mainAPI.permissions import IsDoctor, IsDoctorOrOwnerReadOnly


@extend_schema_view(
    list=extend_schema(
        summary='Danh sách thuốc của phiên khám',
        tags=['Doctor Workflow', 'Patient Dashboard'],
        description='Lấy danh sách các loại thuốc đã được kê cho phiên khám này. Bác sĩ có thể xem tất cả, sinh viên chỉ có thể xem thuốc từ phiên khám đã hoàn tất (COMPLETED) của chính mình.'
    ),
    retrieve=extend_schema(
        summary='Chi tiết một loại thuốc đã kê',
        tags=['Doctor Workflow', 'Patient Dashboard'],
        description='Xem chi tiết thuốc. Sinh viên chỉ có thể xem nếu thuộc phiên khám đã hoàn tất (COMPLETED) của mình.'
    ),
    create=extend_schema(
        summary='Thêm thuốc vào đơn thuốc',
        tags=['Doctor Workflow'],
        description='Chỉ bác sĩ tạo phiên khám (hoặc Admin) mới có quyền thêm thuốc khi phiên khám đang ở trạng thái DRAFT.',
        responses={
            201: PrescriptionCreateSerializer,
            400: {'description': 'Dữ liệu không hợp lệ hoặc phiên khám đã hoàn tất (COMPLETED)'},
            403: {'description': 'Không có quyền chỉnh sửa đơn thuốc của phiên khám này'},
            404: {'description': 'Không tìm thấy phiên khám'},
        },
        examples=[
            OpenApiExample(
                'Thêm thuốc',
                value={
                    'name': 'Paracetamol 500mg',
                    'morning': True,
                    'evening': True,
                    'before_meal': False,
                    'quantity': 10,
                    'summary': 'Uống sau khi ăn'
                },
                request_only=True,
            )
        ]
    ),
    update=extend_schema(
        summary='Cập nhật thông tin thuốc',
        tags=['Doctor Workflow'],
        description='Chỉ bác sĩ tạo phiên khám (hoặc Admin) mới có quyền cập nhật thuốc khi phiên khám đang ở trạng thái DRAFT.',
    ),
    partial_update=extend_schema(
        summary='Cập nhật một phần thông tin thuốc',
        tags=['Doctor Workflow'],
        description='Chỉ bác sĩ tạo phiên khám (hoặc Admin) mới có quyền cập nhật thuốc khi phiên khám đang ở trạng thái DRAFT.',
        responses={
            200: PrescriptionCreateSerializer,
            400: {'description': 'Dữ liệu không hợp lệ hoặc phiên khám đã hoàn tất (COMPLETED)'},
            403: {'description': 'Không có quyền chỉnh sửa đơn thuốc của phiên khám này'},
            404: {'description': 'Không tìm thấy phiên khám hoặc thuốc'},
        },
    ),
    destroy=extend_schema(
        summary='Xóa thuốc khỏi đơn thuốc',
        tags=['Doctor Workflow'],
        description='Chỉ bác sĩ tạo phiên khám (hoặc Admin) mới có quyền xóa thuốc khi phiên khám đang ở trạng thái DRAFT.',
        responses={
            204: None,
            400: {'description': 'Phiên khám đã hoàn tất (COMPLETED), không thể xóa thuốc'},
            403: {'description': 'Không có quyền chỉnh sửa đơn thuốc của phiên khám này'},
            404: {'description': 'Không tìm thấy phiên khám hoặc thuốc'},
        },
    )
)
class PrescriptionViewSet(viewsets.ModelViewSet):
    """
    CRUD for individual prescription items under an examination.
    Doctors can read/write, students can only read their own.
    """
    permission_classes = [IsDoctorOrOwnerReadOnly]

    def get_permissions(self):
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            return [IsDoctor()]
        return [IsDoctorOrOwnerReadOnly()]

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return Prescription.objects.none()
        qs = Prescription.objects.filter(
            examination_id=self.kwargs['examination_id'],
            examination__is_deleted=False,
        ).select_related('examination')
        if hasattr(self.request.user, 'role') and self.request.user.role == User.Role.STUDENT:
            qs = qs.filter(
                examination__patient=self.request.user,
                examination__status=Examination.Status.COMPLETED
            )
        return qs

    def get_serializer_class(self):
        if self.action in ['create', 'update', 'partial_update']:
            return PrescriptionCreateSerializer
        return PrescriptionSerializer

    def _get_writable_examination(self, examination=None):
        if examination is None:
            examination = get_object_or_404(
                Examination,
                pk=self.kwargs['examination_id'],
                is_deleted=False,
            )
        if (
            examination.doctor != self.request.user
            and self.request.user.role != User.Role.ADMIN
            and not self.request.user.is_superuser
        ):
            raise PermissionDenied('You can only modify prescriptions for your own examinations')
        if examination.status == Examination.Status.COMPLETED:
            raise ValidationError({'error': 'Cannot modify prescriptions of a finalized examination'})
        return examination

    def list(self, request, *args, **kwargs):
        get_object_or_404(
            Examination,
            pk=self.kwargs['examination_id'],
            is_deleted=False,
        )
        return super().list(request, *args, **kwargs)

    def create(self, request, *args, **kwargs):
        self._writable_examination = self._get_writable_examination()
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        examination = getattr(self, '_writable_examination', None) or self._get_writable_examination()
        serializer.save(examination=examination)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', False)
        instance = self.get_object()
        self._writable_examination = self._get_writable_examination(instance.examination)
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        if getattr(instance, '_prefetched_objects_cache', None):
            instance._prefetched_objects_cache = {}
        return Response(serializer.data)

    def perform_update(self, serializer):
        if not getattr(self, '_writable_examination', None):
            self._get_writable_examination(serializer.instance.examination)
        serializer.save()

    def perform_destroy(self, instance):
        self._get_writable_examination(instance.examination)
        instance.delete()
