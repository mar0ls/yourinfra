from django.db import migrations, models


def fill(apps, schema_editor):
    Change = apps.get_model('infra', 'Change')
    users = dict(Change.objects.exclude(actor=None).values_list('actor_id', 'actor__username').distinct())
    for pk, name in users.items():
        Change.objects.filter(actor_id=pk).update(actor_name=name)


class Migration(migrations.Migration):
    dependencies = [('infra', '0013_two_factor')]

    operations = [
        migrations.AddField(
            model_name='change',
            name='actor_name',
            field=models.CharField(blank=True, editable=False, max_length=150),
        ),
        migrations.RunPython(fill, migrations.RunPython.noop),
    ]
