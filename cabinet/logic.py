import os
import numpy as np
import pandas as pd
from django.utils import timezone
from django.db import transaction
from django.db.models import Max
import joblib

# ===========================================================================
#  CONFIGURATION CENTRALE
# ===========================================================================

MODEL_DIR = 'ml_models/'
MIN_SAMPLES_ML = 50        # seuil pour activer XGBoost
MIN_SAMPLES_LSTM = 500     # seuil pour activer LSTM (futur)
HISTORY_WINDOW_SIZE = 20   # taille fenêtre glissante

# Encodage catégoriel des types de visite
VISIT_TYPE_ENCODING = {
    'premiere_visite':    {'complexity': 1.6, 'code': 0},
    'suivi_chronique':    {'complexity': 1.1, 'code': 1},
    'renouvellement':     {'complexity': 0.7, 'code': 2},
    'consultation_aigue': {'complexity': 1.3, 'code': 3},
    'bilan':              {'complexity': 1.4, 'code': 4},
    'urgence':            {'complexity': 1.5, 'code': 5},
    'autre':              {'complexity': 1.0, 'code': 6},
}

# Durées de référence (mode bootstrap)
BASELINE_DURATIONS = {
    'premiere_visite':    18,
    'suivi_chronique':    12,
    'renouvellement':      7,
    'consultation_aigue': 14,
    'bilan':              16,
    'urgence':            15,
    'autre':              10,
}

CODE_TO_VISIT_TYPE = {v['code']: k for k, v in VISIT_TYPE_ENCODING.items()}


# ===========================================================================
#  FEATURE EXTRACTOR
# ===========================================================================

class FeatureExtractor:
    """
    Construit le vecteur de features pour un rendez-vous donné.
    Trois sources :
      - Features patient  (âge, type visite, nouveauté...)
      - Contexte journée  (heure, charge, retard accumulé)
      - Historique récent (moyenne, variance, tendance des dernières durées)
    """

    def extract(self, appointment, historical_window=None) -> dict:
        patient = appointment.patient
        now = timezone.now()
        today = now.date()

        # --- Features patient ---
        age = self._compute_age(patient)
        is_new = int(patient.total_visits == 0)
        visit_type = getattr(appointment, 'visit_type', 'autre')
        visit_info = VISIT_TYPE_ENCODING.get(visit_type, VISIT_TYPE_ENCODING['autre'])

        # --- Features temporelles ---
        hour = now.hour
        day_of_week = now.weekday()

        # --- Contexte journée ---
        patients_seen_today = self._patients_seen_today(today)
        accumulated_delay = self._accumulated_delay(today)

        # --- Historique récent (proxy LSTM) ---
        if historical_window and len(historical_window) >= 3:
            window = historical_window[-10:]
            recent_mean = float(np.mean(window))
            recent_std = float(np.std(window))
            recent_trend = float(window[-1] - window[-3])
        else:
            recent_mean = BASELINE_DURATIONS.get(visit_type, 10)
            recent_std = 3.0
            recent_trend = 0.0

        # Score de complexité IA (peut être None si pas encore analysé)
        ai_score = getattr(appointment, 'complexity_score', None)

        return {
            # Patient
            'age':                  age,
            'is_new_patient':       is_new,
            'is_emergency':         int(appointment.is_emergency),
            'gender_male':          int(patient.gender == 'M'),
            'total_past_visits':    min(patient.total_visits, 20),

            # Type de visite
            'visit_type_code':      visit_info['code'],
            'visit_complexity':     visit_info['complexity'],

            # Temporel
            'hour':                 hour,
            'day_of_week':          day_of_week,
            'is_morning':           int(8 <= hour < 12),
            'is_afternoon':         int(12 <= hour < 18),

            # Contexte journée
            'patients_seen_today':  patients_seen_today,
            'accumulated_delay_min': accumulated_delay,

            # Historique récent
            'recent_mean_duration': recent_mean,
            'recent_std_duration':  recent_std,
            'recent_trend':         recent_trend,

            # Score IA Mistral (None si pas encore analysé)
            'ai_complexity_score':  ai_score,
        }

    def _compute_age(self, patient) -> int:
        if patient.date_of_birth:
            return (timezone.now().date() - patient.date_of_birth).days // 365
        return 40

    def _patients_seen_today(self, today) -> int:
        from .models import Appointment
        return Appointment.objects.filter(
            appointment_date=today,
            status='completed'
        ).count()

    def _accumulated_delay(self, today) -> float:
        from .models import Appointment
        done = Appointment.objects.filter(
            appointment_date=today,
            status='completed',
            actual_duration_minutes__isnull=False,
            estimated_consultation_minutes__isnull=False
        )
        if not done.exists():
            return 0.0
        total = sum(
            (a.actual_duration_minutes - a.estimated_consultation_minutes)
            for a in done
        )
        return round(total / done.count(), 1)


