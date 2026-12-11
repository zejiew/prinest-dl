@echo off
chcp 65001 >nul
echo Building Prinest-DL.exe...
pyinstaller --clean --noconfirm build_exe.spec
echo Done! Output in dist\Prinest-DL.exe
pause
