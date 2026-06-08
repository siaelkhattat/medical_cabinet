from django.shortcuts import render, get_object_or_404, redirect
from django.http import HttpResponse, JsonResponse
from django.views.decorators.http import require_http_methods
from django.utils import timezone
from django.db.models import Avg, Count, Q
from .models import Patient, Appointment, QueueEvent, SystemConfig, DoctorBreak
from .logic import QueueManager, MLPredictor
from .ai_service import analyze_medical_note
from .notification_service import (
    send_welcome_notification,
    send_wait_update_notification,
)
from .validators import normalize_and_validate_phone, PHONE_ERROR_MESSAGE
import json
import re
import logging
from .decorators import role_required
from decimal import Decimal
from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.auth import logout

queue_manager = QueueManager()

from django.contrib import messages

@role_required('assistant')
def assistant_dashboard(request):
    try:
        today = timezone.now().date()
        queue = queue_manager.get_today_queue()
        
        # Stats
        stats = {
            'total': queue.count(),
            'waiting': queue.filter(status='waiting').count(),
            'in_consultation': queue.filter(status='in_consultation').count(),
            'completed': queue.filter(status='completed').count(),
        }
        
        # Calculate avg wait time for completed today.
        # Fallback for legacy records: if arrived_at is missing, use created_at.
        completed_today = Appointment.objects.filter(
            appointment_date=today,
            status='completed',
            consultation_started_at__isnull=False,
        )
        wait_minutes = []
        for appt in completed_today:
            wait_start = appt.arrived_at or appt.created_at
            if wait_start and appt.consultation_started_at and appt.consultation_started_at >= wait_start:
                wait_minutes.append((appt.consultation_started_at - wait_start).total_seconds() / 60.0)

        stats['avg_wait'] = int(sum(wait_minutes) / len(wait_minutes)) if wait_minutes else 0

        current_appointment = queue.filter(status='in_consultation').first()
        current_pos = current_appointment.position if current_appointment else 0
        patients_to_notify = queue_manager.get_patients_to_notify(current_pos)

        # Revenue summary
        paid_today = Appointment.objects.filter(appointment_date=today, payment_status=True).count()
        unpaid_today = Appointment.objects.filter(appointment_date=today, payment_status=False).count()
        revenue_today = Appointment.objects.filter(appointment_date=today, payment_status=True).aggregate(total=Avg('consultation_fee'))  # placeholder, we'll sum below
        total_revenue = sum(a.consultation_fee for a in Appointment.objects.filter(appointment_date=today, payment_status=True))

        context = {
            'queue': queue,
            'stats': stats,
            'patients_to_notify': patients_to_notify,
            'today': today,
            'paid_today': paid_today,
            'unpaid_today': unpaid_today,
            'total_revenue': total_revenue,
        }
        
        if request.htmx:
            return render(request, 'cabinet/partials/queue_table.html', context)
        return render(request, 'cabinet/assistant_dashboard.html', context)
    except Exception as e:
        messages.error(request, f"Error loading assistant dashboard: {str(e)}")
        return render(request, 'cabinet/assistant_dashboard.html', {'queue': [], 'stats': {}, 'today': timezone.now().date()})

@require_http_methods(["POST"])
@role_required('assistant')
def add_to_queue(request):
    patient_id = request.POST.get('patient_id')
    is_emergency = request.POST.get('is_emergency') == 'true'
    visit_type = request.POST.get('visit_type', 'autre')
    
    if visit_type == 'urgence':
        is_emergency = True
    
    if not patient_id:
        return HttpResponse("Patient ID required", status=400)
        
    appointment = queue_manager.add_to_queue(patient_id, visit_type=visit_type, is_emergency=is_emergency)
    return redirect('assistant_dashboard')

