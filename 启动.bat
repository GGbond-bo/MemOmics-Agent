@echo off
set PYTHONUTF8=1
setlocal enabledelayedexpansion
REM 禁止用户级 site-packages 掩盖随包/venv 缺包，确保依赖探针看到真实运行环境。
set "PYTHONNOUSERSITE=1"
cd /d "%~dp0"

set "PORT=%~1"
if "%PORT%"=="" set "PORT=8899"

echo ============================================================
echo         MemOmics-Agent v2.0  —  解压即用一键启动
echo ============================================================
echo.

REM --- 端口占用检测（2026-10-10 修复）---
REM   旧逻辑只看端口有没有人在听，别的程序（如 MiPCAudio 占 8899）会被误判成
REM   "MemOmics 已在运行" → 启动器直接退出，用户双击永远起不来。
REM   现在必须先用 /api/health 确认真的是 MemOmics；不是本程序就自动改端口。
REM   想固定端口、不自动切换：先 set MEMOMICS_STRICT_PORT=1 再启动。
set "PORT_TRIES=0"
:port_check
call :mm_probe_port %PORT%
if not defined PORT_STATE set "PORT_STATE=busy"
if not defined PORT_OWNER set "PORT_OWNER=未知进程"
if "%PORT_STATE%"=="free" goto :port_ready
if "%PORT_STATE%"=="memomics" (
    echo [INFO] MemOmics 已在运行 http://127.0.0.1:%PORT%
    echo        请使用已打开的页面，不重复启动。
    if not "%MEMOMICS_SKIP_RUN%"=="1" start "" /min powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\open_webui.ps1" %PORT%
    echo.
    pause
    exit /b 0
)
if not "%MEMOMICS_STRICT_PORT%"=="1" goto :port_try_next
echo [ERROR] 端口 %PORT% 被占用：%PORT_OWNER%
echo         已设置 MEMOMICS_STRICT_PORT=1，不自动换端口。
pause
exit /b 1

:port_try_next
echo [WARN] 端口 %PORT% 被其他程序占用：%PORT_OWNER%
set /a PORT_TRIES+=1
if !PORT_TRIES! lss 12 goto :port_try_next2
echo [ERROR] 连续 12 个端口都被占用，请手动指定端口，例如：启动.bat 8901
pause
exit /b 1

:port_try_next2
set /a PORT+=1
echo [WARN] 已自动改用端口 %PORT%（也可手动指定：启动.bat 8901）
goto :port_check

:port_ready
echo [INFO] 本次端口: %PORT%
echo.

set "MEMOMICS_HOME=%~dp0memomics_home"
set "HERMES_HOME=%MEMOMICS_HOME%"
set "PYTHONPATH=%~dp0;%~dp0hermes-agent;%PYTHONPATH%"
set "MEMOMICS_PORT=%PORT%"

REM --- 首次安装：config.yaml 不存在时从模板生成（升级保留用户配置）---
REM 2026-10-10：老用户数据还在 hermes_home 时，不要先造 memomics_home 空壳 ——
REM 否则服务端迁移会判定两边都有数据，用户会以为会话/记忆全丢了。
set "MM_LEGACY_SHELL="
if exist "%~dp0hermes_home\config.yaml" set "MM_LEGACY_SHELL=1"
if exist "%~dp0hermes_home\sessions" set "MM_LEGACY_SHELL=1"
if exist "%~dp0hermes_home\state.db" set "MM_LEGACY_SHELL=1"
if defined MM_LEGACY_SHELL goto :mm_skip_gen_config
if not exist "%MEMOMICS_HOME%\config.yaml" (
    if exist "%MEMOMICS_HOME%\config.yaml.example" (
        copy /y "%MEMOMICS_HOME%\config.yaml.example" "%MEMOMICS_HOME%\config.yaml" >nul
        echo [INFO] 已生成默认 config.yaml。API Key 请在 WebUI 设置页填写。
    )
)
:mm_skip_gen_config
set "MEMOMICS_RUN_GATE=1"

REM ============================================================
REM  1. 定位 Python（有效 .venv 直接用；否则首选内置 Miniconda，系统 Python 兜底）
REM ============================================================
set "PYTHON="

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import sys,os; sys.exit(0 if os.path.exists(sys._base_executable) else 1)" >nul 2>&1
    if not errorlevel 1 set "PYTHON=%~dp0.venv\Scripts\python.exe"
)
if defined PYTHON goto :check_deps

