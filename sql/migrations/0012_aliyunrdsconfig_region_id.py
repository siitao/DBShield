from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sql", "0011_ai_review_record"),
    ]

    operations = [
        migrations.AddField(
            model_name="aliyunrdsconfig",
            name="region_id",
            field=models.CharField(
                blank=True,
                default="cn-hangzhou",
                help_text="如 cn-hangzhou、cn-chengdu，用于慢日志等 OpenAPI 调用",
                max_length=50,
                verbose_name="阿里云地域ID",
            ),
        ),
    ]
