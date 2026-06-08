from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("cabinet", "0007_add_sms_sent_at_to_appointment"),
    ]

    operations = [
        migrations.AddField(
            model_name="patient",
            name="allergies",
            field=models.TextField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="patient",
            name="medical_coverage",
            field=models.CharField(
                blank=True,
                choices=[
                    ("cnops", "CNOPS"),
                    ("ramed", "RAMED"),
                    ("amo", "AMO"),
                    ("cnss", "CNSS"),
                ],
                max_length=20,
                null=True,
            ),
        ),
    ]
