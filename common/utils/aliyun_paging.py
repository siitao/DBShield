# -*- coding: UTF-8 -*-
"""阿里云慢日志分页工具。

阿里云 RDS / Redis / MongoDB 的慢日志接口 PageSize 只接受 30~100，
前端分页大小是 20/50/100/200，需要统一换算成合法页大小，
并按页内偏移裁剪出前端实际要的窗口。
"""

PAGE_SIZE_MIN = 30
PAGE_SIZE_MAX = 100

# Mongo/Redis 没有服务端聚合接口，统计需要拉取窗口内明细再聚合；
# 最多拉 20 页（2000 条）防止统计请求过慢
SUMMARY_MAX_PAGES = 20


def page_window(limit, offset):
    """返回 (API 页大小, 起始页码, 页内偏移)"""
    limit = max(int(limit), 1)
    offset = max(int(offset), 0)
    page_size = min(max(limit, PAGE_SIZE_MIN), PAGE_SIZE_MAX)
    return page_size, offset // page_size + 1, offset % page_size


def fetch_page_window(fetch_page, limit, offset):
    """拉取覆盖 [offset, offset+limit) 的数据并裁剪成前端请求的窗口。

    fetch_page(page_size, page_number) -> (items, total_record_count)
    返回 (rows, total, page_size, first_page_number)
    """
    limit = max(int(limit), 1)
    offset = max(int(offset), 0)
    page_size, page_number, window_start = page_window(limit, offset)
    first_page = page_number

    rows = []
    total = 0
    # 需要补齐「页内偏移 + limit」行，跨页时继续拉取
    max_pages = (window_start + limit + page_size - 1) // page_size + 1
    fetched = 0
    while len(rows) < window_start + limit and fetched < max_pages:
        items, total = fetch_page(page_size, page_number)
        if not items:
            break
        rows.extend(items)
        fetched += 1
        if page_number * page_size >= total:
            break
        page_number += 1

    return rows[window_start : window_start + limit], total, page_size, first_page