REM 预装环境：python\ 目录随包自带 Python 3.12 + 全部依赖 + OCR（双击即用）
if exist "%~dp0python\python.exe" (
    "%~dp0python\python.exe" -c "import sys" >nul 2>&1
    if not errorlevel 1 (
        set "PYTHON=%~dp0python\python.exe"
        set "BUNDLED_PY=1"
        REM 2026-09-06 修复：随包 python 必须自给自足——禁用 user-site，否则会用到用户自己的
        REM C:\Users\xxx\AppData\Roaming\Python\... 里的包（或被其中的旧版本遮蔽），换机即崩。
        set "PYTHONNOUSERSITE=1"
    )
)
if defined PYTHON goto :check_deps

set "BASE_PYTHON="

REM 首选：随包内置 Miniconda（安装到 %LOCALAPPDATA%，与解压位置无关，最保险）
set "CONDA_PY=%LOCALAPPDATA%\MemOmics\miniconda\python.exe"
if not exist "!CONDA_PY!" (
    set "CONDA_INSTALLER=%~dp0miniconda\Miniconda3-py312_25.1.1-2-Windows-x86_64.exe"
    if exist "!CONDA_INSTALLER!" (
        echo [INSTALL] 静默安装内置 Miniconda（2-5 分钟，仅此一次）...
        start /wait "" "!CONDA_INSTALLER!" /S /InstallationType=JustMe /RegisterPython=0 /AddToPath=0 /D=%LOCALAPPDATA%\MemOmics\miniconda
    )
)
if exist "!CONDA_PY!" (
    "!CONDA_PY!" -c "import sys" >nul 2>&1
    if not errorlevel 1 (
        set "BASE_PYTHON=!CONDA_PY!"
        echo [OK] 使用内置 Miniconda Python
    ) else (
        echo [WARN] 内置 Miniconda 异常，回退系统 Python...
    )
)

REM 兜底：系统 Python（跳过 WindowsApps 假快捷方式，只认能跑通的 .exe）
if not defined BASE_PYTHON (
    for %%c in (python3.12 python3.11 python3.13 python3 python) do (
        where %%c >nul 2>&1
        if not errorlevel 1 (
            for /f "delims=" %%p in ('where %%c 2^>nul') do (
                if not defined BASE_PYTHON (
                    echo %%p | findstr /i "WindowsApps" >nul 2>&1
                    if errorlevel 1 (
                        echo %%p | findstr /i "\.exe" >nul 2>&1
                        if not errorlevel 1 (
                            "%%p" -c "import sys" >nul 2>&1
                            if not errorlevel 1 set "BASE_PYTHON=%%p"
                        )
                    )
                )
            )
        )
    )
    if not defined BASE_PYTHON (
        for %%d in (
            "%LOCALAPPDATA%\Programs\Python\Python312"
            "%LOCALAPPDATA%\Programs\Python\Python311"
            "%LOCALAPPDATA%\Programs\Python\Python313"
            "C:\Program Files\Python312"
            "C:\Python312"
        ) do (
            if not defined BASE_PYTHON if exist "%%~d\python.exe" set "BASE_PYTHON=%%~d\python.exe"
        )
    )
)
if not defined BASE_PYTHON (
    echo [ERROR] 未找到可用 Python（内置 Miniconda 安装失败且系统无 Python）。
    echo         请手动安装 Python：https://www.python.org/downloads/
    pause
    exit /b 1
)

echo [SETUP] 重建运行环境：用 %BASE_PYTHON% 创建 .venv ...
if exist ".venv" rmdir /s /q ".venv" >nul 2>&1
del ".venv_deps_ok.txt" ".venv_vision_ok.txt" >nul 2>&1
"%BASE_PYTHON%" -m venv ".venv"
if errorlevel 1 (
    echo [ERROR] 创建 .venv 失败
    pause
    exit /b 1
)
set "PYTHON=%~dp0.venv\Scripts\python.exe"
echo [OK] .venv 创建完成

:check_deps
echo [CHECK] Python: "%PYTHON%"

REM 2026-11-27 P1：uv venv 重建的 .venv 默认没有 pip。
REM 在一切依赖检查/安装之前自愈；pip 仍不可用时明确中止，不再假报“依赖就绪”。
if not defined PIP_INDEX_URL (
    set "PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple"
    set "PIP_TRUSTED_HOST=pypi.tuna.tsinghua.edu.cn"
)
"%PYTHON%" -m pip --version >nul 2>&1
if not errorlevel 1 goto :pip_ready
echo [WARN] 当前 Python 缺少 pip，正在用 ensurepip 自愈...
"%PYTHON%" -m ensurepip --upgrade
"%PYTHON%" -m pip --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] pip 自愈失败，已停止启动。
    echo         请手动执行："%PYTHON%" -m ensurepip --upgrade
    echo         然后重跑本启动器；详细错误已显示在上方。
    pause
    exit /b 1
)
echo [OK] pip 已恢复
:pip_ready

