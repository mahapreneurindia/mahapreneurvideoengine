(function (global) {
  "use strict";

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function findActivePhrase(phrases, captions, t) {
    if (Array.isArray(phrases) && phrases.length) {
      for (var i = 0; i < phrases.length; i++) {
        var p = phrases[i];
        if (t >= Number(p.start || 0) && t <= Number(p.end || 9999)) {
          return p;
        }
      }
      return phrases[phrases.length - 1];
    }
    if (Array.isArray(captions) && captions.length) {
      for (var j = 0; j < captions.length; j++) {
        var c = captions[j];
        if (t >= Number(c.start || 0) && t <= Number(c.end || 9999)) {
          return { text: c.text || "", words: null };
        }
      }
      return { text: captions[0].text || "", words: null };
    }
    return null;
  }

  function renderCaptionAt(el, vars, t) {
    if (!el) return;
    var phrases = vars && vars.caption_phrases;
    var captions = vars && vars.captions;
    var accent = (vars && (vars.accent || (vars.brand_kit && vars.brand_kit.accent_hex))) || "#F59E0B";
    var active = findActivePhrase(phrases, captions, t);
    if (!active) {
      el.innerHTML = "";
      return;
    }
    if (Array.isArray(active.words) && active.words.length) {
      var html = active.words.map(function (w) {
        var isActive = t >= Number(w.start || 0) && t <= Number(w.end || 0);
        if (isActive) {
          return '<span style="color:' + escapeHtml(accent) + ';font-weight:800;text-shadow:0 2px 10px rgba(0,0,0,0.45);">' + escapeHtml(w.text) + "</span>";
        }
        return '<span style="opacity:0.92;">' + escapeHtml(w.text) + "</span>";
      }).join(" ");
      el.innerHTML = html;
      return;
    }
    el.textContent = active.text || "";
  }

  function applyBrandKit(root, vars) {
    var kit = (vars && vars.brand_kit) || {};
    if (!root) return;
    if (kit.primary_hex) {
      root.style.setProperty("--bg-top", kit.primary_hex);
      root.style.setProperty("--theme-primary", kit.primary_hex);
    }
    if (kit.accent_hex) {
      root.style.setProperty("--accent", kit.accent_hex);
      root.style.setProperty("--theme-accent", kit.accent_hex);
    }
    var pill = root.querySelector("#header-pill");
    if (pill && kit.brand_name) {
      pill.textContent = kit.brand_name;
    }
    var logoImg = root.querySelector("#brand-logo");
    if (logoImg && kit.logo_path) {
      logoImg.src = kit.logo_path;
      logoImg.style.display = "block";
    }
    var handleEl = root.querySelector("#brand-handle");
    if (handleEl && kit.social_handle) {
      handleEl.textContent = kit.social_handle;
      handleEl.style.display = "inline-block";
    }
    var discEl = root.querySelector("#brand-disclaimer");
    if (discEl && kit.disclaimer) {
      discEl.textContent = kit.disclaimer;
      discEl.style.display = "block";
    }
  }

  global.MahapreneurCaptions = {
    renderCaptionAt: renderCaptionAt,
    applyBrandKit: applyBrandKit,
  };
})(window);
