from django.test import TestCase, Client
from django.urls import reverse
from django.utils import timezone
from django.contrib.auth.models import User
from .models import Patient, Appointment, UserProfile
from .logic import QueueManager
import datetime

class MedicalCabinetTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.patient = Patient.objects.create(
            first_name="John",
            last_name="Doe",
            phone_primary="1234567890",
            gender="M"
        )
        self.queue_manager = QueueManager()
        self.assistant_user = User.objects.create_user(username='assistant', password='pass')
        UserProfile.objects.create(user=self.assistant_user, role='assistant')
        self.doctor_user = User.objects.create_user(username='doctor', password='pass')
        UserProfile.objects.create(user=self.doctor_user, role='doctor')

    def test_add_to_queue(self):
        # Test normal addition
        appointment = self.queue_manager.add_to_queue(self.patient.id)
        self.assertEqual(appointment.position, 1)
        self.assertEqual(appointment.status, 'waiting')
        
        # Test second patient
        patient2 = Patient.objects.create(
            first_name="Jane",
            last_name="Doe",
            phone_primary="0987654321",
            gender="F"
        )
        appointment2 = self.queue_manager.add_to_queue(patient2.id)
        self.assertEqual(appointment2.position, 2)

    def test_emergency_insertion(self):
        # Add two regular patients
        p1 = self.patient
        p2 = Patient.objects.create(first_name="P2", last_name="L2", phone_primary="222", gender="M")
        self.queue_manager.add_to_queue(p1.id)
        self.queue_manager.add_to_queue(p2.id)
        
        # Add emergency patient
        p3 = Patient.objects.create(first_name="EMERGENCY", last_name="PATIENT", phone_primary="333", gender="F")
        self.queue_manager.handle_emergency_insertion(p3.id)
        
        # Check positions
        # P1 should be at 1, Emergency at 1 (if no one is in consultation), others shifted
        # Wait, my logic inserts AFTER in_consultation. If none, it inserts at 1.
        
        appt_emergency = Appointment.objects.get(patient=p3)
        self.assertEqual(appt_emergency.position, 1)
        self.assertTrue(appt_emergency.is_emergency)
        
        appt_p1 = Appointment.objects.get(patient=p1)
        self.assertEqual(appt_p1.position, 2)

    def test_assistant_dashboard_view(self):
        self.client.force_login(self.assistant_user)
        response = self.client.get(reverse('assistant_dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'cabinet/assistant_dashboard.html')

    def test_consultation_fee_completion(self):
        self.client.force_login(self.doctor_user)
        appointment = self.queue_manager.add_to_queue(self.patient.id)
        appointment.status = 'in_consultation'
        appointment.consultation_started_at = timezone.now()
        appointment.consultation_fee = 200
        appointment.save()
        response = self.client.post(reverse('complete_consultation', args=[appointment.id]))
        self.assertEqual(response.status_code, 302)
        appointment.refresh_from_db()
        self.assertEqual(appointment.status, 'completed')
        self.assertEqual(float(appointment.consultation_fee), 200.0)
        
    def test_htmx_assistant_dashboard(self):
        self.client.force_login(self.assistant_user)
        response = self.client.get(reverse('assistant_dashboard'), HTTP_HX_REQUEST='true')
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'cabinet/partials/queue_table.html')

    def test_htmx_update_status(self):
        self.client.force_login(self.assistant_user)
        appointment = self.queue_manager.add_to_queue(self.patient.id)
        response = self.client.post(
            reverse('update_status', args=[appointment.id]),
            {'status': 'waiting'},
            HTTP_HX_REQUEST='true'
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'cabinet/partials/queue_table.html')
        appointment.refresh_from_db()
        self.assertEqual(appointment.status, 'waiting')
        self.assertIsNotNone(appointment.arrived_at)

    def test_patient_search_partial(self):
        self.client.force_login(self.assistant_user)
        response = self.client.get(reverse('patient_search_partial'), {'q': 'John'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'John')
        self.assertTemplateUsed(response, 'cabinet/partials/patient_results.html')

    def test_login_page_renders(self):
        response = self.client.get('/accounts/login/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Sign In')
        self.assertTemplateUsed(response, 'registration/login.html')

    def test_logout_clears_session_and_redirects(self):
        # login assistant user
        self.client.force_login(self.assistant_user)
        # perform logout via custom route
        response = self.client.get('/logout/')
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.endswith('/accounts/login/'))
        # after logout, role redirect should send to login (not authenticated)
        response2 = self.client.get('/role-redirect/')
        self.assertEqual(response2.status_code, 302)
        self.assertTrue(response2.url.endswith('/accounts/login/'))

    def test_language_switch_french_updates_ui(self):
        # Auth as doctor then switch to French, verify translation
        self.client.force_login(self.doctor_user)
        response2 = self.client.get(reverse('doctor_dashboard'), HTTP_ACCEPT_LANGUAGE='fr')
        self.assertContains(response2, 'Déconnexion')

    def test_accept_language_header_applies_translation_on_doctor(self):
        self.client.force_login(self.doctor_user)
        response = self.client.get(reverse('doctor_dashboard'), HTTP_ACCEPT_LANGUAGE='ar')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'الطبيب')  # "Doctor" in Arabic

    def test_language_switch_no_broken_pipe_logs(self):
        with self.assertLogs('cabinet.i18n', level='INFO') as cm:
            response = self.client.get(reverse('switch_language', args=['ar']))
            self.assertEqual(response.status_code, 302)
        joined = "\n".join(cm.output)
        self.assertNotIn('Broken pipe', joined)
        # ensure no hop-by-hop headers set
        self.assertFalse(response.has_header('Connection'))

    def test_switch_all_languages_ok(self):
        from django.conf import settings
        for code, _name in settings.LANGUAGES:
            with self.assertLogs('cabinet.i18n', level='INFO') as cm:
                response = self.client.get(reverse('switch_language', args=[code]))
                self.assertEqual(response.status_code, 302)
                self.assertFalse(response.has_header('Connection'))
                self.assertTrue(any("Language switched" in line for line in cm.output))
