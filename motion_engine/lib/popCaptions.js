(function (global) {
  "use strict";

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function renderPopCaptionAt(el, vars, t) {
    if (!el) return;
    var phrases = (vars && vars.caption_phrases) || [];
    if (!phrases.length) {
      el.innerHTML = "";
      return;
    }

    var active = null;
    for (var i = 0; i < phrases.length; i++) {
      var p = phrases[i];
      if (t >= Number(p.start || 0) && t <= Number(p.end || 9999)) {
        active = p;
        break;
      }
    }
    if (!active) active = phrases[phrases.length - 1];

    var isPortrait = global.innerHeight > global.innerWidth;
    el.style.position = "fixed";
    el.style.left = "50%";
    el.style.top = isPortrait ? "60%" : "74%";
    el.style.transform = "translate(-50%, -50%)";
    el.style.width = isPortrait ? "88%" : "78%";
    el.style.textAlign = "center";
    el.style.pointerEvents = "none";
    el.style.zIndex = "50";

    var accent = (vars && vars.brand_kit && vars.brand_kit.accent_hex) || (vars && vars.accent) || "#FACC15";
    var words = Array.isArray(active.words) ? active.words : [{ text: active.text || "", start: active.start, end: active.end }];

    var html = words.map(function (w) {
      var isHit = t >= Number(w.start || 0) && t <= Number(w.end || 0);
      var color = isHit ? accent : "#FFFFFF";
      return '<span style="display:inline-block;margin:0 6px;color:' + escapeHtml(color) + ';">' + escapeHtml(w.text) + "</span>";
    }).join(" ");

    // Deterministic GSAP-equivalent spring pop curve over 0.12s (0.78 -> 1.08 -> 1.0)
    var dt = Math.max(0, t - Number(active.start || 0));
    var scale = 1.0;
    if (dt < 0.07) {
      scale = 0.78 + (dt / 0.07) * 0.30;
    } else if (dt < 0.12) {
      scale = 1.08 - ((dt - 0.07) / 0.05) * 0.08;
    }

    el.innerHTML =
      '<div style="display:inline-block;transform:scale(' + scale.toFixed(3) + ');' +
      'font-family:\'Noto Sans Devanagari\',sans-serif;font-weight:800;' +
      'font-size:' + (isPortrait ? "50px" : "46px") + ';line-height:1.18;' +
      '-webkit-text-stroke:3px #090D16;paint-order:stroke fill;' +
      'text-shadow:0 6px 20px rgba(0,0,0,0.85);">' + html + "</div>";
  }

  global.MahapreneurPopCaptions = {
    renderPopCaptionAt: renderPopCaptionAt,
  };
})(window);
