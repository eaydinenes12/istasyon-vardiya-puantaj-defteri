param(
    [Parameter(Mandatory=$true)][string]$Sdk,
    [Parameter(Mandatory=$true)][string]$Java,
    [string]$Output = "build\android-preview"
)
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $env:JAVA_HOME = (Resolve-Path $Java).Path
    $env:Path = "$env:JAVA_HOME\bin;$env:Path"
    $sdkRoot = (Resolve-Path $Sdk).Path
    $tools = Join-Path $sdkRoot 'build-tools\35.0.0'
    $platform = Join-Path $sdkRoot 'platforms\android-35\android.jar'
    $out = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
    $classes = Join-Path $out 'classes'
    $dex = Join-Path $out 'dex'
    New-Item -ItemType Directory -Force $classes | Out-Null
    New-Item -ItemType Directory -Force $dex | Out-Null
    $resources = Join-Path $out 'resources.zip'
    $unsigned = Join-Path $out 'unsigned.apk'
    $aligned = Join-Path $out 'aligned.apk'
    $apk = Join-Path $out 'VardiyaYonetici-Onizleme.apk'
    $keystore = Join-Path $out 'preview-signing.p12'
    $previewManifest = Join-Path $out 'AndroidManifest.xml'
    [xml]$manifest = Get-Content -LiteralPath 'android\AndroidManifest.xml' -Raw -Encoding UTF8
    $androidNamespace = 'http://schemas.android.com/apk/res/android'
    $manifest.manifest.SetAttribute('package', 'tr.vardiyapuantaj.mobile.preview')
    $manifest.manifest.SetAttribute('versionName', $androidNamespace, '1.3.0-preview')
    $manifest.manifest.application.SetAttribute('label', $androidNamespace, 'Vardiya Yonetici Aday')
    $manifest.manifest.application.activity.SetAttribute('name', $androidNamespace, 'tr.vardiyapuantaj.mobile.MainActivity')
    $manifest.manifest.application.activity.SetAttribute('label', $androidNamespace, 'Vardiya Yonetici Aday')
    $manifest.Save([System.IO.Path]::GetFullPath($previewManifest))
    function Assert-Native { if ($LASTEXITCODE -ne 0) { throw "Android build command failed: $LASTEXITCODE" } }
    & "$tools\aapt2.exe" compile --dir 'android\res' -o $resources
    Assert-Native
    $generated = Join-Path $out 'generated'
    & "$tools\aapt2.exe" link -I $platform --java $generated --custom-package tr.vardiyapuantaj.mobile --manifest $previewManifest -o $unsigned $resources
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
    if (!(Test-Path -LiteralPath $keystore)) {
        & "$env:JAVA_HOME\bin\keytool.exe" -genkeypair -storetype PKCS12 -keyalg RSA -keysize 3072 -validity 3650 `
            -keystore $keystore -alias local-preview -storepass android -keypass android -dname 'CN=Vardiya Yönetici Preview'
        Assert-Native
    }
    & "$tools\apksigner.bat" sign --ks $keystore --ks-key-alias local-preview --ks-pass pass:android --out $apk $aligned
    Assert-Native
    & "$tools\apksigner.bat" verify --verbose --print-certs $apk
    Assert-Native
    Get-FileHash -LiteralPath $apk
}
finally {
    Pop-Location
}
