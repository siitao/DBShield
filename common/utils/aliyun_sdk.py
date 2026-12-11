# -*- coding: UTF-8 -*-
import datetime
import re
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed

from aliyunsdkcore.acs_exception.exceptions import ServerException
from aliyunsdkcore.client import AcsClient
from aliyunsdkdds.request.v20151201 import (
    DescribeDBInstanceAttributeRequest as DdsDescribeAttributeRequest,
    DescribeRegionsRequest as DdsDescribeRegionsRequest,
)
from aliyunsdkr_kvstore.request.v20150101 import (
    DescribeInstanceAttributeRequest as RedisDescribeAttributeRequest,
    DescribeRegionsRequest as RedisDescribeRegionsRequest,
)
from aliyunsdkrds.request.v20140815 import (
    DescribeDBInstanceAttributeRequest as RdsDescribeAttributeRequest,
    DescribeRegionsRequest as RdsDescribeRegionsRequest,
    DescribeSlowLogsRequest,
    DescribeSlowLogRecordsRequest,
    RequestServiceOfCloudDBARequest,
)
import simplejson as json
import logging

logger = logging.getLogger("default")


class AliyunApiError(Exception):
    """阿里云 OpenAPI 的错误，消息可安全展示给用户（不含连接串等内部细节）"""


def _parse_datetime(value):
    if isinstance(value, datetime.datetime):
        return value
    if isinstance(value, str):
        for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.datetime.strptime(value, fmt)
            except ValueError:
                continue
    return None


def _format_query_dt(value):
    dt = _parse_datetime(value)
    if dt is None:
        return value if isinstance(value, str) else str(value)
    return dt.strftime("%Y-%m-%dT%H:%MZ")


def format_query_time_range(start_time, end_time):
    """格式化阿里云慢日志查询的起止时间（UTC，形如 2026-12-11T00:00Z）。

    前端默认查「当天」，起止日期相同会被格式化成同一时刻，阿里云会报
    InvalidTimeRange / InvalidParam；这里把结束时间补足一天。
    """
    start_dt = _parse_datetime(start_time)
    end_dt = _parse_datetime(end_time)
    if start_dt and end_dt and end_dt <= start_dt:
        end_dt = start_dt + datetime.timedelta(days=1)
    return _format_query_dt(start_dt or start_time), _format_query_dt(
        end_dt or end_time
    )


def _detect_product(instance_id, db_type=""):
    """按实例ID前缀识别云产品，前缀无法识别时退回 db_type"""
    iid = (instance_id or "").strip().lower()
    if iid.startswith("rm-"):
        return "rds"
    if iid.startswith("dds-"):
        return "mongodb"
    if iid.startswith("r-"):
        return "redis"
    return {"mysql": "rds", "mongo": "mongodb", "redis": "redis"}.get(db_type, "")


def _extract_instance_region(product, data):
    """从实例属性接口响应中提取 RegionId"""
    if product == "rds":
        items = (data.get("Items") or {}).get("DBInstanceAttribute") or []
    elif product == "redis":
        items = (data.get("Instances") or {}).get("DBInstanceAttribute") or []
    elif product == "mongodb":
        items = (data.get("DBInstances") or {}).get("DBInstance") or []
    else:
        items = []
    return (items[0] or {}).get("RegionId", "") if items else ""


def _parse_host_region(host):
    """从接入地址提取地域，如 xxx.mysql.cn-chengdu.rds.aliyuncs.com"""
    for part in (host or "").split("."):
        if re.match(r"^(cn|ap|eu|us|me|af|sa)-[a-z0-9-]+$", part):
            return part
    return ""


# DescribeRegions 不可用时兜底探测的常用地域
_FALLBACK_REGIONS = [
    "cn-hangzhou",
    "cn-shanghai",
    "cn-beijing",
    "cn-shenzhen",
    "cn-chengdu",
    "cn-zhangjiakou",
    "cn-huhehaote",
    "cn-wulanchabu",
    "cn-heyuan",
    "cn-guangzhou",
    "cn-qingdao",
    "cn-hongkong",
]


def _build_attribute_request(product, instance_id):
    if product == "rds":
        request = RdsDescribeAttributeRequest.DescribeDBInstanceAttributeRequest()
        request.set_DBInstanceId(instance_id)
    elif product == "redis":
        request = RedisDescribeAttributeRequest.DescribeInstanceAttributeRequest()
        request.set_InstanceId(instance_id)
    else:
        request = DdsDescribeAttributeRequest.DescribeDBInstanceAttributeRequest()
        request.set_DBInstanceId(instance_id)
    request.set_accept_format("json")
    return request


