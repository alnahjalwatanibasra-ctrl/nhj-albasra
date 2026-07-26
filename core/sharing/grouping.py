# -*- coding: utf-8 -*-
"""منطق نقي (بلا Qt) لتجميع ملفات المشاركة حسب اليوم وتصفيتها بالبحث — قابل للاختبار."""
import time
from datetime import date

_AR_DIGITS = str.maketrans('0123456789', '٠١٢٣٤٥٦٧٨٩')
# أسماء الشهور الميلادية بالصيغة العراقية/الشامية (المستخدم في البصرة)
_MONTHS = ['كانون الثاني', 'شباط', 'آذار', 'نيسان', 'أيار', 'حزيران',
           'تموز', 'آب', 'أيلول', 'تشرين الأول', 'تشرين الثاني', 'كانون الأول']


def _ar(n):
    return str(n).translate(_AR_DIGITS)


def day_label(ts, today=None):
    """وسم اليوم لطابع زمني: «اليوم»، «أمس»، وإلا «٢٥ تموز ٢٠٢٦»."""
    today = today or date.today()
    try:
        d = date.fromtimestamp(ts or 0)
    except (ValueError, OSError, OverflowError):
        return 'غير معروف'
    delta = (today - d).days
    if delta == 0:
        return 'اليوم'
    if delta == 1:
        return 'أمس'
    return f'{_ar(d.day)} {_MONTHS[d.month - 1]} {_ar(d.year)}'


def filter_rows(rows, query):
    """تصفية بالبحث: تطابق اسم الملف أو اسم المُشارِك (غير حسّاس لحالة الأحرف)."""
    q = (query or '').strip().lower()
    if not q:
        return rows
    out = []
    for r in rows:
        hay = (r.get('name', '') + ' ' + r.get('sub', '')).lower()
        if q in hay:
            out.append(r)
    return out


def group_by_day(rows, today=None):
    """يجمّع صفوفاً مرتّبة (الأحدث أولاً) في أقسام حسب اليوم.
    يعيد [(وسم اليوم، [صفوف])] بالترتيب نفسه (أحدث يوم أولاً)."""
    today = today or date.today()
    groups = []
    for r in rows:
        label = day_label(r.get('sort', 0), today)
        if groups and groups[-1][0] == label:
            groups[-1][1].append(r)
        else:
            groups.append((label, [r]))
    return groups
