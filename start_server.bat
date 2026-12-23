@echo off
chcp 65001 >nul
cd /d "%~dp0backend"
echo Starting CurriculumRAG at http://127.0.0.1:8000  (close this window to stop)
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
pause
