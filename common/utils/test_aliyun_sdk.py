# -*- coding: UTF-8 -*-
"""阿里云 OpenAPI 封装的单元测试"""

import json
from unittest.mock import Mock

import pytest
from aliyunsdkcore.acs_exception.exceptions import ServerException

import common.utils.aliyun_sdk as aliyun_sdk
from common.utils.aliyun_sdk import Aliyun


class _FakeAK:
    raw_key_id = "test_id"
    raw_key_secret = "test_secret"


class _FakeRds:
    rds_dbinstanceid = "rm-fake"
    ak = _FakeAK()

    def __init__(self, region_id=""):
        self.region_id = region_id


@pytest.mark.parametrize(
    "region_id, expected",
    [("", "cn-hangzhou"), ("cn-chengdu", "cn-chengdu")],
)
def test_aliyun_client_region(mocker, region_id, expected):
    """未配置地域时回退 cn-hangzhou，配置地域后透传给 AcsClient"""
    # 用模块对象而非模块名打补丁：其他测试会用桩模块替换 sys.modules 中的同名项
    client = mocker.patch.object(aliyun_sdk, "AcsClient")
    Aliyun(_FakeRds(region_id))
    client.assert_called_once_with(
        ak="test_id", secret="test_secret", region_id=expected
    )


def test_invalid_db_instance_hint(mocker):
    """地域与实例不匹配时返回可操作提示，而不是原始 404"""
    client = mocker.patch.object(aliyun_sdk, "AcsClient")
    client.return_value.do_action_with_exception.side_effect = ServerException(
        "InvalidDBInstanceId.NotFound", "The specified instance is not found."
    )
    aliyun = Aliyun(_FakeRds("cn-chengdu"))

    with pytest.raises(aliyun_sdk.AliyunApiError) as exc:
        aliyun.DescribeSlowLogRecords("2026-01-01Z", "2026-01-02Z")

    msg = str(exc.value)
    assert "cn-chengdu" in msg
    assert "rm-fake" in msg
    assert "地域ID" in msg


def test_other_server_error_propagates(mocker):
    """其他阿里云错误保持原样抛出，交由调用方处理"""
    client = mocker.patch.object(aliyun_sdk, "AcsClient")
    client.return_value.do_action_with_exception.side_effect = ServerException(
        "Forbidden.RAM", "User not authorized."
    )

    with pytest.raises(ServerException):
        Aliyun(_FakeRds("cn-chengdu")).DescribeSlowLogRecords(
            "2026-01-01Z", "2026-01-02Z"
        )


@pytest.mark.parametrize(
    "instance_id, payload, db_type, expected_region",
    [
        (
            "rm-xxx",
            {"Items": {"DBInstanceAttribute": [{"RegionId": "cn-beijing"}]}},
            "mysql",
            "cn-beijing",
        ),
        (
            "r-xxx",
            {"Instances": {"DBInstanceAttribute": [{"RegionId": "cn-hangzhou"}]}},
            "redis",
            "cn-hangzhou",
        ),
        (
            "dds-xxx",
            {"DBInstances": {"DBInstance": [{"RegionId": "cn-shanghai"}]}},
            "mongo",
            "cn-shanghai",
        ),
    ],
)
def test_detect_instance_region_with_hint(
    mocker, instance_id, payload, db_type, expected_region
):
    """给了候选地域时直接在候选地域查询，三种产品解析结果一致"""
    client = mocker.patch.object(aliyun_sdk, "AcsClient")
    client.return_value.do_action_with_exception.return_value = json.dumps(
        payload
    ).encode()

    assert (
        aliyun_sdk.detect_instance_region(
            "id", "secret", instance_id, db_type, hints=[expected_region]
        )
        == expected_region
    )
    client.assert_called_once_with(
        ak="id",
        secret="secret",
        region_id=expected_region,
        auto_retry=False,
        connect_timeout=3,
        timeout=3,
    )


