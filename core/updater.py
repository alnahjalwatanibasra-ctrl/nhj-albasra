# -*- coding: utf-8 -*-
"""التحديث التلقائي عبر GitHub Releases:
version.json يحمل {version, url, notes} — التطبيق يقارن، ينزّل الـ exe الجديد،
ويستبدل نفسه بعد إغلاقه ثم يعيد تشغيله.
(أُزيل دعم Google Drive نهائياً — GitHub هو المصدر الوحيد.)"""
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from urllib.error import HTTPError


def parse_ver(s):
    """'1.4' ⟵ (1,4,0) — مقارنة أرقام آمنة."""
    nums = [int(x) for x in re.findall(r'\d+', str(s or ''))][:3]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def _open_url(url, timeout, opener=None, ua='NhjALBasra-Updater'):
    req = urllib.request.Request(url, headers={
        'User-Agent': ua, 'Cache-Control': 'no-cache', 'Pragma': 'no-cache'})
    if opener is not None:
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def fetch_manifest_verbose(manifest_url, timeout=30):
    """يجرّب عدة مسارات للوصول للمانيفست ويعيد (البيانات، تقرير المحاولات).
    سبب التعدّد: بيئة جهاز قد تعطّل مساراً دون آخر (بروكسي موروث، ترويسة مرفوضة،
    تخزين وسيط). ولو فشلت كلها نُعيد سبب كل محاولة — لا رسالة عامة تُخفي العلّة."""
    import time as _t
    base = str(manifest_url or '').strip()
    busted = base + (('&' if '?' in base else '?') + '_=%d' % int(_t.time()))
    no_proxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    attempts = (
        ('عادي', busted, None, 'NhjALBasra-Updater'),
        ('بلا بروكسي', busted, no_proxy, 'NhjALBasra-Updater'),
        ('ترويسة متصفّح', base, None, 'Mozilla/5.0'),
        ('بلا بروكسي + متصفّح', base, no_proxy, 'Mozilla/5.0'),
    )
    report = []
    for name, url, opener, ua in attempts:
        try:
            raw = _open_url(url, timeout, opener, ua).read()
            data = json.loads(raw.decode('utf-8-sig'))
            report.append('%s: نجح ✓' % name)
            return data, '\n'.join(report)
        except Exception as e:
            report.append('%s: %s — %s' % (name, type(e).__name__, str(e)[:160]))
    raise RuntimeError('فشلت كل محاولات الاتصال:\n' + '\n'.join(report))


def fetch_manifest(manifest_url, timeout=30):
    """يقرأ version.json — يعيد dict أو يرمي استثناء يحمل تقرير كل المحاولات."""
    data, _report = fetch_manifest_verbose(manifest_url, timeout)
    return data


def check(manifest_url, current_version):
    """يعيد {'version','url','notes'} إن وجد إصدار أحدث، وإلا None."""
    mf = fetch_manifest(manifest_url)
    if parse_ver(mf.get('version')) > parse_ver(current_version):
        return {'version': str(mf.get('version')),
                'url': str(mf.get('url', '')),
                'notes': str(mf.get('notes', ''))}
    return None


def _download_once(url, progress, timeout, opener, user_agent):
    """محاولة واحدة للتنزيل مع حذف أي ملف جزئي أو غير صالح."""
    import socket
    resp = _open_url(url, timeout, opener, user_agent)
    dest = None
    try:
        total = int(resp.headers.get('Content-Length') or 0)
        fd, dest = tempfile.mkstemp(suffix='.exe', prefix='nhj_update_')
        done = 0
        head = b''
        with os.fdopen(fd, 'wb') as f:
            while True:
                try:
                    chunk = resp.read(256 * 1024)
                except socket.timeout:
                    raise RuntimeError('توقّف تدفّق البيانات قبل اكتمال الملف.')
                if not chunk:
                    break
                if not head:
                    head = chunk[:2]
                f.write(chunk)
                done += len(chunk)
                if progress:
                    progress(int(done * 100 / total) if total else -1)

        # فحوص سلامة صارمة — لا يُثبَّت ملف ناقص أو تالف مهما حدث.
        if done < 1_000_000:
            raise RuntimeError('الملف المستلم أصغر من ملف البرنامج المتوقع.')
        if total and done != total:
            raise RuntimeError('التنزيل غير مكتمل (%d من %d بايت).' % (done, total))
        if head != b'MZ':
            raise RuntimeError('البيانات المستلمة ليست ملفاً تنفيذياً صالحاً.')
        return dest
    except Exception:
        if dest:
            try:
                os.remove(dest)
            except OSError:
                pass
        raise
    finally:
        try:
            resp.close()
        except Exception:
            pass


