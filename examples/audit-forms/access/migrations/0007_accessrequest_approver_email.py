from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('access', '0006_auditentry_service_source'),
    ]

    operations = [
        migrations.AddField(
            model_name='accessrequest',
            name='approver_email',
            field=models.EmailField(default='', max_length=254),
            preserve_default=False,
        ),
    ]
