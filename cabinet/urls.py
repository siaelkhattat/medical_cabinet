from django.urls import path
from . import views

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('queue/add/', views.add_to_queue, name='add_to_queue'),
    path('queue/<int:appointment_id>/status/', views.update_status, name='update_status'),
    path('queue/<int:appointment_id>/consultation/', views.consultation_form, name='consultation_form'),
    path('patients/', views.patient_list, name='patient_list'),
    path('patients/search-partial/', views.patient_search_partial, name='patient_search_partial'),
    path('patients/create/', views.create_patient, name='create_patient'),
    path('patients/<int:patient_id>/', views.patient_detail, name='patient_detail'),
    path('notify/', views.sms_notify_list, name='sms_notify_list'),
    path('analytics/today/', views.analytics_today, name='analytics_today'),
    path('health/', views.health_check, name='health_check'),
]
