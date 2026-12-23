$ErrorActionPreference = 'Stop'
$frozen = 'C:\Users\ANIRBAN\NightOwl-worktree\logs\frozen-validation-v3'
$worktree = 'C:\Users\ANIRBAN\NightOwl-worktree'
$dir = Join-Path $env:LOCALAPPDATA 'NightOwl'
$cfg = Get-Content -Raw -LiteralPath (Join-Path $dir 'sonar-config.json') | ConvertFrom-Json
$secure = ConvertTo-SecureString (Get-Content -Raw -LiteralPath (Join-Path $dir 'sonar-token.dpapi'))
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
  $env:SONAR_TOKEN = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
  $env:SONAR_ORGANIZATION = $cfg.SONAR_ORGANIZATION
  $env:SONAR_PROJECT_KEY = $cfg.SONAR_PROJECT_KEY
  $env:SONAR_SCANNER = $cfg.SONAR_SCANNER
  $env:PYTHONPATH = $frozen
  $env:PYTHONUNBUFFERED = '1'
  Set-Location -LiteralPath $frozen
  "LAUNCHER_STARTED=$([DateTime]::UtcNow.ToString('o')) PID=$PID" | Out-File -Append -Encoding utf8 (Join-Path $frozen 'logs\launcher_events.log')
  & 'C:\Users\ANIRBAN\NightOwl\.venv\Scripts\python.exe' -B (Join-Path $worktree 'scripts\run_monitor.py') --repository $frozen --interval-seconds 300 --review-interval-seconds 1800 --duration-hours 6.0
  $code = $LASTEXITCODE
  "LAUNCHER_PYTHON_EXIT=$code AT=$([DateTime]::UtcNow.ToString('o'))" | Out-File -Append -Encoding utf8 (Join-Path $frozen 'logs\launcher_events.log')
  exit $code
} catch {
  "LAUNCHER_ERROR=$($_.Exception.Message) AT=$([DateTime]::UtcNow.ToString('o'))" | Out-File -Append -Encoding utf8 (Join-Path $frozen 'logs\launcher_events.log')
  throw
} finally {
  if ($bstr -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
  Remove-Item Env:SONAR_TOKEN -ErrorAction SilentlyContinue
}
