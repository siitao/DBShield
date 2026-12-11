import simplejson as json
import sys
import types
from unittest.mock import Mock

import pytest

from common.utils.aliyun_paging import page_window

aliyun_sdk = types.ModuleType("common.utils.aliyun_sdk")
aliyun_sdk.Aliyun = Mock(name="Aliyun")
sys.modules["common.utils.aliyun_sdk"] = aliyun_sdk

from sql.engines.cloud import aliyun_rds
from sql.engines.cloud.aliyun_rds import AliyunRDS


@pytest.mark.parametrize(
    "limit, offset, page_size, page_number, window_start",
    [
        (20, 0, 30, 1, 0),
        (20, 20, 30, 1, 20),
        (30, 30, 30, 2, 0),
        (50, 100, 50, 3, 0),
        (100, 200, 100, 3, 0),
        (200, 100, 100, 2, 0),
    ],
)
def test_page_window(limit, offset, page_size, page_number, window_start):
    """前端分页大小换算为阿里云合法的 30~100 页大小，并给出页内偏移"""
    assert page_window(limit, offset) == (page_size, page_number, window_start)


def _engine():
    engine = AliyunRDS.__new__(AliyunRDS)
    engine.instance_name = "rds_instance"
    return engine


def _mock_rds_config(mocker):
    instance_info = Mock(name="instance_info")
    objects = mocker.patch.object(aliyun_rds.AliyunRdsConfig, "objects")
    objects.get.return_value = instance_info
    return instance_info, objects


def test_slowquery_review_formats_rows_and_request_params(mocker):
    _mock_rds_config(mocker)
    aliyun = mocker.patch.object(aliyun_rds, "Aliyun")
    aliyun.utc2local.return_value = "2026-06-01 00:00:00"
    slow_log = {
        "TotalRecordCount": 1,
        "PageRecordCount": 10,
        "PageNumber": 2,
        "Items": {
            "SQLSlowLog": [
                {
                    "SQLHASH": 12345678901234567890,
                    "CreateTime": "2026-06-01Z",
                    "SQLText": "select 1",
                }
            ]
        },
    }
    aliyun.return_value.DescribeSlowLogs.return_value = json.dumps(slow_log)

    result = _engine().slowquery_review(
        "2026-06-01", "2026-06-02", "app_db", limit=30, offset=30
    )

    aliyun.return_value.DescribeSlowLogs.assert_called_once_with(
        "2026-06-01Z",
        "2026-06-02Z",
        PageSize=30,
        PageNumber=2,
        DBName="app_db",
    )
    aliyun.utc2local.assert_called_once_with("2026-06-01Z", utc_format="%Y-%m-%dZ")
    assert result["total"] == 1
    assert result["PageSize"] == 30
    assert result["PageNumber"] == 2
    assert result["rows"][0]["SQLId"] == "12345678901234567890"
    assert result["rows"][0]["CreateTime"] == "2026-06-01 00:00:00"


def test_slowquery_review_omits_empty_db_name(mocker):
    _mock_rds_config(mocker)
    aliyun = mocker.patch.object(aliyun_rds, "Aliyun")
    aliyun.return_value.DescribeSlowLogs.return_value = json.dumps(
        {
            "TotalRecordCount": 0,
            "PageRecordCount": 10,
            "PageNumber": 1,
            "Items": {"SQLSlowLog": []},
        }
    )

    _engine().slowquery_review("2026-06-01", "2026-06-02", "", limit=10, offset=0)

    assert "DBName" not in aliyun.return_value.DescribeSlowLogs.call_args.kwargs


def test_slowquery_review_history_formats_time_and_host(mocker):
    _mock_rds_config(mocker)
    aliyun = mocker.patch.object(aliyun_rds, "Aliyun")
    aliyun.utc2local.return_value = "2026-06-01 08:00:00"
    slow_record = {
        "TotalRecordCount": 1,
        "PageRecordCount": 20,
        "PageNumber": 2,
        "Items": {
            "SQLSlowRecord": [
                {
                    "ExecutionStartTime": "2026-06-01T00:00:00Z",
                    "HostAddress": "10.0.0.1[10.0.0.1:3306]",
                    "SQLText": "select 1",
                }
            ]
        },
    }
    aliyun.return_value.DescribeSlowLogRecords.return_value = json.dumps(slow_record)

    result = _engine().slowquery_review_history(
        "2026-06-01",
        "2026-06-02",
        db_name="app_db",
        sql_id="987",
        limit=30,
        offset=30,
    )

    aliyun.return_value.DescribeSlowLogRecords.assert_called_once_with(
        "2026-05-31T16:00Z",
        "2026-06-02T15:59Z",
        PageSize=30,
        PageNumber=2,
        SQLHASH="987",
        DBName="app_db",
    )
    aliyun.utc2local.assert_called_once_with(
        "2026-06-01T00:00:00Z", utc_format="%Y-%m-%dT%H:%M:%SZ"
    )
    assert result["total"] == 1
    assert result["PageSize"] == 30
    assert result["PageNumber"] == 2
    assert result["rows"][0]["ExecutionStartTime"] == "2026-06-01 08:00:00"
    assert result["rows"][0]["HostAddress"] == "10.0.0.1[10.0.0.1:3306]"


def test_slowquery_review_history_omits_optional_filters(mocker):
    _mock_rds_config(mocker)
    aliyun = mocker.patch.object(aliyun_rds, "Aliyun")
    aliyun.return_value.DescribeSlowLogRecords.return_value = json.dumps(
        {
            "TotalRecordCount": 0,
            "PageRecordCount": 10,
            "PageNumber": 1,
            "Items": {"SQLSlowRecord": []},
        }
    )

    _engine().slowquery_review_history(
        "2026-06-01", "2026-06-02", db_name="", sql_id="", limit=10, offset=0
    )

    kwargs = aliyun.return_value.DescribeSlowLogRecords.call_args.kwargs
    assert "DBName" not in kwargs
    assert "SQLHASH" not in kwargs
