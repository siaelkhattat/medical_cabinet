from django.contrib import admin
from .models import Patient, Appointment, QueueEvent, SystemConfig, UserProfile, DoctorBreak

from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import User

class UserProfileInline(admin.StackedInline):
    model = UserProfile
    can_delete = False
    verbose_name_plural = 'User Profile'

class CustomUserAdmin(UserAdmin):
    inlines = (UserProfileInline, )

# Unregister default User admin and register the new one
admin.site.unregister(User)
admin.site.register(User, CustomUserAdmin)

@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'role')
    list_filter = ('role',)
    search_fields = ('user__username', 'user__email')

@admin.register(Patient)
class PatientAdmin(admin.ModelAdmin):
    list_display = ('first_name', 'last_name', 'phone_primary', 'gender', 'total_visits', 'last_visit_date')
    search_fields = ('first_name', 'last_name', 'phone_primary')
    list_filter = ('gender',)

@admin.register(Appointment)
class AppointmentAdmin(admin.ModelAdmin):
    list_display = ('appointment_date', 'position', 'patient', 'status', 'is_emergency', 'consultation_fee', 'payment_status')
    list_filter = ('status', 'is_emergency', 'appointment_date', 'payment_status')
    search_fields = ('patient__first_name', 'patient__last_name', 'patient__phone_primary')

@admin.register(QueueEvent)
class QueueEventAdmin(admin.ModelAdmin):
    list_display = ('event_type', 'appointment', 'timestamp')
    list_filter = ('event_type',)

@admin.register(SystemConfig)
class SystemConfigAdmin(admin.ModelAdmin):
    list_display = ('config_key', 'updated_at')
    search_fields = ('config_key',)

@admin.register(DoctorBreak)
class DoctorBreakAdmin(admin.ModelAdmin):
    list_display = ('doctor', 'started_at', 'ended_at')
    list_filter = ('doctor',)