def _download_error(error):
    if isinstance(error, HTTPError):
        return f'HTTP {error.code}'
    detail = ' '.join(str(error).split())[:140]
    return f'{type(error).__name__}: {detail}' if detail else type(error).__name__


def download(url, progress=None, timeout=60):
    """ينزّل الملف مع تجربة اتصال النظام ثم المتصفح ثم الاتصال المباشر."""
    target = str(url or '').strip()
    if not target.startswith(('https://', 'http://')):
        raise RuntimeError('رابط تنزيل التحديث غير صالح.')
    no_proxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    attempts = (
        ('اتصال النظام', None, 'Mozilla/5.0 NhjALBasra-Updater'),
        ('ترويسة المتصفح', None, 'Mozilla/5.0'),
        ('اتصال مباشر بلا بروكسي', no_proxy, 'Mozilla/5.0'),
    )
    failures = []
    for label, opener, user_agent in attempts:
        try:
            if progress:
                progress(0)
            return _download_once(target, progress, timeout, opener, user_agent)
        except Exception as exc:
            failures.append(f'{label}: {_download_error(exc)}')
    raise RuntimeError('فشلت محاولات تنزيل التحديث عبر الاتصال المتاح:\n' + '\n'.join(failures))


_INSTALL_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$source = $env:NHJ_UPDATE_SOURCE
$target = $env:NHJ_UPDATE_TARGET
$log = $env:NHJ_UPDATE_LOG
$guiId = [int]$env:NHJ_UPDATE_GUI_PID
$control = $env:NHJ_UPDATE_CONTROL
Get-ChildItem Env:NHJ_UPDATE_* | Remove-Item

function Write-UpdateLog($message) {
    try {
        $line = "[{0}] {1}`r`n" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $message
        [IO.File]::AppendAllText($log, $line, [Text.Encoding]::UTF8)
    } catch {}
}

function Stop-BackgroundSharing {
    $request = [Net.WebRequest]::Create($control)
    $request.Proxy = $null
    $request.AllowAutoRedirect = $false
    $request.Method = 'POST'
    $request.ContentType = 'application/json'
    $request.Timeout = 4000
    $request.ReadWriteTimeout = 4000
    $bytes = [Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -Compress @{exe = $target}))
    $request.ContentLength = $bytes.Length
    try {
        $stream = $request.GetRequestStream()
        try { $stream.Write($bytes, 0, $bytes.Length) } finally { $stream.Dispose() }
        $response = $request.GetResponse()
        try {
            $reader = [IO.StreamReader]::new($response.GetResponseStream())
            try { $reply = $reader.ReadToEnd() | ConvertFrom-Json } finally { $reader.Dispose() }
        } finally { $response.Dispose() }
        if ($reply.ok -ne $true) { throw 'رد غير صالح من خدمة المشاركة.' }
    } catch {
        $errorInfo = $_.Exception
        while ($errorInfo.InnerException -and $errorInfo -isnot [Net.WebException]) {
            $errorInfo = $errorInfo.InnerException
        }
        if ($errorInfo -is [Net.WebException]) {
            if ($errorInfo.Status -eq [Net.WebExceptionStatus]::ConnectFailure) { return }
            if ($errorInfo.Response) {
                $status = [int]$errorInfo.Response.StatusCode
                $errorInfo.Response.Dispose()
                if ($status -eq 409) { throw 'هناك مشاركة أو تنزيل جارٍ. أعد التحديث بعد اكتماله.' }
                if ($status -eq 404) { throw 'خدمة المشاركة تعمل بإصدار قديم لا يدعم إغلاقها للتحديث.' }
            }
        }
        throw
    }
}

