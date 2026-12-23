import uuid

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.forms import AdminUserCreationForm, UserChangeForm, UsernameField
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from .models import (
    User, PatientProfile, DoctorProfile, Appointment, 
    Examination, Prescription, Ticket, TicketReply, UploadedFile, AuditLog,
    PasswordResetToken
)


def _build_placeholder_email(username: str, exclude_pk=None) -> str:
    candidate = f"{username}@placeholder.local".lower()
    try:
        validate_email(candidate)
    except ValidationError:
        candidate = f"user-{uuid.uuid4().hex[:12]}@placeholder.local"

    qs = User.objects.filter(email__iexact=candidate)
    if exclude_pk is not None:
        qs = qs.exclude(pk=exclude_pk)
    if qs.exists():
        candidate = f"user-{uuid.uuid4().hex[:12]}@placeholder.local"
    return candidate


class UserAdminFormCleanMixin:
    auto_populate_student_id = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'email' in self.fields:
            self.fields['email'].required = False
            self.fields['email'].help_text = (
                "Để trống sẽ tự động tạo email tạm (<username>@placeholder.local)."
            )

    def clean_student_id(self):
        value = (self.cleaned_data.get('student_id') or '').strip()
        return value or None

    def clean(self):
        cleaned_data = super().clean()
        exclude_pk = self.instance.pk if self.instance and not self.instance._state.adding else None

        username = (
            cleaned_data.get('username')
            or (getattr(self.instance, 'username', '') if exclude_pk else '')
            or ''
        ).strip()
        if username and 'username' not in self.errors:
            qs = User.objects.filter(username__iexact=username)
            if exclude_pk is not None:
                qs = qs.exclude(pk=exclude_pk)
            if qs.exists():
                self.add_error('username', f"Username '{username}' đã tồn tại.")

        raw_email = (cleaned_data.get('email') or '').strip().lower()
        if raw_email:
            qs = User.objects.filter(email__iexact=raw_email)
            if exclude_pk is not None:
                qs = qs.exclude(pk=exclude_pk)
            if qs.exists():
                self.add_error('email', f"Email '{raw_email}' đã được sử dụng.")
            cleaned_data['email'] = raw_email
        elif username:
            cleaned_data['email'] = _build_placeholder_email(username, exclude_pk=exclude_pk)

        role = cleaned_data.get('role')
        student_id = cleaned_data.get('student_id') or None
        if self.auto_populate_student_id and role == User.Role.STUDENT and not student_id and username:
            student_id = username

        if student_id:
            qs = User.objects.filter(student_id__iexact=student_id)
            if exclude_pk is not None:
                qs = qs.exclude(pk=exclude_pk)
            if qs.exists():
                self.add_error('student_id', f"Mã sinh viên '{student_id}' đã tồn tại.")
        cleaned_data['student_id'] = student_id

        return cleaned_data


class CustomUserCreationForm(UserAdminFormCleanMixin, AdminUserCreationForm):
    auto_populate_student_id = True

    class Meta(AdminUserCreationForm.Meta):
        model = User
        fields = (
            'username',
            'full_name',
            'email',
            'role',
            'student_id',
            'cohort',
            'class_name',
            'phone_number',
            'sex',
            'date_of_birth',
            'address',
            'is_active',
            'is_staff',
            'is_superuser',
        )
        field_classes = {'username': UsernameField}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'role' in self.fields and not self.initial.get('role'):
            self.fields['role'].initial = User.Role.STUDENT


class CustomUserChangeForm(UserAdminFormCleanMixin, UserChangeForm):
    class Meta(UserChangeForm.Meta):
        model = User
        fields = '__all__'
        field_classes = {'username': UsernameField}


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    form = CustomUserChangeForm
    add_form = CustomUserCreationForm

    list_display = ['username', 'full_name', 'email', 'role', 'is_active', 'created_at']
    list_filter = ['role', 'is_active', 'created_at']
    search_fields = ['username', 'email', 'full_name', 'student_id']
    ordering = ['-created_at']
    
    fieldsets = (
        (None, {'fields': ('id', 'username', 'password')}),
        ('Personal Info', {'fields': ('first_name', 'last_name', 'full_name', 'email', 'phone_number', 'student_id', 'cohort', 'class_name', 'sex', 'date_of_birth', 'address')}),
        ('Role', {'fields': ('role',)}),
        ('Permissions', {'fields': ('is_active', 'is_staff', 'is_superuser', 'groups', 'user_permissions')}),
        ('Important dates', {'fields': ('last_login', 'date_joined', 'created_at', 'updated_at')}),
    )
    add_fieldsets = (
        (
            None,
            {
                'classes': ('wide',),
                'fields': ('username', 'usable_password', 'password1', 'password2'),
            },
        ),
        (
            'Personal Info',
            {
                'fields': (
                    'full_name',
                    'email',
                    'phone_number',
                    'student_id',
                    'cohort',
                    'class_name',
                    'sex',
                    'date_of_birth',
                    'address',
                ),
            },
        ),
        (
            'Role & Permissions',
            {
                'fields': ('role', 'is_active', 'is_staff', 'is_superuser'),
            },
        ),
    )
    readonly_fields = ['id', 'created_at', 'updated_at', 'date_joined', 'last_login']

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if obj.role == User.Role.STUDENT:
            PatientProfile.objects.get_or_create(user=obj)