def _probe_region(product, ak, secret, instance_id, region):
    """在指定地域查询实例属性。

    实例属性接口只在实例所在地域可用，地域不对时阿里云返回
    InvalidDBInstanceId.NotFound（实测 RDS/Redis/Mongo 均如此）。
    """
    client = AcsClient(
        ak=ak,
        secret=secret,
        region_id=region,
        # 探测会打很多地域，关掉重试并限制连接超时，避免不可达地域长时间挂起
        auto_retry=False,
        connect_timeout=3,
        timeout=3,
    )
    try:
        data = json.loads(
            client.do_action_with_exception(
                _build_attribute_request(product, instance_id)
            ).decode("utf-8")
        )
    except ServerException as e:
        if e.get_error_code() == "InvalidDBInstanceId.NotFound":
            return ""
        raise
    # 调用成功说明地域正确；响应缺 RegionId 时用探测地域兜底
    return _extract_instance_region(product, data) or region


def _list_regions(product, ak, secret):
    """获取产品支持的地域列表（DescribeRegions 本身不按地域路由）"""
    client = AcsClient(
        ak=ak,
        secret=secret,
        region_id="cn-hangzhou",
        auto_retry=False,
        connect_timeout=5,
        timeout=10,
    )
    if product == "rds":
        request = RdsDescribeRegionsRequest.DescribeRegionsRequest()
        key, sub_key = "Regions", "RDSRegion"
    elif product == "redis":
        request = RedisDescribeRegionsRequest.DescribeRegionsRequest()
        key, sub_key = "RegionIds", "KVStoreRegion"
    else:
        request = DdsDescribeRegionsRequest.DescribeRegionsRequest()
        key, sub_key = "Regions", "DdsRegion"
    request.set_accept_format("json")
    data = json.loads(client.do_action_with_exception(request).decode("utf-8"))
    items = (data.get(key) or {}).get(sub_key) or []
    return list(dict.fromkeys(i.get("RegionId") for i in items if i.get("RegionId")))


def detect_instance_region(ak, secret, instance_id, db_type="", hints=None, host=""):
    """查询阿里云实例的真实地域。

    实例属性接口在错误地域会返回 NotFound，因此先试 hints（表单当前地域、
    接入地址里的地域），再按 DescribeRegions 返回的地域列表并发探测。
    """
    instance_id = (instance_id or "").strip()
    if not instance_id:
        raise AliyunApiError("请先填写 RDS 实例ID")
    product = _detect_product(instance_id, db_type)
    if not product:
        raise AliyunApiError(
            "无法识别实例类型，请检查实例ID（应以 rm-、r- 或 dds- 开头）"
        )

    hints = [str(h).strip() for h in (hints or []) if str(h or "").strip()]
    host_region = _parse_host_region(host)
    if host_region:
        hints.append(host_region)

    tried = []
    server_errors = []
    network_error = False
    saw_not_found = False
    for region in dict.fromkeys(hints):
        tried.append(region)
        try:
            found = _probe_region(product, ak, secret, instance_id, region)
        except ServerException as e:
            server_errors.append(e)
            continue
        except Exception:
            network_error = True
            continue
        if found:
            return found
        saw_not_found = True

    try:
        regions = _list_regions(product, ak, secret)
    except ServerException as e:
        server_errors.append(e)
        regions = []
    except Exception:
        network_error = True
        regions = []
    regions = [r for r in regions if r not in tried] or [
        r for r in _FALLBACK_REGIONS if r not in tried
    ]
    # 中国地域优先探测，海外地域放后面，减少不可达地域带来的等待
    regions.sort(key=lambda r: 0 if r.startswith("cn-") else 1)

    pool = ThreadPoolExecutor(max_workers=12)
    futures = [
        pool.submit(_probe_region, product, ak, secret, instance_id, region)
        for region in regions
    ]
    try:
        for future in as_completed(futures):
            try:
                found = future.result()
            except ServerException as e:
                server_errors.append(e)
                continue
            except Exception:
                # 单个地域不可达（DNS/网络）不影响整体探测
                network_error = True
                continue
            if found:
                return found
            saw_not_found = True
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    non_notfound = [
        e for e in server_errors if e.get_error_code() != "InvalidDBInstanceId.NotFound"
    ]
    if non_notfound:
        e = non_notfound[0]
        raise AliyunApiError(
            f"阿里云接口调用失败（{e.get_error_code()}）：{e.get_error_msg()}"
        )
    if saw_not_found or not network_error:
        raise AliyunApiError(
            f"阿里云未找到实例 {instance_id}，"
            "请检查实例ID与 AccessKey 是否属于同一账号"
        )
    raise AliyunApiError("无法连接阿里云接口，请检查网络后重试")