REM --- 环境校准 + R 检测 ---
"%PYTHON%" "%~dp0scripts\validate_env.py" >nul 2>&1
REM 旧安装自愈：文件级修复迁移（幂等，失败不影响启动）
"%PYTHON%" "%~dp0scripts\apply_fix_bundle.py" >nul 2>&1
"%PYTHON%" "%~dp0scripts\validate_env.py" --r-bin > "%TEMP%\memomics_rbin.txt" 2>nul
for /f "usebackq delims=" %%r in ("%TEMP%\memomics_rbin.txt") do set "R_BIN=%%r"
del "%TEMP%\memomics_rbin.txt" >nul 2>&1
if exist "%R_BIN%\Rscript.exe" (
    set "PATH=%R_BIN%;%PATH%"
    echo [CHECK] R: %R_BIN%\Rscript.exe
) else (
    echo [INFO] R 未检测到（可选；R 分析如 Seurat 需要）
)

if "%BUNDLED_PY%"=="1" (
    REM 2026-09-06 修复：内置 python 曾经漏装 starlette/pydantic/websockets 等（靠开发机 user-site 兜底，
    REM 用户机器一启动就 ModuleNotFoundError）。这里做核心依赖自检，缺则自动补装一次。
    "%PYTHON%" -c "import fastapi, starlette, uvicorn, websockets, pydantic, httpx" >nul 2>&1
    if not errorlevel 1 goto :deps_done
    echo [WARN] 内置运行环境缺少依赖（如 starlette/websockets），正在自动补装...
    REM 先显式补装核心包集合：pip 不会自动补"已装包的缺失依赖"（starlette 就属于这种，
    REM 2026-09-10 事故根因），所以这里直接点名安装——缺则装、已装则跳过。
    "%PYTHON%" -m pip install --no-user --disable-pip-version-check fastapi starlette pydantic uvicorn websockets httpx python-multipart
    "%PYTHON%" -m pip install --no-user --disable-pip-version-check -r "%~dp0requirements.txt"
    "%PYTHON%" -c "import fastapi, starlette, uvicorn, websockets, pydantic, httpx" >nul 2>&1
    if not errorlevel 1 (
        echo [OK] 依赖补装完成
        goto :deps_done
    )
    echo [ERROR] 内置环境依赖不完整，且自动补装失败（多为无网络）。
    echo         请联网后重跑本启动器，或手动执行：
    echo           "%PYTHON%" -m pip install -r "%~dp0requirements.txt"
    pause
    exit /b 1
)
REM ============================================================
REM  2. 依赖安装（两类独立标记，装成功一次就不再装）
REM ============================================================
set "DEPS_MARK=%~dp0.venv_deps_ok.txt"
set "VISION_MARK=%~dp0.venv_vision_ok.txt"

REM 标记文件只代表上次安装完成；每次仍须真实导入核心包，防止环境被重建后跳过安装。
if exist "!DEPS_MARK!" (
    "%PYTHON%" -c "import fastapi, starlette, uvicorn, websockets, pydantic, httpx" >nul 2>&1
    if not errorlevel 1 goto :vision_install
    echo [WARN] 依赖标记存在，但核心包无法导入；忽略标记并重新安装...
    del "!DEPS_MARK!" >nul 2>&1
)
echo [INSTALL] 安装/修复核心依赖（3-8 分钟）...
"%PYTHON%" -m pip install --upgrade pip --quiet 2>nul
"%PYTHON%" -m pip install -r "%~dp0requirements.txt"
if errorlevel 1 (
    echo [ERROR] 核心依赖安装失败，已停止启动，不会误报“依赖就绪”。
    echo         请检查上方 pip 错误与网络后重跑，或手动执行：
    echo           "%PYTHON%" -m pip install -r "%~dp0requirements.txt"
    pause
    exit /b 1
)
"%PYTHON%" -c "import fastapi, starlette, uvicorn, websockets, pydantic, httpx" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] 安装命令已结束，但核心依赖仍无法导入，已停止启动。
    echo         请把上方错误信息反馈给技术支持，不要继续启动残缺环境。
    pause
    exit /b 1
)
echo installed > "!DEPS_MARK!"
echo [OK] 核心依赖安装完成

