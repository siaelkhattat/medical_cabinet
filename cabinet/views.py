from django.shortcuts import render, get_object_or_404, redirect
from django.http import HttpResponse, JsonResponse
from django.views.decorators.http import require_http_methods
from django.utils import timezone
from django.db.models import Avg, Count, Q, F
from .models import Patient, Appointment, Consultation, QueueEvent, SystemConfig
from .logic import QueueManager, MLPredictor
import json

queue_manager = QueueManager()

from django.contrib import messages

def dashboard(request):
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

        context = {
            'queue': queue,
            'stats': stats,
            'patients_to_notify': patients_to_notify,
            'today': today,
        }
        
        if request.htmx:
            return render(request, 'cabinet/partials/queue_table.html', context)
        return render(request, 'cabinet/dashboard.html', context)
    except Exception as e:
        messages.error(request, f"Error loading dashboard: {str(e)}")
        return render(request, 'cabinet/dashboard.html', {'queue': [], 'stats': {}, 'today': timezone.now().date()})

@require_http_methods(["POST"])
def add_to_queue(request):
    patient_id = request.POST.get('patient_id')
    is_emergency = request.POST.get('is_emergency') == 'true'
    
    if not patient_id:
        return HttpResponse("Patient ID required", status=400)
        
    appointment = queue_manager.add_to_queue(patient_id, is_emergency)
    return redirect('dashboard')

@require_http_methods(["POST"])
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
        appointment.patient.total_visits += 1
        appointment.patient.last_visit_date = now.date()
        appointment.patient.save()
        QueueEvent.objects.create(event_type='completed', appointment=appointment)
    elif new_status == 'no_show':
        QueueEvent.objects.create(event_type='no_show', appointment=appointment)
        
    appointment.save()
    
    if request.htmx:
        return dashboard(request)
    return redirect('dashboard')

@require_http_methods(["GET", "POST"])
def consultation_form(request, appointment_id):
    appointment = get_object_or_404(Appointment, id=appointment_id)
    if request.method == "POST":
        diagnosis = request.POST.get('diagnosis')
        symptoms = request.POST.getlist('symptoms')
        prescription = request.POST.get('prescription')
        fee = request.POST.get('fee', 0)
        payment_status = request.POST.get('payment_status', 'unpaid')
        
        # Parse prescription if it's JSON-like or just store as string for now
        # For simplicity, we'll store it as a list with one entry if it's a string
        prescription_data = [{"item": prescription}] if prescription else []

        consultation = Consultation.objects.create(
            appointment=appointment,
            patient=appointment.patient,
            diagnosis=diagnosis,
            symptoms=symptoms,
            prescription=prescription_data,
            consultation_fee=fee,
            payment_status=payment_status
        )
        
        # Mark appointment as completed
        appointment.status = 'completed'
        appointment.consultation_ended_at = timezone.now()
        appointment.save()
        
        # Update patient stats
        appointment.patient.total_visits += 1
        appointment.patient.last_visit_date = appointment.appointment_date
        appointment.patient.save()
        
        QueueEvent.objects.create(event_type='completed', appointment=appointment)
        
        return redirect('dashboard')
        
    return render(request, 'cabinet/consultation_form.html', {'appointment': appointment})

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
def create_patient(request):
    first_name = request.POST.get('first_name')
    last_name = request.POST.get('last_name')
    phone = request.POST.get('phone')
    gender = request.POST.get('gender')
    
    patient = Patient.objects.create(
        first_name=first_name,
        last_name=last_name,
        phone_primary=phone,
        gender=gender
    )
    
    if request.POST.get('add_to_queue') == 'true':
        queue_manager.add_to_queue(patient.id)
        
    return redirect('dashboard')

def patient_detail(request, patient_id):
    patient = get_object_or_404(Patient, id=patient_id)
    history = Consultation.objects.filter(patient=patient).order_by('-created_at')
    return render(request, 'cabinet/patient_detail.html', {'patient': patient, 'history': history})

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

def health_check(request):
    return HttpResponse("OK")
