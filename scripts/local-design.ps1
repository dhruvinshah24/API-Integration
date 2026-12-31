# Run in a separate powershell.exe process. All settings are process-local.
param([ValidateSet('Init','Start','Stop','Restart','CopyLogin','Browser','Create','Verify')][string]$Action='Start')
$ErrorActionPreference='Stop'
$homeDir=Join-Path $env:LOCALAPPDATA 'IAP-Fiscus-r2'
$root=Split-Path $PSScriptRoot
$backend=Join-Path $root 'backend'
$front=Join-Path $root 'frontend'
$python=Join-Path $backend '.venv\Scripts\python.exe'
Set-Location $backend
$env:PYTHONUTF8='1'
$env:PYTHONPATH=$backend
$env:PYTHONDONTWRITEBYTECODE='1'
$container='iap-local-design-r2'
$volume='iap-local-design-data-r2'
$secrets=Join-Path $homeDir 'login.clixml'
function Get-LocalValue($value) { [Net.NetworkCredential]::new('demo',$value).Password }
function Invoke-LocalDocker { & docker @args; if($LASTEXITCODE){throw 'Docker command failed'} }
function Test-Running($name) {
    if(!(Test-Path "$homeDir\$name.pid")){return $false}
    $proc=Get-Process -Id ([int](Get-Content "$homeDir\$name.pid")) -ErrorAction SilentlyContinue
    return [bool]$proc
}
function Stop-LocalComponent($name) {
    if(Test-Running $name){
        $marker=Get-Content "$homeDir\$name.flag"
        if($marker -notmatch '^[a-f0-9]{32}$'){throw 'Bad process marker'}
        New-Item -ItemType File -Path "$homeDir\$marker" -ErrorAction SilentlyContinue | Out-Null
        for($i=0;$i -lt 60 -and (Test-Running $name);$i++){ Start-Sleep -Milliseconds 500 }
        if(Test-Running $name){throw "Could not stop $name gracefully"}
    }
}
function Start-LocalComponent($name,$exe,$params,$dir) {
    if(Test-Running $name){return}
    $id=[guid]::NewGuid().ToString('N')
    $env:IAP_DEMO_STOP="$homeDir\$id"
    $proc=Start-Process -FilePath $exe -ArgumentList $params -WorkingDirectory $dir -PassThru -WindowStyle Hidden -RedirectStandardOutput "$homeDir\$name-$id.out" -RedirectStandardError "$homeDir\$name-$id.err"
    $proc.Id | Set-Content "$homeDir\$name.pid"
    $id | Set-Content "$homeDir\$name.flag"
    Write-Output "$name PID $($proc.Id)"
}
if($Action -eq 'Init'){
    if((Test-Path $secrets) -or ((Invoke-LocalDocker ps -a --format '{{.Names}}') -contains $container) -or ((Invoke-LocalDocker volume ls --format '{{.Name}}') -contains $volume)){throw 'Already initialized or name conflict'}
    [void][IO.Directory]::CreateDirectory($homeDir)
    $values=@{}
    foreach($name in 'admin','app','jwt','dev'){
        $values[$name]=ConvertTo-SecureString (([guid]::NewGuid().ToString('N'))+([guid]::NewGuid().ToString('N'))) -AsPlainText -Force
    }
    $values | Export-Clixml $secrets
    $env:POSTGRES_DB='iap_design'
    $env:TEST_DB_NAME='iap_design_test'
    $env:POSTGRES_USER='iap_migrator'
    $env:APP_DB_USER='iap_app'
    $env:POSTGRES_PASSWORD=Get-LocalValue $values.admin
    $env:APP_DB_PASSWORD=Get-LocalValue $values.app
    Invoke-LocalDocker run --pull=never -d --name $container --label iap.demo=design-r2 -p 127.0.0.1:55439:5432 -v "$($volume):/var/lib/postgresql/data" -e POSTGRES_USER -e POSTGRES_PASSWORD -e POSTGRES_DB -e APP_DB_USER -e APP_DB_PASSWORD -e TEST_DB_NAME postgres:16-alpine
}
$values=Import-Clixml $secrets
if($Action -eq 'CopyLogin'){
    Set-Clipboard -Value (Get-LocalValue $values.dev)
    return
}
$conf=(Invoke-LocalDocker inspect $container | ConvertFrom-Json)
if($conf.Config.Labels.'iap.demo' -ne 'design-r2' -or $conf.Mounts[0].Name -ne $volume -or $conf.HostConfig.PortBindings.'5432/tcp'[0].HostPort -ne '55439'){throw 'Not our demo container'}
if($Action -in 'Restart','Stop'){
    Stop-LocalComponent worker
    Stop-LocalComponent api
    if($Action -eq 'Stop'){
        Stop-LocalComponent web
        Invoke-LocalDocker stop $container
        return
    }
}
if(!$conf.State.Running){ Invoke-LocalDocker start $container }
for($i=0;$i -lt 45;$i++){
    docker exec $container pg_isready -q -h 127.0.0.1 -U iap_migrator -d iap_design
    if(!$LASTEXITCODE){break}
    Start-Sleep 1
}
if($LASTEXITCODE){throw 'Postgres not ready'}
if($Action -in 'Browser','Create','Verify'){
    $web=(Get-NetTCPConnection -LocalPort 5202 -LocalAddress 127.0.0.1 -State Listen).OwningProcess
    $api=(Get-NetTCPConnection -LocalPort 8202 -LocalAddress 127.0.0.1 -State Listen).OwningProcess
    $app=Get-CimInstance Win32_Process -Filter "ProcessId=$api"
    $launcher=[int](Get-Content "$homeDir\api.pid")
    if($web -ne [int](Get-Content "$homeDir\web.pid") -or
        ($api -ne $launcher -and $app.ParentProcessId -ne $launcher) -or
        $app.CommandLine -notlike '*local-design.py api*'){throw 'Local demo processes not verified'}
    Set-Location $front
    $env:DEMO_LOGIN=Get-LocalValue $values.dev
    node ../scripts/local-design.cjs $Action
    exit $LASTEXITCODE
}
$env:AI_PROVIDER='mock'
$env:AI_MODEL='mock-planner-v1'
$env:APP_ENV='development'
$env:STORAGE_ROOT="$homeDir\storage"
$env:JWT_SECRET_KEY=Get-LocalValue $values.jwt
$env:DATABASE_URL="postgresql+psycopg://iap_app:$(Get-LocalValue $values.app)@127.0.0.1:55439/iap_design"
$env:MIGRATION_DATABASE_URL="postgresql+psycopg://iap_migrator:$(Get-LocalValue $values.admin)@127.0.0.1:55439/iap_design"
$env:ALEMBIC_DATABASE_URL=$env:MIGRATION_DATABASE_URL
$env:PHP_AST_IMAGE='iap-php-ast-parser:1.3.8'
$env:REPO_PARSER_VERSION='php-repo-1.17'
$env:GAP_ENGINE_VERSION='gap-engine-1.1'
$env:GAP_RULES_VERSION='gap-rules-1.16'
$env:API_PORT='8202'
$env:CORS_ORIGINS='http://127.0.0.1:5202'
if($Action -eq 'Init'){
    & $python -c "import subprocess, pathlib; subprocess.run(['docker','exec','-i','iap-local-design-r2','sh'],input=pathlib.Path('../docker/postgres/init/01_init_roles_and_dbs.sh').read_text().encode(),check=True)"
    if($LASTEXITCODE){throw 'DB role setup failed'}
    & $python ../scripts/local-design.py check
    if($LASTEXITCODE){throw 'Settings mismatch'}
    & $python -m alembic upgrade head
    if($LASTEXITCODE){throw 'Schema setup failed'}
    $env:DEV_SEED_PASSWORD=Get-LocalValue $values.dev
    & $python -m app.db.seed
    if($LASTEXITCODE){throw 'Dev account setup failed'}
    $env:DEV_SEED_PASSWORD=$null
    return
}
foreach($name in 'POSTGRES_PASSWORD','APP_DB_PASSWORD','MIGRATION_DATABASE_URL','ALEMBIC_DATABASE_URL'){[Environment]::SetEnvironmentVariable($name,$null,'Process')}
if(!(Test-Running api) -and (Get-NetTCPConnection -LocalPort 8202 -State Listen -ErrorAction SilentlyContinue)){throw 'Port 8202 occupied'}
$env:MIGRATION_DATABASE_URL=$env:DATABASE_URL
Start-LocalComponent api $python '../scripts/local-design.py api' $backend
Start-LocalComponent worker $python '../scripts/local-design.py worker' $backend
$env:DATABASE_URL=$null
$env:MIGRATION_DATABASE_URL=$null
$env:JWT_SECRET_KEY=$null
$env:E2E_BACKEND_PORT='8202'
$env:VITE_API_BASE_URL='http://127.0.0.1:5202'
if(!(Test-Running web) -and (Get-NetTCPConnection -LocalPort 5202 -State Listen -ErrorAction SilentlyContinue)){throw 'Port 5202 occupied'}
Start-LocalComponent web (Get-Command node).Source '--input-type=module -e "import {createServer} from ''vite'';import fs from ''node:fs'';const s=await createServer({server:{port:5202,strictPort:true}});await s.listen();setInterval(async()=>{if(fs.existsSync(process.env.IAP_DEMO_STOP)){await s.close();process.exit()}},500)"' $front
