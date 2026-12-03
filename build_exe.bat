@echo off
rem بناء ملف التوزيع الوحيد: dist\Nhj AL-Basra.exe
python -m PyInstaller run_app.py --name "Nhj AL-Basra" --onefile --windowed --icon assets/logo.ico --splash assets/splash.png --add-data "assets/*.png;assets" --add-data "assets/logo.ico;assets" ^
  --add-data "assets/logo.jpg;assets" --add-data "assets/fonts/*.ttf;assets/fonts" ^
  --add-data "assets/text_rewrite.md;assets" --add-data "ui/theme.qss;ui" --add-data "arjif_archive/assets/publication;arjif_archive/assets/publication" --noconfirm
pause
