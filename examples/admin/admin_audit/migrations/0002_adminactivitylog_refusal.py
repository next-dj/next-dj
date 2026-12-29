from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('admin_audit', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='adminactivitylog',
            name='refusal',
            field=models.CharField(blank=True, max_length=200),
        ),
        migrations.AlterField(
            model_name='adminactivitylog',
            name='response_status',
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
    ]
