@echo off

REM Resolve the repository root from scripts\.
for %%I in ("%~dp0..") do set "dirpath=%%~fI"
pushd "%dirpath%"

REM Check if the virtual environment exists
if not exist "%dirpath%\env" (
    echo:
    echo No virtual environment found! Run scripts\setup_env.bat to set it up first.
    echo:
    if not "%~1"=="--nopause" pause
    exit /b 1
)

REM Check if PyInstaller and pywin32 is installed in the virtual environment
if not exist "%dirpath%\env\scripts\pyinstaller.exe" (
    echo Installing PyInstaller...
    "%dirpath%\env\scripts\pip" install pyinstaller
    if errorlevel 1 (
        echo:
        echo Failed to install PyInstaller.
        echo:
        if not "%~1"=="--nopause" pause
        exit /b 1
    )
    "%dirpath%\env\scripts\python" "%dirpath%\env\scripts\pywin32_postinstall.py" -install -silent
    if errorlevel 1 (
        echo:
        echo Failed to run pywin32_postinstall.py.
        echo:
        if not "%~1"=="--nopause" pause
        exit /b 1
    )
)

REM Run PyInstaller with the specified build spec file
echo Building...
"%dirpath%\env\scripts\pyinstaller" "%dirpath%\packaging\build.spec"
if errorlevel 1 (
    echo:
    echo PyInstaller build failed.
    echo:
    if not "%~1"=="--nopause" pause
    exit /b 1
)

echo:
echo Build completed successfully.
echo:
popd
if not "%~1"=="--nopause" pause
