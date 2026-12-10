# -*- coding: UTF-8 -*-
import simplejson as json
import datetime

from common.utils.aliyun_sdk import Aliyun
from sql.models import AliyunRdsConfig
from sql.engines.mysql import MysqlEngine

# 阿里云慢日志接口的 PageSize 只接受 30~100，超范围会报
# InvalidParameter（前端分页大小可能是 20/50/100/200）
PAGE_SIZE_MIN = 30
PAGE_SIZE_MAX = 100


def _page_window(limit, offset):
    """把前端分页换算成阿里云合法页大小，返回 (页大小, 起始页码, 页内偏移)"""
    limit = max(int(limit), 1)
    offset = max(int(offset), 0)
    page_size = min(max(limit, PAGE_SIZE_MIN), PAGE_SIZE_MAX)
    return page_size, offset // page_size + 1, offset % page_size


class AliyunRDS(MysqlEngine):
    def __init__(self, instance=None):
        super().__init__(instance=instance)
        self.instance_name = instance.instance_name

    # 会话管理（进程列表 / 生成 kill 语句 / kill / 表空间）均直接复用父类
    # MysqlEngine 的原生实现（SHOW PROCESSLIST、information_schema、KILL）。
    # 阿里云 RequestServiceOfCloudDBA 接口已被官方下线，调用会返回
    # HTTP 404 InvalidAction.NotFound，故不再覆写这些方法。
    # 慢日志相关方法仍使用 RDS 独立且有效的 DescribeSlowLogs 系列接口。

    # 获取SQL慢日志统计
    def slowquery_review(self, start_time, end_time, db_name, limit, offset):
        limit = int(limit)
        offset = int(offset)
        # 阿里云 PageSize 只接受 30~100，换算成合法页大小并记录页内偏移
        page_size, page_number, window_start = _page_window(limit, offset)
        values = {"PageSize": page_size}
        # DBName非必传
        if db_name:
            values["DBName"] = db_name

        # UTC时间转化成阿里云需求的时间格式
        start_time = "%sZ" % start_time
        end_time = "%sZ" % end_time

        # 通过实例名称获取关联的rds实例id
        instance_info = AliyunRdsConfig.objects.get(
            instance__instance_name=self.instance_name
        )

        # 前端分页大小可能与阿里云页大小不一致（20/200 等），
        # 按需拉取多页后裁剪成前端要的窗口
        first_page = page_number
        rows = []
        total = 0
        max_pages = (window_start + limit + page_size - 1) // page_size + 1
        fetched = 0
        while len(rows) < window_start + limit and fetched < max_pages:
            values["PageNumber"] = page_number
            slowsql = Aliyun(rds=instance_info).DescribeSlowLogs(
                start_time, end_time, **values
            )
            data = json.loads(slowsql)
            total = data["TotalRecordCount"]
            batch = data["Items"]["SQLSlowLog"]
            if not batch:
                break
            rows.extend(batch)
            fetched += 1
            if page_number * page_size >= total:
                break
            page_number += 1

        sql_slow_log = rows[window_start : window_start + limit]
        # 解决table数据丢失精度、格式化时间
        for SlowLog in sql_slow_log:
            SlowLog["SQLId"] = str(SlowLog["SQLHASH"])
            SlowLog["CreateTime"] = Aliyun.utc2local(
                SlowLog["CreateTime"], utc_format="%Y-%m-%dZ"
            )

        result = {
            "total": total,
            "rows": sql_slow_log,
            "PageSize": page_size,
            "PageNumber": first_page,
        }
        # 返回查询结果
        return result

    # 获取SQL慢日志明细
    def slowquery_review_history(
        self, start_time, end_time, db_name, sql_id, limit, offset
    ):
        limit = int(limit)
        offset = int(offset)
        # 阿里云 PageSize 只接受 30~100，换算成合法页大小并记录页内偏移
        page_size, page_number, window_start = _page_window(limit, offset)
        values = {"PageSize": page_size}
        # SQLId、DBName非必传
        if sql_id:
            values["SQLHASH"] = sql_id
        if db_name:
            values["DBName"] = db_name

        # UTC时间转化成阿里云需求的时间格式
        start_time = datetime.datetime.strptime(
            start_time, "%Y-%m-%d"
        ).date() - datetime.timedelta(days=1)
        start_time = "%sT16:00Z" % start_time
        end_time = "%sT15:59Z" % end_time

        # 通过实例名称获取关联的rds实例id
        instance_info = AliyunRdsConfig.objects.get(
            instance__instance_name=self.instance_name
        )

        # 前端分页大小可能与阿里云页大小不一致（20/200 等），
        # 按需拉取多页后裁剪成前端要的窗口
        first_page = page_number
        rows = []
        total = 0
        max_pages = (window_start + limit + page_size - 1) // page_size + 1
        fetched = 0
        while len(rows) < window_start + limit and fetched < max_pages:
            values["PageNumber"] = page_number
            slowsql = Aliyun(rds=instance_info).DescribeSlowLogRecords(
                start_time, end_time, **values
            )
            data = json.loads(slowsql)
            total = data["TotalRecordCount"]
            batch = data["Items"]["SQLSlowRecord"]
            if not batch:
                break
            rows.extend(batch)
            fetched += 1
            if page_number * page_size >= total:
                break
            page_number += 1

        sql_slow_record = rows[window_start : window_start + limit]
        for SlowRecord in sql_slow_record:
            SlowRecord["ExecutionStartTime"] = Aliyun.utc2local(
                SlowRecord["ExecutionStartTime"], utc_format="%Y-%m-%dT%H:%M:%SZ"
            )
            # HostAddress 保持原样，不做处理

        result = {
            "total": total,
            "rows": sql_slow_record,
            "PageSize": page_size,
            "PageNumber": first_page,
        }

        # 返回查询结果
        return result
