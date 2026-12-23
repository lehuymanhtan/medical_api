from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import MagicMock, patch
import uuid

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from mainAPI.models import (
    Appointment,
    AuditLog,
    Examination,
    PasswordResetToken,
    PatientProfile,
    Prescription,
    QueueEntry,
    User,
)


class ExaminationPrescriptionWorkflowTests(TestCase):
    def setUp(self):
        self.client = APIClient()

        self.doctor = User.objects.create_user(
            username='dr_test',
            email='dr_test@example.com',
            password='Password123!',
            full_name='Dr. Test',
            role=User.Role.DOCTOR,
        )
        self.student = User.objects.create_user(
            username='SV001',
            email='sv001@example.com',
            password='Password123!',
            full_name='Student One',
            role=User.Role.STUDENT,
            student_id='SV001',
        )
        PatientProfile.objects.create(user=self.student)

    def _extract_results(self, data):
        return data['results'] if isinstance(data, dict) and 'results' in data else data

    def test_qr_prescribe_finalize_and_student_view_workflow(self):
        # 1. Doctor scans QR & creates examination (DRAFT)
        self.client.force_authenticate(user=self.doctor)
        lookup_res = self.client.get(f'/api/v1/patients/lookup?qr_code={self.student.id}')
        self.assertEqual(lookup_res.status_code, status.HTTP_200_OK)

        create_res = self.client.post(
            '/api/v1/examinations/',
            {
                'patient_id': str(self.student.id),
                'symptoms': 'Fever and headache',
                'initial_diagnosis': 'Suspected flu',
            },
            format='json',
        )
        self.assertEqual(create_res.status_code, status.HTTP_201_CREATED)
        exam_id = create_res.data['id']

        # 2. Doctor updates draft examination via PATCH (reproduces TypeError on partial kwarg)
        patch_res = self.client.patch(
            f'/api/v1/examinations/{exam_id}/',
            {'notes': 'Drink plenty of water'},
            format='json',
        )
        self.assertEqual(patch_res.status_code, status.HTTP_200_OK)
        self.assertEqual(patch_res.data['notes'], 'Drink plenty of water')

        # 3. Doctor prescribes medicine
        med_res = self.client.post(
            f'/api/v1/examinations/{exam_id}/medicines/',
            {
                'name': 'Paracetamol 500mg',
                'morning': True,
                'evening': True,
                'before_meal': False,
                'quantity': 10,
                'summary': 'Take after meals',
            },
            format='json',
        )
        self.assertEqual(med_res.status_code, status.HTTP_201_CREATED)
        med_id = str(Prescription.objects.get(examination_id=exam_id).id)

        # Before finalize (still DRAFT), student medicines list is empty
        self.client.force_authenticate(user=self.student)
        pre_meds_res = self.client.get('/api/v1/users/me/medicines')
        self.assertEqual(pre_meds_res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(self._extract_results(pre_meds_res.data)), 0)

        # 4. Doctor finalizes examination (reproduces AttributeError on Examination.prescription)
        self.client.force_authenticate(user=self.doctor)
        finalize_res = self.client.post(
            f'/api/v1/examinations/{exam_id}/finalize/',
            {
                'final_diagnosis': 'Seasonal Influenza',
                'notes': 'Rest for 3 days',
            },
            format='json',
        )
        self.assertEqual(finalize_res.status_code, status.HTTP_200_OK)
        self.assertEqual(finalize_res.data['status'], Examination.Status.COMPLETED)
        self.assertIsNotNone(finalize_res.data['finalized_at'])

        audit_log = AuditLog.objects.filter(
            action=AuditLog.Action.EXAMINATION_FINALIZED,
            object_id=exam_id,
        ).first()
        self.assertIsNotNone(audit_log)
        self.assertEqual(audit_log.additional_data['final_diagnosis'], 'Seasonal Influenza')
        self.assertEqual(len(audit_log.additional_data['medicines']), 1)
        self.assertEqual(audit_log.additional_data['medicines'][0]['name'], 'Paracetamol 500mg')

        # 5. Student views prescriptions and examination detail (reproduces READONLY_METHODS bug)
        self.client.force_authenticate(user=self.student)

        my_meds_res = self.client.get('/api/v1/users/me/medicines')
        self.assertEqual(my_meds_res.status_code, status.HTTP_200_OK)
        my_meds = self._extract_results(my_meds_res.data)
        self.assertEqual(len(my_meds), 1)
        self.assertEqual(my_meds[0]['name'], 'Paracetamol 500mg')

        exam_meds_res = self.client.get(f'/api/v1/examinations/{exam_id}/medicines/')
        self.assertEqual(exam_meds_res.status_code, status.HTTP_200_OK)
        exam_meds = self._extract_results(exam_meds_res.data)
        self.assertEqual(len(exam_meds), 1)

        exam_detail_res = self.client.get(f'/api/v1/examinations/{exam_id}/')
        self.assertEqual(exam_detail_res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(exam_detail_res.data['medicines']), 1)

        med_detail_res = self.client.get(f'/api/v1/examinations/{exam_id}/medicines/{med_id}/')
        self.assertEqual(med_detail_res.status_code, status.HTTP_200_OK)
        self.assertEqual(med_detail_res.data['name'], 'Paracetamol 500mg')

        # Student cannot modify or delete medicines
        forbidden_res = self.client.delete(f'/api/v1/examinations/{exam_id}/medicines/{med_id}/')
        self.assertEqual(forbidden_res.status_code, status.HTTP_403_FORBIDDEN)


class BugfixAuditRegressionTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

        self.admin = User.objects.create_user(
            username='admin_test',
            email='admin@example.com',
            password='Password123!',
            full_name='Admin User',
            role=User.Role.ADMIN,
        )
        self.doctor1 = User.objects.create_user(
            username='dr_one',
            email='dr1@example.com',
            password='Password123!',
            full_name='Dr. One',
            role=User.Role.DOCTOR,
        )
        self.doctor2 = User.objects.create_user(
            username='dr_two',
            email='dr2@example.com',
            password='Password123!',
            full_name='Dr. Two',
            role=User.Role.DOCTOR,
        )
        self.student1 = User.objects.create_user(
            username='SV101',
            email='sv101@example.com',
            password='Password123!',
            full_name='Student 101',
            role=User.Role.STUDENT,
            student_id='SV101',
        )
        PatientProfile.objects.create(user=self.student1)

        self.student2 = User.objects.create_user(
            username='SV102',
            email='sv102@placeholder.local',
            password='Password123!',
            full_name='Student 102',
            role=User.Role.STUDENT,
            student_id='SV102',
        )
        PatientProfile.objects.create(user=self.student2)

    def tearDown(self):
        cache.clear()

    def test_tickets_endpoint_is_removed(self):
        self.client.force_authenticate(user=self.student1)
        self.assertEqual(self.client.get('/api/v1/tickets/').status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(self.client.post('/api/v1/tickets/', {}).status_code, status.HTTP_404_NOT_FOUND)

    def test_critical_03_prescription_immutability_404_and_examination_soft_delete(self):
        self.client.force_authenticate(user=self.doctor1)

        # Non-existent examination_id returns 404 instead of 500
        bad_exam_id = uuid.uuid4()
        not_found_res = self.client.post(
            f'/api/v1/examinations/{bad_exam_id}/medicines/',
            {'name': 'Vitamin C', 'quantity': 5},
            format='json',
        )
        self.assertEqual(not_found_res.status_code, status.HTTP_404_NOT_FOUND)

        # Create appointment + draft examination
        appt = Appointment.objects.create(
            patient=self.student1,
            appointment_date=timezone.localdate(),
            reason='Checkup',
        )
        exam_res = self.client.post(
            '/api/v1/examinations/',
            {'patient_id': str(self.student1.id), 'appointment_id': str(appt.id), 'symptoms': 'Cough'},
            format='json',
        )
        self.assertEqual(exam_res.status_code, status.HTTP_201_CREATED)
        draft_exam_id = exam_res.data['id']

        # Other doctor cannot delete or prescribe on Doctor 1's draft examination
        self.client.force_authenticate(user=self.doctor2)
        other_del = self.client.delete(f'/api/v1/examinations/{draft_exam_id}/')
        self.assertEqual(other_del.status_code, status.HTTP_403_FORBIDDEN)
        other_med = self.client.post(
            f'/api/v1/examinations/{draft_exam_id}/medicines/',
            {'name': 'Amoxicillin', 'quantity': 10},
            format='json',
        )
        self.assertEqual(other_med.status_code, status.HTTP_403_FORBIDDEN)

        # Creator doctor soft-deletes DRAFT examination -> reverts appointment to PENDING
        self.client.force_authenticate(user=self.doctor1)
        del_res = self.client.delete(f'/api/v1/examinations/{draft_exam_id}/')
        self.assertEqual(del_res.status_code, status.HTTP_204_NO_CONTENT)

        deleted_exam = Examination.objects.get(id=draft_exam_id)
        self.assertTrue(deleted_exam.is_deleted)
        self.assertIsNotNone(deleted_exam.deleted_at)
        appt.refresh_from_db()
        self.assertEqual(appt.status, Appointment.Status.PENDING)
        self.assertEqual(
            self.client.get(f'/api/v1/examinations/{draft_exam_id}/').status_code,
            status.HTTP_404_NOT_FOUND,
        )

        # Re-create examination on the reverted appointment, add medicine, and finalize
        exam2_res = self.client.post(
            '/api/v1/examinations/',
            {'patient_id': str(self.student1.id), 'appointment_id': str(appt.id), 'symptoms': 'Cough'},
            format='json',
        )
        self.assertEqual(exam2_res.status_code, status.HTTP_201_CREATED)
        exam2_id = exam2_res.data['id']

        med_res = self.client.post(
            f'/api/v1/examinations/{exam2_id}/medicines/',
            {'name': 'Cough Syrup', 'quantity': 1},
            format='json',
        )
        self.assertEqual(med_res.status_code, status.HTTP_201_CREATED)
        med_id = Prescription.objects.get(examination_id=exam2_id).id

        fin_res = self.client.post(
            f'/api/v1/examinations/{exam2_id}/finalize/',
            {'final_diagnosis': 'Mild bronchitis'},
            format='json',
        )
        self.assertEqual(fin_res.status_code, status.HTTP_200_OK)

        # Once COMPLETED: cannot add/patch/delete medicines and cannot delete examination
        self.assertEqual(
            self.client.post(
                f'/api/v1/examinations/{exam2_id}/medicines/',
                {'name': 'Extra Drug', 'quantity': 1},
                format='json',
            ).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            self.client.patch(
                f'/api/v1/examinations/{exam2_id}/medicines/{med_id}/',
                {'quantity': 99},
                format='json',
            ).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            self.client.delete(f'/api/v1/examinations/{exam2_id}/medicines/{med_id}/').status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            self.client.delete(f'/api/v1/examinations/{exam2_id}/').status_code,
            status.HTTP_400_BAD_REQUEST,
        )

    def test_critical_04_student_cannot_mark_appointment_completed(self):
        appt = Appointment.objects.create(
            patient=self.student1,
            appointment_date=timezone.localdate() + timedelta(days=1),
            reason='Headache',
        )
        self.client.force_authenticate(user=self.student1)

        patch_res = self.client.patch(
            f'/api/v1/appointments/{appt.id}/',
            {'status': Appointment.Status.COMPLETED},
            format='json',
        )
        self.assertEqual(patch_res.status_code, status.HTTP_400_BAD_REQUEST)

        put_res = self.client.put(
            f'/api/v1/appointments/{appt.id}/',
            {'status': Appointment.Status.COMPLETED},
            format='json',
        )
        self.assertEqual(put_res.status_code, status.HTTP_400_BAD_REQUEST)

        # Student CAN still cancel with cancellation_reason
        cancel_res = self.client.patch(
            f'/api/v1/appointments/{appt.id}/',
            {'status': Appointment.Status.CANCELLED, 'cancellation_reason': 'Schedule conflict'},
            format='json',
        )
        self.assertEqual(cancel_res.status_code, status.HTTP_200_OK)
        self.assertEqual(cancel_res.data['status'], Appointment.Status.CANCELLED)

    def test_high_01_localdate_between_midnight_and_7am_vietnam_time(self):
        # 2026-12-22 01:30:00+07:00 == 2026-12-21 18:30:00 UTC
        fake_utc_now = datetime(2026, 12, 21, 18, 30, 0, tzinfo=dt_timezone.utc)
        with patch('django.utils.timezone.now', return_value=fake_utc_now):
            self.assertEqual(str(timezone.localdate()), '2026-12-22')
            self.client.force_authenticate(user=self.student1)

            # Yesterday in VN time (2026-12-21) must be rejected even though UTC date is still 2026-12-21
            past_appt = self.client.post(
                '/api/v1/appointments/',
                {'appointment_date': '2026-12-21', 'reason': 'Early morning test'},
                format='json',
            )
            self.assertEqual(past_appt.status_code, status.HTTP_400_BAD_REQUEST)

            # Queue entry taken at 01:30 AM VN time gets local date 2026-12-22
            q_res = self.client.post('/api/v1/queues/', {}, format='json')
            self.assertEqual(q_res.status_code, status.HTTP_201_CREATED)
            self.assertEqual(q_res.data['date'], '2026-12-22')

    @patch('mainAPI.views.queue.send_fcm_notification')
    def test_high_02_queue_upcoming_5th_waiting_current_ordering_and_requeue_after_completed(self, mock_fcm):
        today = timezone.localdate()
        patients = []
        entries = []
        for idx in range(1, 8):
            u = User.objects.create_user(
                username=f'QSV{idx}',
                email=f'qsv{idx}@placeholder.local',
                password='Password123!',
                full_name=f'Queue Student {idx}',
                role=User.Role.STUDENT,
                student_id=f'QSV{idx}',
            )
            patients.append(u)
            entries.append(
                QueueEntry.objects.create(
                    patient=u,
                    date=today,
                    number=idx,
                    status=QueueEntry.Status.WAITING,
                )
            )

        # Cancel #3 so waiting order after #1 is: #2, #4, #5, #6, #7 (5th waiting is #7, NOT #6!)
        entries[2].status = QueueEntry.Status.CANCELLED
        entries[2].save()

        self.client.force_authenticate(user=self.doctor1)
        call_1 = self.client.post(f'/api/v1/queues/{entries[0].id}/call_patient/')
        self.assertEqual(call_1.status_code, status.HTTP_200_OK)

        # Verify 2nd FCM call notified patient #7 (5th actual WAITING patient)
        self.assertEqual(mock_fcm.call_count, 2)
        notified_upcoming_user = mock_fcm.call_args_list[1][0][0]
        self.assertEqual(notified_upcoming_user.id, patients[6].id)

        # Call #4 first, then call #2 later -> current_queue must return #2 (most recently called), not #4!
        self.client.post(f'/api/v1/queues/{entries[3].id}/call_patient/')
        self.client.post(f'/api/v1/queues/{entries[1].id}/call_patient/')
        curr_res = self.client.get('/api/v1/queues/current/')
        self.assertEqual(curr_res.status_code, status.HTTP_200_OK)
        self.assertEqual(curr_res.data['current']['number'], 2)

        # Mark #1 as COMPLETED -> student #1 can now take a new number later the same day
        done_res = self.client.patch(
            f'/api/v1/queues/{entries[0].id}/',
            {'status': QueueEntry.Status.COMPLETED},
            format='json',
        )
        self.assertEqual(done_res.status_code, status.HTTP_200_OK)

        self.client.force_authenticate(user=patients[0])
        requeue_res = self.client.post('/api/v1/queues/', {}, format='json')
        self.assertEqual(requeue_res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(requeue_res.data['number'], 8)

    @patch('mainAPI.views.password_reset.send_password_reset_email', return_value=True)
    def test_high_04_throttles_password_validation_token_rotation_and_otp_lockout(self, mock_email):
        # 1. X-Forwarded-For spoofing from untrusted IP cannot bypass LoginRateThrottle (10/min)
        for i in range(10):
            res = self.client.post(
                '/api/v1/auth/login',
                {'username': 'SV101', 'password': 'wrong'},
                format='json',
                HTTP_X_FORWARDED_FOR=f'203.0.113.{i + 1}',
            )
            self.assertEqual(res.status_code, status.HTTP_401_UNAUTHORIZED)

        throttled_res = self.client.post(
            '/api/v1/auth/login',
            {'username': 'SV101', 'password': 'wrong'},
            format='json',
            HTTP_X_FORWARDED_FOR='198.51.100.99',
        )
        self.assertEqual(throttled_res.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        cache.clear()

        # 2. Login + Refresh rotation + Logout ownership check
        login_res = self.client.post(
            '/api/v1/auth/login',
            {'username': 'SV101', 'password': 'Password123!'},
            format='json',
        )
        self.assertEqual(login_res.status_code, status.HTTP_200_OK)
        old_refresh = login_res.data['refresh']

        refresh_res = self.client.post(
            '/api/v1/auth/refresh',
            {'refresh': old_refresh},
            format='json',
        )
        self.assertEqual(refresh_res.status_code, status.HTTP_200_OK)
        self.assertIn('token', refresh_res.data)
        self.assertIn('refresh', refresh_res.data)
        rotated_refresh = refresh_res.data['refresh']
        self.assertNotEqual(old_refresh, rotated_refresh)

        # Old refresh token is now blacklisted
        reuse_res = self.client.post('/api/v1/auth/refresh', {'refresh': old_refresh}, format='json')
        self.assertEqual(reuse_res.status_code, status.HTTP_401_UNAUTHORIZED)

        # Another user cannot blacklist student1's refresh token via LogoutView
        self.client.force_authenticate(user=self.student2)
        wrong_logout = self.client.post('/api/v1/auth/logout', {'refresh': rotated_refresh}, format='json')
        self.assertEqual(wrong_logout.status_code, status.HTTP_400_BAD_REQUEST)

        # 3. ChangePasswordView enforces password strength and revokes existing refresh tokens
        self.client.force_authenticate(user=self.student1)
        weak_res = self.client.post(
            '/api/v1/auth/change-password',
            {'old_password': 'Password123!', 'new_password': '123'},
            format='json',
        )
        self.assertEqual(weak_res.status_code, status.HTTP_400_BAD_REQUEST)

        strong_res = self.client.post(
            '/api/v1/auth/change-password',
            {'old_password': 'Password123!', 'new_password': 'StrongerPass456!'},
            format='json',
        )
        self.assertEqual(strong_res.status_code, status.HTTP_200_OK)

        revoked_res = self.client.post('/api/v1/auth/refresh', {'refresh': rotated_refresh}, format='json')
        self.assertEqual(revoked_res.status_code, status.HTTP_401_UNAUTHORIZED)

        # 4. Placeholder email skips Resend & OTP locks out after 5 wrong guesses
        self.client.force_authenticate(user=None)
        self.client.post(
            '/api/v1/auth/forgot-password',
            {'email': 'sv102@placeholder.local'},
            format='json',
        )
        mock_email.assert_not_called()

        self.client.post(
            '/api/v1/auth/forgot-password',
            {'email': 'sv101@example.com'},
            format='json',
        )
        mock_email.assert_called_once()
        otp = PasswordResetToken.objects.filter(user=self.student1, is_used=False).first()
        self.assertIsNotNone(otp)
        real_code = otp.token

        for _ in range(5):
            cache.clear()
            bad_otp_res = self.client.post(
                '/api/v1/auth/reset-password',
                {'email': 'sv101@example.com', 'token': '00000000', 'new_password': 'NewValidPass789!'},
                format='json',
            )
            self.assertEqual(bad_otp_res.status_code, status.HTTP_400_BAD_REQUEST)

        # Even the real OTP is now burned after 5 failed attempts
        cache.clear()
        locked_res = self.client.post(
            '/api/v1/auth/reset-password',
            {'email': 'sv101@example.com', 'token': real_code, 'new_password': 'NewValidPass789!'},
            format='json',
        )
        self.assertEqual(locked_res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_high_05_batch_duplicate_validation_case_insensitive_email_and_invalid_qr(self):
        self.client.force_authenticate(user=self.admin)

        # Intra-batch duplicate username or email returns 400 instead of 500 IntegrityError
        dup_batch = self.client.post(
            '/api/v1/admin/accounts/batch-create',
            {
                'accounts': [
                    {'username': 'SV500', 'name': 'A', 'password': 'Password123!', 'email': 'Dup@Example.com'},
                    {'username': 'sv500', 'name': 'B', 'password': 'Password123!', 'email': 'dup@example.com'},
                ]
            },
            format='json',
        )
        self.assertEqual(dup_batch.status_code, status.HTTP_400_BAD_REQUEST)

        # Case-insensitive email check against existing DB email
        case_email = self.client.post(
            '/api/v1/admin/accounts/create',
            {'username': 'SV501', 'name': 'C', 'password': 'Password123!', 'email': 'SV101@EXAMPLE.COM'},
            format='json',
        )
        self.assertEqual(case_email.status_code, status.HTTP_400_BAD_REQUEST)

        # Invalid QR code returns 400 instead of 500 ValidationError
        self.client.force_authenticate(user=self.doctor1)
        bad_qr = self.client.get('/api/v1/patients/lookup?qr_code=not-a-valid-uuid')
        self.assertEqual(bad_qr.status_code, status.HTTP_400_BAD_REQUEST)

    def test_medium_01_health_check_pings_real_redis(self):
        mock_client = MagicMock()
        mock_client.ping.side_effect = Exception('Connection refused')
        with patch('mainAPI.views.health.redis.Redis.from_url', return_value=mock_client):
            res = self.client.get('/api/v1/health/')
            self.assertEqual(res.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
            self.assertEqual(res.data['status'], 'unhealthy')

        mock_client.ping.side_effect = None
        mock_client.ping.return_value = True
        with patch('mainAPI.views.health.redis.Redis.from_url', return_value=mock_client):
            res_ok = self.client.get('/api/v1/health/')
            self.assertEqual(res_ok.status_code, status.HTTP_200_OK)
            self.assertEqual(res_ok.data['redis'], 'connected')


class DjangoAdminUserCreationTests(TestCase):
    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username='superadmin',
            email='superadmin@example.com',
            password='AdminPassword123!',
            full_name='Super Admin',
            role=User.Role.ADMIN,
        )
        self.client.force_login(self.superuser)

    def test_admin_add_multiple_users_without_email_creates_profiles_and_avoids_500(self):
        add_url = '/admin/mainAPI/user/add/'

        # GET add page renders custom fields cleanly
        get_res = self.client.get(add_url)
        self.assertEqual(get_res.status_code, 200)
        self.assertContains(get_res, 'name="full_name"')
        self.assertContains(get_res, 'name="role"')
        self.assertContains(get_res, 'name="email"')

        # 1st student without email or student_id
        res1 = self.client.post(
            add_url,
            {
                'username': 'sv_admin_01',
                'usable_password': 'true',
                'password1': 'ValidPass123!',
                'password2': 'ValidPass123!',
                'full_name': 'Student Admin 01',
                'email': '',
                'role': User.Role.STUDENT,
                'is_active': 'on',
            },
        )
        self.assertEqual(res1.status_code, 302)
        u1 = User.objects.get(username='sv_admin_01')
        self.assertEqual(u1.email, 'sv_admin_01@placeholder.local')
        self.assertEqual(u1.student_id, 'sv_admin_01')
        self.assertTrue(PatientProfile.objects.filter(user=u1).exists())

        # 2nd student without email (previously crashed with 500 Duplicate entry '' for email)
        res2 = self.client.post(
            add_url,
            {
                'username': 'sv_admin_02',
                'usable_password': 'true',
                'password1': 'ValidPass123!',
                'password2': 'ValidPass123!',
                'full_name': 'Student Admin 02',
                'email': '',
                'role': User.Role.STUDENT,
                'is_active': 'on',
            },
        )
        self.assertEqual(res2.status_code, 302)
        u2 = User.objects.get(username='sv_admin_02')
        self.assertEqual(u2.email, 'sv_admin_02@placeholder.local')
        self.assertEqual(u2.student_id, 'sv_admin_02')
        self.assertTrue(PatientProfile.objects.filter(user=u2).exists())

        # Multiple doctors without email or student_id (student_id must stay None, not '')
        for idx in (1, 2):
            doc_res = self.client.post(
                add_url,
                {
                    'username': f'dr_admin_{idx}',
                    'usable_password': 'true',
                    'password1': 'ValidPass123!',
                    'password2': 'ValidPass123!',
                    'full_name': f'Doctor Admin {idx}',
                    'email': '',
                    'student_id': '',
                    'role': User.Role.DOCTOR,
                    'is_active': 'on',
                },
            )
            self.assertEqual(doc_res.status_code, 302)
            doc = User.objects.get(username=f'dr_admin_{idx}')
            self.assertIsNone(doc.student_id)
            self.assertFalse(PatientProfile.objects.filter(user=doc).exists())

    def test_admin_duplicate_email_or_student_id_returns_form_error_not_500(self):
        add_url = '/admin/mainAPI/user/add/'
        dup_res = self.client.post(
            add_url,
            {
                'username': 'new_unique_user',
                'usable_password': 'true',
                'password1': 'ValidPass123!',
                'password2': 'ValidPass123!',
                'full_name': 'Dup Email User',
                'email': 'SUPERADMIN@EXAMPLE.COM',
                'role': User.Role.STUDENT,
                'is_active': 'on',
            },
        )
        self.assertEqual(dup_res.status_code, 200)
        self.assertFalse(User.objects.filter(username='new_unique_user').exists())