if ([Console]::ReadLine() -ne 'install') {
    Remove-Item -LiteralPath $source -Force -ErrorAction SilentlyContinue
    exit 0
}

$staged = "$target.$([Guid]::NewGuid().ToString('N')).update"
$backup = "$staged.previous"
$rollback = "$staged.failed"
$restoreFailed = $false
try {
    $gui = Get-Process -Id $guiId -ErrorAction SilentlyContinue
    if ($gui -and -not $gui.WaitForExit(20000)) { throw 'لم تُغلق نافذة التطبيق ضمن المهلة.' }
    [IO.File]::Copy($source, $staged)
    Stop-BackgroundSharing
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        try {
            [IO.File]::Replace($staged, $target, $backup, $true)
            break
        } catch {
            if ($attempt -eq 19 -or [IO.File]::Exists($backup)) { throw }
            Start-Sleep -Milliseconds 500
        }
    }
    Start-Sleep -Seconds 2
    Start-Process -FilePath $target
    Write-UpdateLog 'اكتمل استبدال الملف التنفيذي وطلب تشغيله.'
    Remove-Item -LiteralPath $source, $backup -Force -ErrorAction SilentlyContinue
} catch {
    $reason = $_.Exception.Message
    if ([IO.File]::Exists($backup)) {
        try {
            if ([IO.File]::Exists($target)) {
                [IO.File]::Replace($backup, $target, $rollback, $true)
            } else {
                [IO.File]::Move($backup, $target)
            }
        } catch {
            $restoreFailed = $true
            $reason += "`r`nتعذّر إرجاع النسخة السابقة: $backup`r`n" + $_.Exception.Message
        }
    }
    Write-UpdateLog "تعذر التثبيت. $reason | الملف المنزّل: $source"
    if (-not $restoreFailed -and (-not $gui -or $gui.HasExited)) {
        try { Start-Process -FilePath $target } catch {
            Write-UpdateLog ("تعذرت إعادة تشغيل التطبيق: " + $_.Exception.Message)
        }
    }
    Add-Type -AssemblyName System.Windows.Forms
    [void][Windows.Forms.MessageBox]::Show(
        "تعذّر تثبيت تحديث نهج البصرة.`r`n$reason`r`n`r`nسجل التحديث:`r`n$log",
        'تحديث نهج البصرة', 'OK', 'Warning')
    exit 1
} finally {
    Remove-Item -LiteralPath $staged, $rollback -Force -ErrorAction SilentlyContinue
}
exit 0
"""


def apply_and_restart(new_exe_path, close, log_path):
    """Start the installer only after the window accepts a normal close."""
    if not getattr(sys, 'frozen', False):
        raise RuntimeError('الاستبدال الذاتي متاح في نسخة exe فقط')
    from .sharing.daemon import CONTROL_HOST, CONTROL_PORT

    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(('_MEI', '_PYI'))}
    env.update(
        NHJ_UPDATE_SOURCE=os.path.abspath(new_exe_path),
        NHJ_UPDATE_TARGET=sys.executable,
        NHJ_UPDATE_LOG=os.path.abspath(log_path),
        NHJ_UPDATE_GUI_PID=str(os.getpid()),
        NHJ_UPDATE_CONTROL=f'http://{CONTROL_HOST}:{CONTROL_PORT}/stop-for-update',
    )
    script = base64.b64encode(_INSTALL_SCRIPT.encode('utf-16le')).decode('ascii')
    powershell = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'),
                              'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
    process = subprocess.Popen(
        [powershell, '-NoLogo', '-NoProfile', '-NonInteractive', '-EncodedCommand', script],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        close_fds=True, env=env, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    with process.stdin as instructions:
        if not close():
            return False
        instructions.write(b'install\n')
    return True
