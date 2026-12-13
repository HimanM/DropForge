@echo off
cls
for %%I in ("%~dp0..") do set "dirpath=%%~fI"
set /p "choice=Start with a console? (y/n) "
if "%choice%"=="y" (
    set "exepath=%dirpath%\env\scripts\python"
) else (
    set "exepath=%dirpath%\env\scripts\pythonw"
)
start "TwitchDropsMiner" "%exepath%" "%dirpath%\main.py"