@require_http_methods(["POST"])
@role_required('assistant', 'doctor')
def update_status(request, appointment_id):
    appointment = get_object_or_404(Appointment, id=appointment_id)
    new_status = request.POST.get('status')
    
    if new_status not in dict(Appointment.STATUS_CHOICES):
        return HttpResponse("Invalid status", status=400)
        
    old_status = appointment.status
    appointment.status = new_status
    
    now = timezone.now()
    if new_status == 'waiting' and not appointment.arrived_at:
        appointment.arrived_at = now
        QueueEvent.objects.create(event_type='arrived', appointment=appointment)
    elif new_status == 'in_consultation':
        if not appointment.arrived_at:
            appointment.arrived_at = now
        appointment.consultation_started_at = now
        QueueEvent.objects.create(event_type='consultation_started', appointment=appointment)
    elif new_status == 'completed':
        appointment.consultation_ended_at = now
        if appointment.consultation_started_at and appointment.consultation_ended_at:
            appointment.duration_seconds = int((appointment.consultation_ended_at - appointment.consultation_started_at).total_seconds())
        appointment.patient.total_visits += 1
        appointment.patient.last_visit_date = now.date()
        appointment.patient.save()
    elif new_status == 'no_show':
        QueueEvent.objects.create(event_type='no_show', appointment=appointment)
        
    appointment.save()
    
    if new_status == 'completed':
        if getattr(appointment, 'duration_seconds', None) is not None:
            actual_duration = round(appointment.duration_seconds / 60.0, 1)
            queue_manager.mark_consultation_done(appointment.id, actual_duration)
        else:
            queue_manager.mark_consultation_done(appointment.id, 15.0)
    
    if request.htmx:
        # Return appropriate partial based on role
        if getattr(getattr(request.user, 'profile', None), 'role', None) == 'assistant':
            return assistant_dashboard(request)
        return doctor_dashboard(request)
    # Redirect based on role
    role = getattr(getattr(request.user, 'profile', None), 'role', None)
    if role == 'assistant':
        return redirect('assistant_dashboard')
    if role == 'doctor' and new_status == 'in_consultation':
        return redirect('doctor_consultation', appointment_id=appointment.id)
    return redirect('doctor_dashboard' if role == 'doctor' else 'assistant_dashboard')

@require_http_methods(["POST"])
@role_required('doctor')
def complete_consultation(request, appointment_id):
    appointment = get_object_or_404(Appointment, id=appointment_id)
    appointment.status = 'completed'
    appointment.consultation_ended_at = timezone.now()
    doctor_notes = request.POST.get('doctor_notes')
    if doctor_notes is not None:
        appointment.doctor_notes = doctor_notes
    if appointment.consultation_started_at and appointment.consultation_ended_at:
        appointment.duration_seconds = int((appointment.consultation_ended_at - appointment.consultation_started_at).total_seconds())
    
    appointment.save()
    
    if getattr(appointment, 'duration_seconds', None) is not None:
        actual_duration = round(appointment.duration_seconds / 60.0, 1)
        queue_manager.mark_consultation_done(appointment.id, actual_duration)
    else:
        queue_manager.mark_consultation_done(appointment.id, 15.0)
    appointment.patient.total_visits += 1
    appointment.patient.last_visit_date = appointment.appointment_date
    appointment.patient.save()
    return redirect('doctor_dashboard')

@role_required('assistant')
def patient_list(request):
    query = request.GET.get('q', '')
    if query:
        patients = Patient.objects.filter(
            Q(first_name__icontains=query) | 
            Q(last_name__icontains=query) | 
            Q(phone_primary__icontains=query)
        ).order_by('-created_at')
    else:
        patients = Patient.objects.all().order_by('-created_at')[:20]
    return render(request, 'cabinet/patients.html', {'patients': patients, 'query': query})

@role_required('assistant')
def patient_search_partial(request):
    query = request.GET.get('q', '')
    if query:
        patients = Patient.objects.filter(
            Q(first_name__icontains=query) | 
            Q(last_name__icontains=query) | 
            Q(phone_primary__icontains=query)
        )[:10]
    else:
        patients = []
    return render(request, 'cabinet/partials/patient_results.html', {'patients': patients})

