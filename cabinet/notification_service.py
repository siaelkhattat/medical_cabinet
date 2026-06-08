"""
cabinet/notification_service.py
Service centralisé pour les notifications WhatsApp/SMS via Twilio.

Deux déclencheurs :
  - send_welcome_notification(appointment)   → à l'inscription
  - send_bulk_update_notifications(appts)    → après recalcul de la file
"""

import re
import logging
import datetime
from .validators import normalize_and_validate_phone

try:
    from twilio.base.exceptions import TwilioRestException
except ImportError:  # pragma: no cover - only when Twilio is absent
    class TwilioRestException(Exception):
        pass

logger = logging.getLogger(__name__)

def _clinic_name() -> str:
    """Lazy getter — évite ImproperlyConfigured à l'import."""
    from django.conf import settings
    return getattr(settings, 'CLINIC_NAME', 'Cabinet Médical Dr. Er-Raki')

# ---------------------------------------------------------------------------
#  Utilitaires
# ---------------------------------------------------------------------------

def normalize_phone(phone: str):
    """
    Normalise un numéro marocain (ou international) vers le format E.164.
    Exemples acceptés :
      0612345678  → +212612345678
      212612…     → +212612…
      00212612…   → +212612…
      +212612…    → +212612…  (inchangé)
    Retourne None si le numéro est invalide / trop court.
    """
    try:
        return normalize_and_validate_phone(phone)
    except Exception:
        logger.warning("[Notif] Format de numéro non reconnu : '%s'", phone)
        return None


def format_expected_time(wait_minutes) -> str:
    """Retourne l'heure estimée de passage au format HH:MM."""
    from django.utils import timezone
    if wait_minutes is None:
        return "bientôt"
    now = timezone.now()
    expected = now + datetime.timedelta(minutes=float(wait_minutes))
    return expected.strftime("%H:%M")


def _get_twilio_client():
    """Initialise et retourne un client Twilio ou None en cas d'erreur."""
    from django.conf import settings
    try:
        from twilio.rest import Client
        sid = getattr(settings, 'TWILIO_ACCOUNT_SID', '')
        token = getattr(settings, 'TWILIO_AUTH_TOKEN', '')
        if not sid or not token:
            logger.warning("[Twilio] Credentials manquants dans les settings.")
            return None
        return Client(sid, token)
    except ImportError:
        logger.error("[Twilio] Package 'twilio' non installé.")
        return None


# ---------------------------------------------------------------------------
#  Constructeurs de messages
# ---------------------------------------------------------------------------

def build_welcome_message(appointment) -> str:
    patient = appointment.patient
    wait_min = appointment.estimated_wait_minutes or 0
    expected = format_expected_time(wait_min)
    clinic = _clinic_name()
    lang = (getattr(patient, 'preferred_language', None) or 'fr').lower()

    if lang == 'ar':
        return (
            f"مرحبًا {patient.first_name} 👋\n"
            f"أنت مسجّل في {clinic}.\n"
            f"رقمك في الطابور: #{appointment.position}\n"
            f"الوقت المتوقع: ~{int(wait_min)} دقيقة (حوالي الساعة {expected}).\n"
            f"شكرًا على ثقتكم 🏥"
        )
    return (
        f"Bonjour {patient.first_name} 👋\n"
        f"Vous êtes enregistré(e) au {clinic}.\n"
        f"Votre numéro de passage : #{appointment.position}\n"
        f"Temps d'attente estimé (IA) : ~{int(wait_min)} min (vers {expected}).\n"
        f"Merci de votre confiance 🏥"
    )


def build_update_message(appointment) -> str:
    patient = appointment.patient
    wait_min = appointment.estimated_wait_minutes or 0
    expected = format_expected_time(wait_min)
    clinic = _clinic_name()
    lang = (getattr(patient, 'preferred_language', None) or 'fr').lower()

    if lang == 'ar':
        return (
            f"🔄 تحديث | {patient.first_name}\n"
            f"تم تحديث وقت انتظارك في {clinic}.\n"
            f"رقمك: #{appointment.position} — الوقت الجديد: ~{int(wait_min)} دقيقة (حوالي {expected})."
        )
    return (
        f"🔄 Mise à jour | {patient.first_name}\n"
        f"Votre temps d'attente au {clinic} a été recalculé.\n"
        f"N° passage: #{appointment.position} — Nouveau délai estimé (IA) : ~{int(wait_min)} min (vers {expected})."
    )


# ---------------------------------------------------------------------------
#  Envoi
# ---------------------------------------------------------------------------

def _send_whatsapp(to_phone: str, body: str):
    """Envoi bas niveau. Retourne (success, reason)."""
    from django.conf import settings
    normalized = normalize_phone(to_phone)
    if not normalized:
        logger.warning("[Notif] Numéro invalide, envoi annulé : '%s'", to_phone)
        return False, "invalid_number"

    client = _get_twilio_client()
    if not client:
        return False, "twilio_not_configured"

    from_number = getattr(settings, 'TWILIO_WHATSAPP_NUMBER', 'whatsapp:+14155238886')
    whatsapp_to = f"whatsapp:{normalized}"

    try:
        message = client.messages.create(
            body=body,
            from_=from_number,
            to=whatsapp_to,
        )
        logger.info("[Notif] ✅ Envoyé à %s (SID: %s)", normalized, message.sid)
        return True, None
    except TwilioRestException as exc:
        logger.error("[Notif] ❌ Échec Twilio envoi à %s : %s", normalized, exc)
        twilio_code = getattr(exc, "code", None)
        if twilio_code in {21211, 21614}:
            return False, "invalid_number"
        return False, "twilio_error"
    except Exception as exc:
        logger.error("[Notif] ❌ Échec envoi à %s : %s", normalized, exc)
        msg = str(exc).lower()
        if (
            "failed to resolve" in msg
            or "name resolution" in msg
            or "nodename nor servname" in msg
        ):
            return False, "network_error"
        return False, "send_failed"


def send_welcome_notification(appointment):
    """
    Déclencheur 1 — Message de bienvenue à l'inscription.
    Met à jour reminder_sent=True sur l'appointment si envoyé.
    """
    phone = getattr(appointment.patient, 'phone_primary', None)
    body = build_welcome_message(appointment)
    success, reason = _send_whatsapp(phone, body)

    if success:
        appointment.reminder_sent = True
        appointment.save(update_fields=['reminder_sent'])

    return success, reason


def send_wait_update_notification(appointment) -> bool:
    """
    Déclencheur 2 — Mise à jour du temps d'attente pour un patient.
    """
    phone = getattr(appointment.patient, 'phone_primary', None)
    body = build_update_message(appointment)
    success, _ = _send_whatsapp(phone, body)
    return success


def send_bulk_update_notifications(appointments, max_count: int = 3) -> dict:
    """
    Notifie les `max_count` prochains patients en attente.
    Appelé automatiquement par QueueManager.recalculate_wait_times().
    """
    results = {'sent': 0, 'failed': 0, 'skipped': 0}
    count = 0

    for appt in appointments:
        if count >= max_count:
            break
        if appt.status not in ('waiting',):
            results['skipped'] += 1
            continue

        success = send_wait_update_notification(appt)
        if success:
            results['sent'] += 1
        else:
            results['failed'] += 1
        count += 1

    logger.info("[Notif] Bulk update résultats : %s", results)
    return results
