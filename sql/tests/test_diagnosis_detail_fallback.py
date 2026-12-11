# -*- coding:utf-8 -*-
"""AI 慢查诊断：统计源缺失时回退明细采集的单元测试。

背景：慢查统计是聚合数据（本地 summary 表由聚合任务产出，阿里云
DescribeSlowLogs 按天聚合且存在延迟），刚发生的慢 SQL 只在明细里。
从「慢查明细」页触发诊断不能因为统计表暂无该指纹就直接失败。
"""
import datetime

import pytest

from sql.models import AIDiagnosisTask, MySQLSlowQueryDetail
from sql.services.diagnosis import _collect_stats, diagnose_slowquery_task


def _detail(instance, sql_hash="hash1", db_name="db1", query_time=2.0, **kwargs):
    return MySQLSlowQueryDetail.objects.create(
        instance=instance,
        sql_hash=sql_hash,
        execution_start_time=kwargs.pop(
            "execution_start_time", datetime.datetime(2026, 12, 11, 14, 3, 0)
        ),
        db_name=db_name,
        sql_text=kwargs.pop("sql_text", "select * from t where id = 1"),
        query_time=query_time,
        rows_examined=kwargs.pop("rows_examined", 1000),
        rows_sent=kwargs.pop("rows_sent", 10),
        **kwargs,
    )


@pytest.mark.django_db
def test_stats_falls_back_to_local_detail(db_instance):
    """本地实例：summary 表无该指纹时回退明细并计算基础指标"""
    _detail(db_instance, sql_hash="hashA", query_time=1.0)
    _detail(db_instance, sql_hash="hashA", query_time=2.0)
    _detail(db_instance, sql_hash="hashA", query_time=3.0)

    stats = _collect_stats(db_instance, "mysql", "hashA", "db1")

    assert stats["sample_sql"] == "select * from t where id = 1"
    assert stats["db_name"] == "db1"
    assert stats["total_execution_counts"] == 3
    assert stats["total_execution_times"] == pytest.approx(6000.0)
    assert stats["query_time_avg"] == pytest.approx(2000.0)
    assert stats["query_time_p95"] == pytest.approx(2900.0)
    assert stats["parse_total_row_counts"] == 3000
    assert stats["return_total_row_counts"] == 30


@pytest.mark.django_db
def test_detail_fallback_retries_without_db_name(db_instance):
    """前端库名与明细落库口径不一致时，去掉库名条件仍能取到样本"""
    _detail(db_instance, sql_hash="hashB", db_name="other_db")

    stats = _collect_stats(db_instance, "mysql", "hashB", "db_name_mismatch")

    assert stats["sample_sql"]
    assert stats["total_execution_counts"] == 1


@pytest.mark.django_db
def test_aliyun_stats_falls_back_to_slow_log_records(db_instance, mocker):
    """阿里云实例：DescribeSlowLogs 无该指纹时回退 DescribeSlowLogRecords"""
    mocker.patch("sql.services.diagnosis._is_aliyun_rds", return_value=True)
    mocker.patch("sql.services.diagnosis._collect_aliyun_stats", return_value={})
    fake_engine = mocker.Mock()
    fake_engine.slowquery_review_history.return_value = {
        "total": 2,
        "rows": [
            {
                "SQLHash": "hashAli",
                "SQLText": "select * from t where id = 1",
                "DBName": "db1",
                "QueryTimeMS": 1500,
                "ParseRowCounts": 100,
                "ReturnRowCounts": 5,
            },
            {
                "SQLHash": "hashAli",
                "SQLText": "select * from t where id = 1",
                "DBName": "db1",
                "QueryTimeMS": 3000,
                "ParseRowCounts": 200,
                "ReturnRowCounts": 10,
            },
        ],
    }
    mocker.patch("sql.services.diagnosis.get_engine", return_value=fake_engine)

    stats = _collect_stats(db_instance, "mysql", "hashAli", "db1")

    fake_engine.slowquery_review_history.assert_called_once()
    assert stats["sample_sql"] == "select * from t where id = 1"
    assert stats["total_execution_counts"] == 2
    assert stats["query_time_p95"] == pytest.approx(2925.0)
    assert stats["parse_total_row_counts"] == 300
    assert stats["return_total_row_counts"] == 15


@pytest.mark.django_db
def test_task_fails_when_stats_and_detail_both_missing(db_instance, django_user_model):
    """统计与明细都无记录时任务失败，并提示聚合延迟/过期清理"""
    user = django_user_model.objects.create(username="diag_user2", is_active=True)
    task = AIDiagnosisTask.objects.create(
        user=user,
        instance=db_instance,
        db_name="db1",
        sql_hash="missing_hash",
        status="pending",
        model="m",
    )

    diagnose_slowquery_task(task.id)

    task.refresh_from_db()
    assert task.status == "failed"
    assert "统计和明细中均无样本记录" in task.error


@pytest.mark.django_db
def test_task_succeeds_with_detail_fallback(db_instance, django_user_model, mocker):
    """仅明细有记录时，诊断任务在回退后正常完成（端到端）"""
    user = django_user_model.objects.create(username="diag_user3", is_active=True)
    _detail(db_instance, sql_hash="hashC")
    task = AIDiagnosisTask.objects.create(
        user=user,
        instance=db_instance,
        db_name="db1",
        sql_hash="hashC",
        status="pending",
        model="m",
    )
    mocker.patch("sql.services.diagnosis._collect_trend", return_value="趋势平稳")
    mocker.patch("sql.services.diagnosis._collect_table_schemas", return_value="DDL")
    mocker.patch("sql.services.diagnosis._collect_explain", return_value="EXPLAIN")
    mock_client = mocker.patch("common.utils.ai_gateway.OpenaiClient").return_value
    mock_client.default_chat_model = "test-model"
    mock_client.diagnose_slowquery_by_openai.return_value = {
        "root_cause": "缺索引",
        "severity": "high",
        "bottleneck_type": "missing_index",
        "evidence": [],
        "suggestions": [],
        "confidence": 0.8,
        "_prompt_tokens": 10,
        "_completion_tokens": 5,
    }

    diagnose_slowquery_task(task.id)

    task.refresh_from_db()
    assert task.status == "success"
    assert mock_client.diagnose_slowquery_by_openai.call_args.kwargs["sample_sql"]
