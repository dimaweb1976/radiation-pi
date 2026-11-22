param(
    [Parameter(Mandatory = $true)][string]$LanAddress
)
$ErrorActionPreference = 'Stop'

$ip = [System.Net.IPAddress]::Parse($LanAddress)
if ($ip.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetwork) {
    throw 'LanAddress must be an IPv4 address assigned to this Windows computer.'
}
$serverProject = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..\radiation-monitoring-system')).Path
$project = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$certificateDirectory = Join-Path $project 'data\lan-https'
New-Item -ItemType Directory -Path $certificateDirectory -Force | Out-Null
$databasePath = (Join-Path $certificateDirectory 'radiation-test').Replace('\', '/')
$keyStore = Join-Path $certificateDirectory 'server.p12'
$certificate = Join-Path $certificateDirectory 'server.crt'
$passwordFile = Join-Path $certificateDirectory 'keystore-password.txt'
$addressFile = Join-Path $certificateDirectory 'address.txt'

if (Test-Path -LiteralPath $keyStore) {
    if ((Get-Content -LiteralPath $addressFile -Raw).Trim() -ne $LanAddress) {
        throw 'Existing certificate is for another IP. Use a new data/lan-https directory and install its new certificate on Pi.'
    }
    $password = (Get-Content -LiteralPath $passwordFile -Raw).Trim()
} else {
    $password = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
    & keytool -genkeypair -alias radiation-test -keyalg RSA -keysize 3072 -sigalg SHA256withRSA `
        -validity 365 -dname "CN=$LanAddress" -ext "SAN=IP:$LanAddress" `
        -keystore $keyStore -storetype PKCS12 -storepass $password -keypass $password -noprompt
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the HTTPS certificate.' }
    & keytool -exportcert -rfc -alias radiation-test -keystore $keyStore `
        -storepass $password -file $certificate
    if ($LASTEXITCODE -ne 0) { throw 'Could not export the HTTPS certificate.' }
    [System.IO.File]::WriteAllText($passwordFile, $password)
    [System.IO.File]::WriteAllText($addressFile, $LanAddress)
}

$settings = @{
    SPRING_DATASOURCE_URL = "jdbc:h2:file:$databasePath;MODE=PostgreSQL;NON_KEYWORDS=VALUE;DB_CLOSE_ON_EXIT=FALSE"
    SPRING_DATASOURCE_DRIVER_CLASS_NAME = 'org.h2.Driver'
    SPRING_DATASOURCE_USERNAME = 'sa'
    SPRING_DATASOURCE_PASSWORD = ''
    SPRING_JPA_HIBERNATE_DDL_AUTO = 'update'
    SERVER_ADDRESS = $LanAddress
    SERVER_PORT = '18443'
    SERVER_SSL_KEY_STORE = 'file:///' + $keyStore.Replace('\', '/')
    SERVER_SSL_KEY_STORE_PASSWORD = $password
    SERVER_SSL_KEY_STORE_TYPE = 'PKCS12'
    SERVER_SSL_KEY_ALIAS = 'radiation-test'
    RADIATION_ADMIN_TOKEN = 'pi-integration-admin-token-only'
    RADIATION_DEVICE_TOKENS = '1:pi-integration-device-token-only'
}
$old = @{}
foreach ($name in $settings.Keys) {
    $old[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
    [Environment]::SetEnvironmentVariable($name, $settings[$name], 'Process')
}
try {
    Write-Host "Test HTTPS server: https://$($LanAddress):18443/"
    Write-Host "Pi trust certificate: $certificate"
    Push-Location $serverProject
    try { & (Join-Path $serverProject 'mvnw.cmd') 'spring-boot:test-run' }
    finally { Pop-Location }
} finally {
    foreach ($name in $settings.Keys) {
        [Environment]::SetEnvironmentVariable($name, $old[$name], 'Process')
    }
}
