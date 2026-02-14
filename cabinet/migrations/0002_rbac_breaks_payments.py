from django.db import migrations, models
import django.db.models.deletion
from django.core.validators import MinValueValidator
from decimal import Decimal
from django.conf import settings


class Migration(migrations.Migration):

    dependencies = [
        ('cabinet', '0001_initial'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RemoveField(
            model_name='patient',
            name='phone_secondary',
        ),
        migrations.RemoveField(
            model_name='patient',
            name='allergies',
        ),
        migrations.RemoveField(
            model_name='patient',
            name='chronic_conditions',
        ),
        migrations.RemoveField(
            model_name='patient',
            name='preferred_language',
        ),
        migrations.AddField(
            model_name='appointment',
            name='consultation_fee',
            field=models.DecimalField(blank=True, null=True, max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal('0.00'))]),
        ),
        migrations.AddField(
            model_name='appointment',
            name='payment_status',
            field=models.CharField(default='unpaid', max_length=10, choices=[('paid', 'Paid'), ('unpaid', 'Unpaid'), ('partial', 'Partial')]),
        ),
        migrations.AddField(
            model_name='appointment',
            name='payment_method',
            field=models.CharField(blank=True, null=True, max_length=10, choices=[('cash', 'Cash'), ('card', 'Card'), ('mobile', 'Mobile')]),
        ),
        migrations.AddField(
            model_name='appointment',
            name='paid_amount',
            field=models.DecimalField(blank=True, null=True, max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal('0.00'))]),
        ),
        migrations.CreateModel(
            name='DoctorBreak',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('started_at', models.DateTimeField(auto_now_add=True)),
                ('ended_at', models.DateTimeField(blank=True, null=True)),
                ('doctor', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='breaks', to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name='UserProfile',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('role', models.CharField(max_length=20, choices=[('admin', 'Admin'), ('doctor', 'Doctor'), ('assistant', 'Assistant')])),
                ('user', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='profile', to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.DeleteModel(
            name='Consultation',
        ),
    ]
