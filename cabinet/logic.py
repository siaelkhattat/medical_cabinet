import datetime
from django.utils import timezone
from django.db import transaction
from django.db.models import Max, F
from .models import Patient, Appointment, QueueEvent, SystemConfig
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
import joblib
import os

class MLPredictor:
    def __init__(self):
        self.base_duration = 10
        self.model_path = 'ml_models/duration_model.joblib'
        self.model = self._load_model()

    def _load_model(self):
        if os.path.exists(self.model_path):
            try:
                import joblib
                return joblib.load(self.model_path)
            except:
                return None
        return None

    def extract_features(self, appointment):
        patient = appointment.patient
        now = timezone.now()
        
        # Age calculation
        age = 40 # default
        if patient.date_of_birth:
            age = (now.date() - patient.date_of_birth).days // 365
        
        features = {
            'hour': now.hour,
            'day_of_week': now.weekday(),
            'patient_age': age,
            'is_new': patient.total_visits == 0,
            'is_emergency': appointment.is_emergency,
            'gender': 1 if patient.gender == 'M' else 0,
        }
        return features

    def predict_duration(self, appointment):
        features = self.extract_features(appointment)
        
        if self.model:
            # Future: Use trained model
            # df = pd.DataFrame([features])
            # return self.model.predict(df)[0]
            pass

        # Rule-based logic
        duration = self.base_duration
        hour = features['hour']
        
        # Time of day multipliers
        if 8 <= hour < 11:
            duration *= 0.8
        elif 11 <= hour < 14:
            duration *= 1.3
        elif 14 <= hour < 18:
            duration *= 1.1
            
        # Patient factors
        if features['is_new']:
            duration *= 1.5
        else:
            duration *= 0.7
            
        if features['patient_age'] > 65:
            duration *= 1.2
            
        if features['is_emergency']:
            duration *= 1.4

        return round(duration)

    def train_model(self, historical_data):
        # Placeholder for future implementation
        # df = pd.DataFrame(historical_data)
        # X = df.drop('actual_duration', axis=1)
        # y = df['actual_duration']
        # self.model = RandomForestRegressor(n_estimators=100)
        # self.model.fit(X, y)
        # joblib.dump(self.model, self.model_path)
        pass

class QueueManager:
    def __init__(self):
        self.predictor = MLPredictor()

    def get_today_queue(self):
        today = timezone.now().date()
        return Appointment.objects.filter(appointment_date=today).order_by('position')

    def calculate_offset(self, current_position):
        # Predict how many patients ahead to notify
        # For now, let's say we notify 3 patients ahead
        config = SystemConfig.objects.filter(config_key='notification_offset').first()
        if config:
            return config.config_value.get('offset', 3)
        return 3

    def predict_consultation_duration(self, appointment):
        return self.predictor.predict_duration(appointment)

    def get_patients_to_notify(self, current_position):
        offset = self.calculate_offset(current_position)
        today = timezone.now().date()
        return Appointment.objects.filter(
            appointment_date=today,
            position__gt=current_position,
            position__lte=current_position + offset,
            status='waiting'
        ).order_by('position')

    @transaction.atomic
    def handle_emergency_insertion(self, patient_id):
        today = timezone.now().date()
        patient = Patient.objects.get(id=patient_id)
        
        # Get current active appointment (in_consultation)
        current_active = Appointment.objects.filter(
            appointment_date=today, 
            status='in_consultation'
        ).first()
        
        insert_after = current_active.position if current_active else 0
        
        # Shift all subsequent positions safely (reverse order to avoid unique constraint conflict)
        subsequent = Appointment.objects.filter(
            appointment_date=today, 
            position__gt=insert_after
        ).order_by('-position')
        
        for appt in subsequent:
            appt.position += 1
            appt.save()
        
        # Insert emergency patient
        new_pos = insert_after + 1
        appointment = Appointment.objects.create(
            patient=patient,
            appointment_date=today,
            position=new_pos,
            status='waiting',
            is_emergency=True
        )
        
        # Log event
        QueueEvent.objects.create(
            event_type='patient_registered',
            appointment=appointment,
            event_data={'is_emergency': True}
        )
        
        return appointment

    @transaction.atomic
    def handle_no_show(self, appointment_id):
        appointment = Appointment.objects.get(id=appointment_id)
        appointment.status = 'no_show'
        appointment.save()
        
        # Log event
        QueueEvent.objects.create(
            event_type='no_show',
            appointment=appointment
        )
        
        # Logic to notify next patient could go here
        return appointment

    def add_to_queue(self, patient_id, is_emergency=False):
        today = timezone.now().date()
        patient = Patient.objects.get(id=patient_id)
        
        if is_emergency:
            return self.handle_emergency_insertion(patient_id)
            
        max_pos = Appointment.objects.filter(appointment_date=today).aggregate(Max('position'))['position__max'] or 0
        new_pos = max_pos + 1
        
        appointment = Appointment.objects.create(
            patient=patient,
            appointment_date=today,
            position=new_pos,
            status='waiting'
        )
        
        # Estimate wait time
        # Sum of estimated durations of all patients before this one
        prev_appointments = Appointment.objects.filter(
            appointment_date=today,
            position__lt=new_pos,
            status__in=['waiting', 'in_consultation']
        )
        
        total_wait = 0
        for appt in prev_appointments:
            total_wait += self.predict_consultation_duration(appt)
            
        appointment.estimated_wait_minutes = total_wait
        appointment.estimated_consultation_minutes = self.predict_consultation_duration(appointment)
        appointment.save()
        
        # Log event
        QueueEvent.objects.create(
            event_type='patient_registered',
            appointment=appointment
        )
        
        return appointment

    def recalculate_wait_times(self):
        today = timezone.now().date()
        appointments = Appointment.objects.filter(
            appointment_date=today,
            status__in=['waiting', 'in_consultation']
        ).order_by('position')
        total = 0
        for appt in appointments:
            appt.estimated_consultation_minutes = self.predict_consultation_duration(appt)
            appt.estimated_wait_minutes = total
            appt.save()
            total += appt.estimated_consultation_minutes
