from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="SearchLog",
            fields=[
                ("id", models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("question", models.TextField()),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("routed_endpoints", models.JSONField(default=list)),
                ("router_latency_ms", models.IntegerField(blank=True, null=True)),
                ("answer", models.TextField(blank=True)),
                ("executor_latency_ms", models.IntegerField(blank=True, null=True)),
                ("api_calls", models.JSONField(default=list)),
                ("api_call_count", models.IntegerField(default=0)),
                ("total_latency_ms", models.IntegerField(blank=True, null=True)),
                ("had_error", models.BooleanField(db_index=True, default=False)),
                ("error_detail", models.TextField(blank=True)),
            ],
            options={
                "verbose_name": "Search Log",
                "verbose_name_plural": "Search Logs",
                "ordering": ["-created_at"],
            },
        ),
    ]
