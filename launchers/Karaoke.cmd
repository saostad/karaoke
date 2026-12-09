@echo off
rem Karaoke starter for Windows: double-click this file.
rem
rem The first start downloads uv (a small tool that installs Python and the app's libraries)
rem into %USERPROFILE%\Karaoke\runtime, then the app itself (about 150 MB) and opens it in
rem the browser. The AI components download later, the first time a song is processed.
rem No admin rights are needed. When Windows asks whether Python may use the network, allow
rem Private networks so your phone and the TV app can connect.
rem
rem KARAOKE_DATA_DIR changes the data folder (default %USERPROFILE%\Karaoke),
rem KARAOKE_PORT the port (8765).
setlocal
chcp 65001 >nul

set "HERE=%~dp0"
if exist "%HERE%app\pyproject.toml" (
    set "APP=%HERE%app"
) else if exist "%HERE%..\pyproject.toml" (
    set "APP=%HERE%.."
) else (
    echo Karaoke: the app folder is missing next to this file. Download Karaoke again.
    pause
    exit /b 1
)
if defined KARAOKE_DATA_DIR (set "DATA=%KARAOKE_DATA_DIR%") else (set "DATA=%USERPROFILE%\Karaoke")
if not defined KARAOKE_PORT set "KARAOKE_PORT=8765"

where uv >nul 2>nul
if %errorlevel%==0 (
    set "UVEXE=uv"
    goto run
)
rem Keep everything the app downloads under the data folder, so deleting it removes all.
set "UVEXE=%DATA%\runtime\uv\uv.exe"
set "UV_CACHE_DIR=%DATA%\runtime\uv-cache"
set "UV_PYTHON_INSTALL_DIR=%DATA%\runtime\python"
if exist "%UVEXE%" goto run

echo Karaoke: first start, downloading uv...
set "UV_INSTALL_DIR=%DATA%\runtime\uv"
set "UV_NO_MODIFY_PATH=1"
rem Started from PowerShell 7, the inherited PSModulePath stops Windows PowerShell from
rem loading its own modules (Get-ExecutionPolicy fails); let it use its defaults.
set "PSModulePath="
powershell -NoProfile -ExecutionPolicy ByPass -Command "irm https://astral.sh/uv/install.ps1 | iex"
if not exist "%UVEXE%" (
    echo Karaoke: could not download uv. Check the internet connection and try again.
    pause
    exit /b 1
)

:run
echo Karaoke: starting on port %KARAOKE_PORT% (the first start downloads Python and the app)...
echo Karaoke: on a phone or the TV app, use this computer's address shown in the app.
"%UVEXE%" run --project "%APP%" --frozen --no-dev karaoke serve --port %KARAOKE_PORT% --open
if errorlevel 1 (
    echo.
    echo Karaoke stopped with an error; see the messages above.
    pause
    exit /b 1
)