# ===========================================================================
#  PREDICTEURS (un par mode)
# ===========================================================================

class RulesPredictor:
    """
    Mode 1 — Bootstrap (< 50 consultations).
    Durées de référence + bonus additifs par facteur de risque.
    Si un score de complexité IA est disponible, il est utilisé comme
    multiplicateur : score 5 = ×1.0 (neutre), 10 = ×2.0, 1 = ×0.2.
    """

    def predict(self, features: dict) -> tuple:
        visit_type = CODE_TO_VISIT_TYPE.get(features['visit_type_code'], 'autre')
        base = BASELINE_DURATIONS.get(visit_type, 10)

        bonus = 0.0
        if features['is_new_patient']:   bonus += 5
        if features['age'] > 65:         bonus += 2
        if features['is_emergency']:     bonus += 3
        if 11 <= features['hour'] < 14:  bonus += 2
        if features['accumulated_delay_min'] > 5: bonus += 1

        duration = base + bonus

        # --- Multiplicateur IA ---
        ai_complexity = features.get('ai_complexity_score')
        if ai_complexity is not None:
            # Normalisation : score 5 = neutre (×1.0), 10 = ×2.0, 1 = ×0.2
            multiplier = ai_complexity / 5.0
            duration = duration * multiplier
            # L'incertitude diminue quand l'IA a analysé le cas
            sigma = 3.0
        else:
            sigma = 5.0  # incertitude élevée en mode bootstrap sans IA

        return round(max(5, duration), 1), sigma


class XGBoostPredictor:
    """
    Mode 2 — XGBoost (50 à 499 consultations).
    Entraîné sur les données réelles du cabinet.
    """

    MODEL_PATH = os.path.join(MODEL_DIR, 'duration_model_xgb.joblib')

    def __init__(self):
        self.model = self._load()

    def _load(self):
        if os.path.exists(self.MODEL_PATH):
            try:
                return joblib.load(self.MODEL_PATH)
            except Exception:
                return None
        return None

    def is_ready(self) -> bool:
        return self.model is not None

    def predict(self, features: dict) -> tuple:
        # ai_complexity_score est une feature IA non présente dans le modèle XGBoost
        # entraîné sur l'ancien jeu de features — on l'isole avant prédiction.
        XGB_EXCLUDE = {'ai_complexity_score'}
        xgb_features = {k: v for k, v in features.items() if k not in XGB_EXCLUDE}
        df = pd.DataFrame([xgb_features])
        duration = float(self.model.predict(df)[0])

        # Appliquer le multiplicateur IA en post-traitement
        ai_score = features.get('ai_complexity_score')
        if ai_score is not None:
            duration = duration * (ai_score / 5.0)
            sigma = 3.0
        else:
            sigma = features.get('recent_std_duration', 3.0)

        return round(max(5, duration), 1), round(sigma, 1)

    def train(self, records) -> dict:
        from xgboost import XGBRegressor
        from sklearn.model_selection import cross_val_score

        extractor = FeatureExtractor()
        rows = []
        for appt in records:
            try:
                f = extractor.extract(appt)
                f['actual_duration'] = appt.actual_duration_minutes
                rows.append(f)
            except Exception:
                continue

        if len(rows) < MIN_SAMPLES_ML:
            return {'status': 'insufficient_data', 'count': len(rows)}

        df = pd.DataFrame(rows)
        X = df.drop('actual_duration', axis=1)
        y = df['actual_duration']

        model = XGBRegressor(
            n_estimators=200,
            max_depth=4,
            learning_rate=0.05,
            subsample=0.8,
            random_state=42,
            n_jobs=-1
        )

        scores = cross_val_score(
            model, X, y, cv=5,
            scoring='neg_mean_absolute_error'
        )
        model.fit(X, y)
        os.makedirs(MODEL_DIR, exist_ok=True)
        joblib.dump(model, self.MODEL_PATH)
        self.model = model

        return {
            'status': 'trained',
            'model': 'xgboost',
            'samples': len(df),
            'mae_cv': round(-scores.mean(), 2),
            'features': list(X.columns)
        }