@require_http_methods(["POST"])
@role_required('assistant')
def create_patient(request):
    full_name = request.POST.get('full_name') or ''
    parts = full_name.strip().split(' ', 1)
    first_name = parts[0] if parts else ''
    last_name = parts[1] if len(parts) > 1 else ''
    phone_raw = request.POST.get('phone', '').strip()
    gender = request.POST.get('gender')
    age = request.POST.get('age')
    medical_coverage = request.POST.get('medical_coverage') or None
    allergies = (request.POST.get('allergies') or '').strip()
    chief_complaint = request.POST.get('chief_complaint')
    assistant_notes = request.POST.get('assistant_notes', '').strip()
    fee = request.POST.get('fee') or '150'
    paid = request.POST.get('paid') == 'true'
    visit_type = request.POST.get('visit_type') or 'autre'

    try:
        phone = normalize_and_validate_phone(phone_raw)
    except Exception:
        messages.error(request, PHONE_ERROR_MESSAGE)
        return redirect('assistant_dashboard')

    patient = Patient.objects.filter(phone_primary=phone).first()
    if patient:
        patient.first_name = first_name or patient.first_name
        patient.last_name = last_name or patient.last_name
        patient.gender = gender or patient.gender
        patient.medical_coverage = medical_coverage or patient.medical_coverage
        patient.allergies = allergies or patient.allergies
        if age:
            try:
                patient.age = int(age)
            except Exception:
                pass
        patient.full_clean()
        patient.save()
    else:
        patient = Patient(
            first_name=first_name or 'Unknown',
            last_name=last_name or '',
            phone_primary=phone,
            gender=gender,
            age=int(age) if age else None,
            medical_coverage=medical_coverage,
            allergies=allergies or None,
        )
        patient.full_clean()
        patient.save()

    appointment = queue_manager.add_to_queue(
        patient.id, visit_type=visit_type, is_emergency=(visit_type == 'urgence')
    )
    appointment.chief_complaint = chief_complaint
    try:
        appointment.consultation_fee = Decimal(fee)
    except Exception:
        appointment.consultation_fee = Decimal('150.00')
    appointment.payment_status = paid
    if paid:
        appointment.payment_received_at = timezone.now()

    # --- Analyse IA Mistral ---
    if assistant_notes:
        appointment.assistant_notes = assistant_notes
        logger.info("[IA] Lancement de l'analyse Mistral pour la note : %r", assistant_notes[:80])
        try:
            ai_result = analyze_medical_note(assistant_notes)
            if ai_result and isinstance(ai_result, dict):
                appointment.ai_analysis = ai_result  # JSONField — Django sérialise automatiquement
                raw_score = ai_result.get('complexity_score')
                if raw_score is not None:
                    try:
                        appointment.complexity_score = float(raw_score)
                        logger.info(
                            "[IA] ✅ Analyse sauvegardée — complexity_score=%.1f, symptoms=%d, diagnostics=%d",
                            appointment.complexity_score,
                            len(ai_result.get('symptoms', [])),
                            len(ai_result.get('possible_diagnostics', [])),
                        )
                    except (ValueError, TypeError):
                        logger.warning(
                            "[IA] complexity_score non numérique reçu de Mistral: %s", raw_score
                        )
            else:
                logger.warning(
                    "[IA] ⚠️ Mistral a retourné None ou un résultat invalide pour la note. ai_result=%r",
                    ai_result,
                )
        except Exception as exc:
            logger.error(
                "[IA] ❌ Erreur inattendue lors de l'analyse Mistral : %s", exc, exc_info=True
            )
    else:
        logger.debug("[IA] Pas de note assistante fournie — analyse IA ignorée.")

    appointment.save()
    logger.info(
        "[IA] Appointment #%s sauvegardé — ai_analysis is None: %s, complexity_score: %s",
        appointment.id,
        appointment.ai_analysis is None,
        appointment.complexity_score,
    )

    # Recalculer la durée estimée avec le score IA maintenant disponible
    if appointment.complexity_score is not None:
        try:
            from .logic import MLPredictor as _MLPredictor
            _predictor = _MLPredictor()
            new_duration, new_sigma, _ = _predictor.predict_duration(appointment)
            appointment.estimated_consultation_minutes = new_duration
            appointment.prediction_sigma = new_sigma
            appointment.save(update_fields=['estimated_consultation_minutes', 'prediction_sigma'])
            # Recalculer le temps d'attente final après mise à jour IA
            appointment.refresh_from_db()
        except Exception as exc:
            logger.error(
                "Erreur recalcul durée post-IA (appointment #%s) : %s",
                appointment.id, exc, exc_info=True
            )

    # --- Déclencheur 1 : Notification de bienvenue WhatsApp ---
    try:
        sent, reason = send_welcome_notification(appointment)
        if sent:
            appointment.sms_sent_at = timezone.now()
            appointment.save(update_fields=['sms_sent_at'])
            logger.info("[Notif] Message de bienvenue envoyé au patient #%s", appointment.patient.id)
        else:
            logger.warning("[Notif] Envoi bienvenue échoué pour appointment #%s", appointment.id)
            if reason == "invalid_number":
                messages.error(request, "Échec de l'envoi SMS : Numéro invalide")
            elif reason in {"network_error", "twilio_not_configured", "twilio_error", "send_failed"}:
                messages.error(request, "Échec de l'envoi SMS : problème Twilio/réseau")
            else:
                messages.error(request, "Échec de l'envoi SMS")
    except Exception as exc:
        logger.error("[Notif] Erreur déclencheur bienvenue : %s", exc, exc_info=True)
        messages.error(request, "Échec de l'envoi SMS : problème Twilio/réseau")

    return redirect('assistant_dashboard')

