"""Opt-in HTTPS service for Android. It never routes to the desktop HTTP API."""
from __future__ import annotations

from datetime import date, datetime, timezone
from html import escape
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import logging
import re
import secrets
import ssl
import sqlite3
import socket
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import access
import access_services
import controls
import linked_leave
import mobile_manager
import operations
import scheduling
from storage import Store
from cryptography import x509
from cryptography.x509.oid import NameOID


_COOKIE = "__Host-vardiya"
_MODES = {"auto": "Otomatik", "phone": "Telefon", "tablet": "Tablet"}
_STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f2f6f3;color:#19332a;font:16px system-ui,sans-serif}
header{background:#163d32;color:#fff;padding:1rem max(1rem,calc((100vw - 64rem)/2))}
header p,h1{margin:.25rem 0}main{max-width:66rem;margin:auto;padding:1rem}h2{font-size:1.2rem;margin:0 0 .85rem}
nav{display:flex;flex-wrap:wrap;gap:.45rem;margin-bottom:1rem}nav a{padding:.65rem .8rem;border:1px solid #6c8378;
border-radius:.5rem;color:#153e33;text-decoration:none;background:#fff}nav [aria-current]{background:#194e3f;color:#fff}
.panels{display:grid;gap:1rem;align-items:start}.panel{padding:1rem;background:#fff;border:1px solid #d5e0d9;
border-radius:.7rem;min-width:0}.panel ul{list-style:none;padding:0;margin:0}.panel li{padding:.7rem 0;border-top:1px solid #d5e0d9;
overflow-wrap:anywhere}.panel p{line-height:1.45}kbd{font:inherit}label{display:block;margin:.7rem 0}
input,select,textarea,button{font:inherit;width:100%;min-height:44px;margin-top:.25rem;padding:.5rem;border:1px solid #6c8378;border-radius:.4rem}
button{background:#194e3f;color:#fff;font-weight:600;cursor:pointer}.status{border:1px solid #6c8378;background:white;padding:.75rem}
form+form{margin-top:1rem}a:focus-visible,button:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible{outline:3px solid #9a5d19;outline-offset:2px}
@media(min-width:37.5rem){.tablet .panels{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(min-width:48rem){.auto .panels{grid-template-columns:repeat(2,minmax(0,1fr))}}
.change-table{border-collapse:collapse;width:100%;background:#fff}
.change-table th,.change-table td{border:1px solid #ccd7cf;padding:.55rem;text-align:left;vertical-align:top}
"""


def diagnostics(config_path, *, runtime=None, startup_error=""):
    """Read-only mobile HTTPS diagnostics; never weakens TLS or edits configuration."""
    result = {
        "service": {"status": "warning", "message": "Mobil HTTPS hizmeti henüz başlatılmadı."},
        "network": {"status": "warning", "message": "Yerel ağ ve güvenlik duvarı erişimi burada sınanmıyor."},
        "address": {"status": "warning", "message": "Yayımlanmış mobil adres doğrulanamadı."},
        "certificate": {"status": "warning", "message": "Sertifika ve anahtar henüz doğrulanmadı."},
        "addresses": [],
    }
    path = Path(config_path)
    if not path.is_file():
        result["service"] = {"status": "info", "message": "Mobil HTTPS kapalı; mobil-https.json ayar dosyası yok."}
        result["network"] = {"status": "info", "message": "Hizmet kapalı olduğu için yerel ağ denetlenmedi."}
        result["address"] = {"status": "info", "message": "Yayımlanmış HTTPS adresi yok."}
        result["certificate"] = {"status": "info", "message": "Hizmet kapalı; sertifika dosyası aranmadı."}
        return result
    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        result["service"] = {"status": "error", "message": "Mobil HTTPS ayar dosyası okunamadı."}
        for key in ("network", "address", "certificate"):
            result[key] = {"status": "warning", "message": "Ayarlar okunamadığı için bu bölüm doğrulanamadı."}
        return result
    try:
        validate_config(config)
    except ValueError:
        result["service"] = {"status": "error", "message": "Mobil HTTPS ayar alanları geçersiz."}
        for key in ("network", "address", "certificate"):
            result[key] = {"status": "warning", "message": "Ayar biçimi düzeltilmeden doğrulanamadı."}
        return result

    bind, port, origin = config["bind"], config["port"], config["origin"]
    if not isinstance(config["certificate"], str) or not isinstance(config["key"], str):
        result["service"] = {"status": "error", "message": "Sertifika ve anahtar dosyası adları geçersiz."}
        result["certificate"] = {"status": "error", "message": "Sertifika ve anahtar dosyası adları geçersiz."}
        return result
    certificate_path, key_path = path.parent / str(config["certificate"]), path.parent / str(config["key"])
    try:
        parsed = urlsplit(origin) if isinstance(origin, str) else None
        parsed_port = parsed.port if parsed else None
    except ValueError:
        parsed, parsed_port = None, None
    address_ok = bool(parsed and parsed.scheme == "https" and parsed.hostname and not parsed.username
                     and not parsed.path and not parsed.query and not parsed.fragment
                     and type(port) is int and 1 <= port <= 65535
                     and (parsed_port or 443) == port and parsed.netloc == parsed.netloc.lower())
    if address_ok:
        result["address"] = {"status": "ok", "message": f"HTTPS adresi ve port eşleşiyor: {origin}"}
    else:
        result["address"] = {"status": "error", "message": "Adres https:// biçiminde olmalı ve port ayarıyla eşleşmeli."}

    try:
        import workspace_tools
        addresses = workspace_tools.local_addresses()
        result["addresses"] = addresses
        bind_ok = isinstance(bind, str) and bool(bind)
        if bind_ok:
            try:
                ipaddress.ip_address(bind)
            except ValueError:
                socket.getaddrinfo(bind, port if type(port) is int else 443)
        result["network"] = {
            "status": "warning" if bind_ok else "error",
            "message": ("Windows güvenlik duvarı, Wi-Fi istemci yalıtımı ve yönlendirici kuralları ayrı doğrulanmalıdır. "
                        "Güvenliği kapatmayın; telefonun aynı güvenilir ağa bağlı olduğunu ve yayımlanan adresi kullanabildiğini kontrol edin.")
            if bind_ok else "Bağlanma adresi geçersiz.",
        }
    except (OSError, ValueError, TypeError):
        result["network"] = {
            "status": "error",
            "message": "Bağlanma adresi çözümlenemedi. Windows ağ bağdaştırıcısını ve seçilen adresi kontrol edin.",
        }

    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(certificate_path, key_path)
        certificate = x509.load_pem_x509_certificate(certificate_path.read_bytes())
        now = datetime.now(timezone.utc)
        if not certificate.not_valid_before_utc <= now <= certificate.not_valid_after_utc:
            raise ValueError("Sertifika geçerli tarih aralığında değil.")
        hostname = parsed.hostname if parsed else ""
        names = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        try:
            ip = ipaddress.ip_address(hostname)
            matched = ip in names.get_values_for_type(x509.IPAddress)
        except ValueError:
            dns_names = names.get_values_for_type(x509.DNSName)
            common_names = certificate.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
            candidates = dns_names or [item.value for item in common_names]
            matched = any(
                hostname == candidate or (
                    candidate.startswith("*.") and hostname.endswith(candidate[1:])
                    and hostname.count(".") == candidate.count(".")
                ) for candidate in candidates
            )
        if not matched:
            raise ValueError("Sertifika adı HTTPS adresiyle eşleşmiyor.")
        result["certificate"] = {
            "status": "ok",
            "message": f"Sertifika/anahtar eşleşiyor; geçerlilik {certificate.not_valid_after_utc.date().isoformat()} tarihine kadar. "
                       "Telefonun sertifika yetkilisine güvenmesi ayrıca gerekir.",
        }
    except (OSError, ValueError, ssl.SSLError, x509.ExtensionNotFound):
        result["certificate"] = {
            "status": "error",
            "message": "Sertifika süresi, adres adı veya özel anahtar doğrulanamadı; yeni geçerli sertifika/anahtar eşleştirin.",
        }

    if runtime is not None:
        result["service"] = {"status": "ok", "message": "Mobil HTTPS hizmeti çalışıyor."}
    elif startup_error:
        result["service"] = {"status": "error", "message": "Mobil HTTPS başlatılamadı; ayrıntılı neden yukarıdaki bölümlerde."}
    else:
        result["service"] = {"status": "warning", "message": "Ayarlar bulundu; hizmet uygulama başlangıcında etkinleştirilecek."}
    return result


def _panel(title, content):
    return f'<section class="panel"><h2>{escape(title)}</h2>{content}</section>'


def _page(content, mode, message="", nonce="", manager_only=False, workspace=False):
    client_query = "&client=manager" if manager_only else ""
    title = "Vardiya Yönetici" if manager_only else "Vardiya Mobil"
    subtitle = "Yönetici portalı · HTTPS" if manager_only else "Merkezi kayıt · HTTPS"
    nav = "".join(f'<a href="/?mode={key}{client_query}"{" aria-current=true" if key == mode else ""}>{label}</a>'
                  for key, label in _MODES.items())
    if manager_only:
        nav = ""
    status = f'<p class="status" role="status">{escape(message)}</p>' if message else ""
    monitor = (f"""<script nonce="{escape(nonce, quote=True)}">
      const sessionTimer=setInterval(async()=>{{
        try {{
          const response=await fetch("/session",{{cache:"no-store",credentials:"same-origin"}});
          if(!response.ok) {{
            clearInterval(sessionTimer);
            document.body.replaceChildren();
            const notice=document.createElement("p");
            notice.setAttribute("role","alert");
            notice.textContent="Oturum veya personel bağlantısı iptal edildi. Yeniden giriş yapın.";
            document.body.append(notice);
          }}
        }} catch {{
          clearInterval(sessionTimer);
          document.body.replaceChildren();
          const notice=document.createElement("p");
          notice.setAttribute("role","alert");
          notice.textContent="Güvenli bağlantı doğrulanamadı. Oturum içeriği kapatıldı.";
          document.body.append(notice);
        }}
      }},5000);
    </script>""" if nonce else "")
    return f"""<!doctype html><html lang="tr"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title><meta name="vardiya-manager-protocol" content="2"><style>{_STYLE}{mobile_manager.STYLE if manager_only else ""}</style><body class="{mode}{" manager" if manager_only else ""}{" workspace" if workspace else ""}">
<header><h1>{title}</h1><p>{subtitle}</p></header>
<main><nav aria-label="Ekran düzeni">{nav}</nav>{status}<div class="panels">{content}</div></main>{monitor}</body></html>"""


def _form(action, mode, contents, *, csrf="", client=""):
    hidden = f'<input type="hidden" name="csrf" value="{escape(csrf)}">' if csrf else ""
    client_query = "&client=manager" if client == "manager" else ""
    return f'<form method="post" action="/{action}?mode={mode}{client_query}">{hidden}{contents}</form>'


def _login(mode, manager_only=False):
    admin = _panel("Yönetici girişi", _form("admin-login", mode,
        '<label>Kullanıcı adı<input name="username" maxlength="80" required autocomplete="username"></label>'
        '<label>Parola<input type="password" name="password" maxlength="160" required autocomplete="current-password"></label><button>Yönetici olarak aç</button>',
        client="manager" if manager_only else ""))
    if manager_only:
        return admin
    return _panel("Personel girişi", _form("employee-login", mode,
        '<label>Personel bağlantı kodu<input type="password" name="code" maxlength="43" required autocomplete="off"></label>'
        '<p>Windows uygulamasından verilen personel bağlantısının sonundaki kodu girin.</p><button>Programımı aç</button>')) + admin


def _employee(store, employee_id, mode, csrf, token, device_session_id):
    import open_shifts
    plans = store._setting("published_plans", {})
    shifts = []
    for period in sorted(plans, reverse=True)[:12]:
        for row in plans[period].get("entries", ()):
            if row["employee_id"] != employee_id:
                continue
            for day, shift in row.get("days", {}).items():
                if shift.get("kind") == "work":
                    shifts.append((day, f'{shift["start"]}–{shift["end"]} · {row["section"]}'))
                elif shift.get("kind") == "weekly_off":
                    shifts.append((day, "Hafta tatili"))
    rows = "".join(f'<li><time>{escape(day)}</time> · {escape(label)}</li>' for day, label in sorted(shifts)[:370])
    changes = access_services._employee_plan_changes(plans, employee_id)
    change_rows = "".join(
        f'<tr><td>{escape(item["date"])}</td><td>{escape(item["section"])}</td>'
        f'<td>{escape(item["before"] or "Yeni vardiya")}</td>'
        f'<td>{escape(item["after"] or "Kaldırıldı")}</td></tr>'
        for item in changes[:80]
    )
    rendered_change_rows = change_rows or '<tr><td colspan="4">Yayımlanmış değişiklik yok.</td></tr>'
    receipts = {row["month"]: row for row in store.connection.execute(
        "SELECT month,revision FROM portal_plan_views WHERE token_hash=? AND confirmed=1",
        (access_services._token_hash(token),),
    )}
    confirmations = []
    for period in sorted(plans, reverse=True)[:12]:
        plan = plans[period]
        if not isinstance(plan, dict) or not any(
            isinstance(row, dict) and row.get("employee_id") == employee_id
            for row in plan.get("entries", ())
        ):
            continue
        revision = plan.get("source_revision")
        if not isinstance(revision, str) or not revision:
            continue
        receipt = receipts.get(period)
        if receipt and receipt["revision"] == revision:
            confirmations.append(f'<p role="status">{escape(period)} yayınının bu sürümünü okudunuz.</p>')
        else:
            confirmations.append(_form("plan-read", mode,
                f'<input type="hidden" name="month" value="{escape(period)}">'
                f'<input type="hidden" name="revision" value="{escape(revision)}">'
                '<button>Bu yayın sürümünü okudum</button>', csrf=csrf))
    history = store.connection.execute(
        "SELECT kind,start_date,end_date,status FROM portal_requests WHERE employee_id=? ORDER BY id DESC LIMIT 50",
        (employee_id,)).fetchall()
    labels = {"leave": "İzin", "swap": "Takas", "availability": "Uygunluk", "preference": "Vardiya tercihi",
              "pending": "Bekliyor", "accepted": "İşlem bekliyor", "rejected": "Reddedildi"}
    requests = "".join(f'<li>{labels[row[0]]} · {escape(row[1])}–{escape(row[2])} · {labels[row[3]]}</li>' for row in history)
    now = access_services._now()
    device_sessions = store.connection.execute(
        "SELECT s.session_id,s.created_at,s.last_seen_at,s.expires_at,s.revoked_at,"
        "CASE WHEN s.revoked_at IS NULL AND s.expires_at>? AND e.active=1 "
        "AND t.revoked_at IS NULL AND t.expires_at>? THEN 1 ELSE 0 END AS active "
        "FROM portal_device_sessions s JOIN employees e ON e.id=s.employee_id "
        "JOIN portal_tokens t ON t.token_hash=s.token_hash "
        "WHERE s.employee_id=? ORDER BY s.created_at DESC LIMIT 50",
        (now, now, employee_id),
    ).fetchall()
    session_rows = []
    for session in device_sessions:
        current = session["session_id"] == device_session_id
        status = "İptal edildi" if session["revoked_at"] else "Etkin" if session["active"] else "Süresi doldu"
        created = datetime.fromtimestamp(session["created_at"]).strftime("%d.%m.%Y %H:%M")
        seen = datetime.fromtimestamp(session["last_seen_at"]).strftime("%d.%m.%Y %H:%M")
        revoke = ""
        if session["active"] and not current:
            revoke = _form("device-session-revoke", mode,
                f'<input type="hidden" name="session_id" value="{escape(session["session_id"])}">'
                '<button>Oturumu kapat</button>', csrf=csrf)
        session_rows.append(
            f'<li><strong>{"Bu oturum" if current else "Diğer oturum"}</strong> · {status}'
            f'<p>Giriş: {created} · Son etkinlik: {seen}</p>{revoke}</li>'
        )
    swaps = []
    for item in operations.mutual_swaps(store, employee_id=employee_id):
        if item["status"] != "pending":
            continue
        index = item["employees"].index(employee_id)
        old, new = (item["pair"][i]["shift"] for i in (index, 1 - index))
        summary = escape(f"{item['date']} · {old['start']}–{old['end']} → {new['start']}–{new['end']}")
        accepted = employee_id in item["accepted"]
        response = ('<p>Yanıtınız kaydedildi.</p>' if accepted else '<button name="decision" value="accept">Kabul et</button>')
        response += '<button name="decision" value="decline">Reddet / kabulü geri çek</button>'
        swaps.append(f'<li>{summary}' + _form("swap-response", mode,
            f'<input type="hidden" name="id" value="{escape(item["id"])}">{response}', csrf=csrf) + '</li>')
    request_form = _form("request", mode,
        '<label>Tür<select name="kind"><option value="leave">İzin</option><option value="swap">Takas</option>'
        '<option value="availability">Uygunluk</option><option value="preference">Vardiya tercihi</option></select></label>'
        '<label>Başlangıç<input type="date" name="start_date" required></label>'
        '<label>Bitiş<input type="date" name="end_date" required></label>'
        + access_services.availability_calendar_fields()
        + '<label>Açıklama<textarea name="details" maxlength="300"></textarea></label><button>Talebi gönder</button>',
        csrf=csrf)
    return _panel("Yayımlanan programım", f'<ul>{rows or "<li>Yayımlanan vardiya yok.</li>"}</ul>') + _panel(
        "Programımdaki son değişiklikler",
        f'<p>Eski ve yeni yayınlanan vardiya bilgisi.</p>'
        '<table class="change-table"><thead><tr><th>Tarih</th><th>Bölüm</th>'
        '<th>Önceki vardiya</th><th>Yeni yayınlanan vardiya</th></tr></thead><tbody>'
        f'{rendered_change_rows}'
        '</tbody></table><h3>Yayın sürümü onayı</h3>'
        f'<p>Her yeni yayın sürümü için ayrı okuma onayı gerekir.</p>{"".join(confirmations)}') + _panel(
        "Dönemlik puantaj incelemem",
        '<p>Çalışma saati plandan hesaplanır; gerçek giriş-çıkış ölçümü değildir. Teyit veya itiraz puantajı değiştirmez; son karar yöneticinindir.</p>' +
        access_services.period_review_markup(store, employee_id,
            lambda fields: _form("period-review", mode, fields, csrf=csrf))) + _panel(
        "Taleplerim", '<p>' + escape(access_services.preference_windows_message(store)) + '</p>'
        '<p>Vardiya tercihi esnek bir istektir, zorunlu uygunluk veya izin değildir. Kabul edilen talepler ayrıca işlenir; plan otomatik değişmez. Sağlık veya ücret bilgisi yazmayın.</p>' + request_form + f'<ul>{requests or "<li>Henüz talep yok.</li>"}</ul><h3>Karşılıklı takas</h3>'
        f'<ul>{"".join(swaps) or "<li>Bekleyen takas yok.</li>"}</ul>') + _panel(
        "Açık vardiyalar", open_shifts.employee_markup(
            store, employee_id, lambda fields: _form("open-shift-response", mode, fields, csrf=csrf))) + _panel(
        "Cihaz oturumlarım",
        '<p>Son 50 girişiniz listelenir. Bu oturum açık kalır; diğer etkin oturumları tek tek kapatabilirsiniz.</p>'
        f'<ul>{"".join(session_rows) or "<li>Mobil oturum bulunamadı.</li>"}</ul>')


def _manager(store, mode, csrf, selected_day, client=""):
    import attendance_period_reviews
    import open_shifts

    pending_reviews = [
        (publication, person)
        for publication in reversed(attendance_period_reviews.publications(store))
        for person in publication["people"]
        if person["response"] is not None and person["decision"] is None
    ]
    review_items = []
    for publication, person in pending_reviews[:50]:
        response = person["response"]
        label = "Teyit" if response["kind"] == "confirm" else "İtiraz"
        detail = escape(response["reason"]) if response["reason"] else "Gerekçe yok"
        fields = (
            f'<input type="hidden" name="id" value="{escape(publication["id"], quote=True)}">'
            f'<input type="hidden" name="employee_id" value="{person["id"]}">'
            '<label>Karar açıklaması<textarea name="note" minlength="3" maxlength="500" required></textarea></label>'
            '<button name="kind" value="accepted">Yanıtı kabul et</button>'
            '<button name="kind" value="rejected">Yanıtı reddet</button>'
        )
        review_items.append(
            f'<li><strong>{escape(person["name"])} · {escape(publication["month"])} · {label}</strong>'
            f'<p>{detail}</p><p>Planda hesaplanan çalışma: {person["planned_hours"]} saat · '
            f'Puantaj mesaisi: {person["overtime_hours"]} saat</p>'
            + (_form("period-decision", mode, fields, csrf=csrf, client=client)
               if 1 <= person["id"] < 2**53
               else '<p>Personel kimliği güvenle okunamadığı için karar verilemez.</p>') + '</li>'
        )
    review_limit = (f'<p>Bekleyen {len(pending_reviews)} yanıttan ilk 50 tanesi gösteriliyor.</p>'
                    if len(pending_reviews) > 50 else "")
    rows = store.connection.execute(
        "SELECT r.id,r.kind,r.start_date,r.end_date,r.details,r.created_at,e.name FROM portal_requests r "
        "JOIN employees e ON e.id=r.employee_id WHERE r.status='pending' ORDER BY r.id DESC LIMIT 50").fetchall()
    requests = []
    labels = {"leave": "İzin", "swap": "Takas", "availability": "Uygunluk", "preference": "Vardiya tercihi"}
    windows = access_services.preference_windows(store)
    for row in rows:
        classification = access_services.preference_classification(
            windows, row["kind"], row["start_date"], row["end_date"], row["created_at"], row["id"])
        suffix = " · Son tarih sonrası değişiklik talebi" if classification == "late" else ""
        description = escape(f"{row['name']} · {labels[row['kind']]} · {row['start_date']}–{row['end_date']}{suffix}")
        review = _form("review", mode, f'<input type="hidden" name="id" value="{row["id"]}">'
                       '<button name="decision" value="accepted">Kabul et</button>'
                       '<button name="decision" value="rejected">Reddet</button>', csrf=csrf, client=client)
        requests.append(f'<li><strong>{description}</strong><p>{escape(row["details"])}</p>{review}</li>')
    month = selected_day[:7]
    saved = store.schedule_month(month)
    names = {person["id"]: person["name"] for person in store.people(active_only=True)}
    shifts = [row for row in saved["entries"] if row["employee_id"] in names
              and row["days"].get(selected_day, {}).get("kind") == "work"]
    client_field = '<input type="hidden" name="client" value="manager">' if client == "manager" else ""
    selector = (f'<form method="get" action="/"><input type="hidden" name="mode" value="{mode}">{client_field}'
                f'<label>Gün<input type="date" name="day" value="{escape(selected_day)}" required></label>'
                '<button>Günü göster</button></form>')
    entries = []
    for row in shifts:
        shift = row["days"][selected_day]
        title = escape(f'{names[row["employee_id"]]} · {row["section"]}')
        fields = "".join(f'<input type="hidden" name="{key}" value="{escape(value)}">' for key, value in
                         (("day", selected_day), ("row_id", row["row_id"]), ("revision", saved["revision"])))
        fields += (f'<label>Başlangıç<input type="time" name="start" value="{escape(shift["start"])}" required></label>'
                   f'<label>Bitiş (SS:DD)<input name="end" value="{escape(shift["end"])}" maxlength="5" required></label>'
                   '<button>Bu vardiyayı kaydet</button>')
        entries.append(f'<li><strong>{title}</strong>{_form("edit", mode, fields, csrf=csrf, client=client)}</li>')
    result = "".join(entries) or "<li>Düzenlenebilir kayıtlı çalışma vardiyası yok.</li>"
    offer_rows = []
    for offer in open_shifts.manager_offers(store, month):
        applicants = []
        for person in offer["applicants"]:
            reasons = "; ".join(person["reasons"])
            advisories = "; ".join(person["advisories"])
            decision = ""
            if offer["accepting"] and not reasons:
                fields = (
                    f'<input type="hidden" name="id" value="{escape(offer["id"], quote=True)}">'
                    f'<input type="hidden" name="employee_id" value="{person["employee_id"]}">'
                    f'<input type="hidden" name="revision" value="{escape(saved["revision"], quote=True)}">'
                    f'<input type="hidden" name="advisories" value="{escape(json.dumps(person["advisories"], ensure_ascii=False), quote=True)}">'
                    '<label><input type="checkbox" name="confirm" value="yes" required> '
                    'Kayıtlı çizelgeye atamayı onaylıyorum; yayın ayrıca yapılır.</label><button>Bu kişiyi ata</button>'
                )
                decision = _form("open-shift-approve", mode, fields, csrf=csrf, client=client)
            applicants.append(
                f'<li><strong>{escape(person["name"])}</strong>'
                f'{escape(" · Atandı") if offer["selected"] == person["employee_id"] else ""}'
                f'{f"<p>Engeller: {escape(reasons)}</p>" if reasons else ""}'
                f'{f"<p>Uyarılar: {escape(advisories)}</p>" if advisories else ""}{decision}</li>'
            )
        status = {"open": "Açık", "approved": "Atandı", "cancelled": "İptal edildi",
                  "expired": "Vardiya başladı", "locked": "Dönem kilitli"}[offer["display_status"]]
        cancel = (_form("open-shift-cancel", mode,
                        f'<input type="hidden" name="id" value="{escape(offer["id"], quote=True)}">'
                        '<button>Açık vardiyayı iptal et</button>', csrf=csrf, client=client)
                  if offer["status"] == "open" else "")
        title = escape(f'{offer["date"]} · {offer["section"]} · {offer["start"]}–{offer["end"]} · {status}')
        offer_rows.append(f'<li><strong>{title}</strong><ul>{"".join(applicants) or "<li>Gönüllü yok.</li>"}</ul>{cancel}</li>')
    sections = "".join(f'<option value="{escape(section, quote=True)}">{escape(section)}</option>'
                       for section in scheduling.section_names())
    create_fields = (f'<label>Gün<input type="date" name="date" value="{escape(selected_day, quote=True)}" required></label>'
                     f'<label>Bölüm<select name="section">{sections}</select></label>'
                     '<label>Başlangıç<input type="time" name="start" required></label>'
                     '<label>Bitiş<input type="time" name="end" required></label>'
                     '<button>Açık vardiya oluştur</button>')
    open_shift_panel = (
        '<p>Seçilen günün ayındaki açık vardiyalar gösterilir. Başvuru planı değiştirmez; '
        'atama kayıtlı planı değiştirir, personel görünümü için ayrıca yayın gerekir. '
        'Kayıtlı kontroller eksik veri veya hukuki uygunluğu doğrulamaz.</p>' +
        _form("open-shift-create", mode, create_fields, csrf=csrf, client=client) +
        f'<ul>{"".join(offer_rows) or "<li>Bu ay açık vardiya yok.</li>"}</ul>'
    )
    return _panel("Puantaj teyidi yanıtları",
                  '<p>Karar puantajı değiştirmez; çalışma saati plandan hesaplanır.</p>' + review_limit +
                  f'<ul>{"".join(review_items) or "<li>Bekleyen yanıt yok.</li>"}</ul>') + _panel(
        "Bekleyen talepler", '<p>Kabul, talebi işleme hazırlar; vardiyaya izin yazmaz.</p>'
                  f'<ul>{"".join(requests) or "<li>Bekleyen talep yok.</li>"}</ul>') + _panel(
        "Tek gün düzenle", selector + '<p>Yalnız kayıtlı çalışma saatleri değişir. Personel görünümü için Windows’tan yeniden yayımlayın.</p>'
        f'<ul>{result}</ul>') + _panel("Açık vardiyalar", open_shift_panel)


def _edit_day(store, fields, authorize, *, cell=False):
    expected = {"day", "row_id", "revision", "start", "end"}
    if cell:
        expected |= {"kind", "custom_code"}
    if set(fields) != expected or not re.fullmatch(r"[a-f0-9]{32}", fields["revision"]):
        raise ValueError("Gün düzenleme isteği geçersiz.")
    day = date.fromisoformat(fields["day"]).isoformat()
    month = scheduling.validate_month(day[:7])

    def prepare():
        authorize()
        current = store.schedule_month(month)["entries"]
        entries = operations._shift_copy(current)
        row = next((row for row in entries if row["row_id"] == fields["row_id"]), None)
        shift = row["days"].get(day) if row else None
        if (not row or row["employee_id"] not in {person["id"] for person in store.people(active_only=True)}
                or (not cell and (not shift or shift.get("kind") != "work"))):
            raise ValueError("Bu gün için düzenlenebilir çalışma vardiyası bulunamadı.")
        shift = shift or {}
        old_end = (scheduling._time_interval(day, shift["start"], shift["end"])[1]
                   if shift.get("kind") == "work" else datetime.fromisoformat(day))
        kind = fields["kind"] if cell else "work"
        changed = shift.copy() if kind == shift.get("kind") else {}
        changed["kind"] = kind
        for key in ("fill_color", "note"):
            if key in shift:
                changed[key] = shift[key]
        if kind == "work":
            changed.update(start=fields["start"], end=fields["end"])
        elif kind == "custom":
            changed["custom_code"] = fields["custom_code"]
        row["days"][day] = changed
        entries = scheduling.normalize_schedule_entries(month, entries, store.people())
        normalized = next(row for row in entries if row["row_id"] == fields["row_id"])["days"].get(day, {})
        new_end = (scheduling._time_interval(day, normalized["start"], normalized["end"])[1]
                   if normalized.get("kind") == "work" else datetime.fromisoformat(day))
        store.assert_date_range_unlocked(day, max(old_end, new_end).date().isoformat())
        neighbors = [entry for period in scheduling.adjacent_months(month) if period != month
                     for entry in store.schedule_month(period)["entries"]]
        names = {person["id"]: person["name"] for person in store.people()}
        controls.assert_no_new_overlaps(current + neighbors, entries + neighbors, names)
        prepared = linked_leave.prepare_schedule_save(store, month, entries)
        if prepared["entries"] != entries or any(
                item.get("date") == day and item.get("employee_id") == row["employee_id"]
                for item in prepared["conflicts"]):
            raise ValueError("Bağlı izin nedeniyle saat değişikliği kaydedilmedi.")
        return entries

    if not store._save_month("schedule_months", month, None, fields["revision"], "schedule.mobile_edit",
                             f"Mobil vardiya hücresi düzenlendi: {day}", prepare_payload=prepare, authorize=authorize):
        raise ValueError("Vardiya başka bir kullanıcı tarafından değiştirildi; güncel günü yeniden açın.")
    return day


def validate_config(config):
    fields = {"bind", "port", "origin", "certificate", "key"}
    if (not isinstance(config, dict) or set(config) not in (fields, fields | {"manager_only"})
            or type(config.get("manager_only", False)) is not bool):
        raise ValueError("Mobil HTTPS ayar alanları geçersiz.")


class MobileServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 12

    def __init__(self, address, data_path, origin, context, manager_only=False):
        super().__init__(address, MobileHandler, bind_and_activate=False)
        self.data_path = data_path
        self.tls = context
        self.origin = origin
        self.manager_only = manager_only
        self.sessions = {}
        self.guard = threading.Lock()
        self.capacity = threading.BoundedSemaphore(16)
        try:
            self.server_bind()
            self.server_activate()
        except OSError:
            self.server_close()
            raise

    def process_request(self, request, client_address):
        if not self.capacity.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.capacity.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            try:
                request.settimeout(8)
                secured = self.tls.wrap_socket(request, server_side=True)
            except OSError:
                self.shutdown_request(request)
                return
            super().process_request_thread(secured, client_address)
        finally:
            self.capacity.release()


class MobileHandler(BaseHTTPRequestHandler):
    def log_request(self, code="-", size="-"):
        pass

    def _send(self, status, body, cookie=None, csp_nonce="", location=None):
        content = body.encode("utf-8")
        self.send_response(status)
        csp = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        if csp_nonce:
            csp += f"; script-src 'nonce-{csp_nonce}'; connect-src 'self'"
        for name, value in (
            ("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(content))),
            ("Cache-Control", "no-store"), ("Referrer-Policy", "same-origin"), ("X-Content-Type-Options", "nosniff"),
            ("Content-Security-Policy", csp),
        ):
            self.send_header(name, value)
        if cookie is not None:
            ttl = 1800 if cookie else 0
            self.send_header("Set-Cookie", f"{_COOKIE}={cookie}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age={ttl}")
        if location is not None:
            self.send_header("Location", location)
        self.end_headers()
        self.wfile.write(content)

    def _excel(self, content, filename):
        self.send_response(200)
        for name, value in (
            ("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            ("Content-Disposition", f'attachment; filename="{filename}"'),
            ("Content-Length", str(len(content))), ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"), ("Content-Security-Policy", "default-src 'none'"),
        ):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(content)

    def _session(self, store):
        jar = SimpleCookie(self.headers.get("Cookie", ""))
        raw = jar[_COOKIE].value if _COOKIE in jar else ""
        with self.server.guard:
            record = self.server.sessions.get(raw)
        if not record or record["expires"] < time.monotonic():
            return raw, None
        if record["role"] == "employee":
            valid = access_services._valid_token(store.connection, record["credential"])
            device = access_services._valid_device_session(
                store.connection, raw, record["credential"], record["identity"],
            ) if valid and valid[0] == record["identity"] else None
            return (raw, record) if device else (raw, None)
        record_now = next((user for user in store._user_records() if user["username"] == record["identity"]), {})
        return (raw, record) if record_now.get("role") == "admin" and secrets.compare_digest(
            access.account_guard(record_now), record["credential"]) else (raw, None)

    def _login(self, store, path, fields):
        with store.connection:
            allowed = access_services._rate(store.connection, "mobile-login:" + self.client_address[0], 10, 300)
        if not allowed:
            raise ValueError("Çok fazla giriş denemesi. Birkaç dakika sonra tekrar deneyin.")
        if path == "/employee-login" and set(fields) == {"code"}:
            code = fields["code"].strip()
            person = access_services._valid_token(store.connection, code)
            if person:
                return "employee", person[0], code
        if path == "/admin-login" and set(fields) == {"username", "password"} \
                and len(fields["username"]) <= 80 and len(fields["password"]) <= 160:
            user, guard = store.authenticate_with_guard(fields["username"], fields["password"])
            if user and user["role"] == "admin" and isinstance(guard, str):
                record = next((row for row in store._user_records() if row["username"] == user["username"]), {})
                if record.get("role") == "admin" and secrets.compare_digest(access.account_guard(record), guard):
                    return "admin", user["username"], guard
        raise ValueError("Giriş bilgileri doğrulanamadı.")

    def _dispatch(self, write):
        parsed = urlsplit(self.path)
        routes = {"/employee-login", "/admin-login", "/logout", "/request", "/review", "/edit",
                  "/swap-response", "/plan-read", "/period-review", "/period-decision", "/open-shift-response",
                  "/open-shift-create", "/open-shift-cancel", "/open-shift-approve", "/device-session-revoke"}
        routes.update(mobile_manager.POST_PAGES)
        manager_page = parsed.path in mobile_manager.PAGES or parsed.path in mobile_manager.EXPORTS
        if self.headers.get("Host") != urlsplit(self.server.origin).netloc or parsed.netloc \
                or parsed.path not in (routes if write else {"/", "/session", "/plan-read", *mobile_manager.PAGES, *mobile_manager.EXPORTS}):
            self._send(404, "Sayfa bulunamadı.")
            return
        mode = "auto"
        manager_only = False
        try:
            query = parse_qs(parsed.query, max_num_fields=7)
            if any(len(values) != 1 for values in query.values()) or set(query) - {"mode", "client", "day", "month", "week", "kind", "revision"}:
                raise ValueError("Ekran seçimi geçersiz.")
            kind = query.get("kind", ["schedule"])[0]
            revision = query.get("revision", [""])[0]
            if kind not in ("schedule", "attendance") or not re.fullmatch(r"(?:[a-f0-9]{32})?", revision):
                raise ValueError("Arşiv veya şablon seçimi geçersiz.")
            mode = query.get("mode", ["auto"])[0]
            if mode not in _MODES:
                mode = "auto"
            client = query.get("client", [""])[0]
            if client not in ("", "manager"):
                raise ValueError("Mobil istemci türü geçersiz.")
            manager_only = self.server.manager_only or client == "manager"
            day = date.fromisoformat(query.get("day", [date.today().isoformat()])[0]).isoformat()
            month = scheduling.validate_month(query.get("month", [day[:7]])[0])
            if "month" in query and "day" not in query:
                day = month + "-01"
            week_value = query.get("week", ["0"])[0]
            if not re.fullmatch(r"[0-5]", week_value):
                raise ValueError("Hafta seçimi geçersiz.")
            week = int(week_value)
            template_page = parsed.path in {"/manager/templates", "/manager/template-print",
                                            "/manager/template-schedule.xlsx", "/manager/template-attendance.xlsx"}
            if not template_page and week >= len(scheduling.week_starts(month)):
                raise ValueError("Seçilen hafta bu ayda bulunmuyor.")
            with Store(self.server.data_path) as store:
                raw, record = self._session(store)
                clear_cookie = bool(manager_only and record and record["role"] != "admin")
                if manager_only and record and record["role"] != "admin":
                    with self.server.guard:
                        self.server.sessions.pop(raw, None)
                    record = None
                if record and record["role"] == "employee":
                    with store.connection:
                        access_services._record_portal_activity(store.connection, record["credential"])
                if not write and parsed.path == "/session":
                    self._send(204 if record else 401, "")
                    return
                if manager_page and (not record or record["role"] != "admin"):
                    self._send(403, _page(_login(mode, True), mode, "Bu ekran için yönetici girişi gerekir.",
                                          manager_only=True))
                    return
                message, cookie = "", "" if clear_cookie else None
                if write:
                    if self.headers.get("Origin") != self.server.origin or self.headers.get("Content-Type", "").split(";")[0] != "application/x-www-form-urlencoded":
                        self._send(403, "İstek doğrulanamadı.")
                        return
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= (8192 if parsed.path in {"/period-decision", "/manager/task-add"} else 2048):
                        self._send(413, "İstek çok büyük veya boş.")
                        return
                    pairs = parse_qs(self.rfile.read(length).decode("utf-8"), keep_blank_values=True,
                                     max_num_fields=20, strict_parsing=True)
                    if any(len(values) != 1 for values in pairs.values()):
                        raise ValueError("İstek alanları geçersiz.")
                    fields = {key: values[0] for key, values in pairs.items()}
                    if parsed.path in {"/employee-login", "/admin-login"}:
                        if manager_only and parsed.path != "/admin-login":
                            raise ValueError("Yönetici uygulamasında yalnızca yönetici girişi kullanılabilir.")
                        role, identity, credential = self._login(store, parsed.path, fields)
                        device_session_id = secrets.token_hex(12) if role == "employee" else None
                        record = {"role": role, "identity": identity, "credential": credential,
                                  "csrf": secrets.token_urlsafe(24), "expires": time.monotonic() + 1800,
                                  "client": "manager" if manager_only else "",
                                  "device_session_id": device_session_id}
                        cookie = secrets.token_urlsafe(32)
                        if role == "employee":
                            with store.connection:
                                access_services._record_device_session(
                                    store.connection, device_session_id, cookie, credential,
                                    identity, access_services._now() + 1800,
                                )
                        with self.server.guard:
                            self.server.sessions = {key: value for key, value in self.server.sessions.items()
                                                    if key != raw and value["expires"] >= time.monotonic()}
                            if len(self.server.sessions) >= 500:
                                raise ValueError("Oturum kapasitesine ulaşıldı.")
                            self.server.sessions[cookie] = record
                    elif not record or not secrets.compare_digest(fields.pop("csrf", "").encode(), record["csrf"].encode()):
                        self._send(403, "Oturum geçersiz. Yeniden giriş yapın.")
                        return
                    elif parsed.path == "/logout":
                        if record["role"] == "employee":
                            with store.connection:
                                store.connection.execute(
                                    "UPDATE portal_device_sessions SET revoked_at=? WHERE session_hash=? "
                                    "AND revoked_at IS NULL",
                                    (access_services._now(), access_services._token_hash(raw)),
                                )
                        with self.server.guard:
                            self.server.sessions.pop(raw, None)
                        record, cookie = None, ""
                    else:
                        message, selected = self._write(store, record, parsed.path, fields)
                        day = selected or day
                        month = selected[:7] if selected else month
                        if parsed.path in mobile_manager.POST_PAGES:
                            if parsed.path == "/manager/template-print":
                                kind, week = fields["kind"], int(fields["index"])
                            else:
                                week = min(week, len(scheduling.week_starts(month)) - 1)
                            with self.server.guard:
                                record["notice"] = message
                            location = mobile_manager.POST_PAGES[parsed.path] + "?" + urlencode(
                                {"mode": mode, "client": "manager", "month": month, "week": week, "kind": kind})
                            self._send(303, "", location=location)
                            return
                if not record:
                    content = _login(mode, manager_only)
                else:
                    manager_only = manager_only or record["role"] == "admin"
                    if record["role"] == "employee":
                        content = _employee(store, record["identity"], mode, record["csrf"], record["credential"],
                                            record["device_session_id"])
                    elif manager_page:
                        store.connection.execute("BEGIN")
                        if self._session(store)[1] is None:
                            raise ValueError("Yönetici oturumu artık geçerli değil.")
                        if parsed.path in mobile_manager.EXPORTS:
                            if parsed.path == mobile_manager.EXPORT:
                                data, filename = mobile_manager.attendance_excel(store, month)
                            else:
                                template_kind = "schedule" if parsed.path == "/manager/template-schedule.xlsx" else "attendance"
                                data, filename = mobile_manager.template_excel(store, template_kind, month, week)
                            store.connection.rollback()
                            self._excel(data, filename)
                            return
                        content = mobile_manager.render(store, parsed.path, month, week, record["csrf"], kind, revision)
                        store.connection.rollback()
                    else:
                        content = mobile_manager.navigation(month) + _manager(
                            store, mode, record["csrf"], day, "manager")
                    with self.server.guard:
                        message = message or record.pop("notice", "")
                    content += _form("logout", mode, "<button>Oturumu kapat</button>", csrf=record["csrf"],
                                     client="manager" if manager_only else "")
                nonce = secrets.token_urlsafe(18) if record else ""
                self._send(200, _page(content, mode, message, nonce, manager_only, manager_page), cookie, nonce)
        except (ValueError, UnicodeError) as exc:
            self._send(400, _page(_panel("İşlem yapılmadı", '<p><a href="/">Güncel ekrana dön</a></p>'), mode,
                                  str(exc), manager_only=manager_only))
        except sqlite3.IntegrityError:
            self._send(409, _page(_panel("Kayıt değişmedi", '<p><a href="/">Güncel ekrana dön</a></p>'), mode,
                                  "Vardiya korumalı veya kayıt eş zamanlı değişti."))
        except (OSError, sqlite3.OperationalError):
            logging.getLogger(__name__).exception("Mobil depolama işlemi tamamlanamadı")
            self._send(503, _page(_panel("İşlem sonucu doğrulanamadı",
                                        '<p>İşlemi tekrarlamadan önce güncel kaydı kontrol edin.</p>'),
                                  mode, "Depolama, yedek veya veri bağlantısı hatası. Yöneticiye başvurun.",
                                  manager_only=manager_only))

    def _write(self, store, record, path, fields):
        if record["role"] == "employee" and path in ("/request", "/swap-response", "/plan-read", "/period-review",
                                                     "/open-shift-response", "/device-session-revoke"):
            if path in ("/request", "/open-shift-response", "/period-review"):
                access_services._begin_portal_change(store, record["credential"], record["identity"])
            else:
                store.connection.execute("BEGIN IMMEDIATE")
            with store.connection:
                valid = access_services._valid_token(store.connection, record["credential"])
                if not valid or valid[0] != record["identity"]:
                    raise ValueError("Personel bağlantısı artık geçerli değil.")
                if path == "/device-session-revoke":
                    if set(fields) != {"session_id"} or not re.fullmatch(r"[a-f0-9]{24}", fields["session_id"]) \
                            or fields["session_id"] == record.get("device_session_id"):
                        raise ValueError("Yalnızca başka bir etkin cihaz oturumunu seçin.")
                    now = access_services._now()
                    changed = store.connection.execute(
                        "UPDATE portal_device_sessions SET revoked_at=? "
                        "WHERE session_id=? AND employee_id=? AND revoked_at IS NULL AND expires_at>?",
                        (now, fields["session_id"], record["identity"], now),
                    ).rowcount
                    if not changed:
                        raise ValueError("Etkin cihaz oturumu bu personel için bulunamadı.")
                    store.actor = f"Personel portalı #{record['identity']}"
                    store.record_change("access.portal.device_self_revoke", "Personel kendi cihaz oturumunu kapattı")
                    return "Seçilen cihaz oturumu kapatıldı.", None
                if path == "/plan-read":
                    if set(fields) != {"month", "revision"}:
                        raise ValueError("Yayın onayı geçersiz.")
                    if not access_services._rate(
                        store.connection, "mobile-read:" + access_services._token_hash(record["credential"]),
                        120, 86400,
                    ):
                        raise ValueError("Okuma onayı sınırına ulaşıldı.")
                    if not access_services._confirm_plan_read(
                        store, record["credential"], record["identity"],
                        fields["month"], fields["revision"], store._setting("published_plans", {}),
                    ):
                        raise ValueError("Yayın sürümü değişti; güncel programı yeniden açın.")
                    return "Yayın sürümü okundu olarak kaydedildi.", None
                if not access_services._rate(store.connection, "mobile-post:" + str(record["identity"]), 30, 86400):
                    raise ValueError("Günlük talep sınırına ulaşıldı.")
                if path == "/period-review":
                    import attendance_period_reviews
                    store.actor = f"Personel portalı #{record['identity']}"
                    attendance_period_reviews.respond(self, store, record["identity"], fields)
                    access_services._notify(store, access_services._recipients(store, "portal.review"), "request",
                                            "Yeni dönemlik puantaj yanıtı yönetici incelemesini bekliyor.")
                    return "Puantaj yanıtınız kaydedildi.", None
                if path == "/swap-response":
                    if set(fields) != {"id", "decision"} or not re.fullmatch(r"[a-f0-9]{24}", fields["id"]):
                        raise ValueError("Takas yanıtı geçersiz.")
                    operations.respond_mutual_swap(store, record["identity"], fields["id"], fields["decision"])
                    return "Takas yanıtınız kaydedildi.", None
                if path == "/open-shift-response":
                    import open_shifts
                    if set(fields) != {"id", "decision"}:
                        raise ValueError("Açık vardiya başvurusu geçersiz.")
                    store.actor = f"Personel portalı #{record['identity']}"
                    open_shifts.respond(store, record["identity"], fields["id"], fields["decision"])
                    access_services._notify(store, access_services._recipients(store, "portal.review"), "request",
                                            "Açık vardiya başvurusu güncellendi.")
                    return "Açık vardiya yanıtınız kaydedildi.", None
                classification = access_services.submit_portal_request(store, record["identity"], fields)
                access_services._notify(store, access_services._recipients(store, "portal.review"), "request",
                                        "Yeni mobil personel talebi incelenmeyi bekliyor.")
            message = ("Toplama süresi doldu; değişiklik talebiniz yönetici incelemesine gönderildi."
                       if classification == "late" else "Talebiniz kaydedildi.")
            return message, None
        if record["role"] == "admin" and path in {"/review", "/edit", "/period-decision",
                                                "/open-shift-create", "/open-shift-cancel", "/open-shift-approve",
                                                *mobile_manager.POST_PAGES}:
            store.actor = record["identity"]
            def authorize():
                user = next((user for user in store._user_records() if user["username"] == store.actor), {})
                if user.get("role") != "admin" or not secrets.compare_digest(
                    access.account_guard(user), record["credential"]
                ):
                    raise ValueError("Yönetici oturumu artık geçerli değil.")
            if path == "/edit":
                return "Vardiya kaydedildi.", _edit_day(store, fields, authorize)
            if path == "/manager/schedule-cell":
                return "Vardiya kaydedildi; planı ayrıca yayımlayın.", _edit_day(store, fields, authorize, cell=True)
            if path in mobile_manager.POST_PAGES:
                return mobile_manager.write(store, path, fields, authorize)
            if path in ("/open-shift-create", "/open-shift-cancel", "/open-shift-approve"):
                import open_shifts
                if path == "/open-shift-create":
                    item = open_shifts.create(store, fields, authorize)
                    return "Açık vardiya oluşturuldu.", item["date"]
                if path == "/open-shift-cancel":
                    if set(fields) != {"id"}:
                        raise ValueError("Açık vardiya iptali geçersiz.")
                    item = open_shifts._find(open_shifts._offers(store), fields["id"])
                    open_shifts.cancel(store, fields["id"], authorize)
                    return "Açık vardiya iptal edildi.", item["date"]
                if (set(fields) != {"id", "employee_id", "revision", "advisories", "confirm"}
                        or not re.fullmatch(r"[0-9]{1,18}", fields["employee_id"])
                        or not re.fullmatch(r"(?:[a-f0-9]{32})?", fields["revision"])
                        or fields["confirm"] != "yes"):
                    raise ValueError("Açık vardiya onayı geçersiz.")
                try:
                    advisories = json.loads(fields["advisories"])
                except (ValueError, TypeError):
                    raise ValueError("Açık vardiya uyarıları geçersiz; listeyi yenileyin.") from None
                item = open_shifts._find(open_shifts._offers(store), fields["id"])
                open_shifts.approve(store, fields["id"], int(fields["employee_id"]),
                                    fields["revision"], advisories, authorize)
                return "Vardiya kaydedildi; planı ayrıca yayımlayın.", item["date"]
            if path == "/period-decision":
                import attendance_period_reviews
                if (set(fields) != {"id", "employee_id", "kind", "note"}
                        or not re.fullmatch(r"[0-9]{1,18}", fields["employee_id"])):
                    raise ValueError("Puantaj teyit kararı geçersiz.")
                payload = {**fields, "employee_id": int(fields["employee_id"])}
                authorize()
                access_services._backup_portal_change(store)
                store.connection.execute("BEGIN IMMEDIATE")
                with store.connection:
                    authorize()
                    attendance_period_reviews.decide(store, payload)
                return "Puantaj yanıtı kararı kaydedildi; puantaj değiştirilmedi.", None
            if set(fields) != {"id", "decision"} or not re.fullmatch(r"[0-9]{1,18}", fields["id"]) \
                    or fields["decision"] not in ("accepted", "rejected"):
                raise ValueError("Talep kararı geçersiz.")
            authorize()
            access_services._backup_portal_change(store)
            store.connection.execute("BEGIN IMMEDIATE")
            with store.connection:
                authorize()
                changed = store.connection.execute(
                    "UPDATE portal_requests SET status=?,reviewed_at=?,reviewer=? WHERE id=? AND status='pending'",
                    (fields["decision"], access_services._now(), record["identity"], int(fields["id"]))).rowcount
                if not changed:
                    raise ValueError("Talep bulunamadı veya daha önce incelendi.")
                store.record_change("access.portal.review", f"Mobil talep incelendi: {fields['id']}",
                                    {"request_id": str(int(fields["id"])), "decision": fields["decision"], "previous_status": "pending",
                                     "status": fields["decision"]})
            return "Talep kararı kaydedildi.", None
        raise ValueError("Bu işlem için yetkiniz yok.")

    def do_GET(self):
        self._dispatch(False)

    def do_POST(self):
        self._dispatch(True)


def start(data_path, host, port, origin, certificate, key, manager_only=False):
    if type(manager_only) is not bool:
        raise ValueError("Yönetici erişim ayarı geçersiz.")
    parsed = urlsplit(origin)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.path or parsed.query or parsed.fragment \
            or (parsed.port or 443) != port or parsed.netloc != parsed.netloc.lower():
        raise ValueError("Mobil HTTPS adresi ve portu geçersiz.")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certificate, key)
    server = MobileServer((host, port), data_path, origin, context, manager_only=manager_only)
    threading.Thread(target=server.serve_forever, daemon=True, name="vardiya-mobile-https").start()
    return server