:vision_install
if exist "!VISION_MARK!" (
    "%PYTHON%" -c "import rapidocr_onnxruntime, cv2" >nul 2>&1
    if not errorlevel 1 goto :deps_done
    echo [INFO] 读图标记存在，但组件无法导入；重新安装可选读图组件...
    del "!VISION_MARK!" >nul 2>&1
)
echo [INSTALL] 安装读图组件（OCR 看图，约 200MB，仅此一次）...
"%PYTHON%" -m pip install -r "%~dp0requirements-vision.txt"
if errorlevel 1 (
    echo [INFO] 读图组件未安装成功（可选，不影响其他功能；下次自动重试）
    goto :deps_done
)
"%PYTHON%" -c "import rapidocr_onnxruntime, cv2" >nul 2>&1
if errorlevel 1 (
    echo [INFO] 读图组件导入校验未通过（可选，不影响核心功能；下次自动重试）
    goto :deps_done
)
echo installed > "!VISION_MARK!"
echo [OK] 读图组件安装完成

:deps_done
REM 所有分支共用最终闸门：只有真实导入成功才允许打印“依赖就绪”并启动服务。
"%PYTHON%" -c "import fastapi, starlette, uvicorn, websockets, pydantic, httpx" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] 核心依赖终检失败，已阻止启动。
    echo         请运行："%PYTHON%" -m pip install -r "%~dp0requirements.txt"
    pause
    exit /b 1
)
echo [OK] 依赖就绪

REM ============================================================
REM  3. 启动（前台运行，关窗即停）
REM ============================================================
if "%MEMOMICS_SKIP_RUN%"=="1" (
    echo [TEST] MEMOMICS_SKIP_RUN=1 — 环境就绪，跳过启动。
    pause
    exit /b 0
)

echo.
echo [START] http://127.0.0.1:%PORT%

REM 2026-08-23: 桌面图标（企鹅图；双击=已运行则开浏览器，未运行则启动；幂等，OneDrive 桌面兼容）
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\create_desktop_icon.ps1" 2>nul
echo         3 秒后自动打开浏览器（如未打开请手动访问）
echo         关闭本窗口 = 停止 MemOmics
echo.

REM 延迟自动开浏览器（不阻塞启动；显式浏览器打开，规避系统默认关联损坏）
start "" /min powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\open_webui.ps1" %PORT%


set "MEMOMICS_SUPERVISED=1"
> "%MEMOMICS_HOME%\.launcher_supervised" echo supervised
:mm_supervised_run
"%PYTHON%" webui\server.py
set "MMRC=%errorlevel%"
if "%MMRC%"=="77" goto :mm_restart
if exist "%MEMOMICS_HOME%\.restart_pending" goto :mm_restart
del "%MEMOMICS_HOME%\.launcher_supervised" >nul 2>&1
echo.
echo Exit code: %MMRC%
pause
exit /b 0
:mm_restart
del "%MEMOMICS_HOME%\.restart_pending" >nul 2>&1
echo.
echo [restart] 收到应用内重启请求，3 秒后自动重启...
timeout /t 3 /nobreak >nul
goto :mm_supervised_run

:mm_probe_port
REM  %1=端口；回填 PORT_STATE=free|memomics|busy 与 PORT_OWNER
REM  注意：本子程序必须放在文件末尾（主流程 exit /b 0 之后），只由 call 进入。
set "PORT_STATE=free"
set "PORT_OWNER="
set "PORT_PID="
set "MM_NET=%TEMP%\memomics_net_%RANDOM%.txt"
netstat -ano > "%MM_NET%" 2>nul
for /f "tokens=5" %%a in ('findstr /r /c:":%1 .*LISTENING" "%MM_NET%"') do if not defined PORT_PID set "PORT_PID=%%a"
del "%MM_NET%" >nul 2>&1
if not defined PORT_PID exit /b 0
powershell -NoProfile -ExecutionPolicy Bypass -Command "try{$r=Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 'http://127.0.0.1:%1/api/health'; if($r.Content -match 'MemOmics'){exit 7}}catch{}; exit 0" >nul 2>&1
if errorlevel 7 (set "PORT_STATE=memomics" & exit /b 0)
set "PORT_STATE=busy"
for /f "tokens=1 delims=," %%a in ('tasklist /FI "PID eq %PORT_PID%" /NH /FO CSV 2^>nul') do if not defined PORT_OWNER set "PORT_OWNER=%%~a PID %PORT_PID%"
if not defined PORT_OWNER set "PORT_OWNER=PID %PORT_PID%"
exit /b 0