@role_required('assistant')
def patient_detail(request, patient_id):
    patient = get_object_or_404(Patient, id=patient_id)
    history = Appointment.objects.filter(patient=patient, status='completed').order_by('-consultation_ended_at')
    return render(request, 'cabinet/patient_detail.html', {'patient': patient, 'history': history})

@role_required('assistant')
def sms_notify_list(request):
    queue = queue_manager.get_today_queue()
    current_appointment = queue.filter(status='in_consultation').first()
    
    if current_appointment:
        current_pos = current_appointment.position
    else:
        first_waiting = queue.filter(status='waiting').order_by('position').first()
        current_pos = first_waiting.position - 1 if first_waiting else 0
    
    patients_to_notify = queue_manager.get_patients_to_notify(current_pos)
    
    context = {
        'patients': patients_to_notify,
        'current_pos': current_pos
    }
    return render(request, 'cabinet/notify.html', context)

logger = logging.getLogger(__name__)

def format_moroccan_phone_for_whatsapp(phone):
    phone = re.sub(r'[^\d+]', '', phone)
    if phone.startswith('+212'):
        pass
    elif phone.startswith('00212'):
        phone = '+' + phone[2:]
    elif phone.startswith('212'):
        phone = '+' + phone
    elif phone.startswith('0'):
        phone = '+212' + phone[1:]
    else:
        phone = '+212' + phone
    return f"whatsapp:{phone}"

@require_http_methods(["POST"])
@role_required('assistant')
def mark_sms_sent(request, appointment_id):
    appointment = get_object_or_404(Appointment, id=appointment_id)

    try:
        from .notification_service import build_welcome_message, _send_whatsapp
        phone = appointment.patient.phone_primary
        body = build_welcome_message(appointment)
        success, reason = _send_whatsapp(phone, body)

        if success:
            appointment.reminder_sent = True
            appointment.sms_sent_at = timezone.now()
            appointment.save(update_fields=['reminder_sent', 'sms_sent_at'])
            messages.success(request, f"✅ WhatsApp envoyé à {appointment.patient.first_name} !")
        else:
            if reason == "invalid_number":
                messages.error(request, "Échec de l'envoi SMS : Numéro invalide")
            else:
                messages.error(request, "Échec de l'envoi SMS : problème Twilio/réseau")

    except Exception as e:
        logger.error(f"Erreur mark_sms_sent: {str(e)}")
        messages.error(request, f"Erreur WhatsApp : {str(e)}")

    return redirect('sms_notify_list')

@require_http_methods(["POST"])
@role_required('assistant')
def mark_payment_paid(request, appointment_id):
    appointment = get_object_or_404(Appointment, id=appointment_id)
    appointment.payment_status = True
    appointment.payment_received_at = timezone.now()
    appointment.save()
    return redirect('assistant_dashboard')

@role_required('doctor')
def doctor_consultation(request, appointment_id):
    appointment = get_object_or_404(Appointment, id=appointment_id)
    if appointment.status != 'in_consultation':
        return redirect('doctor_dashboard')
    # Previous visit notes
    prev_appt = Appointment.objects.filter(patient=appointment.patient, status='completed').exclude(id=appointment.id).order_by('-consultation_ended_at').first()
    prev_notes = prev_appt.doctor_notes if prev_appt and prev_appt.doctor_notes else None

    # Désérialisation défensive : si ai_analysis est une string JSON, on la parse
    ai_analysis = appointment.ai_analysis
    if isinstance(ai_analysis, str):
        try:
            ai_analysis = json.loads(ai_analysis)
            logger.info("[IA] ai_analysis désérialisé depuis string pour appointment #%s", appointment_id)
        except (json.JSONDecodeError, TypeError):
            logger.warning("[IA] ai_analysis illisible (string non-JSON) pour appointment #%s", appointment_id)
            ai_analysis = None

    context = {
        'appointment': appointment,
        'prev_notes': prev_notes,
        'ai_analysis': ai_analysis,  # dict Python garanti ou None
    }
    return render(request, 'cabinet/consultation.html', context)

