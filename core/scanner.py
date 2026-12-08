# -*- coding: utf-8 -*-
"""المسح الضوئي عبر WIA على ويندوز — رمادي 300 نقطة/إنش (مثالي لقراءة النصوص).
معزول تماماً: يعتمد على pywin32 (win32com) المتاح داخل exe، ويفشل بلطف إن غاب."""
import os, tempfile, time

# ثوابت WIA
WIA_IMG_GRAYSCALE = 2
WIA_INTENT_TEXT = 0x00000002          # نية «نص» — رمادي عالي التباين
DPI = 300
# معرّفات خصائص WIA للعنصر (الأفقي/الرأسي دقة، نوع البيانات)
P_HORIZ_DPI, P_VERT_DPI = 6147, 6148
P_HORIZ_POS, P_VERT_POS = 6149, 6150
P_HORIZ_EXT, P_VERT_EXT = 6151, 6152
P_DATATYPE = 4103
WIA_FMT_JPEG = '{B96B3CAE-0728-11D3-9D7B-0000F81EF32E}'


class ScannerError(Exception):
    """خطأ مسح برسالة عربية مفهومة للمستخدم."""


def _wia_error(stage, error):
    detail = ' '.join(str(error).split())[:180]
    code = getattr(error, 'hresult', None)
    if isinstance(code, int):
        code_text = f'WIA 0x{code & 0xFFFFFFFF:08X}'
        detail = f'{code_text}: {detail}' if detail else code_text
    return f'{stage} ({detail})' if detail else stage


def _wia():
    try:
        import win32com.client
        return win32com.client.Dispatch('WIA.CommonDialog'), win32com.client.Dispatch('WIA.DeviceManager')
    except Exception:
        raise ScannerError('ميزة المسح تعمل في نسخة البرنامج المثبّتة (exe) على ويندوز فقط.')


def list_scanners():
    """اكتشاف ماسحات WIA المتاحة وإرجاع الاسم ومعرّف كل جهاز."""
    try:
        import pythoncom
    except ImportError as exc:
        raise ScannerError('تعذّر تحميل مكوّن المسح في ويندوز.') from exc
    try:
        pythoncom.CoInitialize()
    except Exception as exc:
        raise ScannerError('تعذّر تهيئة فحص أجهزة السكانر.') from exc
    dialog = dm = info = None
    try:
        try:
            dialog, dm = _wia()
        except ScannerError:
            raise
        except Exception as exc:
            raise ScannerError('تعذّر فحص أجهزة السكانر. تأكد من تثبيت تعريف الماسح وإعادة المحاولة.') from exc
        out = []
        try:
            for info in dm.DeviceInfos:
                try:
                    if info.Type != 1:      # 1 = ماسح ضوئي
                        continue
                    device_id = str(info.DeviceID or '').strip()
                    if not device_id:
                        continue
                    name = str(_prop(info.Properties, 'Name') or 'ماسح ضوئي').strip()
                    manufacturer = str(_prop(info.Properties, 'Manufacturer') or '').strip()
                    out.append({'device_id': device_id, 'name': name,
                                'manufacturer': manufacturer})
                except Exception:
                    continue
        except Exception as exc:
            raise ScannerError('تعذّرت قراءة قائمة أجهزة السكانر التي اكتشفها ويندوز.') from exc
        return out
    finally:
        info = dm = dialog = None
        pythoncom.CoUninitialize()


def _prop(props, name):
    for p in props:
        if p.Name == name:
            return p.Value
    return None


def _set(props, pid, value):
    for p in props:
        if p.PropertyID == pid:
            p.Value = value
            return True
    return False


def _set_extent_to_max(props, pid):
    """Use the scanner's maximum supported pixel range for a full-page scan."""
    for prop in props:
        if prop.PropertyID == pid:
            if prop.SubType == 1:       # WIA range subtype
                prop.Value = int(prop.SubTypeMax)
                return True
            return False
    return False


def scan_to_file(device_id=None, progress=None):
    """يمسح صفحة واحدة رمادي 300dpi ويعيد مسار صورة JPEG مؤقتة.
    يرفع ScannerError برسالة عربية عند أي فشل."""
    _, dm = _wia()
    devices = [i for i in dm.DeviceInfos if i.Type == 1]
    if not devices:
        raise ScannerError('لم يُعثر على ماسح ضوئي — تأكد أن الجهاز مشغّل ومتصل.')
    device_id = str(device_id or '').strip()
    if not device_id:
        raise ScannerError('اختر جهاز السكانر من الإعدادات قبل بدء المسح.')
    selected = next((info for info in devices
                     if str(getattr(info, 'DeviceID', '') or '').strip() == device_id), None)
    if selected is None:
        raise ScannerError('الماسح المحدد غير متصل أو لم يتعرف عليه ويندوز. افحص الأجهزة من الإعدادات.')
    if progress:
        progress('جاري الاتصال بالماسح...')
    try:
        device = selected.Connect()
    except Exception as exc:
        raise ScannerError(_wia_error('تعذّر الاتصال بالماسح المحدد؛ تحقق من تشغيله وعدم استخدامه من برنامج آخر', exc)) from exc

    try:
        items = device.Items
        if items.Count < 1:
            raise ScannerError('لم يعرض الماسح أي مصدر للصفحات.')
        item = items.Item(1)
    except ScannerError:
        raise
    except Exception as exc:
        raise ScannerError(_wia_error('تعذّر الوصول إلى مصدر الصفحات في الماسح', exc)) from exc
    props = item.Properties
    # يبدأ WIA أحياناً بمنطقة اقتصاص صغيرة محفوظة من التعريف. صفّر نقطة
    # البداية ثم اضبط الامتدادين على الحد الأعلى الذي يعلنه الماسح بالدقة المختارة.
    for pid, value in ((P_HORIZ_DPI, DPI), (P_VERT_DPI, DPI),
                       (P_DATATYPE, WIA_IMG_GRAYSCALE),
                       (P_HORIZ_POS, 0), (P_VERT_POS, 0)):
        try:
            _set(props, pid, value)
        except Exception:
            pass                    # بعض التعريفات لا تسمح بتغيير كل الخصائص
    for pid in (P_HORIZ_EXT, P_VERT_EXT):
        try:
            _set_extent_to_max(props, pid)
        except Exception:
            pass

    if progress:
        progress('جاري المسح... (لا تحرّك الورقة)')
    try:
        image = item.Transfer(WIA_FMT_JPEG)
    except Exception as e:
        msg = str(e).lower()
        if 'paper' in msg or 'empty' in msg:
            raise ScannerError('لا توجد ورقة في الماسح — ضع الورقة وأعد المحاولة.')
        raise ScannerError(_wia_error('رفض الماسح تنفيذ النقل؛ تحقق من تعريف WIA والاتصال والورقة', e)) from e

    dest = os.path.join(tempfile.gettempdir(), 'nhj_scan_%d.jpg' % int(time.time() * 1000))
    try:
        if os.path.exists(dest):
            os.remove(dest)
        image.SaveFile(dest)
    except Exception as exc:
        raise ScannerError(_wia_error('تعذّر حفظ الصورة التي أعادها الماسح', exc)) from exc
    return dest
