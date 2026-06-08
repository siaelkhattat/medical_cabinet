from django.db import models
from django.utils import timezone
from django.core.validators import MinValueValidator
from django.core.exceptions import ValidationError
from decimal import Decimal
from django.contrib.auth.models import User
from .validators import normalize_and_validate_phone

class Patient(models.Model):
    COVERAGE_CHOICES = [
        ("cnops", "CNOPS"),
        ("ramed", "RAMED"),
        ("amo", "AMO"),
        ("cnss", "CNSS"),
    ]

    GENDER_CHOICES = [
        ('M', 'Male'),
        ('F', 'Female'),
        ('Other', 'Other'),
    ]

    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    phone_primary = models.CharField(
        max_length=20, unique=True,
        help_text="Format international recommandé : +212XXXXXXXXX"
    )
    date_of_birth = models.DateField(blank=True, null=True)
    age = models.IntegerField(blank=True, null=True)
    medical_coverage = models.CharField(
        max_length=20, choices=COVERAGE_CHOICES, blank=True, null=True
    )
    allergies = models.TextField(blank=True, null=True)
    gender = models.CharField(max_length=10, choices=GENDER_CHOICES)
    total_visits = models.IntegerField(default=0)
    last_visit_date = models.DateField(blank=True, null=True)
    preferred_language = models.CharField(max_length=5, blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.first_name} {self.last_name}"

    def clean_phone_number(self):
        self.phone_primary = normalize_and_validate_phone(self.phone_primary)
        return self.phone_primary

    def clean(self):
        super().clean()
        try:
            self.clean_phone_number()
        except ValidationError:
            raise

class Appointment(models.Model):
    STATUS_CHOICES = [
        ('scheduled', 'Scheduled'),
        ('waiting', 'Waiting'),
        ('in_consultation', 'In Consultation'),
        ('completed', 'Completed'),
        ('no_show', 'No Show'),
        ('cancelled', 'Cancelled'),
    ]

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name='appointments')
    appointment_date = models.DateField()
    position = models.IntegerField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='scheduled')
    visit_type = models.CharField(max_length=30, default='autre')
    chief_complaint = models.TextField(blank=True, null=True)
    notes = models.TextField(blank=True, null=True)
    is_emergency = models.BooleanField(default=False)
    estimated_wait_minutes = models.IntegerField(blank=True, null=True)
    estimated_consultation_minutes = models.IntegerField(blank=True, null=True)
    actual_duration_minutes = models.FloatField(null=True, blank=True)
    prediction_sigma = models.FloatField(null=True, blank=True)
    reminder_sent = models.BooleanField(default=False)
    sms_sent_at = models.DateTimeField(blank=True, null=True, help_text="Horodatage du dernier envoi WhatsApp")
    consultation_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('150.00'), validators=[MinValueValidator(Decimal('0.00'))])
    payment_status = models.BooleanField(default=True)
    payment_received_at = models.DateTimeField(blank=True, null=True)
    doctor_notes = models.TextField(blank=True, null=True)
    duration_seconds = models.IntegerField(blank=True, null=True, validators=[MinValueValidator(0)])

    # --- Champs Agent IA Médical ---
    assistant_notes = models.TextField(
        blank=True, null=True,
        help_text="Note libre saisie par l'assistante lors de l'inscription"
    )
    ai_analysis = models.JSONField(
        blank=True, null=True,
        help_text="Analyse structurée générée par Mistral (symptoms, diagnostics, treatments)"
    )
    complexity_score = models.FloatField(
        blank=True, null=True,
        help_text="Score de complexité clinique 1-10 fourni par l'IA"
    )
    
    created_at = models.DateTimeField(auto_now_add=True)
    arrived_at = models.DateTimeField(blank=True, null=True)
    consultation_started_at = models.DateTimeField(blank=True, null=True)
    consultation_ended_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        unique_together = ('appointment_date', 'position')
        ordering = ['appointment_date', 'position']

    def __str__(self):
        return f"Appt {self.position} on {self.appointment_date} - {self.patient}"

class DoctorBreak(models.Model):
    doctor = models.ForeignKey(User, on_delete=models.CASCADE, related_name='breaks')
    started_at = models.DateTimeField(auto_now_add=True)
    ended_at = models.DateTimeField(blank=True, null=True)

    @property
    def is_active(self):
        return self.ended_at is None

    def __str__(self):
        return f"Break by {self.doctor} at {self.started_at}"

class QueueEvent(models.Model):
    EVENT_TYPE_CHOICES = [
        ('patient_registered', 'Patient Registered'),
        ('arrived', 'Arrived'),
        ('consultation_started', 'Consultation Started'),
        ('completed', 'Completed'),
        ('no_show', 'No Show'),
    ]

    event_type = models.CharField(max_length=30, choices=EVENT_TYPE_CHOICES)
    appointment = models.ForeignKey(Appointment, on_delete=models.CASCADE, null=True, blank=True, related_name='events')
    event_data = models.JSONField(default=dict, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.event_type} at {self.timestamp}"

class SystemConfig(models.Model):
    config_key = models.CharField(max_length=100, unique=True)
    config_value = models.JSONField()
    description = models.TextField(blank=True, null=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.config_key

class UserProfile(models.Model):
    ROLE_CHOICES = [
        ('admin', 'Admin'),
        ('doctor', 'Doctor'),
        ('assistant', 'Assistant'),
    ]
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    role = models.CharField(max_length=20, choices=ROLE_CHOICES)
    preferred_language = models.CharField(max_length=5, blank=True, null=True)

    def __str__(self):
        return f"{self.user} ({self.role})"
