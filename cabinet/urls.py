from django.urls import path
from . import views

urlpatterns = [
    path('assistant/', views.assistant_dashboard, name='assistant_dashboard'),
    path('doctor/', views.doctor_dashboard, name='doctor_dashboard'),
    path('doctor/consultation/<int:appointment_id>/', views.doctor_consultation, name='doctor_consultation'),
    path('doctor/day-summary/', views.day_summary, name='day_summary'),
    path('admin-panel/', views.admin_panel, name='admin_panel'),
    path('', views.assistant_dashboard, name='dashboard'),
    path('queue/add/', views.add_to_queue, name='add_to_queue'),
    path('queue/<int:appointment_id>/status/', views.update_status, name='update_status'),
    path('queue/<int:appointment_id>/complete/', views.complete_consultation, name='complete_consultation'),
    path('queue/live/', views.live_queue, name='live_queue'),
    path('patients/', views.patient_list, name='patient_list'),
    path('patients/search-partial/', views.patient_search_partial, name='patient_search_partial'),
    path('patients/create/', views.create_patient, name='create_patient'),
    path('patients/<int:patient_id>/', views.patient_detail, name='patient_detail'),
    path('notify/', views.sms_notify_list, name='sms_notify_list'),
    path('notify/<int:appointment_id>/mark-sent/', views.mark_sms_sent, name='mark_sms_sent'),
    path('payments/<int:appointment_id>/mark-paid/', views.mark_payment_paid, name='mark_payment_paid'),
    path('doctor/break/start/', views.start_break, name='start_break'),
    path('doctor/break/end/', views.end_break, name='end_break'),
    path('role-redirect/', views.role_redirect, name='role_redirect'),
    path('logout/', views.logout_view, name='logout'),
    path('analytics/today/', views.analytics_today, name='analytics_today'),
    path('health/', views.health_check, name='health_check'),
    path('i18n/switch/<str:code>/', views.switch_language, name='switch_language'),
]