def _client_factory(regions, payloads):
    """按地域返回不同响应的 AcsClient 工厂（扫描路径）"""

    def factory(ak=None, secret=None, region_id=None, **kwargs):
        client = Mock()

        def action(request):
            if request.get_action_name() == "DescribeRegions":
                return json.dumps(
                    {"Regions": {"RDSRegion": [{"RegionId": r} for r in regions]}}
                ).encode()
            if region_id in payloads:
                return json.dumps(payloads[region_id]).encode()
            raise ServerException(
                "InvalidDBInstanceId.NotFound",
                "The specified instance is not found.",
            )

        client.do_action_with_exception.side_effect = action
        return client

    return factory


def test_detect_instance_region_by_scan(mocker):
    """没有候选地域时按 DescribeRegions 列表并发探测"""
    client = mocker.patch.object(aliyun_sdk, "AcsClient")
    client.side_effect = _client_factory(
        ["cn-hangzhou", "cn-chengdu"],
        {
            "cn-chengdu": {
                "Items": {"DBInstanceAttribute": [{"RegionId": "cn-chengdu"}]}
            }
        },
    )

    assert aliyun_sdk.detect_instance_region("id", "secret", "rm-xxx") == "cn-chengdu"


def test_detect_instance_region_from_host(mocker):
    """接入地址里带地域时优先用它，不再扫描"""
    client = mocker.patch.object(aliyun_sdk, "AcsClient")
    client.return_value.do_action_with_exception.return_value = json.dumps(
        {"Items": {"DBInstanceAttribute": [{"RegionId": "cn-chengdu"}]}}
    ).encode()

    assert (
        aliyun_sdk.detect_instance_region(
            "id", "secret", "rm-xxx", host="rm-x.mysql.cn-chengdu.rds.aliyuncs.com"
        )
        == "cn-chengdu"
    )
    client.assert_called_once_with(
        ak="id",
        secret="secret",
        region_id="cn-chengdu",
        auto_retry=False,
        connect_timeout=3,
        timeout=3,
    )


@pytest.mark.parametrize(
    "host, expected",
    [
        ("rm-x.mysql.cn-chengdu.rds.aliyuncs.com", "cn-chengdu"),
        ("rm-x.mysql.rds.aliyuncs.com", ""),
        ("r-x.redis.cn-beijing.aliyuncs.com", "cn-beijing"),
        ("", ""),
    ],
)
def test_parse_host_region(host, expected):
    assert aliyun_sdk._parse_host_region(host) == expected


def test_detect_instance_region_unknown_type():
    """无法识别前缀且没有 db_type 时给出提示"""
    with pytest.raises(aliyun_sdk.AliyunApiError) as exc:
        aliyun_sdk.detect_instance_region("id", "secret", "foo-xxx", "")
    assert "无法识别实例类型" in str(exc.value)


@pytest.mark.parametrize(
    "start, end, expected",
    [
        # 同一天（前端默认范围）：结束时间补足一天，避免 start == end 被拒绝
        ("2026-12-11", "2026-12-11", ("2026-12-11T00:00Z", "2026-12-12T00:00Z")),
        ("2026-12-10", "2026-12-11", ("2026-12-10T00:00Z", "2026-12-11T00:00Z")),
        (
            "2026-12-11 08:30:00",
            "2026-12-11 09:00:00",
            ("2026-12-11T08:30Z", "2026-12-11T09:00Z"),
        ),
    ],
)
def test_format_query_time_range(start, end, expected):
    assert aliyun_sdk.format_query_time_range(start, end) == expected


def test_detect_instance_region_not_found(mocker):
    """实例不存在时提示检查实例ID与 AK"""
    mocker.patch.object(aliyun_sdk, "_list_regions", return_value=["cn-hangzhou"])
    client = mocker.patch.object(aliyun_sdk, "AcsClient")
    client.return_value.do_action_with_exception.side_effect = ServerException(
        "InvalidDBInstanceId.NotFound", "The specified instance is not found."
    )

    with pytest.raises(aliyun_sdk.AliyunApiError) as exc:
        aliyun_sdk.detect_instance_region("id", "secret", "rm-xxx")
    assert "rm-xxx" in str(exc.value)
