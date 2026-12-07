"use strict";

(() => {
  const e = escapeHtml;
  const call = (path, method, data) => request(path, { method, body: JSON.stringify(data) });
  const buttonStyle = "min-height:44px";
  function dialog(id, title, description) {
    const box = extrasDialog(id, title, description);
    box.querySelector(".extras-body").innerHTML = '<p role="status">Yükleniyor…</p>';
    showExtras(box);
    return box.querySelector(".extras-body");
  }
  function fail(body, error) {
    const status = body.querySelector("[data-error]") || body;
    status.textContent = error.message;
    status.setAttribute("role", "alert");
  }
  async function permissions() {
    const body = dialog("access-permissions", "Özel yetkiler", "Yetkileri yalnız yönetici değiştirir.");
    try {
      const data = await request("/api/access/permissions");
      const users = data.users.filter((item) => item.role === "operator");
      body.innerHTML = `<p data-error role="alert"></p>${users.length ? `
        <form><label>Kullanıcı <select name="username">${users.map(u => `<option value="${e(u.username)}">${e(u.username)}</option>`).join("")}</select></label>
        <fieldset><legend>Yetkiler</legend>${Object.entries(data.permissions).map(([id, label]) =>
    `<label class="extras-check" style="display:block;min-height:44px"><input type="checkbox" name="permission" value="${e(id)}"> ${e(label)}${data.sensitive.includes(id) ? " · hassas" : ""}</label>`).join("")}</fieldset>
        <section class="extras-note" data-permission-preview aria-live="polite"></section>
        <button class="button button-primary" style="${buttonStyle}">Yetkileri kaydet</button></form>` :
    "<p>Önce Kullanıcılar ve parolalar bölümünden özel yetkili kullanıcı oluşturun.</p>"}`;
      const form = body.querySelector("form");
      if (!form) return;
      const preview = form.querySelector("[data-permission-preview]");
      const renderPreview = () => {
        const selected = [...form.querySelectorAll('[name="permission"]:checked')].map((checkbox) => checkbox.value);
        const effects = { pages: [], fields: [], actions: [], outputs: [] };
        for (const permission of selected) for (const key of Object.keys(effects)) {
          for (const item of data.effects[permission][key]) if (!effects[key].includes(item)) effects[key].push(item);
        }
        const sections = [["Sayfalar", "pages"], ["Görebileceği alanlar", "fields"],
          ["Yapabileceği işlemler", "actions"], ["Alabileceği çıktılar", "outputs"]];
        preview.innerHTML = `<strong>Kaydetmeden önce örnek erişim</strong>${
          sections.map(([title, key]) => `<p><b>${title}:</b> ${effects[key].length
            ? effects[key].map(e).join(" · ") : "Bu seçimle yok"}</p>`).join("")}
          <p>Önizleme seçili yetkilerin etkisini gösterir; henüz uygulanmadı. Kaydetme sonrasında her istek sunucuda ayrıca denetlenir.</p>`;
      };
      const sync = () => {
        const user = users.find(u => u.username === form.username.value);
        form.querySelectorAll('[name="permission"]').forEach(c => { c.checked = user.permissions.includes(c.value); });
        renderPreview();
      };
      sync();
      form.username.addEventListener("change", sync);
      form.querySelectorAll('[name="permission"]').forEach((checkbox) =>
        checkbox.addEventListener("change", renderPreview));
      form.addEventListener("submit", async event => {
        event.preventDefault();
        const selected = [...form.querySelectorAll('[name="permission"]:checked')].map(c => c.value);
        const current = users.find(u => u.username === form.username.value);
        const sensitive = selected.filter(p => data.sensitive.includes(p) && !current.permissions.includes(p));
        if (sensitive.length && !confirm(`Hassas yetkiler verilsin mi?\n${sensitive.map(p => data.permissions[p]).join(", ")}`)) return;
        const submit = form.querySelector("button");
        submit.disabled = true;
        try {
          const result = await call("/api/access/permissions", "PUT",
            { username: form.username.value, permissions: selected, confirm_sensitive: !!sensitive.length });
          current.permissions = result.users.find(u => u.username === current.username).permissions;
          body.querySelector("[data-error]").textContent = "Yetkiler kaydedildi.";
        } catch (error) { fail(body, error); } finally { submit.disabled = false; }
      });
    } catch (error) { fail(body, error); }
  }

  async function links() {
    const body = dialog("access-links", "Personel bağlantıları", "Bağlantı yalnız seçili personele aittir. Güvenli bir kanaldan paylaşın.");
    try {
      const [data, deviceData, announcementData] = await Promise.all([
        request("/api/access/portal-links"), request("/api/access/device-sessions"),
        request("/api/access/announcements"),
      ]);
      body.innerHTML = `<p data-error role="alert"></p><form class="forms-fields">
        <label>Personel<select name="employee_id" required><option value="">Seçin</option>${extrasPeopleOptions("", true)}</select></label>
        <label>Geçerlilik (gün)<input name="days" type="number" min="1" max="90" value="7" required></label>
        <button class="button button-primary" style="${buttonStyle}">Bağlantı oluştur</button></form>
        <p data-result role="status"></p><p>Bağlantı yalnız oluşturulduğunda gösterilir; telefon hizmeti ayrıca açılmalıdır.
          Son etkinlik bağlantı bazında tutulur; aynı bağlantıyı kullanan cihazlar ayrı ayrı tanımlanmaz.
          Bir bağlantıyı iptal etmek yalnız o bağlantıyı kapatır; diğer bağlantılar etkilenmez.</p>
        <h3>Bağlantılar</h3><div data-list></div>`;
      const list = body.querySelector("[data-list]");
      body.insertAdjacentHTML("beforeend", `<h3>Cihaz oturumları</h3>
        <p>Her mobil HTTPS girişine ayrı oturum kimliği verilir. Bir oturumu kapatmak diğer cihazları ve personel bağlantılarını etkilemez.</p>
        <div data-device-sessions></div>`);
      body.insertAdjacentHTML("beforeend", `<h3>Personel duyuruları</h3>
        <form data-announcement-form class="forms-fields">
          <label>Hedef personel<select name="employee_id" required>
            <option value="">Seçin</option><option value="all">Tüm aktif personel</option>${extrasPeopleOptions("", true)}
          </select></label>
          <label>Başlık<input name="title" maxlength="100" required></label>
          <label>Duyuru metni<textarea name="message" maxlength="1000" rows="4" required></textarea></label>
          <label>Geçerlilik (gün)<input name="days" type="number" min="1" max="90" value="7" required></label>
          <button class="button button-primary" style="${buttonStyle}">Duyuruyu yayımla</button>
        </form>
        <p>Genel duyuru yalnız açıkça “Tüm aktif personel” seçildiğinde yayımlanır. Duyurular en çok 90 gün görünür; iptal edilen veya süresi dolan duyurular portalda gösterilmez.</p>
        <div data-announcements></div>`);
      const deviceList = body.querySelector("[data-device-sessions]");
      const announcementList = body.querySelector("[data-announcements]");
      const render = () => {
        list.innerHTML = data.links.length ? `<table class="extras-table"><thead><tr><th>Personel</th><th>Bitiş</th><th>Durum</th><th>Son etkinlik</th><th>Görülen plan sürümü</th><th></th></tr></thead><tbody>${data.links.map(link => {
          const versions = link.plan_versions || [];
          const activity = link.last_seen_at
            ? new Date(link.last_seen_at * 1000).toLocaleString("tr-TR") : "Henüz açılmadı";
          const versionText = versions.length ? versions.slice(0, 3).map((version) => {
            const viewed = version.viewed_revision
              ? `görülen ${e(version.viewed_revision.slice(0, 8))}` : "henüz açılmadı";
            return `${e(version.month)} · yayın ${e(version.published_revision.slice(0, 8))} · ${viewed}`;
          }).join("<br>") : "Yayımlanmış plan yok";
          return `<tr><td>${e(link.name)}</td><td>${new Date(link.expires_at * 1000).toLocaleDateString("tr-TR")}</td><td>${link.revoked_at ? "İptal" : link.expires_at * 1000 <= Date.now() ? "Süresi doldu" : "Etkin"}</td><td>${e(activity)}</td><td>${versionText}</td><td>${link.revoked_at ? "" : `<button class="button button-light" style="${buttonStyle}" data-revoke="${e(link.token_hash)}">İptal et</button>`}</td></tr>`;
        }).join("")}</tbody></table>` : "<p>Bağlantı yok.</p>";
      };
      const renderDevices = () => {
        deviceList.innerHTML = deviceData.sessions.length ? `<table class="extras-table"><thead><tr>
          <th>Personel</th><th>Cihaz oturumu</th><th>Oluşturuldu</th><th>Son etkinlik</th><th>Durum</th><th></th>
          </tr></thead><tbody>${deviceData.sessions.map(session => {
            const status = session.revoked_at ? "İptal" : session.active ? "Etkin" : "Süresi doldu";
            return `<tr><td>${e(session.name)}</td><td>${e(session.session_id)}</td>
              <td>${new Date(session.created_at * 1000).toLocaleString("tr-TR")}</td>
              <td>${new Date(session.last_seen_at * 1000).toLocaleString("tr-TR")}</td><td>${status}</td>
              <td>${session.active ? `<button class="button button-light" style="${buttonStyle}" data-device-revoke="${e(session.session_id)}">Oturumu kapat</button>` : ""}</td></tr>`;
          }).join("")}</tbody></table>` : "<p>Henüz mobil cihaz oturumu yok.</p>";
      };
      const renderAnnouncements = () => {
        announcementList.innerHTML = announcementData.announcements.length ? `<table class="extras-table"><thead><tr>
          <th>Hedef</th><th>Duyuru</th><th>Oluşturuldu</th><th>Bitiş</th><th>Durum</th><th></th>
          </tr></thead><tbody>${announcementData.announcements.map(item => {
            const active = !item.revoked_at && item.expires_at * 1000 > Date.now();
            return `<tr><td>${e(item.audience)}</td><td><strong>${e(item.title)}</strong><p style="white-space:pre-wrap">${e(item.message)}</p></td>
              <td>${new Date(item.created_at * 1000).toLocaleString("tr-TR")}</td>
              <td>${new Date(item.expires_at * 1000).toLocaleDateString("tr-TR")}</td>
              <td>${item.revoked_at ? "İptal" : active ? "Etkin" : "Süresi doldu"}</td>
              <td>${active ? `<button class="button button-light" style="${buttonStyle}" data-announcement-revoke="${e(item.id_text)}">İptal et</button>` : ""}</td></tr>`;
          }).join("")}</tbody></table>` : "<p>Henüz duyuru yok.</p>";
      };
      render();
      renderDevices();
      renderAnnouncements();
      body.querySelector("form").addEventListener("submit", async event => {
        event.preventDefault();
        const form = event.currentTarget, submit = form.querySelector("button");
        submit.disabled = true;
        try {
          const result = await call("/api/access/portal-links", "POST", { employee_id: Number(form.employee_id.value), days: Number(form.days.value) });
          body.querySelector("[data-result]").textContent = result.origins.length
            ? `Personel bağlantısı: ${result.origins.map(origin => origin + result.path).join(" · ")}. Yalnız güvenilir ağda paylaşın.`
            : `Telefon hizmeti kapalı. Açtıktan sonra adresinin sonuna ekleyin: ${result.path}`;
          const fresh = await request("/api/access/portal-links");
          data.links = fresh.links; render();
          deviceData.sessions = (await request("/api/access/device-sessions")).sessions; renderDevices();
        } catch (error) { fail(body, error); } finally { submit.disabled = false; }
      });
      body.querySelector("[data-announcement-form]").addEventListener("submit", async event => {
        event.preventDefault();
        const form = event.currentTarget, submit = form.querySelector("button");
        const employeeValue = form.employee_id.value;
        if (employeeValue === "all" && !confirm("Duyuru tüm aktif personelin portalında gösterilsin mi?")) return;
        submit.disabled = true;
        try {
          const result = await call("/api/access/announcements", "POST", {
            employee_id: employeeValue === "all" ? null : Number(employeeValue),
            title: form.elements.namedItem("title").value,
            message: form.elements.namedItem("message").value, days: Number(form.days.value),
          });
          announcementData.announcements = (await request("/api/access/announcements")).announcements;
          renderAnnouncements();
          form.reset();
          form.days.value = "7";
          body.querySelector("[data-result]").textContent =
            `Duyuru yayımlandı. Geçerlilik sonu: ${new Date(result.expires_at * 1000).toLocaleDateString("tr-TR")}.`;
        } catch (error) { fail(body, error); } finally { submit.disabled = false; }
      });
      announcementList.addEventListener("click", async event => {
        const button = event.target.closest("[data-announcement-revoke]");
        if (!button || !confirm("Bu duyuru personel portalından kaldırılsın mı?")) return;
        button.disabled = true;
        try {
          await call("/api/access/announcements/revoke", "POST", { id: button.dataset.announcementRevoke });
          announcementData.announcements = (await request("/api/access/announcements")).announcements;
          renderAnnouncements();
        } catch (error) { fail(body, error); button.disabled = false; }
      });
      list.addEventListener("click", async event => {
        const button = event.target.closest("[data-revoke]");
        if (!button || !confirm("Bu bağlantı iptal edilsin mi?")) return;
        button.disabled = true;
        try {
          await call("/api/access/portal-links/revoke", "POST", { token_hash: button.dataset.revoke });
          data.links = (await request("/api/access/portal-links")).links; render();
          deviceData.sessions = (await request("/api/access/device-sessions")).sessions; renderDevices();
        } catch (error) { fail(body, error); button.disabled = false; }
      });
      deviceList.addEventListener("click", async event => {
        const button = event.target.closest("[data-device-revoke]");
        if (!button || !confirm("Bu cihaz oturumu hemen kapatılsın mı?")) return;
        button.disabled = true;
        try {
          await call("/api/access/device-sessions/revoke", "POST", { session_id: button.dataset.deviceRevoke });
          deviceData.sessions = (await request("/api/access/device-sessions")).sessions; renderDevices();
        } catch (error) { fail(body, error); button.disabled = false; }
      });
    } catch (error) { fail(body, error); }
  }

  async function reviews() {
    const body = dialog("access-requests", "Personel talepleri", "Kabul, çizelgeye işlemez. İzinler Bağlantılı izinler bölümünde ayrıca oluşturulup onaylanır. Talep ile izin kaydı eşleştirilmez; yeniden oluşturmadan önce izin kayıtlarını kontrol edin.");
    try {
      const [data, collection] = await Promise.all([
        request("/api/access/requests"), request("/api/access/preference-windows"),
      ]);
      const cursors = [null];
      let pageIndex = 0;
      let requestsBusy = false;
      const kind = { leave: "İzin", swap: "Takas", availability: "Uygunluk", preference: "Vardiya tercihi" };
      const status = { pending: "Bekliyor", accepted: "Kabul edildi · işlem bekliyor", rejected: "Reddedildi" };
      const requestId = item => {
        if (item.id_text !== undefined) {
          if (typeof item.id_text !== "string" || !/^[1-9]\d{0,18}$/.test(item.id_text)
              || (item.id_text.length === 19 && item.id_text > "9223372036854775807")
              || (Number.isSafeInteger(item.id) && String(item.id) !== item.id_text)) return null;
          return item.id_text;
        }
        return Number.isSafeInteger(item.id) && item.id > 0 ? String(item.id) : null;
      };
      body.innerHTML = `<p data-error role="alert"></p>
        <details><summary>Haftalık tercih ve uygunluk toplama</summary>
          <p>Toplama açıldıktan sonra son tarihe kadar gönderilen kayıtlar listelenir. Süre dolunca liste sabit kalır;
          sonraki istekler ayrı yönetici incelemesine gider ve çizelgeye kendiliğinden işlenmez.
          Daha önceki talepler bu listeye alınmaz. Son tarih değiştirilemez.</p>
          ${collection.can_open ? `<form data-preference-window class="forms-fields">
            <label>Hafta başlangıcı (Pazartesi)<input type="date" name="week" required></label>
            <label>Son tarih (bu bilgisayarın yerel saati)<input type="datetime-local" name="deadline" required></label>
            <button type="submit" class="button button-primary">Toplamayı aç</button></form>` : ""}
          <button type="button" class="button button-light" data-preference-refresh>Listeyi yenile</button>
          <div data-preference-list aria-live="polite"></div></details><div data-review-list></div>`;
      const renderCollection = () => {
        body.querySelector("[data-preference-list]").innerHTML = collection.windows.length ?
          collection.windows.map(window => `<details><summary>${e(window.week)} haftası · ${window.closed ? "Süre doldu · liste sabit" : "Toplama açık"} · son ${e(new Date(window.deadline * 1000).toLocaleString("tr-TR"))}</summary>
            ${window.submissions.length ? `<ul>${window.submissions.map(item =>
              `<li>${e(item.name)} · ${e(kind[item.kind])} · ${e(item.start_date)} – ${e(item.end_date)} · ${e(item.details)}</li>`).join("")}</ul>` :
              "<p>Bu dönemde henüz kayıt yok.</p>"}</details>`).join("") : "<p>Henüz toplama dönemi açılmadı.</p>";
      };
      const render = () => {
        body.querySelector("[data-review-list]").innerHTML = `<p role="status">Sayfa ${pageIndex + 1} · Bu sayfada ${data.requests.length} talep. Yeni talepler için ilk sayfayı yenileyin.</p>
          <div class="dialog-footer">
            <button type="button" class="button button-light" data-request-page="previous"${requestsBusy || pageIndex === 0 ? " disabled" : ""}>Yeni kayıtlara dön</button>
            <button type="button" class="button button-light" data-request-page="next"${requestsBusy || !data.next_before ? " disabled" : ""}>Daha eski talepler</button>
            <button type="button" class="button button-light" data-request-page="refresh"${requestsBusy ? " disabled" : ""}>Bu sayfayı yenile</button>
          </div>${["pending", "accepted", "rejected"].map(group => {
          const items = data.requests.filter(r => r.status === group);
          return `<h3>${status[group]}</h3>${items.length ? `<table class="extras-table"><thead><tr><th>Personel</th><th>Talep</th><th>Tarih</th><th>Açıklama</th><th>İşlem</th></tr></thead><tbody>${items.map(r =>
            `<tr><td>${e(r.name)}</td><td>${e(kind[r.kind])}${r.preference_collection === "late" ? "<br><strong>Son tarih sonrası değişiklik talebi</strong>" : ""}</td><td>${e(r.start_date)} – ${e(r.end_date)}</td><td>${e(r.details)}</td><td>${!requestId(r) ? "Talep kimliği okunamadı; işlem yapılamaz." : group === "pending" ? `<button class="button button-light" style="${buttonStyle}" data-review="${requestId(r)}" data-decision="accepted"${requestsBusy ? " disabled" : ""}>Kabul et</button> <button class="button button-light" style="${buttonStyle}" data-review="${requestId(r)}" data-decision="rejected"${requestsBusy ? " disabled" : ""}>Reddet</button>` : group === "accepted" && r.kind === "leave" ? `<button class="button button-light" style="${buttonStyle}" data-leave="${requestId(r)}"${requestsBusy ? " disabled" : ""}>İzin oluşturma ekranını aç</button>` : "—"}</td></tr>`).join("")}</tbody></table>` : "<p>Bu sayfada kayıt yok.</p>"}`;
        }).join("")}`;
      };
      const loadRequests = async cursor => {
        const fresh = await request(`/api/access/requests${cursor === null ? "" : `?before=${encodeURIComponent(cursor)}`}`);
        data.requests = fresh.requests;
        data.next_before = fresh.next_before;
      };
      renderCollection(); render();
      const windowForm = body.querySelector("[data-preference-window]");
      if (windowForm) windowForm.addEventListener("submit", async event => {
        event.preventDefault();
        const values = new FormData(windowForm);
        const week = values.get("week"), deadlineValue = values.get("deadline");
        const deadline = new Date(deadlineValue);
        if (Number.isNaN(deadline.getTime())) { fail(body, new Error("Geçerli son tarih seçin.")); return; }
        const button = windowForm.querySelector("button");
        button.disabled = true;
        try {
          await call("/api/access/preference-windows", "POST", { week, deadline: deadline.toISOString() });
          let fresh;
          try { fresh = await request("/api/access/preference-windows"); }
          catch (error) { throw new Error(`Toplama açıldı ancak liste yenilenemedi: ${error.message}`); }
          collection.windows = fresh.windows; renderCollection();
          const current = new FormData(windowForm);
          if (current.get("week") === week && current.get("deadline") === deadlineValue) windowForm.reset();
          body.querySelector("[data-error]").textContent = "Tercih toplama dönemi açıldı.";
        } catch (error) { fail(body, error); } finally { button.disabled = false; }
      });
      body.addEventListener("click", async event => {
        const refresh = event.target.closest("[data-preference-refresh]");
        if (refresh) {
          refresh.disabled = true;
          try { collection.windows = (await request("/api/access/preference-windows")).windows; renderCollection(); }
          catch (error) { fail(body, error); } finally { refresh.disabled = false; }
          return;
        }
        const pageButton = event.target.closest("[data-request-page]");
        if (pageButton) {
          if (requestsBusy) return;
          const action = pageButton.dataset.requestPage;
          const target = action === "next" ? data.next_before
            : action === "previous" ? cursors[pageIndex - 1] : cursors[pageIndex];
          if (target === undefined || (action === "next" && !target)) return;
          requestsBusy = true; render();
          try {
            await loadRequests(target);
            if (action === "next") { cursors.splice(pageIndex + 1); cursors.push(target); pageIndex++; }
            else if (action === "previous") pageIndex--;
            body.querySelector("[data-error]").textContent = "";
          } catch (error) { fail(body, error); }
          finally {
            requestsBusy = false; render();
            const focus = body.querySelector(`[data-request-page="${action}"]:not(:disabled)`)
              || body.querySelector('[data-request-page="refresh"]');
            focus?.focus();
          }
          return;
        }
        const link = event.target.closest("[data-leave]");
        if (link) {
          if (requestsBusy) return;
          const item = data.requests.find(r => requestId(r) === link.dataset.leave);
          if (!window.linkedLeave) { fail(body, new Error("Bağlantılı izin ekranı yüklenmedi.")); return; }
          if (item && !Number.isSafeInteger(item.employee_id)) {
            fail(body, new Error("Personel kimliği güvenle okunamadı; izin oluşturulmadı."));
            return;
          }
          if (!item || !state.people.some(person => person.id === item.employee_id && person.active)) {
            fail(body, new Error("Talep sahibi etkin personel listesinde bulunamadı. Personel durumunu kontrol edip uygulamayı yenileyin."));
            return;
          }
          link.disabled = true;
          try {
            const people = await request("/api/people");
            if (!people.people.some(person => person.id === item.employee_id && person.active)) {
              fail(body, new Error("Talep sahibi artık etkin değil. Personel durumunu kontrol edip uygulamayı yenileyin."));
              return;
            }
          } catch (error) {
            fail(body, error);
            return;
          } finally {
            link.disabled = false;
          }
          if (!body.closest("dialog").open || !link.isConnected) return;
          body.closest("dialog").close();
          const cells = [];
          for (let day = Date.parse(`${item.start_date}T12:00:00Z`), end = Date.parse(`${item.end_date}T12:00:00Z`); day <= end; day += 86400000) {
            cells.push({ employee_id: item.employee_id, date: new Date(day).toISOString().slice(0, 10) });
          }
          window.linkedLeave.open({ cells, require_kind: true, require_active: true });
          return;
        }
        const button = event.target.closest("[data-review]");
        if (!button || requestsBusy || !confirm(button.dataset.decision === "accepted" ? "Talep kabul edilsin mi? Henüz çizelgeye işlenmez." : "Talep reddedilsin mi?")) return;
        const selectedId = button.dataset.review;
        requestsBusy = true; render();
        try {
          await call("/api/access/requests/review", "POST", { id: selectedId, decision: button.dataset.decision });
          try { await loadRequests(cursors[pageIndex]); }
          catch (error) { throw new Error(`Karar kaydedildi ancak liste yenilenemedi: ${error.message}`); }
          body.querySelector("[data-error]").textContent = "";
        } catch (error) { fail(body, error); }
        finally {
          requestsBusy = false; render();
          const focus = body.querySelector(`[data-leave="${selectedId}"], [data-review="${selectedId}"]`)
            || body.querySelector('[data-request-page="refresh"]');
          focus?.focus();
        }
      });
    } catch (error) { fail(body, error); }
  }

  async function notifications() {
    const body = dialog("access-notifications", "Bildirimler", "Okundu işareti yasal tebligat değildir.");
    try {
      const data = await request("/api/access/notifications");
      const render = () => {
        body.innerHTML = `<p data-error role="alert"></p>${data.notifications.length ? `<table class="extras-table"><thead><tr><th>Bildirim</th><th>Durum</th><th></th></tr></thead><tbody>${data.notifications.map(n =>
          `<tr><td>${e(n.message)}<br><small>${new Date(n.created_at * 1000).toLocaleString("tr-TR")}</small></td><td>${n.read_at ? "Okundu" : "Teslim edildi · okunmadı"}</td><td>${n.read_at ? "" : `<button class="button button-light" style="${buttonStyle}" data-read="${e(n.id_text)}">Okundu işaretle</button>`}</td></tr>`).join("")}</tbody></table>` : "<p>Bildirim yok.</p>"}`;
      };
      render();
      body.addEventListener("click", async event => {
        const button = event.target.closest("[data-read]");
        if (!button) return;
        button.disabled = true;
        try {
          await call("/api/access/notifications/read", "POST", { id: button.dataset.read });
          data.notifications = (await request("/api/access/notifications")).notifications; render();
        } catch (error) { fail(body, error); button.disabled = false; }
      });
    } catch (error) { fail(body, error); }
  }
  async function periodReviews() {
    const body = dialog("attendance-period-reviews", "Puantaj dönem teyitleri",
      "Personel katılımı isteğe bağlıdır. Teyit ve kararlar puantajı değiştirmez.");
    body.innerHTML = `<p data-error role="status" aria-live="polite"></p>
      <p>Yalnız kayıtlı bilgiler yayımlanır. Çalışma saati plandan hesaplanır; gerçek giriş-çıkış ölçümü değildir.
      Mesai hesaplanan veya elle girilen puantaj değeridir. Önce içeriği inceleyin; yayımlanan sürüm personele açılır.</p>
      <form data-preview class="forms-fields"><label>Dönem<input type="month" name="month" value="${e(extrasActiveMonth())}" required></label>
      <button class="button button-primary">Dönemi önizle</button></form>
      <div data-preview-result aria-live="polite"></div><div data-publications></div>`;
    const form = body.querySelector("[data-preview]");
    const previewBox = body.querySelector("[data-preview-result]");
    const list = body.querySelector("[data-publications]");
    let preview = null, sequence = 0, publications = [];
    const clear = () => { sequence++; preview = null; previewBox.textContent = ""; };
    form.elements.month.addEventListener("change", clear);
    const refresh = async () => {
      publications = (await request("/api/attendance-period-reviews")).publications;
      list.innerHTML = `<h3>Yayımlanan sürümler ve yanıtlar</h3>${publications.length ?
        [...publications].reverse().map(item => `<details><summary>${e(item.month)} · ${e(item.published_at)} · ${e(item.actor)}</summary>
          <p>Eski sürümlerin yanıtları korunur. Yönetici kararı puantajı işlemez.</p>
          ${item.people.map(person => `<section><h4>${e(person.name)}</h4><p>${!person.response ? "Henüz yanıt yok" :
            `${person.response.kind === "confirm" ? "Teyit" : "İtiraz"} · ${e(person.response.reason)} · ${e(person.response.at)}`}</p>
            ${person.decision ? `<p>Yönetici: ${person.decision.kind === "accepted" ? "Kabul" : "Ret"} · ${e(person.decision.note)} · ${e(person.decision.actor)} · ${e(person.decision.at)}</p>` :
              person.response && Number.isSafeInteger(person.id) && person.id > 0 ? `<form data-decision data-id="${e(item.id)}" data-employee="${person.id}">
                <label>Karar açıklaması<textarea name="note" minlength="3" maxlength="500" required></textarea></label>
                <button name="kind" value="accepted">Yanıtı kabul et</button>
                <button name="kind" value="rejected">Yanıtı reddet</button></form>` :
                person.response ? "<p>Personel kimliği güvenle okunamadığı için karar verilemez.</p>" : ""}</section>`).join("")}</details>`).join("") :
        "<p>Henüz yayın yok.</p>"}`;
    };
    try { await refresh(); } catch (error) { fail(body, error); }
    form.addEventListener("submit", async event => {
      event.preventDefault();
      clear();
      const current = sequence, month = form.elements.month.value, button = form.querySelector("button");
      button.disabled = true;
      try {
        const result = await request(`/api/attendance-period-reviews/preview?month=${encodeURIComponent(month)}`);
        if (sequence !== current || form.elements.month.value !== month) return;
        preview = result;
        previewBox.innerHTML = `<h3>${e(result.month)} · yayın önizlemesi</h3>
          ${result.people.map(person => `<details><summary>${e(person.name)} · plan saati ${e(person.planned_hours)} · mesai ${e(person.overtime_hours)}</summary>
            <table class="extras-table"><thead><tr><th>Tarih</th><th>Puantaj kodu</th></tr></thead><tbody>${
              Object.entries(person.codes).filter(([, code]) => code).map(([day, code]) =>
                `<tr><td>${e(day)}</td><td>${e(code)}</td></tr>`).join("") || '<tr><td colspan="2">Kod yok.</td></tr>'
            }</tbody></table></details>`).join("")}
          <button type="button" class="button button-primary" data-publish>Bu sürümü personele yayımla</button>`;
      } catch (error) { fail(body, error); } finally { button.disabled = false; }
    });
    previewBox.addEventListener("click", async event => {
      const button = event.target.closest("[data-publish]");
      if (!button || !preview || !confirm("Görüntülenen puantaj sürümü ilgili personele yayımlansın mı?")) return;
      const item = preview;
      button.disabled = true;
      try {
        await call("/api/attendance-period-reviews/publish", "POST",
          {month: item.month, fingerprint: item.fingerprint});
        if (preview === item) clear();
        try { await refresh(); } catch (error) { throw new Error(`Yayın kaydedildi ancak liste yenilenemedi: ${error.message}`); }
        body.querySelector("[data-error]").textContent = "Puantaj sürümü yayımlandı.";
      } catch (error) { fail(body, error); } finally { button.disabled = false; }
    });
    list.addEventListener("submit", async event => {
      const target = event.target.closest("[data-decision]");
      if (!target) return;
      event.preventDefault();
      const kind = event.submitter?.value;
      const buttons = target.querySelectorAll("button");
      buttons.forEach(button => { button.disabled = true; });
      try {
        const employee = Number(target.dataset.employee);
        if (!Number.isSafeInteger(employee) || employee < 1) throw new Error("Personel kimliği güvenle okunamadı; karar kaydedilmedi.");
        await call("/api/attendance-period-reviews/decision", "POST",
          {id: target.dataset.id, employee_id: employee, kind, note: target.elements.note.value});
        try { await refresh(); } catch (error) { throw new Error(`Karar kaydedildi ancak liste yenilenemedi: ${error.message}`); }
        body.querySelector("[data-error]").textContent = "Yönetici kararı kaydedildi; puantaj değiştirilmedi.";
      } catch (error) { fail(body, error); buttons.forEach(button => { button.disabled = false; }); }
    });
  }
  EXTRAS_MENU.push(["Özel yetkiler", permissions], ["Personel bağlantıları", links],
    ["Personel talepleri", reviews], ["Puantaj dönem teyitleri", periodReviews], ["Bildirimler", notifications]);
})();
