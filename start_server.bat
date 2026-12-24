@echo off
chcp 65001 >nul
setlocal EnableExtensions

set "ROOT=%~dp0"
set "SETUP_ONLY=0"
if /I "%~1"=="--setup-only" set "SETUP_ONLY=1"

set "PY_VER=3.12"
if exist "%ROOT%.python-version" (
  set /p PY_VER=<"%ROOT%.python-version"
)
set "PY_VER=%PY_VER: =%"

rem Scope all uv state and Python installations strictly inside this repository.
set "UV_EXE=%ROOT%.tools\uv.exe"
set "UV_PYTHON_INSTALL_DIR=%ROOT%.python"
set "UV_CACHE_DIR=%ROOT%.uv-cache"
set "UV_TOOL_DIR=%ROOT%.tools"
set "UV_PYTHON_PREFERENCE=only-managed"
set "UV_LINK_MODE=copy"

set "VENV_DIR=%ROOT%.venv"
set "VENV_PY=%ROOT%.venv\Scripts\python.exe"
set "REQ_FILE=%ROOT%backend\requirements.txt"
set "STAMP_FILE=%ROOT%.venv\.deps_stamp"

if not exist "%REQ_FILE%" (
  echo [ERROR] Requirements file not found: "%REQ_FILE%"
  goto :fail
)

set "REQ_HASH="
for /f "skip=1 tokens=*" %%H in ('certutil -hashfile "%REQ_FILE%" SHA256 2^>nul') do (
  if not defined REQ_HASH set "REQ_HASH=%%H"
)
if defined REQ_HASH set "REQ_HASH=%REQ_HASH: =%"
set "STAMP=%PY_VER%:%REQ_HASH%"

set "NEED_VENV=0"
if not exist "%VENV_PY%" set "NEED_VENV=1"
if "%NEED_VENV%"=="0" if not exist "%VENV_DIR%\pyvenv.cfg" set "NEED_VENV=1"
if "%NEED_VENV%"=="0" (
  set "CFG_HOME="
  for /f "usebackq tokens=1,* delims==" %%A in ("%VENV_DIR%\pyvenv.cfg") do (
    if /I "%%A"=="home" set "CFG_HOME=%%B"
    if /I "%%A"=="home " set "CFG_HOME=%%B"
  )
  call :check_cfg_home
)

set "NEED_DEPS=0"
if "%NEED_VENV%"=="1" set "NEED_DEPS=1"
if "%NEED_DEPS%"=="1" goto :deps_check_done
set "OLD_STAMP="
if exist "%STAMP_FILE%" set /p OLD_STAMP=<"%STAMP_FILE%"
if /I not "%OLD_STAMP%"=="%STAMP%" set "NEED_DEPS=1"
if "%NEED_DEPS%"=="1" goto :deps_check_done
"%VENV_PY%" -c "import uvicorn, fastapi" >nul 2>&1
if errorlevel 1 set "NEED_DEPS=1"
:deps_check_done

if "%NEED_VENV%"=="0" if "%NEED_DEPS%"=="0" goto :launch

rem Step 1: Ensure portable uv.exe exists under .tools\
if not exist "%UV_EXE%" (
  echo [INFO] Bootstrapping portable uv into ".tools\uv.exe"...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Add-Type -AssemblyName System.IO.Compression.FileSystem; $dest=$env:UV_EXE; $dir=Split-Path -Parent $dest; if(-not(Test-Path $dir)){New-Item -ItemType Directory -Path $dir -Force|Out-Null}; $tmp=Join-Path $dir 'uv.whl'; $mirrors=@('https://pypi.tuna.tsinghua.edu.cn/simple/uv/','https://mirrors.aliyun.com/pypi/simple/uv/','https://pypi.org/simple/uv/'); $ok=$false; foreach($idx in $mirrors){try{Write-Host ('[INFO] Checking uv index: '+$idx); $resp=Invoke-WebRequest -Uri $idx -UseBasicParsing -TimeoutSec 20; $ms=[regex]::Matches($resp.Content,'href=[\x22\x27]([^\x22\x27#]+win_amd64\.whl)(?:#[^\x22\x27]*)?[\x22\x27]'); if($ms.Count -eq 0){continue}; $href=[System.Net.WebUtility]::HtmlDecode($ms[$ms.Count-1].Groups[1].Value); $url=[Uri]::new([Uri]$idx,$href).AbsoluteUri; Write-Host ('[INFO] Downloading '+$url); Invoke-WebRequest -Uri $url -OutFile $tmp -UseBasicParsing -TimeoutSec 120; $zip=[System.IO.Compression.ZipFile]::OpenRead($tmp); try{$entry=$zip.Entries|Where-Object{$_.FullName -eq 'uv.exe' -or $_.FullName.EndsWith('/uv.exe')}|Select-Object -First 1; if(-not $entry){throw 'uv.exe not found in wheel'}; [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry,$dest,$true)}finally{$zip.Dispose()}; Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue; $ok=$true; break}catch{Write-Host ('[WARN] Mirror failed: '+$_.Exception.Message); Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue}}; if(-not $ok){exit 1}"
  if errorlevel 1 (
    echo [ERROR] Failed to download portable uv from all mirrors.
    goto :fail
  )
)