@role_required('doctor')
def day_summary(request):
    today = timezone.now().date()
    appts = Appointment.objects.filter(appointment_date=today, status='completed').order_by('consultation_started_at')
    durations = [a.duration_seconds or 0 for a in appts]
    total = len(durations)
    total_seconds = sum(durations)
    avg = int(total_seconds / total) if total else 0
    fastest = min([d for d in durations if d > 0], default=0)
    longest = max(durations, default=0)
    median = 0
    if total:
        sorted_d = sorted(durations)
        mid = total // 2
        median = sorted_d[mid] if total % 2 == 1 else int((sorted_d[mid - 1] + sorted_d[mid]) / 2)
    def fmt_seconds(s):
        h = s // 3600
        m = (s % 3600) // 60
        sc = s % 60
        parts = []
        if h: parts.append(f"{h}h")
        if m or (h and sc): parts.append(f"{m}min")
        parts.append(f"{sc}s")
        return " ".join(parts)
    context = {
        'date': today,
        'appointments': appts,
        'stats': {
            'total': total,
            'total_human': fmt_seconds(total_seconds),
            'avg_human': fmt_seconds(avg),
            'fastest_human': fmt_seconds(fastest),
            'longest_human': fmt_seconds(longest),
            'median_human': fmt_seconds(median),
        }
    }
    return render(request, 'cabinet/day_summary.html', context)

from django.utils import translation
import logging
def switch_language(request, code):
    logger = logging.getLogger('cabinet.i18n')
    try:
        if request.method == 'POST':
            code = request.POST.get('language', code)
        referer = request.META.get('HTTP_REFERER', '/')
        if code not in ['fr', 'ar', 'en']:
            logger.warning(f"Unsupported language code received: {code}")
            messages.error(request, "Unsupported language selection.")
            return redirect(referer)
        translation.activate(code)
        request.session['django_language'] = code
        profile = getattr(request.user, 'profile', None)
        if profile:
            profile.preferred_language = code
            profile.save()
        logger.info(f"Language switched to {code} from {referer}")
        messages.success(request, "Language updated.")
        return redirect(referer)
    except BrokenPipeError as bpe:
        logger.error("Broken pipe during language switch", exc_info=bpe)
        messages.error(request, "Connection issue while switching language. Please try again.")
        return redirect(referer or '/')
    except Exception as e:
        logger.exception("Error switching language")
        messages.error(request, "Error switching language.")
        return redirect(referer or '/')

@role_required('admin')
def analytics_today(request):
    today = timezone.now().date()
    # Basic analytics
    total = Appointment.objects.filter(appointment_date=today).count()
    completed = Appointment.objects.filter(appointment_date=today, status='completed').count()
    
    return JsonResponse({
        'date': str(today),
        'total_appointments': total,
        'completed_appointments': completed,
    })

@role_required('admin', 'doctor', 'assistant')
def health_check(request):
    return HttpResponse("OK")

@role_required('doctor')
def doctor_dashboard(request):
    today = timezone.now().date()
    queue = queue_manager.get_today_queue()
    current = queue.filter(status='in_consultation').first()
    next_patient = queue.filter(status='waiting').order_by('position').first()
    active_break = DoctorBreak.objects.filter(doctor=request.user, ended_at__isnull=True).first()
    total = queue.count()
    completed = queue.filter(status='completed').count()
    remaining = total - completed

    # Fetch previous notes for next patient, if any
    prev_notes = None
    if next_patient:
        prev_appt = Appointment.objects.filter(patient=next_patient.patient, status='completed').order_by('-consultation_ended_at').first()
        if prev_appt and prev_appt.doctor_notes:
            prev_notes = prev_appt.doctor_notes

    # Désérialisation défensive de ai_analysis pour next_patient
    # (JSONField Django retourne normalement un dict, mais sécurité en cas de migration/import)
    next_patient_ai_analysis = None
    if next_patient and next_patient.ai_analysis is not None:
        ai_raw = next_patient.ai_analysis
        if isinstance(ai_raw, str):
            try:
                next_patient_ai_analysis = json.loads(ai_raw)
                logger.info("[IA] next_patient.ai_analysis désérialisé depuis string (id=%s)", next_patient.id)
            except (json.JSONDecodeError, TypeError):
                logger.warning("[IA] next_patient.ai_analysis illisible pour id=%s", next_patient.id)
        elif isinstance(ai_raw, dict):
            next_patient_ai_analysis = ai_raw
        else:
            logger.warning("[IA] next_patient.ai_analysis type inattendu: %s", type(ai_raw))

    # Désérialisation défensive pour current
    current_ai_analysis = None
    if current and current.ai_analysis is not None:
        ai_raw = current.ai_analysis
        if isinstance(ai_raw, str):
            try:
                current_ai_analysis = json.loads(ai_raw)
            except (json.JSONDecodeError, TypeError):
                pass
        elif isinstance(ai_raw, dict):
            current_ai_analysis = ai_raw

    context = {
        'current': current,
        'current_ai_analysis': current_ai_analysis,
        'next_patient': next_patient,
        'next_patient_ai_analysis': next_patient_ai_analysis,
        'active_break': active_break,
        'today': today,
        'total': total,
        'completed': completed,
        'remaining': remaining,
        'prev_notes': prev_notes,
    }
    return render(request, 'cabinet/doctor_dashboard.html', context)

