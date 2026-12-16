(() => {
  "use strict";

  const app = document.getElementById("app");
  const baseUrl = new URL(".", document.currentScript?.src || location.href);
  const MIB = 1024 * 1024;
  const state = {
    screen: "pair",
    bootstrap: null,
    conversations: [],
    conversationCursor: "",
    conversationHasMore: false,
    conversationsLoading: false,
    activeThread: null,
    messages: [],
    nextCursor: "",
    hasMore: false,
    chatLoading: false,
    commandPending: false,
    search: "",
    filter: "all",
    theme: "light",
    motion: "on",
    threadsReadInFlight: new Set(),
    lightbox: [],
    lightboxIndex: 0,
  };

  const THREAD_CACHE_LIMIT = 20;
  const threadCache = new Map();
  let messageController = null;
  let pollPromise = null;
  let homeSignature = "";
  let recentSignature = "";
  let conversationListSignature = "";

  const IOS_DOWNLOAD_HINT = "Trình duyệt sẽ mở hộp thoại Lưu/Tải xuống. Trên iOS, chọn Chia sẻ → Lưu vào Files nếu được hỏi.";
  const MEDIA_POLL_INTERVAL_MS = 2000;
  const mediaDownloadControllers = new Map();

  const iconPaths = {
    home: '<path d="m3 10 9-7 9 7"/><path d="M5 9v11h14V9"/><path d="M9 20v-7h6v7"/>',
    chat: '<path d="M21 11.5a8.4 8.4 0 0 1-9 8.5 9.5 9.5 0 0 1-4-.9L3 21l1.7-4.8A8.2 8.2 0 0 1 3 11.5 8.4 8.4 0 0 1 12 3a8.4 8.4 0 0 1 9 8.5Z"/><path d="M8 10h8M8 14h5"/>',
    settings: '<path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>',
    power: '<path d="M12 2v10"/><path d="M18.4 5.6a9 9 0 1 1-12.8 0"/>',
    shield: '<path d="M12 3 4.5 6v5.5c0 4.7 3.2 7.8 7.5 9.5 4.3-1.7 7.5-4.8 7.5-9.5V6L12 3Z"/><path d="m8.5 12 2.2 2.2 4.8-5"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/>',
    chevron: '<path d="m9 18 6-6-6-6"/>',
    back: '<path d="m15 18-6-6 6-6"/>',
    bell: '<path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9"/><path d="M10 21h4"/>',
    image: '<rect x="3" y="4" width="18" height="16" rx="3"/><circle cx="8.5" cy="9" r="1.5"/><path d="m21 15-5-5L5 20"/>',
    file: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z"/><path d="M14 2v6h6M8 13h8M8 17h5"/>',
    video: '<rect x="3" y="5" width="14" height="14" rx="3"/><path d="m17 10 4-2v8l-4-2"/>',
    audio: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M6 11a6 6 0 0 0 12 0M12 17v4M8 21h8"/>',
    check: '<path d="m5 12 4 4L19 6"/>',
    close: '<path d="m6 6 12 12M18 6 6 18"/>',
    link: '<path d="M10 13a5 5 0 0 0 7.5.5l2-2a5 5 0 0 0-7-7l-1.1 1.1"/><path d="M14 11a5 5 0 0 0-7.5-.5l-2 2a5 5 0 0 0 7 7l1.1-1.1"/>',
    refresh: '<path d="M20 11a8 8 0 0 0-14-5L3 9"/><path d="M3 4v5h5M4 13a8 8 0 0 0 14 5l3-3"/><path d="M21 20v-5h-5"/>',
    moon: '<path d="M20.5 14.3A8.5 8.5 0 0 1 9.7 3.5 8.5 8.5 0 1 0 20.5 14.3Z"/>',
    motion: '<path d="M3 12h4l2.5-6 5 12 2.5-6h4"/>',
    sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    cloud: '<path d="M7 18h10a4 4 0 0 0 .6-8A6 6 0 0 0 6 8.5 4.8 4.8 0 0 0 7 18Z"/>',
    download: '<path d="M12 3v12"/><path d="m7 10 5 5 5-5M4 21h16"/>',
    more: '<circle cx="5" cy="12" r="1" fill="currentColor" stroke="none"/><circle cx="12" cy="12" r="1" fill="currentColor" stroke="none"/><circle cx="19" cy="12" r="1" fill="currentColor" stroke="none"/>',
    alert: '<path d="M12 3 2 21h20L12 3Z"/><path d="M12 9v5M12 18h.01"/>',
    camera: '<path d="M4 7h4l2-3h4l2 3h4v13H4Z"/><circle cx="12" cy="13" r="4"/>',
  };

  class ApiError extends Error {
    constructor(message, code = "server_error", status = 0) {
      super(message);
      this.code = code;
      this.status = status;
    }
  }

  function icon(name, size = 20) {
    return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${iconPaths[name] || iconPaths.alert}</svg>`;
  }

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[character]);
  }

  function formatNumber(value) {
    return new Intl.NumberFormat("vi-VN").format(Number(value) || 0);
  }

  function formatBytes(value) {
    const size = Number(value) || 0;
    if (size < 1024) return `${size} B`;
    const units = ["KiB", "MiB", "GiB"];
    let amount = size / 1024;
    let unit = units[0];
    for (let index = 1; index < units.length && amount >= 1024; index += 1) {
      amount /= 1024;
      unit = units[index];
    }
    return `${amount.toFixed(amount >= 10 ? 0 : 1)} ${unit}`;
  }

  function formatTime(value) {
    const timestamp = Number(value) || 0;
    if (!timestamp) return "";
    const date = new Date(timestamp);
    const now = new Date();
    const sameDay = date.toDateString() === now.toDateString();
    if (sameDay) return date.toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit" });
    const yesterday = new Date(now);
    yesterday.setDate(now.getDate() - 1);
    if (date.toDateString() === yesterday.toDateString()) return "Hôm qua";
    return date.toLocaleDateString("vi-VN", { day: "2-digit", month: "2-digit" });
  }

  function initials(name) {
    const words = String(name || "?").trim().split(/\s+/);
    if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
    return `${words[0][0]}${words[words.length - 1][0]}`.toUpperCase();
  }

  function readStorage(key, fallback = "") {
    try { return localStorage.getItem(key) || fallback; } catch { return fallback; }
  }

  function writeStorage(key, value) {
    try { localStorage.setItem(key, value); } catch { /* Storage can be unavailable in private mode. */ }
  }

  function deviceName() {
    const saved = readStorage("nsm_device_name");
    if (saved) return saved;
    const source = /Android/i.test(navigator.userAgent) ? "Điện thoại Android" : /iPhone|iPad/i.test(navigator.userAgent) ? "iPhone / iPad" : "Điện thoại";
    writeStorage("nsm_device_name", source);
    return source;
  }

  function deviceInstallationId() {
    const saved = readStorage("nsm_device_installation");
    if (saved) return saved;
    const bytes = new Uint8Array(18);
    crypto.getRandomValues(bytes);
    const encoded = btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    const value = `devinstall_${encoded}`;
    writeStorage("nsm_device_installation", value);
    return value;
  }

  function applyTheme(theme) {
    state.theme = theme === "dark" ? "dark" : "light";
    document.documentElement.dataset.theme = state.theme;
    document.querySelector('meta[name="theme-color"]')?.setAttribute("content", state.theme === "dark" ? "#101511" : "#f3f5f2");
  }

  function applyMotion(motion) {
    state.motion = motion === "off" ? "off" : "on";
    document.documentElement.dataset.motion = state.motion;
  }

  let refreshPromise = null;

  async function performRefresh() {
    if (!refreshPromise) {
      refreshPromise = request("api/session/refresh", { method: "POST", body: "{}" }, false).finally(() => {
        refreshPromise = null;
      });
    }
    return refreshPromise;
  }

  function refreshSession() {
    if (navigator.locks?.request) {
      return navigator.locks.request("notistalker-session-refresh", performRefresh);
    }
    return performRefresh();
  }

  async function request(path, options = {}, retry = true) {
    const headers = new Headers(options.headers || {});
    headers.set("Accept", "application/json");
    headers.set("X-Notistalker-Client", "mobile-v1");
    if (options.body) headers.set("Content-Type", "application/json");
    let response;
    try {
      response = await fetch(new URL(path, baseUrl), { ...options, headers, credentials: "same-origin", cache: "no-store" });
    } catch (error) {
      if (error.name === "AbortError") throw error;
      throw new ApiError("Không thể kết nối máy Windows. Kiểm tra mạng rồi thử lại.", "network");
    }
    if (response.status === 401 && retry && path !== "api/session/refresh") {
      await refreshSession();
      return request(path, options, false);
    }
    let payload = {};
    try { payload = await response.json(); } catch { payload = {}; }
    if (!response.ok) {
      throw new ApiError(payload.message || "Yêu cầu không thành công.", payload.code || "server_error", response.status);
    }
    return payload;
  }

  function toast(message, kind = "info") {
    document.querySelector(".toast")?.remove();
    const node = document.createElement("div");
    node.className = `toast ${kind}`;
    node.setAttribute("role", kind === "error" ? "alert" : "status");
    node.innerHTML = `${icon(kind === "error" ? "alert" : "check", 18)}<span>${escapeHtml(message)}</span>`;
    app.appendChild(node);
    window.setTimeout(() => node.remove(), 3400);
  }

  function offlineBanner() {
    return navigator.onLine ? "" : '<div class="offline-banner">Đang ngoại tuyến. Dữ liệu đã tải vẫn xem được; thao tác mới cần mạng.</div>';
  }

  function bottomNav(active) {
    const unread = Number(state.bootstrap?.summary?.unread || 0);
    const badge = unread > 0 ? `<span class="nav-unread-badge">${unread > 99 ? "99+" : unread}</span>` : "";
    return `<nav class="bottom-nav" aria-label="Điều hướng chính">
      <button class="nav-item ${active === "home" ? "active" : ""}" data-screen="home"><span class="nav-icon">${icon("home")}</span>Tổng quan</button>
      <button class="nav-item ${active === "chats" ? "active" : ""}" data-screen="chats"><span class="nav-icon">${icon("chat")}${badge}</span>Tin nhắn</button>
      <button class="nav-item ${active === "settings" ? "active" : ""}" data-screen="settings"><span class="nav-icon">${icon("settings")}</span>Cài đặt</button>
    </nav>`;
  }

  function renderPair(mode = "idle", message = "") {
    state.screen = "pair";
    let visual = "";
    if (mode === "pairing") {
      visual = `<div class="pair-visual card"><span class="spinner"></span><strong>Đang xác nhận thiết bị...</strong><span>Mã ghép chỉ dùng một lần và sẽ hết hạn sau 5 phút.</span></div>`;
    } else if (mode === "success") {
      visual = `<div class="success-hero"><span class="success-check">${icon("check", 34)}</span><span class="eyebrow">GHÉP THIẾT BỊ</span><h1>Đã kết nối an toàn</h1><p>Điện thoại này có thể xem tin nhắn đã lưu và điều khiển bộ thu Zalo trên máy Windows.</p></div>
        <div class="pair-device card"><span class="avatar">PC</span><div><strong>Máy Windows</strong><span>Phòng làm việc</span></div><span class="device-check">${icon("check", 16)}</span></div>
        <div class="security-note">${icon("shield", 19)}<span>Mã ghép đã được sử dụng. Phiên truy cập được mã hóa và có thể thu hồi bất cứ lúc nào.</span></div>
        <button class="primary-button full" data-screen="home">Mở Notistalker ${icon("chevron", 18)}</button>`;
    } else {
      visual = `<div class="pair-hero"><span class="eyebrow">TRUY CẬP RIÊNG TƯ</span><h1>Ghép với máy Windows</h1><p>Quét mã QR được hiển thị trong ứng dụng Notistalker trên máy tính.</p></div>
        <div class="pair-visual card ${mode === "error" ? "error" : ""}"><span class="scan-frame">${icon(mode === "error" ? "alert" : "camera", 52)}</span><strong>${mode === "error" ? "Không thể ghép thiết bị" : "Sẵn sàng quét mã QR"}</strong><span>${escapeHtml(message || "Dùng camera điện thoại để quét mã QR trên máy Windows. Ứng dụng sẽ tự động xác nhận.")}</span></div>`;
    }
    app.innerHTML = `<main class="screen screen-pair">${mode === "success" ? "" : `<div class="pair-top"><span class="brand-mark"><img src="icon-192.png" alt=""></span><span class="brand-name">Notistalker</span></div>`}${visual}
      ${mode === "success" ? "" : `<div class="pair-steps"><div><span>1</span><p>Mở <strong>Notistalker</strong> trên máy Windows</p></div><div><span>2</span><p>Chọn mục <strong>Điện thoại</strong> và bật truy cập</p></div><div><span>3</span><p>Quét mã QR bằng camera điện thoại</p></div></div><div class="private-link">${icon("link", 16)}<span>Liên kết Cloudflare riêng tư</span><strong>••••••••</strong></div>`}
    </main>`;
    bindScreenButtons();
  }

  function connectionInfo() {
    const capture = state.bootstrap?.capture || { state: "stopped", message: "Chưa kết nối" };
    const online = ["online", "listening"].includes(capture.state);
    const busy = ["starting", "restoring", "connecting", "authenticating", "qr_pending", "qr_wait", "qr_scanned", "reconnecting", "stopping"].includes(capture.state);
    const labels = {
      online: "Đang hoạt động",
      listening: "Đang hoạt động",
      starting: "Đang kết nối",
      restoring: "Đang kết nối",
      connecting: "Đang kết nối",
      authenticating: "Đang kết nối",
      qr_pending: "Cần quét QR",
      qr_wait: "Cần quét QR",
      qr_scanned: "Đang xác nhận",
      reconnecting: "Đang thử lại",
      needs_qr: "Cần đăng nhập lại",
      fatal: "Cần kiểm tra",
      stopping: "Đang ngắt kết nối",
      stopped: "Đã ngắt kết nối",
      logged_out: "Chưa đăng nhập",
    };
    return { capture, online, busy, status: labels[capture.state] || "Chưa kết nối" };
  }

  function renderHome() {
    state.screen = "home";
    const summary = state.bootstrap?.summary || { conversations: 0, messages: 0, recalled: 0, unread: 0 };
    const connection = connectionInfo();
    const isStopping = connection.capture.state === "stopping";
    const title = connection.online
      ? "Bộ thu Zalo đang hoạt động"
      : isStopping
        ? "Đang ngắt kết nối..."
        : connection.busy
          ? "Đang thiết lập kết nối..."
          : "Bộ thu Zalo đang dừng";
    const description = connection.online ? "Tin nhắn mới đang được lưu trên máy Windows." : connection.capture.state === "needs_qr" ? "Cần hoàn tất đăng nhập QR trên máy Windows." : "Bạn vẫn có thể xem toàn bộ tin nhắn đã lưu.";
    const buttonText = connection.online
      ? "Ngắt kết nối bộ thu"
      : isStopping
        ? "Đang ngắt kết nối..."
        : connection.busy
          ? "Đang kết nối..."
          : "Kết nối bộ thu Zalo";
    const recent = state.conversations.slice(0, 2).map(conversationRow).join("");
    app.innerHTML = `<main class="screen">${offlineBanner()}
      <header class="app-header"><div><span class="greeting">Xin chào</span><h1>Tổng quan</h1></div><button class="icon-button" data-screen="settings" aria-label="Mở cài đặt">${icon("settings", 21)}</button></header>
      <section class="connection-card card ${connection.online ? "connected" : "disconnected"}" id="connection-card">
        <div class="connection-head"><span class="connection-icon" id="connection-icon">${icon(connection.online ? "cloud" : "power", 22)}</span><span class="status-pill ${connection.online ? "online" : "offline"}" id="connection-status"><span class="status-dot"></span>${escapeHtml(connection.status)}</span></div>
        <h2 id="connection-title">${escapeHtml(title)}</h2><p id="connection-description">${escapeHtml(description)}</p>
        <div class="connection-meta"><span class="status-dot"></span><span id="connection-message">${escapeHtml(connection.capture.message || "Trạng thái chưa xác định")}</span><span>•</span><span>Máy Windows</span></div>
        <button id="connection-action" class="${connection.online ? "danger-button" : "primary-button"} full" ${connection.busy || state.commandPending ? "disabled" : ""}>${icon("power", 18)}${escapeHtml(state.commandPending ? "Đang gửi lệnh..." : buttonText)}</button>
      </section>
      <section class="metric-grid" aria-label="Thống kê lưu trữ">
        <button class="metric card" data-screen="chats"><span class="metric-icon">${icon("chat", 18)}</span><strong data-metric="messages">${formatNumber(summary.messages)}</strong><span>Tin nhắn đã lưu</span></button>
        <button class="metric card" data-screen="chats"><span class="metric-icon">${icon("home", 18)}</span><strong data-metric="conversations">${formatNumber(summary.conversations)}</strong><span>Hội thoại</span></button>
        <button class="metric card unread-metric" data-filter="unread"><span class="metric-icon">${icon("bell", 18)}</span><strong data-metric="unread">${formatNumber(summary.unread)}</strong><span>Chưa đọc</span></button>
        <button class="metric card" data-filter="recalled"><span class="metric-icon">${icon("refresh", 18)}</span><strong data-metric="recalled">${formatNumber(summary.recalled)}</strong><span>Tin đã thu hồi</span></button>
      </section>
      <div class="section-heading"><h2>Hội thoại gần đây</h2><button class="text-button" data-screen="chats">Xem tất cả ${icon("chevron", 15)}</button></div>
      <section class="recent-list card" id="recent-list">${recent || '<div class="empty-state"><strong>Chưa có hội thoại</strong><span>Tin nhắn mới sẽ xuất hiện tại đây.</span></div>'}</section>
      <div class="private-card card"><span class="private-icon">${icon("link", 19)}</span><div><strong>Liên kết riêng tư đang bật</strong><span id="public-host">${escapeHtml(publicHost())}</span></div><span class="secure-dot"></span></div>
    </main>${bottomNav("home")}`;
    homeSignature = bootstrapHomeSignature(state.bootstrap);
    recentSignature = conversationSignature(state.conversations.slice(0, 2));
    bindScreenButtons();
    document.getElementById("connection-action")?.addEventListener("click", () => sendConnection(connection.online ? "disconnect" : "connect"));
  }

  function bootstrapHomeSignature(bootstrap) {
    return JSON.stringify({
      accountName: bootstrap?.accountName || "",
      summary: bootstrap?.summary || {},
      capture: bootstrap?.capture || {},
      publicUrl: bootstrap?.publicUrl || "",
    });
  }

  function conversationSignature(conversations) {
    return JSON.stringify(conversations || []);
  }

  function updateHome() {
    const summary = state.bootstrap?.summary || { conversations: 0, messages: 0, recalled: 0, unread: 0 };
    const connection = connectionInfo();
    const isStopping = connection.capture.state === "stopping";
    const title = connection.online
      ? "Bộ thu Zalo đang hoạt động"
      : isStopping
        ? "Đang ngắt kết nối..."
        : connection.busy
          ? "Đang thiết lập kết nối..."
          : "Bộ thu Zalo đang dừng";
    const description = connection.online ? "Tin nhắn mới đang được lưu trên máy Windows." : connection.capture.state === "needs_qr" ? "Cần hoàn tất đăng nhập QR trên máy Windows." : "Bạn vẫn có thể xem toàn bộ tin nhắn đã lưu.";
    const buttonText = connection.online
      ? "Ngắt kết nối bộ thu"
      : isStopping
        ? "Đang ngắt kết nối..."
        : connection.busy
          ? "Đang kết nối..."
          : "Kết nối bộ thu Zalo";
    const card = document.getElementById("connection-card");
    card?.classList.toggle("connected", connection.online);
    card?.classList.toggle("disconnected", !connection.online);
    const connectionIcon = document.getElementById("connection-icon");
    if (connectionIcon) connectionIcon.innerHTML = icon(connection.online ? "cloud" : "power", 22);
    const status = document.getElementById("connection-status");
    if (status) {
      status.className = `status-pill ${connection.online ? "online" : "offline"}`;
      status.innerHTML = `<span class="status-dot"></span>${escapeHtml(connection.status)}`;
    }
    const titleNode = document.getElementById("connection-title");
    if (titleNode) titleNode.textContent = title;
    const descriptionNode = document.getElementById("connection-description");
    if (descriptionNode) descriptionNode.textContent = description;
    const messageNode = document.getElementById("connection-message");
    if (messageNode) messageNode.textContent = connection.capture.message || "Trạng thái chưa xác định";
    const publicHostNode = document.getElementById("public-host");
    if (publicHostNode) publicHostNode.textContent = publicHost();
    document.querySelectorAll("[data-metric]").forEach((node) => {
      node.textContent = formatNumber(summary[node.dataset.metric] || 0);
    });
    const button = document.getElementById("connection-action");
    if (button) {
      button.className = `${connection.online ? "danger-button" : "primary-button"} full`;
      button.disabled = Boolean(connection.busy || state.commandPending);
      button.innerHTML = `${icon("power", 18)}${escapeHtml(state.commandPending ? "Đang gửi lệnh..." : buttonText)}`;
      button.onclick = () => sendConnection(connection.online ? "disconnect" : "connect");
    }
    const nav = document.querySelector(".bottom-nav");
    if (nav) {
      nav.outerHTML = bottomNav("home");
      bindScreenButtons();
    }
    homeSignature = bootstrapHomeSignature(state.bootstrap);
    updateRecentConversations();
  }

  function updateRecentConversations() {
    const section = document.getElementById("recent-list");
    if (!section) return;
    const recent = state.conversations.slice(0, 2);
    const signature = conversationSignature(recent);
    if (signature === recentSignature) return;
    recentSignature = signature;
    section.innerHTML = recent.map(conversationRow).join("") || '<div class="empty-state"><strong>Chưa có hội thoại</strong><span>Tin nhắn mới sẽ xuất hiện tại đây.</span></div>';
    bindScreenButtons();
  }

  function publicHost() {
    try {
      const url = new URL(state.bootstrap?.publicUrl || location.origin);
      return `${url.hostname}/r/••••••••`;
    } catch {
      return "Cloudflare Tunnel • riêng tư";
    }
  }

  function avatarUrl(hash) {
    return new URL(`api/avatar/${encodeURIComponent(hash)}`, baseUrl).href;
  }

  function renderAvatarHtml({ name, hash = "", memberHashes = [], isGroup = false, memberCount = 0, small = false, isAdmin = false }) {
    const sizeClass = small ? "avatar avatar-small" : "avatar";
    let inner = escapeHtml(initials(name));
    if (hash) {
      inner = `<img class="avatar-img" src="${escapeHtml(avatarUrl(hash))}" alt="${escapeHtml(name)}" loading="lazy" decoding="async">`;
    } else if (isGroup && Array.isArray(memberHashes) && memberHashes.length >= 2) {
      const imgs = memberHashes.slice(0, 4).map((h) => `<img src="${escapeHtml(avatarUrl(h))}" alt="" loading="lazy" decoding="async">`).join("");
      inner = `<span class="avatar-collage count-${Math.min(4, memberHashes.length)}">${imgs}</span>`;
    }
    const groupBadge = isGroup && !small
      ? `<span class="avatar-group-badge">${memberCount > 0 ? escapeHtml(String(memberCount)) : "N"}</span>`
      : "";
    const adminBadge = isAdmin ? `<span class="avatar-admin-badge" title="Trưởng/phó nhóm">🔑</span>` : "";
    return `<span class="avatar-wrap ${small ? "small" : ""}"><span class="${sizeClass}">${inner}</span>${groupBadge}${adminBadge}</span>`;
  }

  function conversationRow(conversation) {
    const unread = Number(conversation.unreadCount || 0);
    const avatarHtml = renderAvatarHtml({
      name: conversation.name,
      hash: conversation.avatarHash || "",
      memberHashes: conversation.memberAvatarHashes || [],
      isGroup: conversation.kind === "group",
      memberCount: conversation.memberCount || 0,
    });
    const unreadBadge = unread > 0 ? `<span class="unread-badge">${unread > 99 ? "99+" : unread}</span>` : "";
    const unreadDot = unread > 0 ? '<span class="avatar-unread-dot" aria-hidden="true"></span>' : "";
    return `<button class="conversation-row ${unread > 0 ? "unread" : ""}" data-thread="${escapeHtml(conversation.threadId)}"><span class="avatar-wrap">${avatarHtml}${unreadDot}</span><span class="conversation-copy"><span class="conversation-title"><strong>${escapeHtml(conversation.name)}</strong>${unreadBadge}<time>${escapeHtml(formatTime(conversation.lastTimestamp))}</time></span><span class="conversation-preview ${conversation.recalledCount && conversation.lastMessage === "Tin nhắn đã thu hồi" ? "recalled-preview" : ""}">${escapeHtml(conversation.lastMessage)}</span></span></button>`;
  }

  function renderChats() {
    state.screen = "chats";
    conversationListSignature = "";
    app.innerHTML = `<main class="screen">${offlineBanner()}
      <header class="app-header"><div><span class="greeting">Lưu trữ cục bộ</span><h1>Tin nhắn đã lưu</h1></div><span class="count-badge">${formatNumber(state.bootstrap?.summary?.conversations || 0)}</span></header>
      <label class="search-box">${icon("search", 18)}<input id="conversation-search" type="search" value="${escapeHtml(state.search)}" placeholder="Tìm hội thoại hoặc tin nhắn" aria-label="Tìm hội thoại hoặc tin nhắn" autocomplete="off"></label>
      <div class="filter-row"><button class="filter-pill ${state.filter === "all" ? "active" : ""}" data-filter="all">Tất cả</button><button class="filter-pill ${state.filter === "unread" ? "active" : ""}" data-filter="unread">Chưa đọc <span>${formatNumber(state.bootstrap?.summary?.unread || 0)}</span></button><button class="filter-pill ${state.filter === "recalled" ? "active" : ""}" data-filter="recalled">Đã thu hồi <span>${formatNumber(state.bootstrap?.summary?.recalled || 0)}</span></button><span class="list-total" id="list-total"></span></div>
      <section class="thread-list card" id="thread-list" aria-live="polite"></section>
      <div class="archive-note">${icon("shield", 17)}<span>Tin nhắn vẫn được giữ lại khi người gửi thu hồi.</span></div>
    </main>${bottomNav("chats")}`;
    bindScreenButtons();
    updateConversationList();
    let timer = 0;
    document.getElementById("conversation-search")?.addEventListener("input", (event) => {
      state.search = event.target.value;
      window.clearTimeout(timer);
      timer = window.setTimeout(() => loadConversations(false), 260);
    });
  }

  function updateConversationHeader() {
    const badge = document.querySelector(".count-badge");
    if (badge) badge.textContent = formatNumber(state.bootstrap?.summary?.conversations || 0);
    document.querySelectorAll(".filter-row [data-filter]").forEach((button) => {
      button.classList.toggle("active", button.dataset.filter === state.filter);
      const count = button.querySelector("span");
      if (count && button.dataset.filter === "unread") count.textContent = formatNumber(state.bootstrap?.summary?.unread || 0);
      if (count && button.dataset.filter === "recalled") count.textContent = formatNumber(state.bootstrap?.summary?.recalled || 0);
    });
  }

  function updateConversationList() {
    if (state.screen === "home") updateRecentConversations();
    updateConversationHeader();
    const list = document.getElementById("thread-list");
    if (!list) return;
    const total = document.getElementById("list-total");
    if (total) total.textContent = `${state.conversations.length} hội thoại`;
    const signature = JSON.stringify({
      items: state.conversations,
      cursor: state.conversationCursor,
      hasMore: state.conversationHasMore,
    });
    const loadMore = list.querySelector(".load-more-conversations");
    if (loadMore) {
      loadMore.disabled = state.conversationsLoading;
      loadMore.textContent = state.conversationsLoading ? "Đang tải..." : "Tải thêm hội thoại";
    }
    if (signature === conversationListSignature) return;
    conversationListSignature = signature;
    if (!state.conversations.length) {
      list.innerHTML = `<div class="empty-state">${icon("search", 28)}<strong>Không tìm thấy hội thoại</strong><span>Thử một từ khóa khác.</span></div>`;
      return;
    }
    list.innerHTML = state.conversations.map(conversationRow).join("");
    bindScreenButtons();
    if (state.conversationHasMore) {
      const button = element("button", "secondary-button full load-more-conversations", state.conversationsLoading ? "Đang tải..." : "Tải thêm hội thoại");
      button.disabled = state.conversationsLoading;
      button.addEventListener("click", () => loadConversations(true, true));
      list.appendChild(button);
    }
  }

  function activeConversation() {
    return state.conversations.find((conversation) => conversation.threadId === state.activeThread) || { name: "Hội thoại", kind: "user" };
  }

  function renderChat() {
    state.screen = "chat";
    const conversation = activeConversation();
    const headerAvatar = renderAvatarHtml({
      name: conversation.name,
      hash: conversation.avatarHash || "",
      memberHashes: conversation.memberAvatarHashes || [],
      isGroup: conversation.kind === "group",
      memberCount: conversation.memberCount || 0,
      small: true,
    });
    const subParts = [conversation.kind === "group" ? "Hội thoại nhóm" : "Hội thoại cá nhân"];
    if (conversation.kind === "group" && conversation.memberCount > 0) subParts.push(`${conversation.memberCount} thành viên`);
    subParts.push("đã lưu");
    app.innerHTML = `<main class="screen screen-chat">
      <header class="chat-header"><button class="icon-button" data-screen="chats" aria-label="Quay lại danh sách">${icon("back", 21)}</button>${headerAvatar}<div class="chat-header-copy"><strong>${escapeHtml(conversation.name)}</strong><span>${escapeHtml(subParts.join(" • "))}</span></div><button class="icon-button" id="chat-refresh" aria-label="Làm mới tin nhắn">${icon("refresh", 19)}</button></header>
      <div class="chat-toolbar"><span>${icon("shield", 14)} Lưu cục bộ trên máy Windows</span><span id="chat-count"></span></div>
      <section class="message-list" id="message-list" aria-live="polite"></section>
    </main>`;
    bindScreenButtons();
    document.getElementById("chat-refresh")?.addEventListener("click", () => loadMessages(false, { scrollBottom: true }));
  }

  function messageSignature(messages) {
    return JSON.stringify(messages || []);
  }

  function getThreadCache(threadId) {
    const entry = threadCache.get(threadId);
    if (!entry) return null;
    threadCache.delete(threadId);
    threadCache.set(threadId, entry);
    return entry;
  }

  function storeThreadCache(threadId, latestSignature = "") {
    const entry = {
      messages: state.messages,
      nextCursor: state.nextCursor,
      hasMore: state.hasMore,
      latestSignature: latestSignature || messageSignature(state.messages.slice(-50)),
    };
    threadCache.delete(threadId);
    threadCache.set(threadId, entry);
    while (threadCache.size > THREAD_CACHE_LIMIT) threadCache.delete(threadCache.keys().next().value);
  }

  function renderMessageControls() {
    const list = document.getElementById("message-list");
    if (!list) return;
    const count = document.getElementById("chat-count");
    if (count) count.textContent = state.chatLoading ? "Đang tải..." : `${formatNumber(state.messages.length)} tin`;
    let marker = list.querySelector(":scope > .page-marker");
    if (!marker) {
      marker = element("div", "page-marker");
      list.prepend(marker);
    }
    marker.innerHTML = `<span></span>${state.chatLoading ? "Đang tải..." : state.hasMore ? "Tải thêm tin cũ" : "Đã tải hết tin nhắn"}<span></span>`;
    let button = list.querySelector(":scope > #load-more");
    if (state.hasMore && !state.chatLoading) {
      if (!button) {
        button = element("button", "secondary-button load-more");
        button.id = "load-more";
        button.innerHTML = `${icon("refresh", 16)} Tải thêm`;
        button.addEventListener("click", () => loadMessages(true));
        marker.after(button);
      }
    } else {
      button?.remove();
    }
    const empty = list.querySelector(":scope > .empty-state");
    if (!state.messages.length && !state.chatLoading) {
      if (!empty) {
        const node = element("div", "empty-state");
        node.innerHTML = `${icon("chat", 28)}<strong>Chưa có tin nhắn phù hợp</strong><span>Tin nhắn mới sẽ xuất hiện tại đây.</span>`;
        list.appendChild(node);
      }
    } else {
      empty?.remove();
    }
  }

  function renderMessageList() {
    const list = document.getElementById("message-list");
    if (!list) return;
    list.replaceChildren();
    renderMessageControls();
    const fragment = document.createDocumentFragment();
    state.messages.forEach((message) => fragment.appendChild(messageNode(message)));
    list.appendChild(fragment);
  }

  function mergeMessages(latest, existing) {
    const byId = new Map((existing || []).map((message) => [message.id, message]));
    (latest || []).forEach((message) => byId.set(message.id, message));
    return [...byId.values()].sort((left, right) =>
      Number(left.timestamp || left.receivedTimestamp || 0) - Number(right.timestamp || right.receivedTimestamp || 0)
      || Number(left.receivedTimestamp || 0) - Number(right.receivedTimestamp || 0)
      || String(left.id).localeCompare(String(right.id))
    );
  }

  function syncRenderedMessages() {
    const list = document.getElementById("message-list");
    if (!list) return;
    const existing = new Map([...list.querySelectorAll(":scope > .message[data-message-id]")].map((node) => [node.dataset.messageId, node]));
    const desiredIds = new Set(state.messages.map((message) => message.id));
    existing.forEach((node, id) => {
      if (!desiredIds.has(id)) node.remove();
    });
    let reference = null;
    for (let index = state.messages.length - 1; index >= 0; index -= 1) {
      const message = state.messages[index];
      const signature = messageSignature([message]);
      let node = existing.get(message.id);
      if (!node || node.dataset.signature !== signature) {
        const replacement = messageNode(message);
        node?.replaceWith(replacement);
        node = replacement;
      }
      if (node.parentNode !== list || node.nextElementSibling !== reference) list.insertBefore(node, reference);
      reference = node;
    }
    renderMessageControls();
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function mediaUrl(media) {
    return new URL(`api/media/${encodeURIComponent(media.id)}`, baseUrl).href;
  }

  function mediaDownloadUrl(media) {
    const url = new URL(mediaUrl(media));
    url.searchParams.set("download", "1");
    return url;
  }

  function isIos() {
    return /iPad|iPhone|iPod/.test(navigator.userAgent)
      || (navigator.platform === "MacIntel" && Number(navigator.maxTouchPoints || 0) > 1);
  }

  function storedMedia(mediaId) {
    return state.messages.flatMap((message) => message.media || []).find((media) => media.id === mediaId) || null;
  }

  function cancelMediaDownloadRequests() {
    mediaDownloadControllers.forEach((controller) => controller.abort());
    mediaDownloadControllers.clear();
  }

  function waitForMediaPoll() {
    return new Promise((resolve) => window.setTimeout(resolve, MEDIA_POLL_INTERVAL_MS));
  }

  function setDownloadStatus(button, message, kind = "") {
    const root = button?.closest(".media-download-controls, .lightbox");
    const status = root?.querySelector(".media-download-status");
    if (!status) return;
    status.textContent = message;
    status.hidden = !message;
    status.classList.toggle("error", kind === "error");
  }

  function mediaDownloadButton(media, className = "media-download-button") {
    const button = element("button", className);
    button.type = "button";
    button.innerHTML = `${icon("download", 16)}<span>Tải về máy</span>`;
    button.setAttribute("aria-label", `Tải ${media.originalName || "tệp đính kèm"} về máy`);
    button.title = "Tải tệp về máy";
    button.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      downloadMedia(media, button);
    });
    return button;
  }

  function mediaDownloadControls(media) {
    const controls = element("div", "media-download-controls");
    controls.dataset.mediaId = media.id;
    const status = element("p", "media-download-status");
    status.hidden = true;
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    const hint = element("p", "media-download-hint", IOS_DOWNLOAD_HINT);
    hint.hidden = !isIos();
    controls.append(mediaDownloadButton(media), status, hint);
    return controls;
  }

  function safeDownloadFilename(value) {
    const cleaned = String(value || "tệp")
      .replace(/[\\/:*?"<>|\u0000-\u001f]/g, "_")
      .replace(/^\.+$/, "tệp")
      .slice(0, 180);
    return cleaned || "tệp";
  }

  async function sha256Hex(blob) {
    const digest = await crypto.subtle.digest("SHA-256", await blob.arrayBuffer());
    return [...new Uint8Array(digest)].map((value) => value.toString(16).padStart(2, "0")).join("");
  }

  function triggerBrowserDownload(blob, filename) {
    const objectUrl = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = objectUrl;
    anchor.download = filename;
    anchor.rel = "noopener";
    anchor.style.display = "none";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 60_000);
  }

  async function saveDownloadedBlob(blob, filename, type) {
    if (isIos() && navigator.share) {
      const file = new File([blob], filename, { type });
      if (!navigator.canShare || navigator.canShare({ files: [file] })) {
        try {
          await navigator.share({ files: [file], title: filename });
          return "shared";
        } catch (error) {
          if (error.name === "AbortError") return "cancelled";
          throw error;
        }
      }
    }
    triggerBrowserDownload(blob, filename);
    return "downloaded";
  }

  async function fetchDownloadResponse(url, retry = true) {
    let response = await fetch(url, { credentials: "same-origin", cache: "no-store" });
    if (response.status === 401 && retry) {
      await refreshSession();
      response = await fetchDownloadResponse(url, false);
    }
    return response;
  }

  async function downloadMedia(media, button = null) {
    const root = button?.closest(".media-download-controls, .lightbox");
    const hint = root?.querySelector(".media-download-hint, .lightbox-download-hint");
    const label = button?.querySelector("span");
    const originalLabel = label?.textContent || "";
    if (button) button.disabled = true;
    if (label) label.textContent = "Đang tải...";
    setDownloadStatus(button, "Đang tải tệp về máy và kiểm tra checksum...");
    try {
      await refreshSession();
      const response = await fetchDownloadResponse(mediaDownloadUrl(media).href);
      if (!response.ok) {
        let message = "Máy Windows chưa trả được tệp.";
        try {
          const payload = await response.clone().json();
          message = payload.message || message;
        } catch {}
        throw new ApiError(message, "media_unavailable", response.status);
      }
      const contentType = String(response.headers.get("content-type") || media.mime || "application/octet-stream");
      if (contentType.includes("application/json")) {
        throw new ApiError("Máy Windows trả về dữ liệu không phải tệp.", "invalid_media_response", response.status);
      }
      setDownloadStatus(button, "Đang kiểm tra SHA-256...");
      const blob = await response.blob();
      const expectedHash = String(media.sha256 || "").toLowerCase();
      if (/^[a-f0-9]{64}$/.test(expectedHash)) {
        const actualHash = await sha256Hex(blob);
        if (actualHash !== expectedHash) {
          throw new ApiError("Tệp tải về không khớp checksum; đã dừng để tránh lưu nhầm dữ liệu.", "checksum_mismatch");
        }
      }
      if (hint) hint.hidden = false;
      const filename = safeDownloadFilename(media.originalName || `tệp-${media.id.slice(0, 8)}`);
      const result = await saveDownloadedBlob(blob, filename, contentType);
      setDownloadStatus(
        button,
        result === "shared" ? "Đã mở chia sẻ; chọn Lưu vào Files để hoàn tất." : result === "cancelled" ? "Đã hủy lưu tệp." : "Đã tải tệp về máy.",
      );
    } catch (error) {
      setDownloadStatus(button, error.message || "Không thể tải tệp.", "error");
      handleError(error);
    } finally {
      if (button) button.disabled = false;
      if (label) label.textContent = originalLabel;
    }
  }

  async function waitForMediaAvailable(mediaId, threadId, controller, onProgress) {
    let terminalPolls = 0;
    let polls = 0;
    while (!controller.signal.aborted) {
      if (!state.bootstrap || state.activeThread !== threadId) return null;
      if (state.screen === "chat" && document.visibilityState === "visible") {
        await loadMessages(false);
        polls += 1;
        if (!state.bootstrap || state.screen !== "chat" || state.activeThread !== threadId || controller.signal.aborted) return null;
        const media = storedMedia(mediaId);
        if (media?.available) return media;
        if (media && ["failed", "expired", "missing", "skipped_too_large"].includes(media.state)) {
          terminalPolls += 1;
          if (terminalPolls >= 3) {
            throw new ApiError("Máy Windows chưa tải được tệp. Hãy kiểm tra kết nối Zalo rồi thử lại.", "media_unavailable");
          }
        } else {
          terminalPolls = 0;
        }
        onProgress?.(`Máy Windows đang tải tệp... đã kiểm tra ${polls} lần.`);
      } else {
        onProgress?.("Tạm dừng kiểm tra khi ứng dụng đang ở nền.");
      }
      await waitForMediaPoll();
    }
    return null;
  }

  async function requestMediaDownload(media, container) {
    if (mediaDownloadControllers.has(media.id)) return;
    const threadId = state.activeThread;
    const controller = new AbortController();
    mediaDownloadControllers.set(media.id, controller);
    const button = container.querySelector("[data-request-download]");
    const label = button?.querySelector("span");
    const originalLabel = label?.textContent || "Tải về máy";
    const progress = container.querySelector(".media-download-progress");
    const status = container.querySelector(".media-download-status");
    if (button) button.disabled = true;
    if (label) label.textContent = "Đang gửi yêu cầu...";
    if (progress) progress.hidden = false;
    if (status) {
      status.textContent = "Đang gửi yêu cầu tải tệp...";
      status.hidden = false;
      status.classList.remove("error");
    }
    try {
      await request(`api/media/${encodeURIComponent(media.id)}/request-download`, {
        method: "POST",
        body: "{}",
        signal: controller.signal,
      });
      if (controller.signal.aborted || !state.bootstrap || state.activeThread !== threadId) return;
      if (status) status.textContent = "Đã gửi yêu cầu. Đang chờ máy Windows tải tệp...";
      const available = await waitForMediaAvailable(media.id, threadId, controller, (message) => {
        if (status?.isConnected) {
          status.textContent = message;
          status.hidden = false;
        }
      });
      if (!available) return;
      if (progress) progress.hidden = true;
      const readyControls = document.querySelector(`.media-download-controls[data-media-id="${available.id}"]`);
      await downloadMedia(available, readyControls?.querySelector(".media-download-button") || null);
    } catch (error) {
      if (controller.signal.aborted) return;
      if (status?.isConnected) {
        status.textContent = error.message || "Không thể tải tệp.";
        status.hidden = false;
        status.classList.add("error");
      }
      handleError(error);
    } finally {
      mediaDownloadControllers.delete(media.id);
      if (container.isConnected) {
        if (progress) progress.hidden = true;
        if (button) button.disabled = false;
        if (label) label.textContent = originalLabel;
      }
    }
  }

  function messageNode(message) {
    const unread = message.isRead === false;
    const row = element("div", `message ${message.isSelf ? "self" : ""} ${message.isRecalled ? "recalled" : ""} ${unread ? "unread" : ""}`);
    row.dataset.messageId = message.id;
    row.dataset.signature = messageSignature([message]);
    if (!message.isSelf) {
      const avHolder = document.createElement("span");
      avHolder.innerHTML = renderAvatarHtml({
        name: message.sender,
        hash: message.senderAvatarHash || "",
        small: true,
        isAdmin: Boolean(message.senderIsAdmin),
      });
      row.appendChild(avHolder.firstElementChild);
    }
    const content = element("div", "message-content");
    if (!message.isSelf) content.appendChild(element("span", "sender-name", message.sender));
    const bubble = element("div", `bubble ${message.isRecalled ? "recalled-bubble" : ""} ${unread ? "unread-bubble" : ""}`);
    if (unread) bubble.appendChild(element("span", "message-unread-tag", "Chưa đọc"));
    if (message.quote) {
      const quote = element("div", "quote");
      if (message.quote.senderName) quote.appendChild(element("strong", "", message.quote.senderName));
      quote.appendChild(element("span", "", message.quote.text));
      bubble.appendChild(quote);
    }
    if (message.isRecalled) {
      const label = element("div", "recalled-label");
      label.innerHTML = `${icon("refresh", 14)} Đã thu hồi`;
      bubble.appendChild(label);
    }
    if (message.kind === "text" || !message.media?.length) {
      bubble.appendChild(element("p", "", message.text || (message.isRecalled ? "Tin nhắn đã thu hồi" : "Tin nhắn")));
    }
    (message.media || []).forEach((media) => bubble.appendChild(mediaNode(media, message.id)));
    if (Array.isArray(message.reactions) && message.reactions.length) {
      const rxRow = element("div", "reaction-row");
      message.reactions.slice(0, 6).forEach((rx) => {
        if (!rx?.icon || !rx?.count) return;
        rxRow.appendChild(element("span", "reaction-pill", `${rx.icon} ${rx.count}`));
      });
      if (rxRow.childElementCount) bubble.appendChild(rxRow);
    }
    content.appendChild(bubble);
    const time = element("time", "", formatTime(message.timestamp));
    if (message.isSelf) time.insertAdjacentHTML("beforeend", icon("check", 13));
    content.appendChild(time);
    row.appendChild(content);
    return row;
  }

  function mediaNode(media, messageId = "") {
    const mime = String(media.mime || "");
    if (!media.available) {
      const unavailable = element("div", "media-unavailable");
      unavailable.dataset.mediaState = media.state || "";
      unavailable.appendChild(element("strong", "", media.originalName || "Tệp đính kèm"));
      unavailable.appendChild(element(
        "span",
        "",
        media.state === "skipped_too_large" ? "Tệp vượt giới hạn tự động tải. Bạn có thể yêu cầu tải lại." : "Tệp chưa tải được. Bạn có thể yêu cầu máy Windows tải tệp.",
      ));
      const button = element("button", "media-download-button");
      button.type = "button";
      button.dataset.requestDownload = "1";
      button.innerHTML = `${icon("download", 16)}<span>Tải về máy</span>`;
      button.setAttribute("aria-label", `Yêu cầu tải ${media.originalName || "tệp đính kèm"} về máy`);
      button.addEventListener("click", (event) => {
        event.preventDefault();
        event.stopPropagation();
        requestMediaDownload(media, unavailable);
      });
      const progress = element("progress", "media-download-progress");
      progress.max = 100;
      progress.hidden = true;
      progress.setAttribute("aria-label", "Tiến trình tải tệp trên máy Windows");
      const status = element("p", "media-download-status");
      status.hidden = true;
      status.setAttribute("role", "status");
      status.setAttribute("aria-live", "polite");
      unavailable.append(button, progress, status);
      return unavailable;
    }
    const url = mediaUrl(media);
    if (media.kind === "image" || media.kind === "sticker" || mime.startsWith("image/")) {
      const figure = element("figure", "image-attachment");
      const image = document.createElement("img");
      image.width = 800;
      image.height = 600;
      image.src = url;
      image.alt = media.originalName || "Ảnh đính kèm";
      image.loading = "lazy";
      image.decoding = "async";
      image.addEventListener("error", () => {
        if (figure.querySelector(".media-preview-error")) return;
        image.hidden = true;
        figure.appendChild(element("div", "media-preview-error", "Không thể tải ảnh. Hãy làm mới phiên đăng nhập hoặc thử tải tệp."));
      });
      figure.appendChild(image);
      if (media.originalName || media.size) figure.appendChild(element("figcaption", "media-caption", `${media.originalName || "Ảnh"}${media.size ? ` • ${formatBytes(media.size)}` : ""}`));
      figure.appendChild(mediaDownloadControls(media));
      image.tabIndex = 0;
      image.setAttribute("role", "button");
      image.setAttribute("aria-label", `Xem ảnh ${media.originalName || "đính kèm"}`);
      image.addEventListener("click", () => openLightbox(media.id));
      image.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          openLightbox(media.id);
        }
      });
      return figure;
    }
    if (media.kind === "video" || mime.startsWith("video/")) {
      const wrapper = element("div", "video-attachment");
      const video = document.createElement("video");
      video.src = url;
      video.controls = true;
      video.preload = "metadata";
      video.playsInline = true;
      video.addEventListener("error", () => {
        if (wrapper.querySelector(".media-playback-error")) return;
        wrapper.appendChild(element("p", "media-playback-error", "Không phát được video. Bạn vẫn có thể tải tệp về máy."));
      });
      wrapper.append(video, mediaDownloadControls(media));
      return wrapper;
    }
    if (media.kind === "audio" || mime.startsWith("audio/")) {
      const wrapper = element("div", "audio-attachment");
      const audio = document.createElement("audio");
      audio.src = url;
      audio.controls = true;
      audio.preload = "none";
      audio.addEventListener("error", () => {
        if (wrapper.querySelector(".media-playback-error")) return;
        wrapper.appendChild(element("p", "media-playback-error", "Không phát được âm thanh. Bạn vẫn có thể tải tệp về máy."));
      });
      wrapper.append(audio, mediaDownloadControls(media));
      return wrapper;
    }
    const file = element("div", "file-attachment media-file-card");
    file.innerHTML = `<span class="file-icon">${icon("file", 22)}</span><span><strong>${escapeHtml(media.originalName || "Tệp đính kèm")}</strong><small>${escapeHtml(formatBytes(media.size))} • ${mime === "application/pdf" ? "PDF • Đã tải" : "Đã tải"}</small></span>${icon("download", 18)}`;
    const wrapper = element("div", "file-attachment-wrapper");
    wrapper.append(file, mediaDownloadControls(media));
    return wrapper;
  }

  async function markThreadRead(threadId) {
    if (!threadId || state.threadsReadInFlight.has(threadId)) return;
    const conversation = state.conversations.find((item) => item.threadId === threadId);
    const cached = threadCache.get(threadId);
    const targetMessages = state.activeThread === threadId ? state.messages : cached?.messages || [];
    const hasUnread = Number(conversation?.unreadCount || 0) > 0 || targetMessages.some((message) => message.isRead === false);
    if (!hasUnread) return;
    state.threadsReadInFlight.add(threadId);
    try {
      const data = await request(`api/conversations/${encodeURIComponent(threadId)}/read`, {
        method: "POST",
        body: JSON.stringify({ isRead: true }),
      });
      if (conversation) conversation.unreadCount = 0;
      targetMessages.forEach((message) => {
        message.isRead = true;
        message.readAt = Number(data.serverTime || Date.now());
      });
      if (state.activeThread === threadId) {
        const messagesById = new Map(targetMessages.map((message) => [message.id, message]));
        document.querySelectorAll("#message-list > .message[data-message-id]").forEach((row) => {
          const message = messagesById.get(row.dataset.messageId);
          if (!message) return;
          row.classList.remove("unread");
          row.querySelector(".bubble")?.classList.remove("unread-bubble");
          row.querySelector(".message-unread-tag")?.remove();
          row.dataset.signature = messageSignature([message]);
        });
        storeThreadCache(threadId);
      } else if (cached) {
        cached.messages = targetMessages;
        cached.latestSignature = messageSignature(targetMessages.slice(-50));
      }
      if (state.bootstrap?.summary) {
        state.bootstrap.summary.unread = Math.max(0, Number(state.bootstrap.summary.unread || 0) - Number(data.changed || 0));
      }
      if (state.screen === "chats") updateConversationList();
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 404)) handleError(error);
    } finally {
      state.threadsReadInFlight.delete(threadId);
    }
  }

  function lightboxImages() {
    return state.messages.flatMap((message) => message.media || []).filter((media) =>
      media.available && (media.kind === "image" || media.kind === "sticker" || String(media.mime || "").startsWith("image/"))
    );
  }

  function openLightbox(mediaId) {
    const images = lightboxImages();
    const index = images.findIndex((media) => media.id === mediaId);
    if (index < 0) return;
    state.lightbox = images;
    state.lightboxIndex = index;
    renderLightbox();
  }

  function renderLightbox() {
    document.querySelector(".lightbox")?.remove();
    const media = state.lightbox[state.lightboxIndex];
    if (!media) return;
    const overlay = element("div", "lightbox");
    overlay.setAttribute("role", "dialog");
    overlay.setAttribute("aria-modal", "true");
    overlay.setAttribute("aria-label", media.originalName || "Xem ảnh");

    const top = element("div", "lightbox-top");
    const caption = element("span", "lightbox-caption", `${media.originalName || "Ảnh"} • ${formatBytes(media.size)}`);
    const close = element("button", "lightbox-button", "");
    close.innerHTML = icon("close", 24);
    close.setAttribute("aria-label", "Đóng ảnh");
    close.addEventListener("click", closeLightbox);
    const download = mediaDownloadButton(media, "lightbox-download");
    top.append(caption, download, close);

    const image = document.createElement("img");
    image.src = mediaUrl(media);
    image.alt = media.originalName || "Ảnh đính kèm";

    const previous = element("button", "lightbox-button lightbox-prev", "");
    previous.innerHTML = icon("back", 26);
    previous.setAttribute("aria-label", "Ảnh trước");
    previous.addEventListener("click", (event) => {
      event.stopPropagation();
      state.lightboxIndex = (state.lightboxIndex - 1 + state.lightbox.length) % state.lightbox.length;
      renderLightbox();
    });
    const next = element("button", "lightbox-button lightbox-next", "");
    next.innerHTML = icon("chevron", 26);
    next.setAttribute("aria-label", "Ảnh sau");
    next.addEventListener("click", (event) => {
      event.stopPropagation();
      state.lightboxIndex = (state.lightboxIndex + 1) % state.lightbox.length;
      renderLightbox();
    });
    previous.hidden = state.lightbox.length < 2;
    next.hidden = state.lightbox.length < 2;
    const downloadStatus = element("p", "media-download-status lightbox-download-status");
    downloadStatus.hidden = true;
    downloadStatus.setAttribute("role", "status");
    downloadStatus.setAttribute("aria-live", "polite");
    const downloadHint = element("p", "lightbox-download-hint", IOS_DOWNLOAD_HINT);
    downloadHint.hidden = !isIos();
    overlay.append(top, previous, image, next, downloadStatus, downloadHint);
    overlay.addEventListener("click", (event) => {
      if (event.target === overlay) closeLightbox();
    });
    app.appendChild(overlay);
    document.body.classList.add("lightbox-open");
    close.focus();
  }

  function closeLightbox() {
    document.querySelector(".lightbox")?.remove();
    document.body.classList.remove("lightbox-open");
    state.lightbox = [];
    state.lightboxIndex = 0;
  }

  function renderSettings() {
    state.screen = "settings";
    const limits = state.bootstrap?.limits || { imageLimit: 25 * MIB, fileLimit: 100 * MIB, videoLimit: 250 * MIB };
    const rows = [
      { key: "imageLimit", label: "Ảnh & Sticker", icon: "image", max: 1024, value: Math.round(limits.imageLimit / MIB) },
      { key: "fileLimit", label: "Tài liệu & Tệp", icon: "file", max: 4096, value: Math.round(limits.fileLimit / MIB) },
      { key: "videoLimit", label: "Audio & Video", icon: "video", max: 8192, value: Math.round(limits.videoLimit / MIB) },
    ];
    app.innerHTML = `<main class="screen">${offlineBanner()}
      <header class="app-header"><div><span class="greeting">Riêng tư & lưu trữ</span><h1>Cài đặt</h1></div><span class="settings-shield">${icon("shield", 21)}</span></header>
      <section class="settings-section"><div class="section-heading"><h2>Tự động tải phương tiện</h2></div><p class="section-description">Chỉ tải tệp nhỏ hơn hoặc bằng giới hạn bạn chọn.</p>
        <div class="preset-row"><button data-preset="10,25,50">Tiết kiệm</button><button data-preset="25,100,250">Mặc định</button><button data-preset="50,500,1024">Mở rộng</button></div>
        <div class="limits-card card">${rows.map((row) => `<div class="limit-row"><div class="limit-label"><span class="limit-icon">${icon(row.icon, 19)}</span><div><strong>${row.label}</strong><span id="${row.key}-label">Tối đa ${formatNumber(row.value)} MiB</span></div></div><input id="${row.key}" data-limit="${row.key}" type="range" min="1" max="${row.max}" value="${row.value}" aria-label="Giới hạn ${row.label}"><div class="range-labels"><span>1 MiB</span><span>${formatNumber(row.max)} MiB</span></div></div>`).join("")}</div>
        <button id="save-limits" class="primary-button full">${icon("download", 18)} Lưu giới hạn tải</button>
      </section>
      <section class="settings-section"><div class="section-heading"><h2>Giao diện</h2></div>
        <button class="settings-action card" id="theme-toggle"><span class="limit-icon">${icon(state.theme === "dark" ? "sun" : "moon", 19)}</span><div><strong>Giao diện tối</strong><span>${state.theme === "dark" ? "Đang bật" : "Đang tắt"}</span></div><span class="toggle ${state.theme === "dark" ? "on" : ""}"><span></span></span></button>
        <button class="settings-action card" id="motion-toggle" aria-pressed="${state.motion === "on"}"><span class="limit-icon">${icon("motion", 19)}</span><div><strong>Hiệu ứng chuyển động</strong><span>${state.motion === "on" ? "Đang bật" : "Đang tắt"}</span></div><span class="toggle ${state.motion === "on" ? "on" : ""}"><span></span></span></button>
      </section>
      <section class="settings-section"><div class="section-heading"><h2>Kết nối & bảo mật</h2></div>
        <div class="security-card card"><span class="security-card-icon">${icon("shield", 22)}</span><div><strong>Liên kết riêng tư</strong><p>Thiết bị đã được ghép bằng mã dùng một lần.</p><span class="security-tags"><span>AES-256-GCM</span><span>Cloudflare Tunnel</span></span></div></div>
        <button class="danger-button revoke-button" id="revoke-device">${icon("close", 17)} Thu hồi thiết bị này</button>
      </section>
      <p class="settings-footnote">Dữ liệu gốc vẫn lưu trên máy Windows. Điện thoại chỉ truy cập qua liên kết riêng tư.</p>
    </main>${bottomNav("settings")}`;
    bindScreenButtons();
    document.querySelectorAll("[data-limit]").forEach((input) => input.addEventListener("input", () => {
      document.getElementById(`${input.dataset.limit}-label`).textContent = `Tối đa ${formatNumber(input.value)} MiB`;
    }));
    document.querySelectorAll("[data-preset]").forEach((button) => button.addEventListener("click", () => {
      const values = button.dataset.preset.split(",").map(Number);
      ["imageLimit", "fileLimit", "videoLimit"].forEach((key, index) => {
        const input = document.getElementById(key);
        input.value = values[index];
        document.getElementById(`${key}-label`).textContent = `Tối đa ${formatNumber(values[index])} MiB`;
      });
    }));
    document.getElementById("save-limits")?.addEventListener("click", saveLimits);
    document.getElementById("theme-toggle")?.addEventListener("click", () => {
      applyTheme(state.theme === "dark" ? "light" : "dark");
      writeStorage("nsm_theme", state.theme);
      renderSettings();
    });
    document.getElementById("motion-toggle")?.addEventListener("click", () => {
      applyMotion(state.motion === "on" ? "off" : "on");
      writeStorage("nsm_motion", state.motion);
      renderSettings();
    });
    document.getElementById("revoke-device")?.addEventListener("click", revokeDevice);
  }

  function bindScreenButtons() {
    app.querySelectorAll("[data-screen]").forEach((button) => {
      if (button.dataset.screenBound === "1") return;
      button.dataset.screenBound = "1";
      button.addEventListener("click", () => showScreen(button.dataset.screen));
    });
    app.querySelectorAll("[data-filter]").forEach((button) => {
      if (button.dataset.filterBound === "1") return;
      button.dataset.filterBound = "1";
      button.addEventListener("click", async () => {
        state.filter = button.dataset.filter;
        conversationListSignature = "";
        try {
          if (state.screen === "chats") {
            await loadConversations(false);
          } else {
            showScreen("chats");
          }
        } catch (error) {
          handleError(error);
        }
      });
    });
    app.querySelectorAll("[data-thread]").forEach((button) => {
      if (button.dataset.threadBound === "1") return;
      button.dataset.threadBound = "1";
      button.addEventListener("click", () => openThread(button.dataset.thread));
    });
  }

  async function loadBootstrap(rerender = true) {
    const previousSignature = homeSignature;
    const data = await request("api/bootstrap");
    state.bootstrap = data;
    if (rerender && state.screen === "home" && bootstrapHomeSignature(data) !== previousSignature) updateHome();
    return data;
  }

  async function loadConversations(rerender = true, append = false) {
    if (state.conversationsLoading) return;
    state.conversationsLoading = true;
    updateConversationList();
    const query = new URLSearchParams({ q: state.search, recalled: state.filter === "recalled" ? "1" : "0", unread: state.filter === "unread" ? "1" : "0", limit: "50" });
    if (append && state.conversationCursor) query.set("before", state.conversationCursor);
    try {
      const data = await request(`api/conversations?${query}`);
      state.conversations = append ? [...state.conversations, ...(data.items || [])] : (data.items || []);
      state.conversationCursor = data.nextCursor || "";
      state.conversationHasMore = Boolean(data.hasMore);
      updateConversationList();
      return data;
    } finally {
      state.conversationsLoading = false;
      updateConversationList();
    }
  }

  async function refreshAll() {
    await Promise.all([loadBootstrap(false), loadConversations(false)]);
  }

  async function showScreen(screen) {
    if (screen !== "chat") cancelMediaDownloadRequests();
    if (!state.bootstrap) {
      renderPair("idle");
      return;
    }
    if (screen !== "chat") {
      messageController?.abort();
      messageController = null;
    }
    try {
      if (screen === "home") {
        await refreshAll();
        renderHome();
      } else if (screen === "chats") {
        await loadConversations(false);
        renderChats();
      } else if (screen === "settings") {
        renderSettings();
      }
    } catch (error) {
      handleError(error);
    }
  }

  async function sendConnection(action) {
    if (state.commandPending) return;
    state.commandPending = true;
    if (state.screen === "home") renderHome();
    try {
      await request("api/connection", { method: "POST", body: JSON.stringify({ action }) });
      toast(action === "connect" ? "Đã gửi lệnh kết nối bộ thu." : "Đã gửi lệnh ngắt bộ thu.", "success");
      window.setTimeout(() => loadBootstrap(true).catch(handleError), 900);
    } catch (error) {
      handleError(error);
    } finally {
      state.commandPending = false;
      if (state.screen === "home") renderHome();
    }
  }

  async function openThread(threadId) {
    cancelMediaDownloadRequests();
    messageController?.abort();
    messageController = null;
    const cached = getThreadCache(threadId);
    state.activeThread = threadId;
    state.messages = cached?.messages || [];
    state.nextCursor = cached?.nextCursor || "";
    state.hasMore = cached?.hasMore ?? true;
    state.chatLoading = false;
    renderChat();
    if (cached) {
      renderMessageList();
      window.requestAnimationFrame(() => window.scrollTo(0, document.documentElement.scrollHeight));
    }
    await loadMessages(false, { initial: !cached, scrollBottom: !cached });
  }

  async function loadMessages(prepend, options = {}) {
    if (state.chatLoading || !state.activeThread) return;
    const threadId = state.activeThread;
    if (!prepend) messageController?.abort();
    const controller = new AbortController();
    messageController = controller;
    state.chatLoading = true;
    const list = document.getElementById("message-list");
    const firstExisting = prepend ? list?.querySelector(":scope > .message[data-message-id]") : null;
    const anchorTop = firstExisting?.getBoundingClientRect().top || 0;
    const previousHeight = list?.scrollHeight || 0;
    const previousTop = window.scrollY;
    renderMessageControls();
    const query = new URLSearchParams({ limit: "50" });
    if (prepend && state.nextCursor) query.set("before", state.nextCursor);
    let loaded = false;
    let prependApplied = false;
    let scrollBottom = false;
    try {
      const data = await request(`api/conversations/${encodeURIComponent(threadId)}/messages?${query}`, { signal: controller.signal });
      if (state.activeThread !== threadId) return;
      const items = data.items || [];
      if (prepend) {
        const seen = new Set(state.messages.map((message) => message.id));
        const older = [];
        items.forEach((message) => {
          if (seen.has(message.id)) return;
          seen.add(message.id);
          older.push(message);
        });
        state.messages = [...older, ...state.messages];
        state.nextCursor = data.nextCursor || "";
        state.hasMore = Boolean(data.hasMore);
        if (older.length && list) {
          const fragment = document.createDocumentFragment();
          older.forEach((message) => fragment.appendChild(messageNode(message)));
          if (firstExisting) list.insertBefore(fragment, firstExisting);
          else list.appendChild(fragment);
          prependApplied = true;
        }
        storeThreadCache(threadId, threadCache.get(threadId)?.latestSignature || "");
        renderMessageControls();
      } else {
        const signature = messageSignature(items);
        const cached = threadCache.get(threadId);
        if (!options.initial && cached && signature === cached.latestSignature) {
          state.nextCursor = data.nextCursor || "";
          state.hasMore = Boolean(data.hasMore);
          storeThreadCache(threadId, signature);
          renderMessageControls();
        } else {
          const nearBottom = window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 120;
          state.messages = options.initial ? items : mergeMessages(items, state.messages);
          state.nextCursor = data.nextCursor || "";
          state.hasMore = Boolean(data.hasMore);
          storeThreadCache(threadId, signature);
          if (options.initial) renderMessageList();
          else syncRenderedMessages();
          scrollBottom = Boolean(options.scrollBottom || options.initial || nearBottom);
        }
      }
      loaded = true;
    } catch (error) {
      if (error.name !== "AbortError" && state.activeThread === threadId) handleError(error);
    } finally {
      if (messageController === controller) messageController = null;
      if (state.activeThread === threadId) {
        state.chatLoading = false;
        renderMessageControls();
        if (prependApplied && list) {
          if (firstExisting?.isConnected) {
            window.scrollTo(0, window.scrollY + firstExisting.getBoundingClientRect().top - anchorTop);
          } else {
            window.scrollTo(0, previousTop + list.scrollHeight - previousHeight);
          }
        }
        if (scrollBottom) window.requestAnimationFrame(() => window.scrollTo(0, document.documentElement.scrollHeight));
        if (loaded && !prepend) markThreadRead(threadId).catch(() => {});
      }
    }
  }

  async function saveLimits() {
    const button = document.getElementById("save-limits");
    if (!button) return;
    button.disabled = true;
    button.innerHTML = `${icon("refresh", 18)} Đang lưu...`;
    const limits = {
      imageLimit: Number(document.getElementById("imageLimit").value),
      fileLimit: Number(document.getElementById("fileLimit").value),
      videoLimit: Number(document.getElementById("videoLimit").value),
    };
    try {
      const data = await request("api/settings", { method: "POST", body: JSON.stringify(limits) });
      if (state.bootstrap) state.bootstrap.limits = data.limits;
      toast("Đã lưu giới hạn tự động tải.", "success");
      button.innerHTML = `${icon("check", 18)} Đã lưu giới hạn tải`;
    } catch (error) {
      handleError(error);
      button.innerHTML = `${icon("download", 18)} Lưu giới hạn tải`;
    } finally {
      button.disabled = false;
    }
  }

  async function revokeDevice() {
    if (!window.confirm("Thu hồi quyền truy cập trên thiết bị này? Dữ liệu đã lưu trên máy Windows sẽ không bị xóa.")) return;
    try {
      await request("api/session/revoke", { method: "POST", body: "{}" });
      cancelMediaDownloadRequests();
      state.bootstrap = null;
      state.conversations = [];
      state.messages = [];
      state.activeThread = null;
      threadCache.clear();
      messageController?.abort();
      messageController = null;
      renderPair("idle", "Thiết bị đã được thu hồi. Quét mã QR mới trên máy Windows để kết nối lại.");
    } catch (error) {
      handleError(error);
    }
  }

  function handleError(error) {
    if (error instanceof ApiError && (error.status === 401 || error.code === "invalid_session")) {
      cancelMediaDownloadRequests();
      state.bootstrap = null;
      state.conversations = [];
      state.messages = [];
      state.activeThread = null;
      threadCache.clear();
      messageController?.abort();
      messageController = null;
      renderPair("idle", "Phiên đã hết hạn hoặc bị thu hồi. Hãy quét mã QR mới trên máy Windows.");
      return;
    }
    toast(error.message || "Đã có lỗi xảy ra.", "error");
  }

  async function pairDevice(token) {
    renderPair("pairing");
    try {
      await request("api/pair", { method: "POST", body: JSON.stringify({ token, deviceName: deviceName(), deviceId: deviceInstallationId() }) }, false);
      history.replaceState(null, "", location.pathname + location.search);
      renderPair("success");
      await refreshAll();
      state.screen = "home";
      renderHome();
      toast("Đã ghép thiết bị thành công.", "success");
    } catch (error) {
      renderPair("error", error.message || "Mã ghép không hợp lệ hoặc đã hết hạn.");
    }
  }

  function pairingTokenFromLocation() {
    const fromHash = new URLSearchParams(location.hash.slice(1)).get("pair");
    if (fromHash) return fromHash;
    try {
      const decodedPath = decodeURIComponent(location.pathname);
      const match = decodedPath.match(/\/#?pair=([A-Za-z0-9_-]{20,128})\/?$/);
      return match?.[1] || "";
    } catch {
      return "";
    }
  }

  async function start() {
    applyTheme(readStorage("nsm_theme", "light"));
    applyMotion(readStorage("nsm_motion", "on"));
    const token = pairingTokenFromLocation();
    if (token) {
      history.replaceState(null, "", baseUrl.pathname);
      await pairDevice(token);
      return;
    }
    try {
      await refreshAll();
      renderHome();
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) renderPair("idle");
      else renderPair("error", error.message || "Không thể kết nối máy Windows.");
    }
  }

  window.addEventListener("online", () => {
    toast("Đã khôi phục mạng.", "success");
    if (state.bootstrap) poll().catch(handleError);
  });
  window.addEventListener("offline", () => {
    if (["home", "chats", "settings"].includes(state.screen)) {
      if (state.screen === "home") renderHome();
      else if (state.screen === "chats") renderChats();
      else renderSettings();
    }
  });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && state.bootstrap) poll().catch(handleError);
  });
  document.addEventListener("keydown", (event) => {
    if (!state.lightbox.length) return;
    if (event.key === "Escape") closeLightbox();
    if (event.key === "ArrowLeft") {
      state.lightboxIndex = (state.lightboxIndex - 1 + state.lightbox.length) % state.lightbox.length;
      renderLightbox();
    }
    if (event.key === "ArrowRight") {
      state.lightboxIndex = (state.lightboxIndex + 1) % state.lightbox.length;
      renderLightbox();
    }
  });
  async function poll() {
    if (pollPromise) return pollPromise;
    pollPromise = (async () => {
      if (document.visibilityState !== "visible" || !state.bootstrap) return;
      if (state.screen === "home") {
        const previousSignature = homeSignature;
        const data = await loadBootstrap(false);
        if (state.screen !== "home") return;
        if (bootstrapHomeSignature(data) !== previousSignature) {
          updateHome();
          await loadConversations(false);
        }
      } else if (state.screen === "chats") {
        await Promise.all([loadBootstrap(false), loadConversations(false)]);
      } else if (state.screen === "chat") {
        await loadMessages(false);
      } else {
        await loadBootstrap(false);
      }
    })().catch(handleError).finally(() => {
      pollPromise = null;
    });
    return pollPromise;
  }

  window.setInterval(() => {
    if (document.visibilityState === "visible" && state.bootstrap) poll();
  }, 15000);

  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => navigator.serviceWorker.register(new URL("sw.js", baseUrl), { scope: baseUrl.pathname }).catch(() => {}));
  }

  start();
})();
