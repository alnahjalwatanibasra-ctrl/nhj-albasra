# -*- coding: utf-8 -*-
"""تشغيل التطبيق: python run_app.py
علم --share-daemon يشغّل خدمة المشاركة الخلفية الخفيفة (بلا واجهة Qt)."""
import sys

if '--share-daemon' in sys.argv:
    try:                      # أغلق شاشة بدء PyInstaller فوراً (الخدمة بلا واجهة)
        import pyi_splash
        pyi_splash.close()
    except Exception:
        pass
    from core.sharing.daemon import run_daemon
    sys.exit(run_daemon())

from ui.app import main
sys.exit(main())
