param(
    [Parameter(Mandatory=$true)][string]$Sdk,
    [Parameter(Mandatory=$true)][string]$Java,
    [Parameter(Mandatory=$true)][string]$PreviousApk,
    [string]$Output = "build\android-release",
    [string]$SigningDirectory = "build\android-signing",
    [string]$KeyAlias = "vardiya-mobile"
)
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $env:JAVA_HOME = (Resolve-Path $Java).Path
    $env:Path = "$env:JAVA_HOME\bin;$env:Path"
    $sdkRoot = (Resolve-Path $Sdk).Path
    if (!(Test-Path -LiteralPath $PreviousApk)) {
        throw "Previous APK is missing: $PreviousApk"
    }
    $previous = $PreviousApk
    $tools = Join-Path $sdkRoot 'build-tools\35.0.0'
    $platform = Join-Path $sdkRoot 'platforms\android-35\android.jar'
    $keystore = Join-Path $SigningDirectory 'vardiya-release.p12'
    $passwordFile = Join-Path $SigningDirectory 'password.dpapi.txt'
    if (!(Test-Path -LiteralPath $keystore)) {
        throw 'The original release signing key is missing; refusing to create a replacement key.'
    }
    if (!(Test-Path -LiteralPath $passwordFile)) {
        throw 'The release signing key has no locally protected password file.'
    }
    $secure = ConvertTo-SecureString ((Get-Content -LiteralPath $passwordFile -Raw).Trim())
    $credential = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { $password = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($credential) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($credential) }
    $out = $Output
    $classes = Join-Path $out 'classes'
    $dex = Join-Path $out 'dex'
    New-Item -ItemType Directory -Force $classes | Out-Null
    New-Item -ItemType Directory -Force $dex | Out-Null
    $resources = Join-Path $out 'resources.zip'
    $unsigned = Join-Path $out 'unsigned.apk'
    $aligned = Join-Path $out 'aligned.apk'
    $apk = Join-Path $out 'VardiyaYonetici.apk'
    function Assert-Native { if ($LASTEXITCODE -ne 0) { throw "Android build command failed: $LASTEXITCODE" } }
    function Get-ApkIdentity([string]$Path) {
        $badging = & "$tools\aapt.exe" dump badging $Path 2>&1
        Assert-Native
        $line = $badging | Where-Object { $_ -match "^package: name='([^']+)' versionCode='([0-9]+)'" } | Select-Object -First 1
        if (!$line -or $line -notmatch "^package: name='([^']+)' versionCode='([0-9]+)'") {
            throw "Unable to read package identity from APK: $Path"
        }
        return [pscustomobject]@{ Package = $Matches[1]; VersionCode = [long]$Matches[2] }
    }
    function Get-ApkCertificateSha256([string]$Path) {
        $verification = & "$tools\apksigner.bat" verify --verbose --print-certs $Path 2>&1
        Assert-Native
        $line = $verification | Where-Object {
            $_ -match 'Signer #1 certificate SHA-256 digest:\s*([0-9a-fA-F]+)'
        } | Select-Object -First 1
        if (!$line -or $line -notmatch 'Signer #1 certificate SHA-256 digest:\s*([0-9a-fA-F]+)') {
            throw "Unable to read signer certificate from APK: $Path"
        }
        return $Matches[1].ToLowerInvariant()
    }

    & "$tools\aapt2.exe" compile --dir 'android\res' -o $resources
    Assert-Native
    $generated = Join-Path $out 'generated'
    & "$tools\aapt2.exe" link -I $platform --java $generated --manifest 'android\AndroidManifest.xml' -o $unsigned $resources
    Assert-Native
    $sources = @(Get-ChildItem 'android\src', $generated -Recurse -Filter '*.java' | ForEach-Object FullName)
    & "$env:JAVA_HOME\bin\javac.exe" -encoding UTF-8 --release 8 -classpath $platform -d $classes @sources
    Assert-Native
    $bytecode = @(Get-ChildItem -LiteralPath $classes -Recurse -Filter '*.class' | ForEach-Object FullName)
    & "$tools\d8.bat" --min-api 26 --lib $platform --output $dex @bytecode
    Assert-Native
    Push-Location $dex
    try { & "$tools\aapt.exe" add '..\unsigned.apk' classes.dex; Assert-Native } finally { Pop-Location }
    & "$tools\zipalign.exe" -f -p 4 $unsigned $aligned
    Assert-Native
    $previousPassword = $env:VP_ANDROID_KEYSTORE_PASSWORD
    try {
        $env:VP_ANDROID_KEYSTORE_PASSWORD = $password
        $password = $null
        & "$tools\apksigner.bat" sign --ks $keystore --ks-key-alias $KeyAlias `
            --ks-pass env:VP_ANDROID_KEYSTORE_PASSWORD --out $apk $aligned
        Assert-Native
    } finally {
        $env:VP_ANDROID_KEYSTORE_PASSWORD = $previousPassword
        $password = $null
    }
    & "$tools\zipalign.exe" -c -v 4 $apk
    Assert-Native
    & "$tools\apksigner.bat" verify --verbose --print-certs $apk
    Assert-Native
    $previousIdentity = Get-ApkIdentity $previous
    $candidateIdentity = Get-ApkIdentity $apk
    if ($candidateIdentity.Package -ne $previousIdentity.Package) {
        throw 'The candidate APK package does not match the previous installation.'
    }
    if ($candidateIdentity.VersionCode -le $previousIdentity.VersionCode) {
        throw 'The candidate APK version code must be greater than the previous installation.'
    }
    $previousSigner = Get-ApkCertificateSha256 $previous
    $candidateSigner = Get-ApkCertificateSha256 $apk
    if ($candidateSigner -ne $previousSigner) {
        throw 'The candidate APK signing certificate does not match the previous installation.'
    }
    Get-FileHash -LiteralPath $apk -Algorithm SHA256
}
finally {
    Pop-Location
}