class Aliyun(object):
    def __init__(self, rds):
        try:
            self.DBInstanceId = rds.rds_dbinstanceid
            ak = rds.ak.raw_key_id
            secret = rds.ak.raw_key_secret
            # 地域决定 OpenAPI 的 RegionId 与部分产品的区域接入点，
            # 未配置时沿用 SDK 默认值 cn-hangzhou
            self.region_id = getattr(rds, "region_id", "") or "cn-hangzhou"
            self.clt = AcsClient(ak=ak, secret=secret, region_id=self.region_id)
        except Exception as m:
            raise Exception(f"阿里云认证失败：{m}{traceback.format_exc()}")

    def request_api(self, request, *values):
        if values:
            for value in values:
                for k, v in value.items():
                    request.add_query_param(k, v)
        request.set_accept_format("json")
        try:
            result = self.clt.do_action_with_exception(request)
        except ServerException as e:
            # 地域与实例不匹配时阿里云返回 404 InvalidDBInstanceId.NotFound，
            # 原始信息对用户没有指导意义，这里换成可操作的提示
            if e.get_error_code() == "InvalidDBInstanceId.NotFound":
                raise AliyunApiError(
                    f"阿里云在 {self.region_id} 地域未找到实例 {self.DBInstanceId}，"
                    "请检查实例表单 Aliyun RDS 配置中的实例ID与地域ID是否匹配"
                ) from e
            raise
        return json.dumps(
            json.loads(result.decode("utf-8")),
            indent=4,
            sort_keys=False,
            ensure_ascii=False,
        )

    # 阿里云UTC时间转换为本地时区时间
    @staticmethod
    def utc2local(utc, utc_format):
        utc_time = datetime.datetime.strptime(utc, utc_format)
        local_tm = datetime.datetime.fromtimestamp(0)
        utc_tm = datetime.datetime.utcfromtimestamp(0)
        localtime = utc_time + (local_tm - utc_tm)
        return localtime

    def DescribeSlowLogs(self, StartTime, EndTime, **kwargs):
        """获取实例慢日志列表DBName,SortKey、PageSize、PageNumber"""
        request = DescribeSlowLogsRequest.DescribeSlowLogsRequest()
        values = {
            "action_name": "DescribeSlowLogs",
            "DBInstanceId": self.DBInstanceId,
            "StartTime": StartTime,
            "EndTime": EndTime,
            "SortKey": "TotalExecutionCounts",
        }
        values = dict(values, **kwargs)
        result = self.request_api(request, values)
        return result

    def DescribeSlowLogRecords(self, StartTime, EndTime, **kwargs):
        """查看慢日志明细SQLId,DBName、PageSize、PageNumber"""
        request = DescribeSlowLogRecordsRequest.DescribeSlowLogRecordsRequest()
        values = {
            "action_name": "DescribeSlowLogRecords",
            "DBInstanceId": self.DBInstanceId,
            "StartTime": StartTime,
            "EndTime": EndTime,
        }
        values = dict(values, **kwargs)
        result = self.request_api(request, values)
        return result

    def RequestServiceOfCloudDBA(
        self, ServiceRequestType, ServiceRequestParam, **kwargs
    ):
        """
        获取统计信息：'GetTimedMonData',{"Language":"zh","KeyGroup":"mem_cpu_usage","KeyName":"","StartTime":"2018-01-15T04:03:26Z","EndTime":"2018-01-15T05:03:26Z"}
            mem_cpu_usage、iops_usage、detailed_disk_space
        获取process信息：'ShowProcessList',{"Language":"zh","Command":"Query"}  -- Not Sleep , All
        终止进程：'ConfirmKillSessionRequest',{"Language":"zh","SQLRequestID":75865,"SQLStatement":"kill 34022786;"}
        获取表空间信息：'GetSpaceStatForTables',{"Language": "zh", "OrderType": "Data"}
        获取资源利用信息：'GetResourceUsage',{"Language":"zh"}
        """
        request = RequestServiceOfCloudDBARequest.RequestServiceOfCloudDBARequest()
        values = {
            "action_name": "RequestServiceOfCloudDBA",
            "DBInstanceId": self.DBInstanceId,
            "ServiceRequestType": ServiceRequestType,
            "ServiceRequestParam": ServiceRequestParam,
        }
        values = dict(values, **kwargs)
        result = self.request_api(request, values)
        return result
