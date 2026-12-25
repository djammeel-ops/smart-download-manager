// Smart Download Manager — YouTube integration.
// Injects a "⬇ تحميل" button (with a quality menu) under every YouTube video and a
// floating one on Shorts. Clicking sends the video to the desktop app via background.js.
// NOTE: YouTube enforces Trusted Types, so the DOM is built without innerHTML.
(() => {
  "use strict";
  const WIDGET_ID = "sdm-yt-widget";
  const QUALITIES = [
    ["best", "أفضل جودة (MP4)"],
    ["1080", "فيديو 1080p"],
    ["720", "فيديو 720p"],
    ["480", "فيديو 480p"],
    ["audio", "صوت فقط (MP3)"],
  ];
  const ANCHORS = [
    "ytd-watch-metadata #owner",
    "ytd-watch-metadata #top-row #owner",
    "#above-the-fold #owner",
    "#info-contents #top-level-buttons-computed",
  ];

  function currentVideoUrl() {
    const u = new URL(location.href);
    const v = u.searchParams.get("v");
    if (u.pathname === "/watch" && v) return `https://www.youtube.com/watch?v=${v}`;
    const m = u.pathname.match(/^\/shorts\/([\w-]{6,})/);
    if (m) return `https://www.youtube.com/shorts/${m[1]}`;
    return null;
  }

  // ---------- toast ----------
  let toastTimer = null;
  function toast(text, kind = "info") {
    let el = document.getElementById("sdm-yt-toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "sdm-yt-toast";
      document.documentElement.appendChild(el);
    }
    el.textContent = text;
    el.className = `sdm-show sdm-${kind}`;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.className = ""; }, kind === "info" ? 15000 : 4500);
  }

  async function defaultQuality() {
    try {
      const s = await chrome.storage.local.get(["quality"]);
      return s.quality || "best";
    } catch (e) {
      return "best";
    }
  }

  async function sendVideo(quality) {
    const url = currentVideoUrl();
    if (!url) return;
    const label = (QUALITIES.find(([k]) => k === quality) || [, quality])[1];
    toast(`⏳ جاري الإرسال إلى مدير التحميل (${label})...`, "info");
    try {
      const r = await chrome.runtime.sendMessage({ type: "send", url, referrer: url, quality });
      if (r?.ok) toast("✅ تمت إضافة الفيديو إلى مدير التحميل", "ok");
      else toast(`❌ ${r?.error || "تعذّر الإرسال"}`, "bad");
    } catch (e) {
      toast("❌ أعد تحميل الصفحة (تم تحديث الإضافة)", "bad");
    }
  }

  // ---------- widget ----------
  function closeMenus() {
    document.querySelectorAll(`#${WIDGET_ID} .sdm-menu.sdm-open`).forEach((m) => m.classList.remove("sdm-open"));
  }

  function buildWidget(floating) {
    const wrap = document.createElement("div");
    wrap.id = WIDGET_ID;
    wrap.className = floating ? "sdm-wrap sdm-floating" : "sdm-wrap";
    wrap.dataset.video = currentVideoUrl() || "";

    const main = document.createElement("button");
    main.className = "sdm-btn sdm-main";
    main.type = "button";
    main.title = "تحميل الفيديو بمدير التحميل الذكي";
    main.textContent = "⬇ تحميل";
    main.addEventListener("click", async (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      sendVideo(await defaultQuality());
    });

    const arrow = document.createElement("button");
    arrow.className = "sdm-btn sdm-arrow";
    arrow.type = "button";
    arrow.title = "اختيار الجودة";
    arrow.textContent = "▾";

    const menu = document.createElement("div");
    menu.className = "sdm-menu";
    for (const [key, label] of QUALITIES) {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "sdm-item";
      item.textContent = label;
      item.addEventListener("click", (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        closeMenus();
        try { chrome.storage.local.set({ quality: key }); } catch (e) { /* ignore */ }
        sendVideo(key);
      });
      menu.appendChild(item);
    }
    arrow.addEventListener("click", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      const open = menu.classList.contains("sdm-open");
      closeMenus();
      if (!open) menu.classList.add("sdm-open");
    });

    wrap.append(main, arrow, menu);
    return wrap;
  }

  function findAnchor() {
    for (const sel of ANCHORS) {
      const el = document.querySelector(sel);
      if (el && el.offsetParent !== null) return el;
    }
    return null;
  }

  function ensureWidget() {
    const url = currentVideoUrl();
    const existing = document.getElementById(WIDGET_ID);
    if (!url) {
      existing?.remove();
      return;
    }
    const isShorts = location.pathname.startsWith("/shorts/");
    const anchor = isShorts ? null : findAnchor();
    const target = anchor || document.body;
    const wantFloating = !anchor;

    if (
      existing &&
      existing.parentElement === target &&
      existing.classList.contains("sdm-floating") === wantFloating
    ) {
      existing.dataset.video = url;
      return;
    }
    existing?.remove();
    target.appendChild(buildWidget(wantFloating));
  }

  document.addEventListener("click", closeMenus, true);
  document.addEventListener("yt-navigate-finish", () => setTimeout(ensureWidget, 300));
  window.addEventListener("popstate", () => setTimeout(ensureWidget, 300));
  // YouTube is a single-page app that re-renders often: re-check periodically (cheap).
  setInterval(ensureWidget, 1500);
  ensureWidget();
})();