class LSTMPredictor:
    """
    Mode 3 — LSTM (500+ consultations).
    Réseau de neurones récurrent qui traite la séquence brute
    des consultations, sans agrégation manuelle.

    NON ACTIF pour l'instant — l'infrastructure est prête,
    l'entraînement se déclenchera automatiquement quand
    MIN_SAMPLES_LSTM sera atteint.

    Architecture prévue :
      Input  : séquence de longueur SEQ_LEN × N_FEATURES
      Couche : LSTM(64 units) → Dropout(0.2) → Dense(32) → Dense(1)
      Loss   : MAE   |   Optimizer : Adam(lr=1e-3)
    """

    MODEL_PATH = os.path.join(MODEL_DIR, 'duration_model_lstm.joblib')
    SEQ_LEN = 10   # longueur de la séquence d'entrée

    def __init__(self):
        self.model = self._load()
        self.scaler = self._load_scaler()

    def _load(self):
        if os.path.exists(self.MODEL_PATH):
            try:
                import torch
                return torch.load(self.MODEL_PATH)
            except Exception:
                return None
        return None

    def _load_scaler(self):
        path = os.path.join(MODEL_DIR, 'lstm_scaler.joblib')
        if os.path.exists(path):
            try:
                return joblib.load(path)
            except Exception:
                return None
        return None

    def is_ready(self) -> bool:
        return self.model is not None

    def predict(self, sequence: list) -> tuple:
        """
        sequence : liste de SEQ_LEN dicts de features (consultations récentes).
        Retourne (durée_prédite, sigma).
        """
        if not self.is_ready():
            raise RuntimeError("Modèle LSTM non entraîné.")

        import torch
        X = self._prepare_sequence(sequence)
        with torch.no_grad():
            duration = float(self.model(X).squeeze())
        sigma = 2.5  # LSTM est plus précis, incertitude réduite
        return round(max(5, duration), 1), sigma

    def _prepare_sequence(self, sequence: list):
        import torch
        rows = [list(f.values()) for f in sequence[-self.SEQ_LEN:]]
        # Padding si séquence trop courte
        while len(rows) < self.SEQ_LEN:
            rows.insert(0, [0.0] * len(rows[0]))
        arr = np.array(rows, dtype=np.float32)
        if self.scaler:
            arr = self.scaler.transform(arr)
        return torch.tensor(arr).unsqueeze(0)  # (1, SEQ_LEN, N_FEATURES)

    def train(self, records) -> dict:
        """
        Entraînement LSTM complet.
        Déclenché automatiquement par MLPredictor.train_model()
        quand MIN_SAMPLES_LSTM est atteint.
        """
        try:
            import torch
            import torch.nn as nn
            from torch.utils.data import DataLoader, TensorDataset
            from sklearn.preprocessing import StandardScaler
        except ImportError:
            return {'status': 'error', 'reason': 'PyTorch non installé'}

        extractor = FeatureExtractor()
        all_features = []
        all_durations = []

        for appt in records:
            try:
                f = extractor.extract(appt)
                all_features.append(list(f.values()))
                all_durations.append(appt.actual_duration_minutes)
            except Exception:
                continue

        if len(all_features) < MIN_SAMPLES_LSTM:
            return {'status': 'insufficient_data', 'count': len(all_features)}

        # Normalisation
        scaler = StandardScaler()
        X_scaled = scaler.fit_transform(np.array(all_features, dtype=np.float32))

        # Construction des séquences
        X_seq, y_seq = [], []
        for i in range(self.SEQ_LEN, len(X_scaled)):
            X_seq.append(X_scaled[i - self.SEQ_LEN:i])
            y_seq.append(all_durations[i])

        X_tensor = torch.tensor(np.array(X_seq), dtype=torch.float32)
        y_tensor = torch.tensor(np.array(y_seq), dtype=torch.float32).unsqueeze(1)

        dataset = TensorDataset(X_tensor, y_tensor)
        loader = DataLoader(dataset, batch_size=32, shuffle=True)

        # Modèle
        n_features = X_tensor.shape[2]

        class LSTMModel(nn.Module):
            def __init__(self):
                super().__init__()
                self.lstm = nn.LSTM(n_features, 64, batch_first=True)
                self.dropout = nn.Dropout(0.2)
                self.fc1 = nn.Linear(64, 32)
                self.fc2 = nn.Linear(32, 1)
                self.relu = nn.ReLU()

            def forward(self, x):
                _, (h, _) = self.lstm(x)
                out = self.dropout(h[-1])
                out = self.relu(self.fc1(out))
                return self.fc2(out)

        model = LSTMModel()
        optimizer = torch.optim.Adam(model.parameters(), lr=1e-3)
        criterion = nn.L1Loss()  # MAE

        # Entraînement
        for epoch in range(50):
            for xb, yb in loader:
                optimizer.zero_grad()
                loss = criterion(model(xb), yb)
                loss.backward()
                optimizer.step()

        # Sauvegarde
        os.makedirs(MODEL_DIR, exist_ok=True)
        torch.save(model, self.MODEL_PATH)
        joblib.dump(scaler, os.path.join(MODEL_DIR, 'lstm_scaler.joblib'))
        self.model = model
        self.scaler = scaler

        return {
            'status': 'trained',
            'model': 'lstm',
            'samples': len(y_seq),
            'seq_len': self.SEQ_LEN,
            'n_features': n_features
        }


