param([switch]$CheckOnly)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$taskEntryPoint = Join-Path $PSScriptRoot 'run.py'
$env:PYTHONUTF8 = '1'

function Select-UsablePython([string[]]$Candidates) {
    foreach ($taskCandidate in ($Candidates | Select-Object -Unique)) {
        try {
            & $taskCandidate -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' *> $null
            if ($LASTEXITCODE -ne 0) { continue }

            $taskCheckOutput = & $taskCandidate -u $taskEntryPoint --check 2>&1
            if ($LASTEXITCODE -eq 0) {
                Write-Host "Python: $taskCandidate"
                $taskCheckOutput | ForEach-Object { Write-Host $_ }
                return $taskCandidate
            }
            $taskCheckOutput | ForEach-Object { Write-Host $_ }
        } catch {
            Write-Verbose "Python 检查未通过：$taskCandidate"
        }
    }
}

function Get-CodexPythonCandidates {
    foreach ($taskTool in (Get-Command node.exe,pdfinfo.exe,pwsh.exe -CommandType Application -All -ErrorAction SilentlyContinue)) {
        $taskDirectory = [IO.DirectoryInfo](Split-Path -Parent $taskTool.Source)
        while ($taskDirectory) {
            if ($taskDirectory.Name -eq 'dependencies' -and $taskDirectory.Parent.Name -like 'OpenAI.CodexPrimaryRuntime.*') {
                $taskCandidate = Join-Path $taskDirectory.FullName 'python\python.exe'
                if (Test-Path -LiteralPath $taskCandidate -PathType Leaf) { $taskCandidate }
                break
            }
            $taskDirectory = $taskDirectory.Parent
        }
    }

    if (Get-Command Get-AppxPackage -ErrorAction SilentlyContinue) {
        try {
            $taskPackages = Get-AppxPackage -Name 'OpenAI.CodexPrimaryRuntime*' -ErrorAction Stop |
                Sort-Object Version -Descending
            foreach ($taskPackage in $taskPackages) {
                if (-not $taskPackage.InstallLocation) { continue }
                $taskCandidate = Join-Path $taskPackage.InstallLocation 'dependencies\python\python.exe'
                if (Test-Path -LiteralPath $taskCandidate -PathType Leaf) { $taskCandidate }
            }
        } catch {
            Write-Verbose '当前环境无法读取 Codex 运行时注册信息。'
        }
    }
}

$taskCandidates = @()
$taskVenv = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (Test-Path -LiteralPath $taskVenv -PathType Leaf) { $taskCandidates += $taskVenv }
foreach ($taskCommand in (Get-Command python.exe,python3.exe,py.exe -CommandType Application -All -ErrorAction SilentlyContinue)) {
    if ($taskCommand.Source -notmatch '\\Microsoft\\WindowsApps\\python(3)?\.exe$') {
        $taskCandidates += $taskCommand.Source
    }
}

$taskPython = Select-UsablePython $taskCandidates
if (-not $taskPython) { $taskPython = Select-UsablePython @(Get-CodexPythonCandidates) }
if (-not $taskPython) { throw '未找到可用的 Python 3.10 或更高版本。请按 README 安装 Python、Flask 和 openpyxl 后重试。' }
if ($CheckOnly) { exit 0 }

Write-Host '服务启动成功显示 Running on 后，请打开 http://127.0.0.1:5050'
& $taskPython -u $taskEntryPoint
$taskExitCode = $LASTEXITCODE
if ($taskExitCode -ne 0) { Write-Host "启动失败，退出码：$taskExitCode。请保留本窗口中的报错。" -ForegroundColor Red }
exit $taskExitCode
