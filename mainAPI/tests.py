from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from mainAPI.models import AuditLog, Examination, PatientProfile, Prescription, User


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
