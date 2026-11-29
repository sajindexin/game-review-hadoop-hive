@echo off
cd /d "%~dp0"
setlocal
rem 数据目录与 src/cli.py、src/api.py 保持一致：优先读 GRA_DATA_DIR。
rem 未设置时自动探测：本地基线 data/ 优先，否则用 Hive 构建产物 data_hive/。
set "DATA_DIR=%GRA_DATA_DIR%"
if "%DATA_DIR%"=="" (
  if exist "data\meta.json" (
    set "DATA_DIR=data"
  ) else if exist "data_hive\meta.json" (
    set "DATA_DIR=data_hive"
  ) else (
    set "DATA_DIR=data"
  )
)
if not exist "%DATA_DIR%\meta.json" (
  echo [ERROR] Missing "%DATA_DIR%\meta.json".
  echo   - Build the index first: python -m tools.build_from_hive --out %DATA_DIR%
  echo   - Or set GRA_DATA_DIR to a directory containing meta.json
  echo     ^(CLI and API read the same variable^).
  pause
  exit /b 1
)
echo Data dir: %DATA_DIR%
echo Installing dependencies...
python -m pip install -r requirements.txt
echo.
echo Server: http://127.0.0.1:8000/   API docs: /docs
python -m src.cli --data "%DATA_DIR%" serve --port 8000
pause
