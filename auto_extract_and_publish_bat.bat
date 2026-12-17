@echo off
setlocal EnableExtensions EnableDelayedExpansion

REM Local-only script: syncs with GitHub, extracts the newest XInitiative_GitHub_Repo*.zip
REM into this repo, and then launches publish_update.bat. Listed in .gitignore so it stays private.

set "REPO_DIR=%~dp0"
if "%REPO_DIR:~-1%"=="\" set "REPO_DIR=%REPO_DIR:~0,-1%"
set "DL_DIR=%USERPROFILE%\Downloads"
set "ZIP_PATH="

pushd "%REPO_DIR%"

echo Syncing with GitHub (origin/main)...
git pull --rebase --autostash origin main
if errorlevel 1 (
    echo [WARN] Rebase encountered a conflict or error.
    echo        If you see a conflict, run:
    echo          git checkout --theirs FlipX_Python.zip StationX_Python.zip version.json
    echo          git add FlipX_Python.zip StationX_Python.zip version.json
    echo          git rebase --continue
    echo          git push origin main
    pause
    popd
    exit /b 1
)

echo Pushing any pending local commits...
git push origin main
if errorlevel 1 (
    echo [WARN] Initial push did not complete - continuing with extract and publish...
)

echo.
echo Looking for the newest XInitiative_GitHub_Repo zip...

REM 1) Check the repository folder first, then Downloads
for /f "delims=" %%F in ('powershell -NoProfile -Command "$c = @(); foreach ($d in @('%REPO_DIR%', '%DL_DIR%')) { if (Test-Path $d) { $c += Get-ChildItem -Path $d -Filter 'XInitiative_GitHub_Repo*.zip' -File -ErrorAction SilentlyContinue } }; if ($c.Count -gt 0) { ($c | Sort-Object LastWriteTime -Descending | Select-Object -First 1).FullName }"') do (
    set "ZIP_PATH=%%F"
)

if "%ZIP_PATH%"=="" (
    echo [ERROR] Could not find XInitiative_GitHub_Repo*.zip in:
    echo   - "%REPO_DIR%"
    echo   - "%DL_DIR%"
    pause
    popd
    exit /b 1
)

echo Found: "%ZIP_PATH%"
echo Extracting into "%REPO_DIR%"...

powershell -NoProfile -ExecutionPolicy Bypass -Command "Expand-Archive -Path '%ZIP_PATH%' -DestinationPath '%REPO_DIR%' -Force"
if errorlevel 1 (
    echo [ERROR] Extraction failed.
    pause
    popd
    exit /b 1
)

echo Extraction complete!

if exist "%REPO_DIR%\publish_update.bat" (
    echo Launching publish_update.bat...
    call "%REPO_DIR%\publish_update.bat"
    if not errorlevel 1 (
        if exist "%ZIP_PATH%" (
            echo Cleaning up "%ZIP_PATH%"...
            del /f /q "%ZIP_PATH%"
            if exist "%ZIP_PATH%" (
                echo [WARN] Could not delete "%ZIP_PATH%".
            ) else (
                echo Deleted "%ZIP_PATH%".
            )
        )
    ) else (
        echo [WARN] publish_update.bat exited with an error - keeping "%ZIP_PATH%".
    )
) else (
    echo [ERROR] publish_update.bat was not found in "%REPO_DIR%" after extracting.
    pause
    popd
    exit /b 1
)

popd
endlocal