# ===========================================================================
#  ORCHESTRATEUR — choisit automatiquement le bon prédicteur
# ===========================================================================

class MLPredictor:
    """
    Sélectionne automatiquement le meilleur prédicteur disponible :

      < 50 consultations  → RulesPredictor  (règles métier)
      50 à 499            → XGBoostPredictor (ML classique)
      500+                → LSTMPredictor    (deep learning)

    La bascule est transparente pour QueueManager.
    """

    def __init__(self):
        os.makedirs(MODEL_DIR, exist_ok=True)
        self.extractor = FeatureExtractor()
        self.rules = RulesPredictor()
        self.xgb = XGBoostPredictor()
        self.lstm = LSTMPredictor()
        self.history_window = self._load_history()

    # ------------------------------------------------------------------ #
    #  Prédiction                                                          #
    # ------------------------------------------------------------------ #

    def predict_duration(self, appointment) -> tuple:
        """
        Retourne (durée_prédite, sigma).
        Sélectionne automatiquement le bon prédicteur.
        """
        features = self.extractor.extract(appointment, self.history_window)
        count = self._sample_count()

        if count >= MIN_SAMPLES_LSTM and self.lstm.is_ready():
            # Mode 3 : LSTM
            sequence = self._build_sequence(appointment)
            duration, sigma = self.lstm.predict(sequence)
            mode = 'lstm'

        elif count >= MIN_SAMPLES_ML and self.xgb.is_ready():
            # Mode 2 : XGBoost
            duration, sigma = self.xgb.predict(features)
            mode = 'xgboost'

        else:
            # Mode 1 : règles métier
            duration, sigma = self.rules.predict(features)
            mode = 'rules'

        # Correction par retard accumulé
        delay_correction = features['accumulated_delay_min'] * 0.3
        duration = max(5, round(duration + delay_correction, 1))

        return duration, sigma, mode

    # ------------------------------------------------------------------ #
    #  Entraînement                                                        #
    # ------------------------------------------------------------------ #

    def train_model(self) -> dict:
        """
        Appelle le bon entraîneur selon le volume de données.
        À appeler via une tâche Celery nocturne.
        """
        from .models import Appointment

        records = Appointment.objects.filter(
            status='completed',
            actual_duration_minutes__isnull=False
        ).select_related('patient')

        count = records.count()

        if count >= MIN_SAMPLES_LSTM:
            return self.lstm.train(records)
        elif count >= MIN_SAMPLES_ML:
            return self.xgb.train(records)
        else:
            return {
                'status': 'insufficient_data',
                'count': count,
                'next_threshold': MIN_SAMPLES_ML
            }

    # ------------------------------------------------------------------ #
    #  Calibration continue                                                #
    # ------------------------------------------------------------------ #

    def update_history(self, actual_duration: float):
        self.history_window.append(actual_duration)
        if len(self.history_window) > HISTORY_WINDOW_SIZE:
            self.history_window = self.history_window[-HISTORY_WINDOW_SIZE:]
        self._save_history()

    # ------------------------------------------------------------------ #
    #  Utilitaires                                                         #
    # ------------------------------------------------------------------ #

    def _sample_count(self) -> int:
        from .models import Appointment
        return Appointment.objects.filter(
            status='completed',
            actual_duration_minutes__isnull=False
        ).count()

    def _build_sequence(self, appointment) -> list:
        """
        Construit la séquence des LSTMPredictor.SEQ_LEN dernières
        consultations pour le prédicteur LSTM.
        """
        from .models import Appointment
        today = timezone.now().date()
        recent = Appointment.objects.filter(
            appointment_date=today,
            status='completed'
        ).order_by('-position')[:LSTMPredictor.SEQ_LEN]

        sequence = []
        for appt in reversed(recent):
            sequence.append(self.extractor.extract(appt, self.history_window))

        # Compléter avec le rendez-vous courant en dernière position
        sequence.append(self.extractor.extract(appointment, self.history_window))
        return sequence

    def _load_history(self) -> list:
        path = os.path.join(MODEL_DIR, 'history_window.joblib')
        if os.path.exists(path):
            try:
                return joblib.load(path)
            except Exception:
                return []
        return []

    def _save_history(self):
        joblib.dump(
            self.history_window,
            os.path.join(MODEL_DIR, 'history_window.joblib')
        )

    def get_active_mode(self) -> str:
        count = self._sample_count()
        if count >= MIN_SAMPLES_LSTM and self.lstm.is_ready():
            return 'lstm'
        elif count >= MIN_SAMPLES_ML and self.xgb.is_ready():
            return 'xgboost'
        return 'rules'