"%UV_EXE%" --version
if errorlevel 1 (
  echo [ERROR] Portable uv failed to run: "%UV_EXE%"
  goto :fail
)

rem Step 2: Install standalone Python into .python\ and create isolated .venv\
if "%NEED_VENV%"=="0" goto :after_venv
echo [INFO] Installing project-local Python %PY_VER% into ".python\"...
set "PY_OK=0"
set "UV_PYTHON_INSTALL_MIRROR=https://registry.npmmirror.com/-/binary/python-build-standalone"
"%UV_EXE%" python install %PY_VER%
if not errorlevel 1 set "PY_OK=1"

if "%PY_OK%"=="0" (
  echo [WARN] npmmirror failed, trying ghfast.top mirror...
  set "UV_PYTHON_INSTALL_MIRROR=https://ghfast.top/https://github.com/astral-sh/python-build-standalone/releases/download"
  "%UV_EXE%" python install %PY_VER%
  if not errorlevel 1 set "PY_OK=1"
)

if "%PY_OK%"=="0" (
  echo [WARN] Mirror failed, trying official GitHub release...
  set "UV_PYTHON_INSTALL_MIRROR="
  "%UV_EXE%" python install %PY_VER%
  if not errorlevel 1 set "PY_OK=1"
)

set "UV_PYTHON_INSTALL_MIRROR="
if "%PY_OK%"=="0" (
  echo [ERROR] Failed to install standalone Python %PY_VER% into ".python\".
  goto :fail
)

echo [INFO] Creating isolated virtual environment at ".venv\"...
"%UV_EXE%" venv --python %PY_VER% --seed --clear "%VENV_DIR%"
if errorlevel 1 (
  echo [ERROR] Failed to create virtual environment at "%VENV_DIR%".
  goto :fail
)
call :write_pip_ini
:after_venv

rem Step 3: Install or sync dependencies from backend\requirements.txt
if "%NEED_DEPS%"=="0" goto :after_deps
echo [INFO] Installing Python dependencies into ".venv\"...
set "DEPS_OK=0"
"%UV_EXE%" pip install --python "%VENV_PY%" --index-url https://pypi.tuna.tsinghua.edu.cn/simple -r "%REQ_FILE%"
if not errorlevel 1 set "DEPS_OK=1"

if "%DEPS_OK%"=="0" (
  echo [WARN] Tsinghua mirror failed, trying Aliyun mirror...
  "%UV_EXE%" pip install --python "%VENV_PY%" --index-url https://mirrors.aliyun.com/pypi/simple/ -r "%REQ_FILE%"
  if not errorlevel 1 set "DEPS_OK=1"
)

if "%DEPS_OK%"=="0" (
  echo [WARN] Domestic mirrors failed, trying official PyPI...
  "%UV_EXE%" pip install --python "%VENV_PY%" --index-url https://pypi.org/simple -r "%REQ_FILE%"
  if not errorlevel 1 set "DEPS_OK=1"
)

if "%DEPS_OK%"=="0" (
  echo [ERROR] Failed to install dependencies from "%REQ_FILE%".
  goto :fail
)

if not exist "%VENV_DIR%\pip.ini" call :write_pip_ini

"%VENV_PY%" -c "import uvicorn, fastapi" >nul 2>&1
if errorlevel 1 (
  echo [ERROR] Dependency verification failed ^(uvicorn/fastapi import error^).
  goto :fail
)

>"%STAMP_FILE%" echo %STAMP%
:after_deps

:launch
if "%SETUP_ONLY%"=="1" (
  echo [OK] Project environment is ready at "%VENV_DIR%".
  exit /b 0
)

cd /d "%ROOT%backend"
if not exist "%VENV_PY%" (
  echo [ERROR] Project virtual environment not found at "%VENV_DIR%".
  goto :fail
)

if not exist "%ROOT%.env" if not exist "%ROOT%backend\.env" (
  echo [WARN] .env not found. Copy .env.example to .env and configure API keys.
)
if not exist "%ROOT%frontend\dist\index.html" (
  echo [WARN] frontend\dist not found. Run "npm run build" in frontend\ for web UI.
)

echo Starting CurriculumRAG at http://127.0.0.1:8000  (close this window to stop)
"%VENV_PY%" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
pause
exit /b %ERRORLEVEL%

:check_cfg_home
if not defined CFG_HOME (
  echo [INFO] Existing .venv has no home entry in pyvenv.cfg. Rebuilding...
  set "NEED_VENV=1"
  exit /b 0
)
if "%CFG_HOME:~0,1%"==" " set "CFG_HOME=%CFG_HOME:~1%"
call set "CHECK_REST=%%CFG_HOME:%ROOT%.python\=%%"
if /I "%CHECK_REST%"=="%CFG_HOME%" (
  echo [INFO] Existing .venv is not bound to project-local Python in ".python\". Rebuilding...
  set "NEED_VENV=1"
)
exit /b 0

:write_pip_ini
(
  echo [global]
  echo index-url = https://pypi.tuna.tsinghua.edu.cn/simple
  echo extra-index-url = https://mirrors.aliyun.com/pypi/simple/
  echo trusted-host = pypi.tuna.tsinghua.edu.cn mirrors.aliyun.com
) >"%VENV_DIR%\pip.ini"
exit /b 0

:fail
if "%SETUP_ONLY%"=="0" pause
exit /b 1
