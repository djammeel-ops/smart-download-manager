const $ = (id) => document.getElementById(id);

(async () => {
  const settings = {
    intercept: true, minSizeMB: 1, quality: "best",
    ...(await chrome.storage.local.get(["intercept", "minSizeMB", "quality"])),
  };
  $("intercept").checked = settings.intercept;
  $("minSize").value = settings.minSizeMB;
  $("quality").value = settings.quality;

  $("intercept").onchange = () => chrome.storage.local.set({ intercept: $("intercept").checked });
  $("minSize").onchange = () => chrome.storage.local.set({ minSizeMB: Number($("minSize").value) || 0 });
  $("quality").onchange = () => chrome.storage.local.set({ quality: $("quality").value });

  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const url = tab?.url || "";
  $("url").textContent = url;

  const ping = await chrome.runtime.sendMessage({ type: "ping" });
  if (ping?.ok && ping.paired) {
    $("status").textContent = "✅ التطبيق يعمل ومتصل";
    $("status").className = "status ok";
  } else if (ping?.ok) {
    $("status").textContent = "🔗 التطبيق يعمل — عند أول إرسال وافق على طلب ربط الإضافة في نافذة التطبيق";
    $("status").className = "status warn";
  } else {
    $("status").textContent = "❌ التطبيق غير مُشغّل — شغّل مدير التحميل أولاً";
    $("status").className = "status bad";
    $("send").disabled = true;
  }
  if (!/^https?:/i.test(url)) $("send").disabled = true;

  $("send").onclick = async () => {
    $("send").disabled = true;
    $("msg").textContent = "جاري الإرسال...";
    const r = await chrome.runtime.sendMessage({
      type: "send", url, referrer: url, quality: $("quality").value,
    });
    $("msg").textContent = r?.ok ? "✅ تم الإرسال إلى التطبيق" : `❌ فشل: ${r?.error || ""}`;
    $("send").disabled = false;
  };
})();
