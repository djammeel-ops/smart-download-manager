// Smart Download Manager — browser extension background service worker.
const APP = "http://127.0.0.1:6801";
const MEDIA_HOSTS = [
  "youtube.com", "youtu.be", "facebook.com", "fb.watch", "instagram.com", "tiktok.com",
  "twitter.com", "x.com", "vimeo.com", "dailymotion.com", "soundcloud.com", "twitch.tv",
];
const DEFAULTS = { intercept: true, minSizeMB: 1, quality: "best" };

async function getSettings() {
  return { ...DEFAULTS, ...(await chrome.storage.local.get(Object.keys(DEFAULTS))) };
}

async function isAppRunning() {
  return (await pingApp()).ok;
}

async function pingApp() {
  try {
    const r = await fetch(`${APP}/ping`, { method: "GET" });
    if (!r.ok) return { ok: false, paired: false };
    const data = await r.json().catch(() => ({}));
    return { ok: true, paired: !!data.paired };
  } catch (e) {
    return { ok: false, paired: false };
  }
}

async function cookieHeaderFor(url) {
  try {
    const cookies = await chrome.cookies.getAll({ url });
    return cookies.map((c) => `${c.name}=${c.value}`).join("; ");
  } catch (e) {
    return "";
  }
}

function isMediaPage(url) {
  try {
    const host = new URL(url).hostname.toLowerCase();
    return MEDIA_HOSTS.some((h) => host === h || host.endsWith("." + h));
  } catch (e) {
    return false;
  }
}

function notify(title, message) {
  chrome.notifications.create({
    type: "basic",
    iconUrl: "icons/icon128.png",
    title,
    message,
  });
}

async function sendToApp({ url, filename = "", referrer = "", quality }) {
  const settings = await getSettings();
  const headers = {};
  const cookie = await cookieHeaderFor(url);
  if (cookie) headers["Cookie"] = cookie;
  if (referrer) headers["Referer"] = referrer;
  headers["User-Agent"] = navigator.userAgent;

  let r;
  try {
    r = await fetch(`${APP}/add`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-DM-Client": "extension" },
      body: JSON.stringify({
        url,
        filename,
        headers,
        media_format: quality || settings.quality,
      }),
    });
  } catch (e) {
    throw new Error("التطبيق غير مُشغّل — شغّل مدير التحميل أولاً");
  }
  if (!r.ok) {
    const data = await r.json().catch(() => ({}));
    if (data.error === "not_paired") {
      throw new Error("لم تتم الموافقة على ربط الإضافة — وافق على الطلب في نافذة التطبيق");
    }
    throw new Error(data.error || `HTTP ${r.status}`);
  }
  return true;
}

// Exposed to popup
chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  (async () => {
    if (msg.type === "ping") {
      sendResponse(await pingApp());
    } else if (msg.type === "send") {
      try {
        await sendToApp(msg);
        sendResponse({ ok: true });
      } catch (e) {
        sendResponse({ ok: false, error: e.message || String(e) });
      }
    }
  })();
  return true;
});

// ---- Context menus ----
chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: "dm-link",
      title: "⬇ تحميل الرابط بمدير التحميل",
      contexts: ["link"],
    });
    chrome.contextMenus.create({
      id: "dm-media",
      title: "⬇ تحميل هذا الملف بمدير التحميل",
      contexts: ["video", "audio", "image"],
    });
    chrome.contextMenus.create({
      id: "dm-page",
      title: "🎬 تحميل فيديو هذه الصفحة بمدير التحميل",
      contexts: ["page"],
    });
  });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  let url = info.linkUrl || info.srcUrl || info.pageUrl;
  if (info.menuItemId === "dm-page") url = tab?.url || info.pageUrl;
  if (!url || url.startsWith("blob:") || url.startsWith("data:")) {
    // Video players often use blob: URLs — fall back to the page itself.
    url = tab?.url || info.pageUrl;
  }
  try {
    await sendToApp({ url, referrer: info.pageUrl || "" });
    notify("مدير التحميل الذكي", "تم إرسال الرابط إلى التطبيق ✅");
  } catch (e) {
    notify("مدير التحميل الذكي", e.message || String(e));
  }
});

// ---- Automatic interception of browser downloads ----
const handled = new Set();

chrome.downloads.onCreated.addListener(async (item) => {
  const settings = await getSettings();
  if (!settings.intercept) return;
  const url = item.finalUrl || item.url;
  if (!url || !/^https?:/i.test(url) || handled.has(item.id)) return;
  // Small files (or unknown-size tiny ones) are left to the browser.
  if (item.fileSize > 0 && item.fileSize < settings.minSizeMB * 1024 * 1024) return;

  handled.add(item.id);
  try {
    await chrome.downloads.pause(item.id);
  } catch (e) {
    /* download may already be finished */
  }

  if (!(await isAppRunning())) {
    try { await chrome.downloads.resume(item.id); } catch (e) {}
    return; // app not running → let the browser handle it normally
  }

  try {
    const filename = (item.filename || "").split(/[\\/]/).pop();
    await sendToApp({ url, filename, referrer: item.referrer || "" });
    await chrome.downloads.cancel(item.id);
    await chrome.downloads.erase({ id: item.id });
    notify("مدير التحميل الذكي", `تم تحويل التحميل إلى التطبيق: ${filename || url}`);
  } catch (e) {
    try { await chrome.downloads.resume(item.id); } catch (err) {}
  }
});

self.isMediaPage = isMediaPage;
