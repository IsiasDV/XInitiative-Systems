@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo ============================================
echo   XInitiative Systems - Publish Update
echo ============================================
echo.

set "DL=%USERPROFILE%\Downloads"
set "UPDATED=0"

if exist "%DL%\XInitiative_GitHub_Repo.zip" (
    echo Found XInitiative_GitHub_Repo.zip in Downloads. Extracting...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Expand-Archive -Path '%DL%\XInitiative_GitHub_Repo.zip' -DestinationPath '%~dp0' -Force"
    set "UPDATED=1"
) else (
    for %%F in (FlipX_Python.zip StationX_Python.zip version.json xinitiative_server.py README.md) do (
        if exist "%DL%\%%F" (
            echo Copying %%F from Downloads...
            copy /Y "%DL%\%%F" "%~dp0%%F" >nul
            set "UPDATED=1"
        )
    )
)

if "%UPDATED%"=="0" (
    echo No update files found in "%DL%".
    echo Checking current repo folder for uncommitted changes...
)

echo.
git status -s
echo.

set "MSG="
set /p "MSG=Commit message (press Enter for default): "
if "%MSG%"=="" set "MSG=Update FlipX & StationX"

git add -A
git diff --cached --quiet
if %errorlevel%==0 (
    echo Nothing new to commit. Repo is already up to date.
    pause
    exit /b 0
)

git commit -m "%MSG%"
if %errorlevel% neq 0 (
    echo Commit failed. Check git status above.
    pause
    exit /b 1
)

echo Pushing to GitHub...
git push
if %errorlevel% neq 0 (
    echo Push failed. Make sure you are signed in to GitHub.
    pause
    exit /b 1
)

echo.
echo Done! Updates are live on IsiasDV/XInitiative-Systems.
pause
