from django.db import migrations, models
from django.core.validators import MinValueValidator
from decimal import Decimal


class Migration(migrations.Migration):

    dependencies = [
        ('cabinet', '0002_rbac_breaks_payments'),
    ]

    operations = [
        migrations.AddField(
            model_name='patient',
            name='age',
            field=models.IntegerField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name='appointment',
            name='consultation_fee',
            field=models.DecimalField(decimal_places=2, default=Decimal('150.00'), max_digits=10, validators=[MinValueValidator(Decimal('0.00'))]),
        ),
        migrations.RemoveField(
            model_name='appointment',
            name='payment_method',
        ),
        migrations.RemoveField(
            model_name='appointment',
            name='paid_amount',
        ),
        migrations.RemoveField(
            model_name='appointment',
            name='payment_status',
        ),
        migrations.AddField(
            model_name='appointment',
            name='payment_status',
            field=models.BooleanField(default=True),
        ),
        migrations.AddField(
            model_name='appointment',
            name='payment_received_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
