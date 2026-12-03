# İstasyon Vardiya Puantaj Defteri

Windows üzerinde haftalık vardiyaları planlamak, aylık puantajı kontrol etmek ve Excel çıktısı almak için masaüstü uygulaması. Personel ve çalışma kayıtları yerel SQLite veritabanında saklanır. GitHub paketi boş kayıtlarla ve kuruma özel bilgi içermeyen örnek formlarla gelir.

## Windows için indir

1. [Son sürümden Windows x64 paketini indir](https://github.com/eaydinenes12/istasyon-vardiya-puantaj-defteri/releases/latest). **Assets** altında `VardiyaPuantaj-Windows-x64.zip` dosyasını seç. “Source code” bağlantıları geliştiriciler içindir.
2. ZIP'in **tamamını** yazma iznin olan yeni bir klasöre çıkar. Arşivin içinden çalıştırma. Kurulum sihirbazı veya Python gerekmez; uygulama Microsoft Edge WebView2 Runtime kullanır.
3. `VardiyaPuantaj.exe` dosyasını aç. **Personel** bölümünden personeli ekle, **Vardiya** sayfasında çalışma saatlerini gir ve kaydet. Ardından **Puantaj** sayfasından ayı inceleyebilir ve Excel çıktısı alabilirsin.

`data` klasörü kayıtlarını içerir; silme, paylaşma veya Git’e ekleme. Var olan kurulumu güncellemeden önce uygulamayı kapat ve kayıtlarını yedekle. Boş dağıtım klasörünü mevcut `data` üzerine kopyalama. Örnek formları kullanmadan önce kendi işyerine uygunluğunu kontrol et.

## Android yönetici uygulaması

Android istemcisi yalnızca güvenli HTTPS üzerinden Vardiya sunucusuna bağlanır ve yönetici girişini açar; personel kendi telefon tarayıcısını kullanabilir, APK gerekmez. Uygulama sunucu veya VPN kurmaz. İstasyon dışından bağlantı için istasyon bilgisayarı açık ve internete bağlı olmalı, bilgisayar ile telefon aynı özel VPN’e bağlanmalı ve HTTPS sertifikası telefonda güvenilir olmalıdır. Bu önkoşullar sağlanmadan mobil internet erişimi hazır kabul edilmemelidir.

Komutları bu depo kökünde çalıştırın. Yönetici APK'sı için JDK 17+ ve Android SDK Platform 35/Build Tools 35.0.0 gerekir; `-PreviousApk` ile daha önce kurulu APK'yı verin (bu çalışma alanında `..\MOBIL\VardiyaMobil.apk`). Örneğin: `powershell -File android\build-apk.ps1 -Sdk <SDK> -Java <JDK> -PreviousApk ..\MOBIL\VardiyaMobil.apk`. Başarılı derleme çıktısı `build\android-release\VardiyaYonetici.apk` olur. Betik paket kimliğini, artan sürüm kodunu ve önceki APK ile aynı imza sertifikasını doğrular. Derleme, `build\android-signing\vardiya-release.p12` özgün anahtarını ve aynı Windows hesabında korunan `password.dpapi.txt` parolasını gerektirir; anahtar yoksa yeni anahtar üretmek yerine durur. Parola dosyasını gizli girdiden oluşturmak için `New-Item -ItemType Directory -Force build\android-signing | Out-Null; Read-Host -AsSecureString | ConvertFrom-SecureString | Set-Content build\android-signing\password.dpapi.txt -Encoding ASCII` kullanın. Özgün anahtar farklı bir takma ad kullandıysa `-KeyAlias <alias>` verin. Yerel imza dosyalarını paylaşmayın veya depoya eklemeyin. `build-preview.ps1` yalnızca önizleme APK'sı üretir, dağıtım anahtarı yerine geçmez.

Yönetici görev panosundaki devir görevlerine etkin personel sorumlusu ve son tarih atanabilir; eski, atamasız notlar da görüntülenmeye devam eder.

## Geliştirme ve katkı

Depoyu **Fork** ile hesabına kopyala, klonla ve proje kökünü editöründe aç. Windows x64 için doğrulanmış bağımlılık sürümleri `constraints-3.8.0-windows.txt` dosyasındadır. Windows PowerShell ile, Python 3.15 ve WebView2 Runtime kurulu bir ortamda:

```powershell
py -3.15 -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r requirements.txt -c constraints-3.8.0-windows.txt
$env:VARDIYA_PUANTAJ_DATA_DIR = Join-Path $env:TEMP ("vardiya-deneme-" + [guid]::NewGuid())
& $py prototype_launcher.py
```

```powershell
& $py -B validate_build_inputs.py
& $py -B -m unittest discover -s tests
& $py -m PyInstaller --workpath (Join-Path $env:TEMP ("vardiya-build-" + [guid]::NewGuid())) VardiyaPuantaj.spec
```

Yeni EXE `dist\VardiyaPuantaj.exe` altında oluşur. Windows arayüz sınamaları `tests\acceptance_*.py`, paket denetimleri `araclar\`, Android istemci kaynakları `android\` altındadır. Masaüstü ZIP’i bir Android kurulum paketi değildir.

Değişikliğini ayrı bir dalda yap, ilgili testleri çalıştır ve bir **Pull request** aç. Hata bildirirken **Issues** kullan; çalışan adlarını, puantaj dosyalarını, veritabanını, parolaları veya erişim kodlarını yükleme. Kullanım ve katkı izinleri için [LICENSE](LICENSE) dosyasına bak.
