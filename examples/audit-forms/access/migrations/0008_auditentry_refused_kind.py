from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('access', '0007_accessrequest_approver_email'),
    ]

    operations = [
        migrations.AlterField(
            model_name='auditentry',
            name='kind',
            field=models.CharField(choices=[('dispatched', 'dispatched'), ('validation_failed', 'validation_failed'), ('request_started', 'request_started'), ('access_denied', 'access_denied'), ('receipt_issued', 'receipt_issued'), ('refused', 'refused')], max_length=20),
        ),
    ]