# ===========================================================================
#  QUEUE MANAGER
# ===========================================================================

class QueueManager:

    def __init__(self):
        self.predictor = MLPredictor()

    def get_today_queue(self):
        from .models import Appointment
        today = timezone.now().date()
        return Appointment.objects.filter(
            appointment_date=today
        ).order_by('position')

    @transaction.atomic
    def add_to_queue(self, patient_id, is_emergency=False, visit_type='autre'):
        from .models import Patient, Appointment, QueueEvent
        today = timezone.now().date()
        patient = Patient.objects.get(id=patient_id)

        if is_emergency:
            return self.handle_emergency_insertion(patient_id)

        max_pos = Appointment.objects.filter(
            appointment_date=today
        ).aggregate(Max('position'))['position__max'] or 0
        new_pos = max_pos + 1

        appointment = Appointment.objects.create(
            patient=patient,
            appointment_date=today,
            position=new_pos,
            status='waiting',
            arrived_at=timezone.now(),
            visit_type=visit_type,
        )

        duration, sigma, mode = self.predictor.predict_duration(appointment)
        wait = self._compute_wait_before(new_pos, today)

        appointment.estimated_consultation_minutes = duration
        appointment.estimated_wait_minutes = wait
        appointment.prediction_sigma = sigma
        appointment.save()

        QueueEvent.objects.create(
            event_type='patient_registered',
            appointment=appointment,
            event_data={
                'predicted_duration': duration,
                'sigma': sigma,
                'wait': wait,
                'mode': mode
            }
        )

        return appointment

    @transaction.atomic
    def mark_consultation_done(self, appointment_id, actual_duration: float):
        from .models import Appointment, QueueEvent
        appointment = Appointment.objects.get(id=appointment_id)
        appointment.status = 'completed'
        appointment.actual_duration_minutes = actual_duration
        appointment.save()

        self.predictor.update_history(actual_duration)

        QueueEvent.objects.create(
            event_type='consultation_done',
            appointment=appointment,
            event_data={'actual_duration': actual_duration}
        )

        self.recalculate_wait_times()

    @transaction.atomic
    def recalculate_wait_times(self):
        from .models import Appointment
        today = timezone.now().date()
        appointments = Appointment.objects.filter(
            appointment_date=today,
            status__in=['waiting', 'in_consultation']
        ).order_by('position')

        cumulative = 0.0
        updated = []
        for appt in appointments:
            duration, sigma, mode = self.predictor.predict_duration(appt)
            appt.estimated_consultation_minutes = duration
            appt.estimated_wait_minutes = cumulative
            appt.prediction_sigma = sigma
            appt.save()
            cumulative += duration
            updated.append(appt)

        # --- Déclencheur 2 : notifier les 3 prochains patients en attente ---
        try:
            from .notification_service import send_bulk_update_notifications
            waiting_only = [a for a in updated if a.status == 'waiting']
            send_bulk_update_notifications(waiting_only, max_count=3)
        except Exception as exc:
            import logging
            logging.getLogger(__name__).error(
                "[Notif] Erreur bulk update notifications : %s", exc, exc_info=True
            )

    @transaction.atomic
    def handle_emergency_insertion(self, patient_id):
        from .models import Patient, Appointment, QueueEvent
        today = timezone.now().date()
        patient = Patient.objects.get(id=patient_id)

        current_active = Appointment.objects.filter(
            appointment_date=today,
            status='in_consultation'
        ).first()

        insert_after = current_active.position if current_active else 0

        for appt in Appointment.objects.filter(
            appointment_date=today,
            position__gt=insert_after
        ).order_by('-position'):
            appt.position += 1
            appt.save()

        new_pos = insert_after + 1
        appointment = Appointment.objects.create(
            patient=patient,
            appointment_date=today,
            position=new_pos,
            status='waiting',
            arrived_at=timezone.now(),
            is_emergency=True,
            visit_type='urgence'
        )

        duration, sigma, mode = self.predictor.predict_duration(appointment)
        appointment.estimated_consultation_minutes = duration
        appointment.estimated_wait_minutes = 0
        appointment.prediction_sigma = sigma
        appointment.save()

        QueueEvent.objects.create(
            event_type='patient_registered',
            appointment=appointment,
            event_data={'is_emergency': True, 'predicted_duration': duration, 'mode': mode}
        )

        self.recalculate_wait_times()
        return appointment

    @transaction.atomic
    def handle_no_show(self, appointment_id):
        from .models import Appointment, QueueEvent
        appointment = Appointment.objects.get(id=appointment_id)
        appointment.status = 'no_show'
        appointment.save()

        QueueEvent.objects.create(
            event_type='no_show',
            appointment=appointment
        )

        self.recalculate_wait_times()
        return appointment

    def get_patients_to_notify(self, current_position):
        from .models import Appointment, SystemConfig
        today = timezone.now().date()
        config = SystemConfig.objects.filter(
            config_key='notification_offset'
        ).first()
        offset = config.config_value.get('offset', 3) if config else 3

        return Appointment.objects.filter(
            appointment_date=today,
            position__gt=current_position,
            position__lte=current_position + offset,
            status='waiting'
        ).order_by('position')

    def _compute_wait_before(self, position, today) -> float:
        from .models import Appointment
        prev = Appointment.objects.filter(
            appointment_date=today,
            position__lt=position,
            status__in=['waiting', 'in_consultation']
        )
        total = 0.0
        for appt in prev:
            duration, _, _ = self.predictor.predict_duration(appt)
            total += duration
        return round(total, 1)