@admin.register(PatientProfile)
class PatientProfileAdmin(admin.ModelAdmin):
    list_display = ['user', 'blood_type', 'created_at']
    list_filter = ['blood_type', 'created_at']
    search_fields = ['user__full_name', 'user__email']
    readonly_fields = ['id', 'created_at', 'updated_at']
    
    fieldsets = (
        ('Identifiers', {'fields': ('id',)}),
        ('Patient', {'fields': ('user',)}),
        ('Medical Information', {'fields': ('blood_type', 'allergies', 'chronic_conditions')}),
        ('Vitals', {'fields': ('height', 'weight')}),
        ('Lab Results', {'fields': ('fasting_blood_sugar', 'hba1c', 'red_blood_cells', 'hemoglobin', 'hematocrit', 'white_blood_cells', 'platelets', 'creatinine', 'blood_urea_nitrogen', 'ast_sgot', 'alt_sgpt', 'total_bilirubin', 'total_cholesterol', 'ldl_cholesterol', 'hdl_cholesterol', 'triglycerides', 'sodium', 'potassium', 'calcium')}),
        ('Timestamps', {'fields': ('created_at', 'updated_at')}),
    )


@admin.register(DoctorProfile)
class DoctorProfileAdmin(admin.ModelAdmin):
    list_display = ['user', 'specialization', 'department', 'created_at']
    list_filter = ['specialization', 'department', 'created_at']
    search_fields = ['user__full_name', 'specialization', 'department']
    readonly_fields = ['id', 'created_at', 'updated_at']
    
    fieldsets = (
        ('Identifiers', {'fields': ('id',)}),
        ('Doctor', {'fields': ('user',)}),
        ('Professional Information', {'fields': ('specialization', 'department', 'bio')}),
        ('Timestamps', {'fields': ('created_at', 'updated_at')}),
    )


@admin.register(Appointment)
class AppointmentAdmin(admin.ModelAdmin):
    list_display = ['patient', 'appointment_date', 'status', 'created_at']
    list_filter = [
        'status',
        ('patient', admin.RelatedOnlyFieldListFilter),
        ('cancelled_by', admin.RelatedOnlyFieldListFilter),
        'appointment_date',
        'created_at',
    ]
    search_fields = ['patient__full_name', 'patient__email', 'reason']
    readonly_fields = ['id', 'created_at', 'updated_at']
    date_hierarchy = 'appointment_date'
    
    fieldsets = (
        ('Identifiers', {'fields': ('id',)}),
        ('Appointment Details', {'fields': ('patient', 'appointment_date', 'status', 'reason')}),
        ('Cancellation', {'fields': ('cancelled_by', 'cancellation_reason')}),
        ('Timestamps', {'fields': ('created_at', 'updated_at')}),
    )


@admin.register(Examination)
class ExaminationAdmin(admin.ModelAdmin):
    list_display = ['patient', 'doctor', 'status', 'examination_date', 'finalized_at']
    list_filter = [
        'status',
        ('patient', admin.RelatedOnlyFieldListFilter),
        ('doctor', admin.RelatedOnlyFieldListFilter),
        'examination_date',
        'finalized_at',
    ]
    search_fields = ['patient__full_name', 'doctor__full_name', 'symptoms', 'final_diagnosis']
    readonly_fields = ['id', 'examination_date', 'finalized_at', 'created_at', 'updated_at']
    date_hierarchy = 'examination_date'
    
    fieldsets = (
        ('Identifiers', {'fields': ('id',)}),
        ('Examination Info', {'fields': ('patient', 'doctor', 'appointment', 'status')}),
        ('Clinical Data', {'fields': ('symptoms', 'initial_diagnosis', 'notes')}),
        ('Final Diagnosis', {'fields': ('final_diagnosis',)}),
        ('Vital Signs', {'fields': ('blood_pressure', 'heart_rate', 'temperature')}),
        ('Timestamps', {'fields': ('examination_date', 'finalized_at', 'created_at', 'updated_at')}),
    )


