from django.test import TestCase, Client
from django.urls import reverse
from django.utils import timezone
from .models import Patient, Appointment, Consultation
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

    def test_dashboard_view(self):
        response = self.client.get(reverse('dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'cabinet/dashboard.html')

    def test_consultation_flow(self):
        # Create appointment
        appointment = self.queue_manager.add_to_queue(self.patient.id)
        appointment.status = 'in_consultation'
        appointment.consultation_started_at = timezone.now()
        appointment.save()
        
        # Submit consultation
        response = self.client.post(reverse('consultation_form', args=[appointment.id]), {
            'diagnosis': 'Common Cold',
            'symptoms': ['Fever', 'Cough'],
            'prescription': 'Rest and fluids',
            'fee': 200,
            'payment_status': 'paid'
        })
        
        self.assertEqual(response.status_code, 302) # Redirect to dashboard
        
        # Check consultation object
        consultation = Consultation.objects.get(appointment=appointment)
        self.assertEqual(consultation.diagnosis, 'Common Cold')
        
        # Check appointment status
        appointment.refresh_from_db()
        self.assertEqual(appointment.status, 'completed')
        
    def test_htmx_dashboard(self):
        # Simulate HTMX request
        response = self.client.get(reverse('dashboard'), HTTP_HX_REQUEST='true')
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'cabinet/partials/queue_table.html')

    def test_htmx_update_status(self):
        appointment = self.queue_manager.add_to_queue(self.patient.id)
        
        # Simulate HTMX status update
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
        response = self.client.get(reverse('patient_search_partial'), {'q': 'John'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'John')
        self.assertTemplateUsed(response, 'cabinet/partials/patient_results.html')
