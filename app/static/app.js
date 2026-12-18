// Webhook Relay paneli: kutu listesi, canlı istek akışı, detay, dead-letter yönetimi
(function () {
  "use strict";

  const state = {
    inboxes: [],
    selectedSlug: null,
    selectedInbox: null,
    requests: [],
    total: 0,
    offset: 0,
    limit: 50,
    selectedRequestId: null,
    activeTab: "requests",
    socket: null,
    reconnectTimer: null,
    pollTimer: null,
    deadLetters: [],
  };

  const $ = (id) => document.getElementById(id);

  // --- Yardımcılar ---

  /** HTML özel karakterlerini kaçışlar. */
  function esc(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  /** API çağrısı yapar; hata durumunda detail mesajıyla exception fırlatır. */
  async function api(path, options = {}) {
    const init = { ...options, headers: { ...(options.headers || {}) } };
    if (init.body && !init.headers["Content-Type"]) {
      init.headers["Content-Type"] = "application/json";
    }
    const response = await fetch(path, init);
    if (response.status === 204) return null;
    let data = null;
    try {
      data = await response.json();
    } catch (_) {
      data = null;
    }
    if (!response.ok) {
      const detail = data && data.detail ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : response.statusText;
      throw new Error(detail || "İstek başarısız");
    }
    return data;
  }

  /** Kısa süreli bildirim gösterir. */
  let toastTimer = null;
  function toast(message, isError = false) {
    const el = $("toast");
    el.textContent = message;
    el.classList.toggle("error", isError);
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 2600);
  }

  /** Panoya kopyalar; başarısız olursa hata bildirimi gösterir. */
  async function copyText(text, label = "Kopyalandı") {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const area = document.createElement("textarea");
        area.value = text;
        area.style.position = "fixed";
        area.style.opacity = "0";
        document.body.appendChild(area);
        area.select();
        document.execCommand("copy");
        area.remove();
      }
      toast(label);
    } catch (_) {
      toast("Kopyalanamadı", true);
    }
  }

  /** ISO zamanı kısa yerel biçime çevirir. */
  function formatTime(iso) {
    if (!iso) return "-";
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return iso;
    return date.toLocaleString("tr-TR", {
      day: "2-digit",
      month: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    });
  }

  /** Bayt sayısını okunabilir biçime çevirir. */
  function formatBytes(size) {
    if (size == null) return "-";
    if (size < 1024) return `${size} B`;
    if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
    return `${(size / (1024 * 1024)).toFixed(2)} MB`;
  }

  /** Kutu hook adresini üretir. */
  function hookUrl(slug) {
    return `${window.location.origin}/hook/${slug}`;
  }

  /** İstek için tek satırlık curl komutu üretir. */
  function curlForRequest(req) {
    const url = `${hookUrl(state.selectedSlug)}${req.query ? "?" + req.query : ""}`;
    let cmd = `curl -X ${req.method} '${url.replace(/'/g, "'\\''")}'`;
    if (req.content_type) {
      cmd += ` \\\n  -H 'Content-Type: ${req.content_type.replace(/'/g, "'\\''")}'`;
    }
    if (req.body) {
      cmd += ` \\\n  -d '${req.body.replace(/'/g, "'\\''")}'`;
    }
    return cmd;
  }

  // --- Kutu listesi ---

  /** Kutuları API'den yükler ve kenar çubuğunu çizer. */
  async function loadInboxes() {
    try {
      state.inboxes = await api("/api/inboxes");
      renderInboxList();
    } catch (error) {
      toast(error.message, true);
    }
  }

  /** Kenar çubuğundaki kutu listesini çizer. */
  function renderInboxList() {
    const list = $("inbox-list");
    if (!state.inboxes.length) {
      list.innerHTML = '<li class="muted small" style="padding:8px">Henüz kutu yok.</li>';
      return;
    }
    list.innerHTML = state.inboxes
      .map(
        (inbox) => `
        <li class="inbox-item ${inbox.slug === state.selectedSlug ? "active" : ""}" data-slug="${esc(inbox.slug)}">
          <div class="name">${esc(inbox.name)}</div>
          <div class="slug">/${esc(inbox.slug)} ${inbox.destination_url ? "· iletim açık" : ""} ${inbox.active ? "" : "· pasif"}</div>
        </li>`
      )
      .join("");
  }

  /** Yeni kutu formunu işler. */
  async function handleCreateInbox(event) {
    event.preventDefault();
    const name = $("new-inbox-name").value.trim();
    const destination = $("new-inbox-destination").value.trim();
    if (!name) return;
    try {
      const payload = { name };
      if (destination) payload.destination_url = destination;
      const created = await api("/api/inboxes", { method: "POST", body: JSON.stringify(payload) });
      $("new-inbox-name").value = "";
      $("new-inbox-destination").value = "";
      toast("Kutu oluşturuldu");
      await loadInboxes();
      await selectInbox(created.slug);
    } catch (error) {
      toast(error.message, true);
    }
  }

  // --- Seçili kutu ---

  /** Kutuyu seçer, detayını yükler ve canlı bağlantıyı kurar. */
  async function selectInbox(slug) {
    if (!slug) return;
    closeSocket();
    state.selectedSlug = slug;
    state.selectedRequestId = null;
    state.requests = [];
    state.total = 0;
    state.offset = 0;
    state.deadLetters = [];
    renderInboxList();
    try {
      state.selectedInbox = await api(`/api/inboxes/${encodeURIComponent(slug)}`);
    } catch (error) {
      toast(error.message, true);
      return;
    }
    $("empty-state").classList.add("hidden");
    $("inbox-view").classList.remove("hidden");
    renderInboxHeader();
    renderRequestList();
    renderRequestDetail();
    switchTab("requests");
    connectSocket(slug);
    await loadRequests();
    await loadDeadLetters();
  }

  /** Seçili kutunun üst bilgi kartını doldurur. */
  function renderInboxHeader() {
    const inbox = state.selectedInbox;
    if (!inbox) return;
    $("selected-inbox-name").textContent = inbox.name;
    $("selected-inbox-meta").textContent = `/${inbox.slug} · oluşturuldu ${formatTime(inbox.created_at)} · son geçerlilik ${formatTime(inbox.expires_at)}${inbox.active ? "" : " · pasif"}`;
    $("hook-url").textContent = hookUrl(inbox.slug);
    $("inbox-secret").textContent = inbox.secret || "(tanımlı değil)";
    $("destination-url").value = inbox.destination_url || "";
    $("hook-curl").textContent = `curl -X POST '${hookUrl(inbox.slug)}' -H 'Content-Type: application/json' -d '{"event":"test"}'`;
  }

  /** Hedef URL'yi PATCH ile günceller. */
  async function saveDestination() {
    const inbox = state.selectedInbox;
    if (!inbox) return;
    const value = $("destination-url").value.trim();
    try {
      state.selectedInbox = await api(`/api/inboxes/id/${inbox.id}`, {
        method: "PATCH",
        body: JSON.stringify({ destination_url: value || null }),
      });
      renderInboxHeader();
      toast(value ? "Hedef URL kaydedildi" : "Hedef URL temizlendi");
      await loadInboxes();
    } catch (error) {
      toast(error.message, true);
    }
  }

  /** Seçili kutuyu siler. */
  async function deleteSelectedInbox() {
    const inbox = state.selectedInbox;
    if (!inbox) return;
    if (!window.confirm(`"${inbox.name}" kutusu ve tüm istekleri silinsin mi?`)) return;
    try {
      await api(`/api/inboxes/id/${inbox.id}`, { method: "DELETE" });
      closeSocket();
      state.selectedSlug = null;
      state.selectedInbox = null;
      state.selectedRequestId = null;
      $("inbox-view").classList.add("hidden");
      $("empty-state").classList.remove("hidden");
      toast("Kutu silindi");
      await loadInboxes();
    } catch (error) {
      toast(error.message, true);
    }
  }

  /** Seçili kutunun isteklerini temizler. */
  async function clearRequests() {
    const inbox = state.selectedInbox;
    if (!inbox) return;
    if (!window.confirm("Bu kutudaki tüm istekler silinsin mi?")) return;
    try {
      await api(`/api/inboxes/${encodeURIComponent(inbox.slug)}/requests`, { method: "DELETE" });
      state.selectedRequestId = null;
      state.offset = 0;
      toast("İstekler temizlendi");
      await loadRequests();
      await loadDeadLetters();
    } catch (error) {
      toast(error.message, true);
    }
  }

  // --- İstekler ---

  /** Seçili kutunun isteklerini sayfalı yükler. */
  async function loadRequests(silent = false) {
    const slug = state.selectedSlug;
    if (!slug) return;
    try {
      const page = await api(
        `/api/inboxes/${encodeURIComponent(slug)}/requests?limit=${state.limit}&offset=${state.offset}`
      );
      if (slug !== state.selectedSlug) return;
      state.requests = page.items;
      state.total = page.total;
      renderRequestList();
      renderRequestDetail();
      if (!silent) renderInboxList();
    } catch (error) {
      if (!silent) toast(error.message, true);
    }
  }

  /** Bir isteğin en güncel iletim durumunu rozet olarak döndürür. */
  function deliveryBadge(delivery) {
    if (!delivery) return '<span class="badge none">iletim yok</span>';
    const labels = {
      pending: "bekliyor",
      processing: "gönderiliyor",
      succeeded: "başarılı",
      dead_letter: "dead letter",
    };
    const label = labels[delivery.status] || delivery.status;
    const attemptInfo = delivery.attempts ? ` · ${delivery.attempts}. deneme` : "";
    const title = delivery.last_error ? ` title="${esc(delivery.last_error)}"` : "";
    return `<span class="badge ${esc(delivery.status)}"${title}>${esc(label)}${attemptInfo}</span>`;
  }

  /** İstek listesini çizer. */
  function renderRequestList() {
    const container = $("request-list");
    $("requests-count").textContent = String(state.total);
    if (!state.requests.length) {
      container.innerHTML = '<div class="empty-state small"><p>Bu kutuda henüz istek yok.<br>Hook URL\'sine bir istek gönderin.</p></div>';
    } else {
      container.innerHTML = state.requests
        .map((req) => {
          const preview = req.body ? req.body.replace(/\s+/g, " ").slice(0, 120) : req.query ? `?${req.query}` : "(boş gövde)";
          return `
          <div class="request-item ${req.id === state.selectedRequestId ? "active" : ""}" data-id="${esc(req.id)}">
            <div class="request-item-top">
              <span class="method ${esc(req.method)}">${esc(req.method)}</span>
              ${deliveryBadge(req.delivery)}
              <span class="time">${esc(formatTime(req.received_at))}</span>
            </div>
            <div class="preview">${esc(preview)}</div>
          </div>`;
        })
        .join("");
    }
    const pagination = $("request-pagination");
    if (state.total > state.limit) {
      pagination.classList.remove("hidden");
      const page = Math.floor(state.offset / state.limit) + 1;
      const pages = Math.ceil(state.total / state.limit);
      $("page-info").textContent = `${page} / ${pages}`;
      $("prev-page").disabled = state.offset === 0;
      $("next-page").disabled = state.offset + state.limit >= state.total;
    } else {
      pagination.classList.add("hidden");
    }
  }

  /** Gövdeyi JSON ise renklendirilmiş HTML olarak döndürür. */
  function renderBody(req) {
    if (!req.body) return '<pre class="code">(boş gövde)</pre>';
    const trimmed = req.body.trim();
    const looksJson = (req.content_type || "").includes("json") || trimmed.startsWith("{") || trimmed.startsWith("[");
    if (looksJson) {
      try {
        const parsed = JSON.parse(trimmed);
        return `<pre class="code">${highlightJson(parsed)}</pre>`;
      } catch (_) {
        // geçerli JSON değilse düz metin göster
      }
    }
    return `<pre class="code">${esc(req.body)}</pre>`;
  }

  /** JSON değerini sözdizimi renkleriyle HTML'e çevirir. */
  function highlightJson(value) {
    const text = JSON.stringify(value, null, 2);
    return esc(text).replace(
      /("(\\u[a-fA-F0-9]{4}|\\[^u]|[^\\"])*"(\s*:)?|\b(true|false|null)\b|-?\d+(?:\.\d*)?(?:[eE][+\-]?\d+)?)/g,
      (match) => {
        let cls = "json-number";
        if (/^"/.test(match)) {
          cls = /:$/.test(match) ? "json-key" : "json-string";
        } else if (/^(true|false)$/.test(match)) {
          cls = "json-boolean";
        } else if (match === "null") {
          cls = "json-null";
        }
        return `<span class="${cls}">${match}</span>`;
      }
    );
  }

  /** Seçili isteğin detayını çizer. */
  function renderRequestDetail() {
    const container = $("request-detail");
    const req = state.requests.find((item) => item.id === state.selectedRequestId);
    if (!req) {
      container.innerHTML = '<div class="empty-state small"><p>Detayını görmek için bir istek seçin.</p></div>';
      return;
    }
    const headerRows = Object.entries(req.headers || {})
      .map(([key, value]) => `<tr><td>${esc(key)}</td><td>${esc(value)}</td></tr>`)
      .join("");
    const delivery = req.delivery;
    const deliveryInfo = delivery
      ? `
        <div class="delivery-meta">
          <span><b>Durum</b>${deliveryBadge(delivery)}</span>
          <span><b>Deneme</b>${esc(delivery.attempts)}</span>
          <span><b>Son kod</b>${delivery.last_status_code != null ? esc(delivery.last_status_code) : "-"}</span>
          <span><b>Sonraki deneme</b>${delivery.next_attempt_at ? esc(formatTime(delivery.next_attempt_at)) : "-"}</span>
        </div>
        ${delivery.last_error ? `<div class="error-text" style="margin-top:6px">${esc(delivery.last_error)}</div>` : ""}`
      : '<div class="muted small">Bu kutu için hedef URL tanımlı değil; istek yalnızca kaydedildi.</div>';

    container.innerHTML = `
      <div class="detail-header">
        <span class="method ${esc(req.method)}">${esc(req.method)}</span>
        <span class="muted small">${esc(formatTime(req.received_at))}</span>
        <span class="spacer"></span>
        <button class="btn small" id="copy-request-curl">curl Kopyala</button>
        <button class="btn small" id="copy-request-body">Gövdeyi Kopyala</button>
        ${state.selectedInbox && state.selectedInbox.destination_url ? '<button class="btn small primary" id="replay-request">Yeniden Gönder</button>' : ""}
      </div>

      <div id="detail-delivery">
        <h3>İletim</h3>
        ${deliveryInfo}
      </div>

      <div class="detail-section">
        <h3>İstek Bilgisi</h3>
        <table class="kv-table">
          <tr><td>Kaynak IP</td><td>${esc(req.source_ip || "-")}</td></tr>
          <tr><td>Content-Type</td><td>${esc(req.content_type || "-")}</td></tr>
          <tr><td>Gövde Boyutu</td><td>${esc(formatBytes(req.body_size))}</td></tr>
          <tr><td>Query</td><td>${esc(req.query || "-")}</td></tr>
          <tr><td>Alındığı Zaman</td><td>${esc(formatTime(req.received_at))}</td></tr>
        </table>
      </div>

      <div class="detail-section">
        <h3>curl Örneği <span class="spacer"></span><button class="btn ghost small" id="copy-curl-inline">Kopyala</button></h3>
        <pre class="code" id="detail-curl">${esc(curlForRequest(req))}</pre>
      </div>

      <div class="detail-section">
        <h3>Header'lar (${Object.keys(req.headers || {}).length})</h3>
        <table class="kv-table">${headerRows || '<tr><td colspan="2">(header yok)</td></tr>'}</table>
      </div>

      <div class="detail-section">
        <h3>Gövde</h3>
        ${renderBody(req)}
      </div>
    `;

    $("copy-request-curl").addEventListener("click", () => copyText(curlForRequest(req)));
    $("copy-curl-inline").addEventListener("click", () => copyText(curlForRequest(req)));
    $("copy-request-body").addEventListener("click", () => copyText(req.body || "", "Gövde kopyalandı"));
    const replayBtn = $("replay-request");
    if (replayBtn) replayBtn.addEventListener("click", () => replayRequest(req.id));
  }

  /** Yakalanan isteği hedefe yeniden iletmek üzere kuyruğa ekler. */
  async function replayRequest(requestId) {
    try {
      await api(`/api/requests/${requestId}/replay`, { method: "POST" });
      toast("İstek iletim kuyruğuna eklendi");
      await loadRequests(true);
    } catch (error) {
      toast(error.message, true);
    }
  }

  // --- WebSocket ---

  /** Seçili kutu için WebSocket bağlantısı kurar. */
  function connectSocket(slug) {
    closeSocket();
    const protocol = window.location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${protocol}://${window.location.host}/ws/inboxes/${encodeURIComponent(slug)}`);
    state.socket = ws;
    const indicator = $("live-indicator");

    ws.onopen = () => {
      indicator.textContent = "Canlı bağlantı açık";
      indicator.classList.add("connected");
    };
    ws.onmessage = (event) => {
      let message;
      try {
        message = JSON.parse(event.data);
      } catch (_) {
        return;
      }
      if (message.type === "request" && state.selectedSlug === slug) {
        handleIncomingRequest(message.request);
      }
    };
    ws.onclose = () => {
      indicator.textContent = "Bağlantı kapandı";
      indicator.classList.remove("connected");
      if (state.selectedSlug === slug) {
        clearTimeout(state.reconnectTimer);
        state.reconnectTimer = setTimeout(() => {
          if (state.selectedSlug === slug) connectSocket(slug);
        }, 2000);
      }
    };
    ws.onerror = () => {
      ws.close();
    };
  }

  /** Açık WebSocket bağlantısını kapatır. */
  function closeSocket() {
    clearTimeout(state.reconnectTimer);
    if (state.socket) {
      const socket = state.socket;
      state.socket = null;
      socket.onclose = null;
      socket.onmessage = null;
      try {
        socket.close();
      } catch (_) {
        // yoksay
      }
    }
    const indicator = $("live-indicator");
    indicator.textContent = "Bağlı değil";
    indicator.classList.remove("connected");
  }

  /** WebSocket'ten gelen yeni isteği listeye ekler. */
  function handleIncomingRequest(request) {
    if (state.offset === 0) {
      if (!state.requests.some((item) => item.id === request.id)) {
        state.requests.unshift(request);
        state.total += 1;
        if (state.requests.length > state.limit) state.requests.pop();
      }
    } else {
      state.total += 1;
    }
    renderRequestList();
  }

  // --- Dead letter ---

  /** Seçili kutunun dead-letter iletimlerini yükler. */
  async function loadDeadLetters(silent = false) {
    const slug = state.selectedSlug;
    if (!slug) return;
    try {
      const page = await api(`/api/deliveries?status=dead_letter&inbox_slug=${encodeURIComponent(slug)}&limit=100`);
      if (slug !== state.selectedSlug) return;
      state.deadLetters = page.items;
      $("dead-letter-count").textContent = String(page.total);
      renderDeadLetters();
    } catch (error) {
      if (!silent) toast(error.message, true);
    }
  }

  /** Dead-letter listesini çizer. */
  function renderDeadLetters() {
    const container = $("dead-letter-list");
    if (!state.deadLetters.length) {
      container.innerHTML = '<div class="empty-state small"><p>Dead letter kaydı yok.</p></div>';
      return;
    }
    container.innerHTML = state.deadLetters
      .map(
        (delivery) => `
        <div class="dead-letter-item">
          <span class="method ${esc(delivery.request_method || "")}">${esc(delivery.request_method || "?")}</span>
          <div class="info">
            <div><b>${esc(delivery.destination_url)}</b></div>
            <div class="line2">
              ${delivery.attempts} deneme · son kod: ${delivery.last_status_code != null ? esc(delivery.last_status_code) : "-"}
              · ${esc(formatTime(delivery.updated_at))} · istek: ${esc(delivery.request_id.slice(0, 8))}
            </div>
            ${delivery.last_error ? `<div class="error-text">${esc(delivery.last_error)}</div>` : ""}
          </div>
          <button class="btn small primary retry-delivery" data-id="${esc(delivery.id)}">Tekrar Dene</button>
        </div>`
      )
      .join("");
  }

  /** Dead-letter iletimini elle tekrar kuyruğa alır. */
  async function retryDelivery(deliveryId) {
    try {
      await api(`/api/deliveries/${deliveryId}/retry-now`, { method: "POST" });
      toast("İletim yeniden kuyruğa alındı");
      await loadDeadLetters();
      await loadRequests(true);
    } catch (error) {
      toast(error.message, true);
    }
  }

  // --- Sekmeler ---

  /** İstekler / Dead Letter sekmesini değiştirir. */
  function switchTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll(".tab").forEach((button) => {
      button.classList.toggle("active", button.dataset.tab === tab);
    });
    $("tab-requests").classList.toggle("hidden", tab !== "requests");
    $("tab-dead-letter").classList.toggle("hidden", tab !== "dead-letter");
    if (tab === "dead-letter") loadDeadLetters();
  }

  // --- Olay bağlantıları ---

  function bindEvents() {
    $("create-inbox-form").addEventListener("submit", handleCreateInbox);
    $("refresh-inboxes").addEventListener("click", loadInboxes);
    $("delete-inbox").addEventListener("click", deleteSelectedInbox);
    $("clear-requests").addEventListener("click", clearRequests);
    $("save-destination").addEventListener("click", saveDestination);
    $("copy-hook-url").addEventListener("click", () => copyText($("hook-url").textContent));
    $("copy-secret").addEventListener("click", () => copyText($("inbox-secret").textContent));
    $("copy-hook-curl").addEventListener("click", () => copyText($("hook-curl").textContent));

    $("inbox-list").addEventListener("click", (event) => {
      const item = event.target.closest(".inbox-item");
      if (item) selectInbox(item.dataset.slug);
    });

    $("request-list").addEventListener("click", (event) => {
      const item = event.target.closest(".request-item");
      if (!item) return;
      state.selectedRequestId = item.dataset.id;
      renderRequestList();
      renderRequestDetail();
    });

    $("dead-letter-list").addEventListener("click", (event) => {
      const button = event.target.closest(".retry-delivery");
      if (button) retryDelivery(button.dataset.id);
    });

    document.querySelectorAll(".tab").forEach((button) => {
      button.addEventListener("click", () => switchTab(button.dataset.tab));
    });

    $("prev-page").addEventListener("click", () => {
      state.offset = Math.max(0, state.offset - state.limit);
      loadRequests();
    });
    $("next-page").addEventListener("click", () => {
      state.offset += state.limit;
      loadRequests();
    });
  }

  // Periyodik yenileme: worker ayrı process olduğu için iletim durumları polling ile tazelenir.
  function startPolling() {
    state.pollTimer = setInterval(() => {
      if (!state.selectedSlug) return;
      if (state.activeTab === "requests") {
        loadRequests(true);
      } else {
        loadDeadLetters(true);
      }
    }, 3000);
  }

  bindEvents();
  loadInboxes();
  startPolling();
})();
