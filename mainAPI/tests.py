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
