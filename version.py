"""Uygulama sürümü ve 'Yenilikler' listesi."""

APP_VERSION = "3.10.5"

WHATS_NEW = [
    {
        "version": APP_VERSION,
        "items": ["Kurum adı artık uygulama verisinde ortak saklanır; başka bilgisayar, tarayıcı veya mobil uygulamadan açınca aynı ad gelir. Bu cihazda daha önce girilen ad ilk açılışta bir kez, kaybolmadan ortak ayara taşınır.",
                  "Belgeler ve şablonlar › Belge ve form bilgileri'nde Kurum adı alanı var. Fabrika şablonlarının başlığında {{kurum_adi}} bulunur; önizlemeye ve oluşturulan Word/Excel belgelerine kurum adı kendiliğinden yazılır. Düzenlediğiniz şablonlar değişmez; şablon düzenleyicide Alan ekle › Kurum adı ile ekleyebilirsiniz.",
                  "Android Yönetici uygulaması 1.4.0 kalıcı imzayla yayımlandı. GitHub sürüm sayfasından VardiyaPuantaj-Android.apk olarak indirilir ve önceki kurulumun üzerine veri kaybetmeden güncellenir. Bağlantı ekranında sürüm ve Güncellemeleri göster düğmesi var."],
    },
    {
        "version": "3.10.4",
        "items": ["Tutanak ve belgeler, belge ve form bilgileri, çıktı izleri ve tablo şablonları tek bir Belgeler ve şablonlar sayfasında. Menü, araç araması ve kayıtlı kısayollar bu sayfaya gider.",
                  "Koyu temada açık zeminde kalan beyaz yazılar düzeldi; tüm temalarda sayfa ve pencere yazıları okunur (en az 4,5:1 kontrast). Vardiya ve Puantaj tabloları değişmedi.",
                  "Belge ve form bilgileri'nde şablonu seçince canlı önizlemesi görünür; durumu değiştirdikçe ya da yeni dosya seçtikçe önizleme anında yenilenir. Kaydet'e basana kadar hiçbir şey yazılmaz; yalnız adı veya durumu değiştirmek için dosyayı yeniden yüklemek gerekmez.",
                  "Koyu temada Tüm araçlar başlıkları, alt listeler, arama sonuçları ve açılır yardım panelleri okunur; Esc menüyle birlikte açık alt listeyi de kapatır.",
                  "Yenilikler ve Başlangıç rehberinde yeni özelliklerin yanında Aç düğmesi var. Bugünün özeti ve widget Ayarlar › Genel’de; halka açma, boyut ve yüzen düğme tek pencerede.",
                  "Word ve Excel şablonlarının içeriği kendi biçiminde düzenlenir: Word'de başlık, paragraf ve tablo metinleri; Excel'de hücre ızgarası. Birleştirilmiş hücreler, kenarlıklar ve yazdırma ayarları korunur. Word'de/Excel'de düzenle ile bilgisayardaki Office'te açıp kaydettikten sonra geri alabilirsiniz. Her kayıt sürüm geçmişine düşer; önceki sürüme veya fabrika şablonuna dönülebilir.",
                  "Puantajdaki Tutanak / belge hazırla penceresi adım adım: belge türü, personel ve tarih, bilgiler, canlı önizleme. Şablonu düzenle aynı şablon düzenleyicisini açar; oluşturulan belge düzenlenmiş şablonu kullanır ve belge arşivine düşer."],
    },
    {
        "version": "3.10.3",
        "items": ["Bugünün özeti kartlarında onay bekleyen personel talepleri görünür. Masaüstü widget’ını aç ile günün sayılarını küçük, üstte kalan bir pencerede izleyebilirsiniz.",
                  "Masaüstünde tema, kurum kimliği, halka konumu ve kart düzeni uygulama yeniden açıldığında da korunur."],
    },
    {
        "version": "3.10.2",
        "items": ["Tablolar dışındaki sayfalar ve işlem formları ekran boyutuna uyum sağlar. Uzun araç formlarında bölüme geçebilir, arşiv ve şablonlarda başlıklar arasında gezebilirsiniz."],
    },
    {
        "version": "3.10.1",
        "items": ["Koyu tema artık renkleri tersine çevirmez. Kurum adı, logo, vurgu ve arka plan görselini veya kişisel çalışma alanını Renk ve görünüm'den ayarlayın. Görseller bu cihazda saklanır."],
    },
    {
        "version": "3.10.0",
        "items": ["Halka boyutunu kaydırıcıyla ayarlayın, yüzen düğmesini sürükleyin veya Alt+H ile açın.",
                  "Şeride sağ tıklayarak başlık ekleyin, araçları sıralayın ve adlandırın. Tüm araçlarda fareyle bir başlığın üzerinde durmak alt menüyü açar."],
    },
    {
        "version": "3.9.7",
        "items": [
            "Vardiya planla › Puantaj önizlemesi düğmesine basınca önizleme paneli artık ekrana gelir. Panel vardiya tablosunun altında, ekranın dışında açıldığı için düğme çalışmıyor gibi görünüyordu.",
            "Panel açıldıktan sonra yapılan düzenlemeler sayfayı kaydırmaz; Yukarı çık düğmesi önizleme değerlerinin üstüne binmez.",
        ],
    },
    {
        "version": "3.9.6",
        "items": [
            "Tüm araçlar içindeki Araç veya işlem ara sonuçları okunaklı ve yatay: her araç tek satırda, adı belirgin; sonuçlar küçük kategori başlıkları altında toplanır, geniş pencerede iki sütuna yayılır.",
            "Yerini göster ve Sabitle küçük, ikincil düğmelerdir. Dar pencerede ve büyük yazı boyutunda menü ekrandan taşmaz; araç adları harf harf bölünmez.",
            "Ctrl+K sayfa ayarları açıkken de aramayı açar. Arama kutusunda ↓ ilk kullanılabilir araca gider; Sabitle'den sonra klavye odağı aynı satırda kalır.",
        ],
    },
    {
        "version": "3.9.5",
        "items": [
            "Hızlı giriş ayarlarında ve Vardiya türleri ve renkleri penceresinde her vardiyaya isteğe bağlı tek harflik Vardiya tuşu atanır (ör. Ç → 07:00–15:00). Tuş puantaj kodunu değiştirmez; bir harf yalnız bir girişe atanabilir.",
            "Vardiya tablosunda harf kısayolları düzeldi: hücre seçiliyken atanmış harfe basınca o vardiya yazılır. Tuşu olmayan girişlerde H, S, R gibi tek harfli puantaj kodları eskisi gibi çalışır; birden çok vardiyada ortak olan X seçim listesini açar.",
            "Sayfa ayarları yalnız o sayfanın yapısını ilgilendiren ayarları gösterir. Renk ve görünüm, menü şeridi, kısayol halkası ve klavye tercihleri Ayarlar › Genel bölümündedir; sayfa ayarlarındaki Genel ayarlar düğmesi oraya götürür.",
            "Hızlı giriş ile Vardiya türleri ve renkleri arasındaki geçişler aynı ayar alanında kalır, kaydedilmemiş değişiklik varsa önce sorar. Vardiya ve Puantaj tabloları, hesaplar ve Excel çıktıları değişmedi; veri biçimi şema 11 olarak kalır.",
        ],
    },
    {
        "version": "3.9.4",
        "items": [
            "Personel sayfasında hızlı eklemenin yanında Ayrıntılı personel ekle var: kimlik ve görev, yetkinlikler, not ve görünüm, çalışma düzeni, tercihler ve belgeler tek işlemde kaydedilir. Bilgi hatalıysa kişi eklenmez.",
            "Personel kartı tablo yerine bölümlü bir form düzenindedir. Görev, bölüm, yetkinlik ve belge adlarında kayıtlı seçenekler açılır listeden seçilir; listede olmayan değer yine yazılabilir.",
            "Her sayfadaki Sayfa ayarları düğmesi o sayfanın ayarlarını sayfadan ayrılmadan açar. Yeni Ayarlar sayfası bütün sayfaların ayarlarını tek yerde toplar; iki yer aynı kaydı kullanır ve kaydedilmemiş değişiklik varsa önce sorulur.",
            "Aşağı kaydırınca sağ altta Yukarı çık düğmesi belirir. Vardiya ve Puantaj tabloları, hesaplar ve Excel çıktıları değişmedi; Ayarlar sekmesi kayıtlı menü düzenine kendiliğinden eklenir.",
        ],
    },
    {
        "version": "3.9.3",
        "items": [
            "Renk ve görünüm ayarları Tablo ve görünüm sayfasında doğrudan açık; tema, vurgu rengi, yazı boyutu ve okunabilirlik seçimi hemen uygulanır. Varsayılana dön tek tıkla eski görünüme getirir.",
            "Diğer menüsündeki Görünüm ve renkler girişi bu ayarlara götürür. Tema örnekleri artık gerçek renklerini gösterir; kayıtlı görünüm tercihleri korunur.",
            "Başlık sayfaları sadeleşti: araç şeridi yalnız bir araç açıkken görünür, kısayol etiketi araç adının altına iner. Kayıtlı aylar sayfası tek kart düzeninde, koyu temada yüzeyler saf siyah yerine yumuşak koyu tondadır.",
            "Personel eklenince 'Henüz personel yok' örnek veri bildirimi kalkar. Tablo dışı sayfalarda açılan araçlar kişi sayısını 'vardiya çizelgesinde N personel' olarak açıkça yazar. Vardiya ve Puantaj ekranları değişmedi.",
        ],
    },
    {
        "version": "3.9.2",
        "items": [
            "Üst menüdeki Personel sayfası tüm personel işlerini ayrı başlıklarda toplar: Yeni personel ekle, Liste ve arama, Kişi özeti ve kartı, İzin ve rapor, Talepler ve bağlantılar, Kadro kuralları ve ödünç personel, Kimlik denetimi.",
            "Yeni personel doğrudan Personel sayfasından eklenir; boş veya kayıtlı ad kaydedilmez, eklenen kişinin kartı tek tıkla açılır.",
            "Menü, arama ve kısayol halkasındaki personel araçları Personel sayfasının ilgili bölümünde açılır; üstteki yol göstergesinden bölüme veya genel görünüme dönülür.",
            "Personel ana sayfası artık Personel özeti adını taşır; kayıtlı menü ve halka tercihleri korunur. Personel kartındaki seçenek etiketleri harf harf alt satıra kırılmaz.",
        ],
    },
    {
        "version": "3.9.1",
        "items": [
            "Saat kutularına kısa yazım yeterli: 0730 yazarken 07:30, 17 yazınca 17: olur ve kutudan çıkınca 17:00'a tamamlanır. Geçersiz saat başka bir saate çevrilmez.",
            "Kısayol halkası küçük boyutta gerçekten küçülür; en küçük halka 160 piksel, düğmeler 28 piksel. Dokunmatik ekranda düğmeler büyük kalır.",
            "Menüyü özelleştir veya Tüm araçlar içinden sayfa adlarını menü şeridinde gösterebilir ya da yalnız simgeye indirebilirsiniz. Seçim saklanır.",
            "Vardiya ekranındaki Puantaj önizlemesi, kaydedilmemiş taslağın haftalık puantaj kodlarını ve saatlerini anında gösterir. Hiçbir kayıt değişmez.",
            "Personel listesinin başında ayrı Yeni personel ekle bölümü var; boş ad kaydedilmez, eklenen kişi listede işaretlenir.",
        ],
    },
    {
        "version": "3.9.0",
        "items": [
            "Gece vardiyası başladığı güne çalışma olarak yazılır; ertesi güne otomatik G.Ç. eklenmez. Ayı aşan çalışma saatleri kaybolmaz.",
            "Ayrılış tarihi son çalışma günüdür ve dahildir. Haftalık personel çıkarma veya değiştirme önceki haftaları korur; kapsam önce gösterilir.",
            "Haftalık mesai hücresinden günlük/haftalık manuel karar verilebilir. Sıfır kalıcıdır; otomatik hesaba dönüş ayrıdır. Puantaj ve Excel son kararı kullanır.",
            "Personel listesine ekleme formu, uzun formlara üst Kaydet düğmesi eklendi. H kısayolu yalnız seçili vardiya hücresinde haftalık tatil uygular.",
            "Ortak hızlı giriş ayarlarından ekran yazı tipi, boyutu, kalınlığı ve sütun genişliği seçilir. Bu tercihler Excel/yazdırmayı değiştirmez; gün başlıkları yataydır.",
            "Veri biçimi sürüm 11, eski EXE'nin haftalık kapsam ve manuel mesai kayıtlarını yanlış yorumlamasını engeller. Eski sürüme dönüş için geçiş öncesi yedek gerekir.",
        ],
    },
    {
        "version": "3.8.0",
        "items": [
            "Vardiya çizelgesi istasyon müdürünün imzasında biter. Ek personel kendi bölümünde, imzadan önce listelenir.",
            "Biçimlendirme modunda seçili satırı veya sütunu onayla kaldırabilirsiniz. Geri al, sıradaki işlemi belirtir; Excel çıktısı ekrandaki düzeni izler.",
            "Puantaj gün başlıklarında iş günleri, hafta sonları, resmî ve dinî tatiller ayrı gösterilir. Excel'de tatiller siyah-beyaz baskıda da işaretlidir.",
            "Araçlar menüsünde klavyeyle gezinebilirsiniz. Toplu giriş ve vardiya döngüsü, değişecek personeli kaydetmeden önce gösterir.",
            "Devir defterinde okumak, üstlenmek ve tamamlamak ayrı kaydedilir. Eski döneme ait bekleyen e-postalar kendiliğinden gönderilmez; nedeni geçmişte gösterilir.",
        ],
        "tour": [
            {
                "id": "find-handover",
                "title": "Devir defterini bulun",
                "description": "“Devir” aramasında Yerini göster ile görev panosunu bulun. Notu okuduğunuzu işaretlemek işi üstlenmez veya tamamlamaz.",
                "action": "tool-search",
                "query": "devir",
            },
            {
                "id": "named-undo",
                "title": "Puantajda sıradaki geri alma işlemini görün",
                "description": "Geri al düğmesinin açıklaması, hangi düzenlemenin geri alınacağını gösterir. Tur hiçbir hücreyi değiştirmez.",
                "action": "view-control",
                "view": "attendance",
                "target": "undo-attendance",
            },
        ],
    },
    {
        "version": "3.7.3",
        "items": [
            "Tüm araçlar aramasında Yerini göster, aracı çalıştırmadan kendi menüsünde bulur.",
            "Puantajı kaydettikten sonra tek başınıza yaptığınız son hücre düzenlemesini Geri al ile taslağa geri getirebilir, kontrol edip yeniden kaydedebilirsiniz.",
            "Sunucunun son onayı alınamayan veya yalnız bazı alıcılara kabul edilen e-postalar ayrı gösterilir; aynı gönderim otomatik yinelenmez.",
            "Plan kalitesi tek aktif personelde kayıtlı görev yetkinliklerini gösterir. Yönetici özetinde farklı uzunluktaki aylar için personel, takvim günü ve normal iş günü birlikte okunabilir.",
            "Sorun raporunu kaydetmeden önce her dosyanın içeriğini görebilirsiniz. Paket personel adları, dosya yolları veya özel ayar metinleri içermez.",
            "Yedeğin geri dönüş provasını vardiya ve puantaj için ayrı ayrı seçtiğiniz aylarda yapabilirsiniz.",
            "Canlı asistana hangi kişi ve dönemin gönderileceğini mesajı yollamadan önce görebilirsiniz; tüm personel listesi otomatik verilmez.",
        ],
        "tour": [
            {
                "id": "tool-location",
                "title": "Aracı çalıştırmadan yerini bulun",
                "description": "Tüm araçlarda “yedek” arayın. Sonuçtaki “Yerini göster” seçeneği aracı çalıştırmadan menüdeki konumunu açar.",
                "action": "tool-search",
                "query": "yedek",
            },
            {
                "id": "attendance-undo",
                "title": "Son puantaj düzenlemesini geri alın",
                "description": "Puantaj araç şeridindeki Geri al, kaydedilmiş hücre düzenlemesini yalnız taslağa döndürür; kalıcı olması için yeniden kaydetmeniz gerekir.",
                "action": "view-control",
                "view": "attendance",
                "target": "undo-attendance",
            },
        ],
    },
    {
        "version": "3.7.2",
        "items": [
            "Vardiya ekranına dönünce seçilen hafta korunur. Sonuç bulunmadığında arama ve filtreleri tablodan temizleyebilirsiniz.",
            "Puantajda FM hücresine çift tıklayınca iki aya yayılan gece vardiyasının her aya düşen dakikaları gösterilir.",
            "Kişisel takvim dosyasında vardiya saatleri değişse de aynı kaydın kimliği korunur. Takvim dosyası otomatik eşitleme yapmaz.",
            "E-posta otomasyonunda yedi günlük gönderim provasıyla alıcı, konu, rapor ve dönem gönderim yapmadan incelenebilir.",
            "Yedek doğrulaması ek ve şablon kapsamını gösterir. Uygulama bilgisi ekranında açık şubeyi görebilirsiniz.",
        ],
    },
    {
        "version": "3.7.1",
        "items": [
            "Yardım ve güncelleme menüsünde çalışan EXE/kaynak klasörü, sürüm ve etkin veritabanı konumunu gösteren Uygulama bilgisi.",
        ],
    },
    {
        "version": "3.7.0",
        "items": [
            "Ay sonu kontrol sihirbazı: veri sağlığı, plan, puantaj, izin onayı ve yedek adımlarını denetler; hatasız ay tek tıkla kilitlenir ve çıktılar alınır.",
            "Şablon kitaplığında hazır biçimler (A4 yatay tek sayfa, okunaklı ekran, sade görünüm); kopyalanıp kişisel şablon olarak saklanabilir.",
            "Tutanak metni, başlığı ve imza alanları düzenlenebilir; özel tutanak biçimi şablon olarak kaydedilir.",
            "Personel kartında eksik bilgi göstergesi; izin akışında bekleyen izni hemen onaylama.",
            "Puantajda yer almayan aktif personel için uyarı ve tek tıkla puantaja ekleme.",
            "E-posta: birden çok rapor eki, gönderilemeyen postayı 5/15/60 dakika sonra yeniden deneme, kaçırılan zamanlı gönderimi açılışta tamamlama ve gönderim geçmişi.",
            "Haftalık yasal sınır net 45 saate göre denetlenir; bulut eşitleme klasöründeki veritabanı için uyarı.",
            "Ana menüde sığmayan başlıklar 'Daha fazla' menüsünde; anlaşılır hata iletileri ve kaydedilmemiş değişiklik onayı.",
        ],
    },
    {
        "version": "3.6.0",
        "items": [
            "Canlı asistan, bu bilgisayardaki Ollama modeliyle yazılı sohbet ve onaylı vardiya/puantaj işlemleri sunar.",
            "Mikrofon girişi kullanıcı tarafından başlatılır; tarayıcı konuşma tanımanın çevrimiçi işlenebileceği belirtilir.",
        ],
    },
    {
        "version": "3.5.1",
        "items": [
            "Kolay Kullanım ve mobil HTTPS bağlantısı ana uygulamanın mevcut veritabanını birlikte kullanır.",
            "Mobil bağlantı yalnız açıkça yapılandırılan, TLS doğrulamalı yerel ağ hizmetiyle açılır.",
        ],
    },
    {
        "version": "3.4.0",
        "items": [
            "Ana menü başlıkları ve kişisel düzen korunarak araç arama, sabitleme ve Gelişmiş alt gruplar.",
            "Seçili vardiya ve puantaj günleri için tablo yanında işlem paneli ve odağa dönüş.",
            "Çoklu gün seçimi, hafta kopyalama ve Excel kod yapıştırma için onaylı ortak önizleme; tek adımlı geri alma.",
            "Hesaba özel, kaynak sürümü denetlenen kalıcı kurtarma taslakları ve ayrı kayıt/yayın/kilit göstergesi.",
            "Birleştirilmiş, önem sıralı uyarılar ve ilgili kişi/gün hücresine güvenli geçiş.",
            "Kayıtlı görev ilerlemesi ile gerçek kaynak doğrulamasının ayrı gösterimi.",
            "Ekrana özel sabit personel/tarih başlıkları; yerel süre/tıklama ölçümü ve daha hızlı tablo çizimi.",
        ],
    },
    {
        "version": "3.3.0",
        "items": [
            "Boş kayıt alanına önizlemeli veri aktarımı, kaynak/hedef değişim denetimi ve güvenli geri alma.",
            "Seçili dönem yedeğini hücre farklarıyla karşılaştırma ve onaylı kurtarma.",
            "Personel eşleştirmeli, tekrar uygulanmayan ve çakışma çözen çevrimdışı çalışma paketleri.",
            "Sicil/bordro koduyla kimlik incelemesi ve açık eşleştirmeli PDKS mutabakatı.",
            "Ayrıntılı kullanıcı izinleri, süreli kişisel talep alanı ve teslim/okundu ayrımlı yerel bildirimler.",
            "Veri kalitesi ve iş akışı merkezi, tarihli uygunluk ve kadro kuralları.",
            "Acil personel eksikliği adayları, yayımlama farkları ve sürüme bağlı dönem kapanışı.",
            "Kullanıcı oranlarıyla maliyet senaryosu, eğilim/şube karşılaştırması ve yorgunluk örüntüleri.",
            "Geçmişi koruyan tarihli personel başlangıç, ayrılış ve bölüm değişimi.",
        ],
    },
    {
        "version": "3.2.0",
        "items": [
            "Kolay Kullanım: kayıtlı çalışma düzenleri, hücre odak göstergesi, işlem menüsü ve günlük ifadelerle araç araması.",
            "Kaydetmeden önce hücre bazında değişiklik özeti ve seçili değişikliği geri alma.",
            "İlerlemesi saklanan ayrıntılı başlangıç rehberi ve gerçek kayıtlardan ayrı örnek çalışma.",
            "Puantajda tekli, ayrık ve dikdörtgen seçimden personele ve gerçek günlere özel belge taslakları.",
            "Onaylı tekil ve tekrarlayan izinlerin boş vardiya günlerine güvenli otomatik aktarımı ve bağlantılı geri alma.",
            "İzin yerine adaylar, adil dağılım önerileri ve çakışma nedenleri.",
            "Belge dosyası, imzalı nüsha takibi, bağlı kayıtların güncellik denetimi ve hesap açıklaması.",
            "Süreli kişisel yayımlanmış vardiya paylaşımı ve geri yüklemeden salt okunur yedek inceleme.",
            "Excel/PDF çıktılarında belge kodu, tarih, sürüm ve kaynak izi; kodla güncellik sorgulama.",
        ],
    },
    {
        "version": "3.1.0",
        "items": [
            "Personel listesi sayfası: süzme, kayıtlı görünümler, sütun seçimi ve toplu işlemler (Ctrl+Shift+P).",
            "Boş bölüm satırları gizlenir; ad eklendikçe satırlar kendiliğinden açılır. Sıkı / rahat görünüm.",
            "Şablon kitaplığı: varsayılan, favori ve sık kullanılan şablonlar.",
            "Hızlı girişler düzenlenebilir; vardiya türleri (sabah, akşam, gece, ara, yarım gün) ve renkleri.",
            "Bitiş saati 24:00 yazılabilir; Excel çıktısında 24:00 olarak görünür.",
            "Ctrl+fare tekerleği ile yakınlaştırma, sürüklerken tablonun kendiliğinden kayması.",
            "Kişiselleştirilebilir klavye kısayolları ve kapatılabilir ipuçları.",
            "Doldurma tutamacı, seçim toplamları, Tab ile geçen haftadan öneri, biçimi şablona sıfırlama.",
            "Uyarı merkezi ve ay durumu rozeti; uyarılar kaydı engellemez, gizlenebilir.",
            "Bölüm başına günlük asgari kadro uyarısı; 'Puantajı plana döndür'.",
            "Yazdırma sihirbazı, Excel çıktı önizlemesi, üst/alt bilgi, imza satırı, dosya adı şablonu.",
            "Puantaj Excel çıktısında kod açılır listesi ve renklendirme.",
            "Bordro ekleri: avans listesi, kesinti açıklaması, yemek/yol günleri; resmî tatil ücret / telafi izni seçimi.",
            "Denkleştirme raporu; 2025-2030 dinî bayramlar hazır; çıkış tarihi geçen personel otomatik pasif.",
            "Personel kartında belge geçerlilik tarihleri ve kişiye ait değişiklik geçmişi.",
            "Görev panosu, vardiya devir notları, ay özeti grafikleri, kişisel vardiya kartı (PNG).",
            "Yeni ay sihirbazı: dizilimi kopyalama, son haftayı taslak uygulama, önceki ayı kilitleme.",
            "Komut paleti: Ctrl+K ile personel ve tüm komutlarda arama.",
            "Şubeler: her şube için ayrı veri dosyası.",
            "Telefondan salt okunur haftalık vardiya görüntüleme (yerel ağ, gizli anahtarlı).",
            "Ayarları dışa/içe aktarma, sorun raporu ve örnek veri yükleme.",
            "Yüksek karşıtlık / renk körlüğü renkleri; özelleştirilebilir Bugünün özeti kartları.",
            "Son kalınan yere dönme, ilerleme çubuğu, 'Kaydedildi' göstergesi, anlaşılır bağlantı hataları.",
        ],
    },
    {
        "version": "3.0.0",
        "items": [
            "Bordro, raporlar ve yönetici özeti tek fazla mesai kuralını (günlük sınırı aşan süre) kullanır.",
            "Mola düşümü kuralı ve kişiye özel günlük sınır / mola muafiyeti eklendi.",
            "Puantajda FM hücresine çift tıklayınca gün gün hesap dökümü açılır.",
            "Veri sağlığı denetimi ve tek tıkla güvenli onarım (Araçlar › Veri sağlığı).",
            "Sürüm değişince otomatik yedek; güncelleme sonrası önceki sürüme dönüş.",
            "Kaydedilmemiş değişiklikler taslak olarak saklanır; beklenmedik kapanıştan sonra geri yüklenebilir.",
        ],
    },
]
