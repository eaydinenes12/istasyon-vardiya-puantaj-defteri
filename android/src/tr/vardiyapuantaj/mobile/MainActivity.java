package tr.vardiyapuantaj.mobile;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.res.Configuration;
import android.graphics.Color;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Build;
import android.os.Bundle;
import android.os.Message;
import android.text.InputType;
import android.view.View;
import android.view.WindowManager;
import android.window.OnBackInvokedDispatcher;
import android.webkit.CookieManager;
import android.webkit.SslErrorHandler;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URI;
import java.net.URL;
import java.time.LocalDate;
import java.util.Locale;
import java.util.Objects;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import javax.net.ssl.HttpsURLConnection;

public final class MainActivity extends Activity {
    private static final String PREFERENCES = "connection";
    private String origin = "";
    private String widgetScreen = "";
    private WebView browser;
    private LinearLayout container;
    private TextView notice;
    private static final int SAVE_EXCEL = 21;
    private static final String EXCEL_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
    private String pendingDownload;
    private final ExecutorService downloads = Executors.newSingleThreadExecutor();

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        widgetScreen = state == null ? widgetScreen(getIntent()) : state.getString("pendingWidgetScreen", "");
        getWindow().setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE);
        if (Build.VERSION.SDK_INT >= 33) {
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(
                    OnBackInvokedDispatcher.PRIORITY_DEFAULT, this::back);
        }
        origin = normalize(getSharedPreferences(PREFERENCES, MODE_PRIVATE).getString("origin", ""));
        if (origin.isEmpty()) connectionScreen(""); else connect();
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private static String widgetScreen(Intent intent) {
        String s = intent == null ? null : intent.getStringExtra(DayWidget.SCREEN);
        return "schedule".equals(s) || "attendance".equals(s) || "requests".equals(s) ? s : "";
    }

    @Override protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        state.putString("pendingWidgetScreen", widgetScreen);
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        String target = widgetScreen(intent);
        if (target.isEmpty()) return;
        leave(() -> {
            widgetScreen = target;
            if (browser != null) browser.loadUrl(origin + "/?mode=auto&client=manager");
        });
    }

    private void openWidgetDestination(WebView w) {
        String target = widgetScreen;
        if (target.isEmpty()) return;
        w.evaluateJavascript("!!document.querySelector('nav.workspace-nav')", ready -> {
            if (w != browser || !target.equals(widgetScreen) || !"true".equals(ready)) return;
            widgetScreen = "";
            if ("requests".equals(target)) return;
            LocalDate today = LocalDate.now();
            int week = (today.withDayOfMonth(1).getDayOfWeek().getValue() - 1 + today.getDayOfMonth() - 1) / 7;
            w.loadUrl(origin + "/manager/" + target + "?mode=auto&client=manager&day=" + today + "&week=" + week);
        });
    }

    private LinearLayout frame() {
        if (browser != null) {
            ((LinearLayout) browser.getParent()).removeView(browser);
            browser.destroy();
            browser = null;
        }
        container = new LinearLayout(this);
        container.setOrientation(LinearLayout.VERTICAL);
        container.setBackgroundColor(Color.rgb(242, 246, 243));
        container.setOnApplyWindowInsetsListener((view, insets) -> {
            view.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            return insets;
        });
        setContentView(container);
        container.requestApplyInsets();
        return container;
    }

    private void connectionScreen(String message) {
        LinearLayout outer = frame();
        LinearLayout fields = new LinearLayout(this);
        fields.setOrientation(LinearLayout.VERTICAL);
        fields.setPadding(dp(20), dp(24), dp(20), dp(16));
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.addView(fields);
        outer.addView(scroll, new LinearLayout.LayoutParams(-1, -1));
        TextView title = new TextView(this);
        title.setText(getTitle());
        title.setTextSize(26);
        title.setTextColor(Color.rgb(22, 61, 50));
        fields.addView(title);
        TextView guidance = new TextView(this);
        guidance.setText(message.isEmpty()
                ? "Vardiya sunucusunun güvenli HTTPS adresini girin. VPN gerekiyorsa önce bağlanın."
                : message);
        guidance.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        guidance.setPadding(0, dp(8), 0, dp(12));
        fields.addView(guidance);
        EditText address = new EditText(this);
        address.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        address.setSingleLine(true);
        address.setHint("https://vardiya.ornek:8443");
        address.setContentDescription("Vardiya HTTPS sunucu adresi");
        address.setText(origin);
        fields.addView(address);
        address.setMinHeight(dp(48));
        Button open = new Button(this);
        open.setText("Bağlan");
        fields.addView(open);
        open.setOnClickListener(view -> {
            String proposed = normalize(address.getText().toString());
            if (proposed.isEmpty()) {
                guidance.setText("Yalnız geçerli bir HTTPS sunucu adresi girin; adresin sonuna yol eklemeyin.");
                return;
            }
            boolean changed = !proposed.equals(origin);
            origin = proposed;
            getSharedPreferences(PREFERENCES, MODE_PRIVATE).edit().putString("origin", origin).apply();
            if (changed) {
                open.setEnabled(false);
                CookieManager.getInstance().removeAllCookies(removed -> {
                    CookieManager.getInstance().flush();
                    if (!isDestroyed()) connect();
                });
            } else connect();
        });
        TextView about = new TextView(this);
        about.setText("Sürüm " + versionName() + " · Güncel APK ve kurulum talimatı GitHub sürüm sayfasındadır.");
        about.setTextColor(Color.rgb(70, 84, 78));
        about.setPadding(0, dp(20), 0, dp(4));
        fields.addView(about);
        Button updates = new Button(this);
        updates.setText("Güncellemeleri göster");
        updates.setAllCaps(false);
        updates.setMinHeight(dp(48));
        updates.setContentDescription("Vardiya Yönetici güncel sürüm sayfasını tarayıcıda aç");
        updates.setOnClickListener(view -> {
            try {
                startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(RELEASES)));
            } catch (android.content.ActivityNotFoundException missing) {
                Toast.makeText(this, "Tarayıcı bulunamadı: " + RELEASES, Toast.LENGTH_LONG).show();
            }
        });
        fields.addView(updates);
    }

    private static final String RELEASES = "https://github.com/eaydinenes12/istasyon-vardiya-puantaj-defteri/releases/latest";

    private String versionName() {
        try {
            return getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
        } catch (android.content.pm.PackageManager.NameNotFoundException missing) {
            return "?";
        }
    }

    private static String normalize(String text) {
        try {
            URI value = URI.create(text.trim());
            if (!"https".equalsIgnoreCase(value.getScheme()) || value.getHost() == null
                    || value.getRawUserInfo() != null || value.getRawQuery() != null || value.getRawFragment() != null
                    || !Objects.equals(value.getRawPath(), "") && !Objects.equals(value.getRawPath(), "/")
                    || value.getPort() == 0 || value.getPort() > 65535) return "";
            int port = value.getPort();
            return "https://" + value.getHost().toLowerCase(Locale.ROOT) + (port == -1 || port == 443 ? "" : ":" + port);
        } catch (IllegalArgumentException ignored) {
            return "";
        }
    }

    private boolean sameOrigin(Uri uri) {
        Uri expected = Uri.parse(origin);
        return "https".equals(uri.getScheme()) && Objects.equals(expected.getHost(), uri.getHost())
                && (expected.getPort() == -1 ? 443 : expected.getPort()) == (uri.getPort() == -1 ? 443 : uri.getPort())
                && uri.getUserInfo() == null;
    }

    private void failed(WebView view, String message) {
        view.post(() -> {
            if (view == browser) connectionScreen(message);
        });
    }

    private void connect() {
        LinearLayout outer = frame();
        LinearLayout toolbar = new LinearLayout(this);
        toolbar.setOrientation(LinearLayout.HORIZONTAL);
        toolbar.setPadding(dp(12), dp(4), dp(8), dp(4));
        toolbar.setBackgroundColor(Color.rgb(23, 75, 55));
        TextView title = new TextView(this);
        title.setText(getTitle());
        title.setTextSize(20);
        title.setTextColor(Color.WHITE);
        title.setPadding(0, dp(12), dp(8), dp(8));
        toolbar.addView(title, new LinearLayout.LayoutParams(0, -2, 1));
        Button settings = new Button(this);
        settings.setText("Bağlantı");
        settings.setMinHeight(dp(48));
        settings.setContentDescription("Bağlantı ayarlarını aç");
        settings.setOnClickListener(view -> leave(() -> connectionScreen("")));
        toolbar.addView(settings, new LinearLayout.LayoutParams(-2, -2));
        outer.addView(toolbar, new LinearLayout.LayoutParams(-1, -2));
        notice = new TextView(this);
        notice.setTextSize(14);
        notice.setTextColor(Color.rgb(93, 53, 17));
        notice.setBackgroundColor(Color.rgb(255, 244, 221));
        notice.setPadding(dp(16), dp(8), dp(16), dp(8));
        notice.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        notice.setVisibility(View.GONE);
        outer.addView(notice);
        WebView view = new WebView(this);
        browser = view;
        android.webkit.WebSettings webSettings = view.getSettings();
        webSettings.setJavaScriptEnabled(true);
        webSettings.setAllowFileAccess(false);
        webSettings.setAllowContentAccess(false);
        webSettings.setDomStorageEnabled(true);
        webSettings.setMixedContentMode(android.webkit.WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        webSettings.setCacheMode(android.webkit.WebSettings.LOAD_NO_CACHE);
        webSettings.setSafeBrowsingEnabled(true);
        webSettings.setTextZoom(Math.round(getResources().getConfiguration().fontScale * 100));
        CookieManager.getInstance().setAcceptThirdPartyCookies(view, false);
        view.setWebViewClient(new WebViewClient() {
            private int status = 200;

            @Override public void onPageStarted(WebView w, String url, android.graphics.Bitmap icon) {
                status = 200;
            }

            @Override public boolean shouldOverrideUrlLoading(WebView w, WebResourceRequest request) {
                if (sameOrigin(request.getUrl())) return false;
                Toast.makeText(MainActivity.this, "Yalnız bağlı HTTPS sunucusu açılabilir.", Toast.LENGTH_LONG).show();
                return true;
            }

            @Override public void onPageFinished(WebView w, String url) {
                if (w != browser || !sameOrigin(Uri.parse(url))) return;
                w.evaluateJavascript("(function(){if(!window.vardiyaWatch){window.vardiyaWatch=true;"
                        + "window.vardiyaDirty=false;document.addEventListener('input',function(e){"
                        + "if(e.target.closest('form[method=\"post\"]'))window.vardiyaDirty=true;});"
                        + "document.addEventListener('submit',function(){window.vardiyaDirty=false;});}"
                        + "var m=document.querySelector('meta[name=\"vardiya-manager-protocol\"]');return m?m.content:'';})()",
                        version -> {
                            if (w != browser) return;
                            if (status >= 400) {
                                notice.setText("Sunucu işlemi tamamlayamadı. İşlemi tekrarlamadan güncel kaydı kontrol edin.");
                                notice.setVisibility(View.VISIBLE);
                            } else if (!"\"2\"".equals(version)) {
                                notice.setText("Eski sunucu: mevcut altı işlem kullanılabilir. Haftalık çizelge, aylık puantaj, "
                                        + "personel ve görev ekranları için yönetici sunucu adayı v2 gerekir.");
                                notice.setVisibility(View.VISIBLE);
                            } else {
                                notice.setVisibility(View.GONE);
                                openWidgetDestination(w);
                            }
                        });
            }

            @Override public void onReceivedHttpError(WebView w, WebResourceRequest request, WebResourceResponse response) {
                if (request.isForMainFrame()) status = response.getStatusCode();
            }

            @Override public void onFormResubmission(WebView w, Message dontResend, Message resend) {
                dontResend.sendToTarget();
                notice.setText("Kayıt isteği otomatik tekrarlanmadı. Önce güncel kaydı yeniden açın.");
                notice.setVisibility(View.VISIBLE);
            }

            @Override public void onReceivedSslError(WebView w, SslErrorHandler handler, SslError error) {
                handler.cancel();
                failed(w, "Sunucu sertifikası doğrulanamadı. Adresi ve Android’deki güvenilen sertifikayı kontrol edin.");
            }

            @Override public void onReceivedError(WebView w, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) {
                    failed(w, "Vardiya sunucusuna ulaşılamadı. Güvenli ağa veya VPN'e bağlanıp yeniden deneyin.");
                }
            }
        });
        view.setDownloadListener((url, userAgent, disposition, mime, length) -> {
            Uri uri = Uri.parse(url);
            if (!sameOrigin(uri) || !isExcelPath(uri.getPath())
                    || !EXCEL_TYPE.equals(mime) || pendingDownload != null) {
                Toast.makeText(this, "Bu dosya indirmesi desteklenmiyor veya başka bir kaydetme açık.", Toast.LENGTH_LONG).show();
                return;
            }
            pendingDownload = url;
            Intent create = new Intent(Intent.ACTION_CREATE_DOCUMENT);
            create.addCategory(Intent.CATEGORY_OPENABLE);
            create.setType(EXCEL_TYPE);
            create.putExtra(Intent.EXTRA_TITLE, "/manager/attendance.xlsx".equals(uri.getPath())
                    ? "Vardiya-Puantaj.xlsx" : "Vardiya-Sablon.xlsx");
            startActivityForResult(create, SAVE_EXCEL);
        });
        outer.addView(view, new LinearLayout.LayoutParams(-1, 0, 1));
        view.loadUrl(origin + "/?mode=auto&client=manager");
    }

    private void leave(Runnable action) {
        WebView current = browser;
        if (current == null) { action.run(); return; }
        current.evaluateJavascript("Boolean(window.vardiyaDirty)", dirty -> {
            if (current != browser) return;
            if ("true".equals(dirty)) {
                new AlertDialog.Builder(this).setTitle("Kaydedilmemiş form")
                        .setMessage("Formdaki değişiklikler kaybolacak. Bu ekrandan çıkılsın mı?")
                        .setNegativeButton("Formda kal", null)
                        .setPositiveButton("Çık", (dialog, which) -> action.run()).show();
            } else action.run();
        });
    }

    private void back() {
        leave(() -> { if (browser != null && browser.canGoBack()) browser.goBack(); else finish(); });
    }

    @Override public void onBackPressed() { back(); }

    @Override public void onConfigurationChanged(Configuration configuration) {
        super.onConfigurationChanged(configuration);
        if (browser != null) browser.getSettings().setTextZoom(Math.round(configuration.fontScale * 100));
    }

    private static boolean isExcelPath(String path) {
        return "/manager/attendance.xlsx".equals(path)
                || "/manager/template-schedule.xlsx".equals(path)
                || "/manager/template-attendance.xlsx".equals(path);
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request != SAVE_EXCEL) return;
        String url = pendingDownload;
        pendingDownload = null;
        if (result != RESULT_OK || data == null || data.getData() == null || url == null) return;
        Uri destination = data.getData();
        if (!sameOrigin(Uri.parse(url)) || !isExcelPath(Uri.parse(url).getPath())) return;
        String cookie = CookieManager.getInstance().getCookie(url);
        downloads.execute(() -> {
            HttpsURLConnection connection = null;
            try {
                if (cookie == null || cookie.isEmpty()) throw new java.io.IOException("Oturum bulunamadı.");
                connection = (HttpsURLConnection) new URL(url).openConnection();
                connection.setInstanceFollowRedirects(false);
                connection.setConnectTimeout(10000);
                connection.setReadTimeout(20000);
                connection.setRequestProperty("Cookie", cookie);
                if (connection.getResponseCode() != 200 || connection.getContentType() == null
                        || !connection.getContentType().split(";")[0].equals(EXCEL_TYPE)) {
                    throw new java.io.IOException("Sunucu Excel dosyasını doğrulayamadı.");
                }
                try (InputStream input = connection.getInputStream(); ByteArrayOutputStream bytes = new ByteArrayOutputStream()) {
                    byte[] buffer = new byte[8192];
                    int size;
                    while ((size = input.read(buffer)) != -1) {
                        if (Thread.currentThread().isInterrupted() || bytes.size() + size > 16 * 1024 * 1024)
                            throw new java.io.IOException("Dosya sınırı aşıldı veya işlem kesildi.");
                        bytes.write(buffer, 0, size);
                    }
                    try (OutputStream output = getContentResolver().openOutputStream(destination, "w")) {
                        if (output == null) throw new java.io.IOException("Dosya konumu açılamadı.");
                        bytes.writeTo(output);
                    }
                }
                runOnUiThread(() -> {
                    if (!isDestroyed()) Toast.makeText(this, "Excel dosyası kaydedildi.", Toast.LENGTH_LONG).show();
                });
            } catch (java.io.IOException | SecurityException error) {
                android.util.Log.e("VardiyaDownload", "Authenticated Excel download failed", error);
                runOnUiThread(() -> {
                    if (!isDestroyed()) new AlertDialog.Builder(this).setTitle("Dosya kaydedilemedi")
                            .setMessage("Güvenli bağlantı, oturum veya dosya izni doğrulanamadı. Seçilen dosya boş ya da eksik olabilir. "
                                    + "Güncel oturumdan yeniden indirin.").setPositiveButton("Tamam", null).show();
                });
            } finally {
                if (connection != null) connection.disconnect();
            }
        });
    }

    @Override protected void onDestroy() {
        downloads.shutdownNow();
        if (browser != null) {
            container.removeView(browser);
            browser.destroy();
            browser = null;
        }
        super.onDestroy();
    }
}
