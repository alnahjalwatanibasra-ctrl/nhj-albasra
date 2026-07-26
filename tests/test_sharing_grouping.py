# -*- coding: utf-8 -*-
"""تجميع ملفات المشاركة حسب اليوم + تصفية البحث."""
import time
from datetime import date, timedelta
from core.sharing import grouping as G


def _ts(d):
    return time.mktime(d.timetuple()) + 3600      # منتصف النهار تقريباً


def test_day_label_today_yesterday_and_date():
    today = date(2026, 7, 26)
    assert G.day_label(_ts(today), today) == 'اليوم'
    assert G.day_label(_ts(today - timedelta(days=1)), today) == 'أمس'
    assert G.day_label(_ts(date(2026, 7, 14)), today) == '١٤ تموز ٢٠٢٦'


def test_group_by_day_keeps_order_and_splits():
    today = date(2026, 7, 26)
    rows = [
        {'name': 'a', 'sort': _ts(today)},
        {'name': 'b', 'sort': _ts(today)},
        {'name': 'c', 'sort': _ts(today - timedelta(days=1))},
        {'name': 'd', 'sort': _ts(date(2026, 7, 14))},
    ]
    groups = G.group_by_day(rows, today)
    assert [g[0] for g in groups] == ['اليوم', 'أمس', '١٤ تموز ٢٠٢٦']
    assert [r['name'] for r in groups[0][1]] == ['a', 'b']
    assert len(groups[1][1]) == 1 and len(groups[2][1]) == 1


def test_filter_rows_by_name_and_sharer():
    rows = [
        {'name': 'تقرير_تموز.xlsx', 'sub': 'منك'},
        {'name': 'صورة.jpg', 'sub': 'من: مكتب ب'},
        {'name': 'عقد.pdf', 'sub': 'من: مكتب أ'},
    ]
    assert [r['name'] for r in G.filter_rows(rows, 'تقرير')] == ['تقرير_تموز.xlsx']
    assert len(G.filter_rows(rows, 'مكتب ب')) == 1       # تطابق اسم المُشارِك
    assert len(G.filter_rows(rows, '')) == 3             # فارغ = الكل
    assert G.filter_rows(rows, 'لا يوجد') == []