@role_required('admin')
def admin_panel(request):
    today = timezone.now().date()
    total_appointments = Appointment.objects.filter(appointment_date=today).count()
    total_users = User.objects.count() if 'django.contrib.auth' in settings.INSTALLED_APPS else 0
    context = {
        'total_appointments': total_appointments,
        'total_users': total_users,
        'today': today,
    }
    return render(request, 'cabinet/admin_dashboard.html', context)

@require_http_methods(["POST"])
@role_required('doctor')
def start_break(request):
    active = DoctorBreak.objects.filter(doctor=request.user, ended_at__isnull=True).first()
    if not active:
        DoctorBreak.objects.create(doctor=request.user)
    return redirect('doctor_dashboard')

@require_http_methods(["POST"])
@role_required('doctor')
def end_break(request):
    active = DoctorBreak.objects.filter(doctor=request.user, ended_at__isnull=True).first()
    if active:
        active.ended_at = timezone.now()
        active.save()
        # Optionally recalc wait times after break
        queue_manager.recalculate_wait_times()
    return redirect('doctor_dashboard')

def role_redirect(request):
    if not request.user.is_authenticated:
        return redirect('login')
    profile = getattr(request.user, 'profile', None)
    if profile and getattr(profile, 'preferred_language', None):
        from django.utils import translation
        translation.activate(profile.preferred_language)
        request.session['django_language'] = profile.preferred_language
    role = getattr(profile, 'role', None)
    if role == 'assistant':
        return redirect('assistant_dashboard')
    if role == 'doctor':
        return redirect('doctor_dashboard')
    if role == 'admin':
        return redirect('admin_panel')
    return redirect('assistant_dashboard')

def logout_view(request):
    logout(request)
    try:
        request.session.flush()
    except Exception:
        pass
    response = redirect('login')
    response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response['Pragma'] = 'no-cache'
    response['Expires'] = '0'
    return response

def live_queue(request):
    today = timezone.now().date()
    queue = queue_manager.get_today_queue()
    current = queue.filter(status='in_consultation').first()
    waiting_patients = queue.filter(status='waiting').order_by('position')
    
    current_patient_name = None
    if current:
        last = current.patient.last_name
        current_patient_name = f"{current.patient.first_name} {last[:1]}." if last else current.patient.first_name

    doctor = User.objects.filter(profile__role='doctor').first()
    doctor_name = f"Dr. {doctor.last_name}" if doctor and doctor.last_name else "Le Docteur"
    
    anonymized_waiting = []
    # Using internal method just for display delay info (not best practice but works here)
    accumulated_delay = queue_manager.predictor.extractor._accumulated_delay(today)
    
    import datetime
    for appt in waiting_patients:
        last = appt.patient.last_name
        anon_name = f"{appt.patient.first_name} {last[:1]}." if last else appt.patient.first_name
        
        wait_min = appt.estimated_wait_minutes or 0
        expected_time = timezone.now() + datetime.timedelta(minutes=wait_min)
        
        anonymized_waiting.append({
            'position': appt.position,
            'name': anon_name,
            'wait_minutes': wait_min,
            'expected_time': expected_time,
            'is_emergency': appt.is_emergency
        })
        
    context = {
        'doctor_name': doctor_name,
        'current_patient': current_patient_name,
        'waiting_patients': anonymized_waiting,
        'accumulated_delay': accumulated_delay,
    }
    
    return render(request, 'cabinet/live_queue.html', context)

