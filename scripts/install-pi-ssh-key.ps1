param(
    [string]$PiAddress = '192.168.200.108',
    [string]$WindowsAddress = '192.168.200.105'
)
$ErrorActionPreference = 'Stop'
$keyPath = Join-Path $env:USERPROFILE '.ssh\id_ed25519_radiation_pi'
$publicKeyPath = "$keyPath.pub"
$configPath = Join-Path $env:USERPROFILE '.ssh\config'
function Protect-SshConfig {
    if (-not (Test-Path -LiteralPath $configPath)) { return }
    $currentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    & icacls.exe $configPath '/inheritance:r' '/grant:r' "${currentUser}:(F)" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not restrict permissions on $configPath." }
}
Protect-SshConfig
if (-not (Test-Path -LiteralPath $keyPath) -or -not (Test-Path -LiteralPath $publicKeyPath)) {
    throw "Missing dedicated SSH key $keyPath."
}
$publicKey = (Get-Content -LiteralPath $publicKeyPath -Raw).Trim()
if ($publicKey -notmatch '^ssh-ed25519 [A-Za-z0-9+/=]+(?: .*)?$') {
    throw 'The public key is not a valid Ed25519 key.'
}

# Restrict this key to the Windows LAN address and disable unnecessary forwarding.
$entry = "from=`"$WindowsAddress`",no-agent-forwarding,no-port-forwarding,no-X11-forwarding $publicKey"
$remote = 'umask 077; mkdir -p ~/.ssh; cat >> ~/.ssh/authorized_keys; chmod 700 ~/.ssh; chmod 600 ~/.ssh/authorized_keys'
# An expected rejected key must not stop PowerShell before password fallback.
$ErrorActionPreference = 'Continue'
$result = & ssh.exe -i $keyPath -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=5 `
    "radmon@$PiAddress" 'printf key-login-ok' 2>$null
if ($LASTEXITCODE -ne 0 -or $result -ne 'key-login-ok') {
    Write-Host "Enter the radmon password once to install the public key on $PiAddress."
    $entry | & ssh.exe -o PubkeyAuthentication=no -o PreferredAuthentications=password "radmon@$PiAddress" $remote
    if ($LASTEXITCODE -ne 0) { throw 'Could not install the public key on Raspberry Pi.' }
    $result = & ssh.exe -i $keyPath -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=5 `
        "radmon@$PiAddress" 'printf key-login-ok'
}
if ($LASTEXITCODE -ne 0 -or $result -ne 'key-login-ok') {
    throw 'Public key installed, but passwordless SSH verification failed. Check Pi authorized_keys permissions.'
}
$ErrorActionPreference = 'Stop'
$marker = '# radiation-pi key managed by install-pi-ssh-key.ps1'
if (-not (Test-Path -LiteralPath $configPath) -or
        -not (Select-String -LiteralPath $configPath -SimpleMatch $marker -Quiet)) {
    $identity = $keyPath.Replace('\', '/')
    $block = "`n$marker`nHost radiation-pi $PiAddress`n    HostName $PiAddress`n    User radmon`n    IdentityFile $identity`n    IdentitiesOnly yes`n    BatchMode yes`n"
    [System.IO.File]::AppendAllText($configPath, $block, [System.Text.Encoding]::ASCII)
}
Protect-SshConfig
Write-Host "Passwordless SSH is working. Future commands: ssh radiation-pi or scp <file> radiation-pi:~/"
