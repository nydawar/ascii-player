@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo === Gerador do gif-player.exe ===
echo.

if not exist "media\" (
    echo ERRO: crie a pasta "media" ao lado deste arquivo e coloque dentro
    echo       o .gif, o .mp3 e o .lrc.
    pause
    exit /b 1
)

where py >nul 2>nul
if errorlevel 1 (
    echo ERRO: Python nao encontrado. Instale o Python 3.12 em python.org
    echo       e marque "Add python.exe to PATH" na instalacao.
    pause
    exit /b 1
)

echo Instalando dependencias...
py -m pip install --quiet --upgrade pillow pyinstaller
if errorlevel 1 (
    echo ERRO ao instalar dependencias.
    pause
    exit /b 1
)

echo Gerando o executavel (pode demorar um pouco)...
py -m PyInstaller --onefile --console --clean --noconfirm --name gif-player --add-data "media;media" gif-player.py
if errorlevel 1 (
    echo ERRO ao gerar o executavel.
    pause
    exit /b 1
)

echo.
echo PRONTO! O programa esta em: dist\gif-player.exe
echo Basta dar duplo clique nele (Esc ou Q para sair).
echo.
pause
