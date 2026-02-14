from django.shortcuts import render, get_object_or_404, redirect
from django.http import HttpResponse, JsonResponse
from django.views.decorators.http import require_http_methods
from django.utils import timezone
from django.db.models import Avg, Count, Q, F
from .models import Patient, Appointment, QueueEvent, SystemConfig, DoctorBreak
from .logic import QueueManager, MLPredictor
import json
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
        
        # Calculate avg wait time for completed today
        avg_wait = Appointment.objects.filter(
            appointment_date=today,
            status='completed',
            arrived_at__isnull=False,
            consultation_started_at__isnull=False
        ).annotate(
            wait_time=F('consultation_started_at') - F('arrived_at')
        ).aggregate(avg_wait=Avg('wait_time'))['avg_wait']
        
        if avg_wait:
            stats['avg_wait'] = int(avg_wait.total_seconds() / 60)
        else:
            stats['avg_wait'] = 0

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
    
    if not patient_id:
        return HttpResponse("Patient ID required", status=400)
        
    appointment = queue_manager.add_to_queue(patient_id, is_emergency)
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
        appointment.consultation_started_at = now
        QueueEvent.objects.create(event_type='consultation_started', appointment=appointment)
    elif new_status == 'completed':
        appointment.consultation_ended_at = now
        if appointment.consultation_started_at and appointment.consultation_ended_at:
            appointment.duration_seconds = int((appointment.consultation_ended_at - appointment.consultation_started_at).total_seconds())
        appointment.patient.total_visits += 1
        appointment.patient.last_visit_date = now.date()
        appointment.patient.save()
        QueueEvent.objects.create(event_type='completed', appointment=appointment)
    elif new_status == 'no_show':
        QueueEvent.objects.create(event_type='no_show', appointment=appointment)
        
    appointment.save()
    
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
    appointment.patient.total_visits += 1
    appointment.patient.last_visit_date = appointment.appointment_date
    appointment.patient.save()
    QueueEvent.objects.create(event_type='completed', appointment=appointment)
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
    phone = request.POST.get('phone')
    gender = request.POST.get('gender')
    age = request.POST.get('age')
    chief_complaint = request.POST.get('chief_complaint')
    fee = request.POST.get('fee') or '150'
    paid = request.POST.get('paid') == 'true'
    
    patient = Patient.objects.filter(phone_primary=phone).first()
    if patient:
        patient.first_name = first_name or patient.first_name
        patient.last_name = last_name or patient.last_name
        patient.gender = gender or patient.gender
        if age:
            try:
                patient.age = int(age)
            except:
                pass
        patient.save()
    else:
        patient = Patient.objects.create(
            first_name=first_name or 'Unknown',
            last_name=last_name or '',
            phone_primary=phone,
            gender=gender,
            age=int(age) if age else None,
        )
    
    appointment = queue_manager.add_to_queue(patient.id)
    appointment.chief_complaint = chief_complaint
    try:
        appointment.consultation_fee = Decimal(fee)
    except:
        appointment.consultation_fee = Decimal('150.00')
    appointment.payment_status = paid
    if paid:
        appointment.payment_received_at = timezone.now()
    appointment.save()
        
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
    current_pos = current_appointment.position if current_appointment else 0
    
    patients_to_notify = queue_manager.get_patients_to_notify(current_pos)
    
    context = {
        'patients': patients_to_notify,
        'current_pos': current_pos
    }
    return render(request, 'cabinet/notify.html', context)

@require_http_methods(["POST"])
@role_required('assistant')
def mark_sms_sent(request, appointment_id):
    appointment = get_object_or_404(Appointment, id=appointment_id)
    appointment.reminder_sent = True
    appointment.save()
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
    context = {
        'appointment': appointment,
        'prev_notes': prev_notes,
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
    context = {
        'current': current,
        'next_patient': next_patient,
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