@admin.register(Ticket)
class TicketAdmin(admin.ModelAdmin):
    list_display = ['subject', 'creator', 'assigned_to', 'status', 'created_at', 'resolved_at']
    list_filter = [
        'status',
        ('creator', admin.RelatedOnlyFieldListFilter),
        ('assigned_to', admin.RelatedOnlyFieldListFilter),
        'created_at',
        'resolved_at',
    ]
    search_fields = ['subject', 'creator__full_name', 'assigned_to__full_name']
    readonly_fields = ['id', 'created_at', 'updated_at', 'resolved_at', 'last_reply_at']
    date_hierarchy = 'created_at'
    
    fieldsets = (
        ('Identifiers', {'fields': ('id',)}),
        ('Ticket Details', {'fields': ('subject', 'status', 'creator', 'assigned_to')}),
        ('Related', {'fields': ('related_appointment',)}),
        ('Timestamps', {'fields': ('created_at', 'updated_at', 'last_reply_at', 'resolved_at')}),
    )


@admin.register(TicketReply)
class TicketReplyAdmin(admin.ModelAdmin):
    list_display = ['ticket', 'author', 'is_staff_reply', 'created_at']
    list_filter = [
        ('ticket', admin.RelatedOnlyFieldListFilter),
        ('author', admin.RelatedOnlyFieldListFilter),
        'is_staff_reply',
        'created_at',
    ]
    search_fields = ['ticket__subject', 'author__full_name', 'content']
    readonly_fields = ['id', 'created_at', 'updated_at']
    
    fieldsets = (
        ('Identifiers', {'fields': ('id',)}),
        ('Reply Info', {'fields': ('ticket', 'author', 'is_staff_reply')}),
        ('Content', {'fields': ('content', 'attachment_url')}),
        ('Timestamps', {'fields': ('created_at', 'updated_at')}),
    )


@admin.register(UploadedFile)
class UploadedFileAdmin(admin.ModelAdmin):
    list_display = ['file_name', 'uploaded_by', 'mime_type', 'file_size', 'created_at']
    list_filter = ['mime_type', 'created_at']
    search_fields = ['file_name', 'uploaded_by__full_name']
    readonly_fields = ['id', 'created_at']
    
    fieldsets = (
        ('Identifiers', {'fields': ('id',)}),
        ('File Info', {'fields': ('file', 'file_name', 'file_size', 'mime_type', 'url')}),
        ('Uploaded By', {'fields': ('uploaded_by',)}),
        ('Associations', {'fields': ('examination', 'ticket_reply')}),
        ('Timestamp', {'fields': ('created_at',)}),
    )


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ['action', 'user', 'model_name', 'object_repr', 'timestamp', 'ip_address']
    list_filter = ['action', 'model_name', 'timestamp']
    search_fields = ['user__full_name', 'object_repr', 'ip_address']
    readonly_fields = ['user', 'action', 'model_name', 'object_id', 'object_repr', 
                       'changes', 'additional_data', 'ip_address', 'user_agent', 'timestamp', 'id']
    date_hierarchy = 'timestamp'
    
    fieldsets = (
        ('Identifiers', {'fields': ('id',)}),
        ('Action', {'fields': ('action', 'user', 'timestamp')}),
        ('Target Object', {'fields': ('model_name', 'object_id', 'object_repr')}),
        ('Details', {'fields': ('changes', 'additional_data')}),
        ('Request Info', {'fields': ('ip_address', 'user_agent')}),
    )
    
    def has_add_permission(self, request):
        return False
    
    def has_delete_permission(self, request, obj=None):
        return False

@admin.register(Prescription)
class PrescriptionAdmin(admin.ModelAdmin):
    list_display = ['name', 'examination', 'morning', 'evening', 'before_meal', 'quantity']
    list_filter = ['morning', 'evening', 'before_meal']
    search_fields = ['name', 'examination__patient__full_name']


@admin.register(PasswordResetToken)
class PasswordResetTokenAdmin(admin.ModelAdmin):
    list_display = ['user', 'created_at', 'expires_at', 'is_used']
    list_filter = ['is_used', 'created_at']
    search_fields = ['user__full_name', 'user__email']
    readonly_fields = ['id', 'user', 'token', 'created_at', 'expires_at']

    def has_add_permission(self, request):
        return False
