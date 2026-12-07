// Reusable Rigged Flat-Vector SVG Characters (Kurzgesagt / Vyond aesthetic)
// Bound to CSS theme variables: --theme-primary, --theme-accent, --theme-surface, --theme-text

(function (global) {
  const CHAR_PALETTES = {
    advisor: { suit: "var(--theme-primary, #1E3A8A)", tie: "var(--theme-accent, #F59E0B)", skin: "#F1C27D", hair: "#1F2937", badge: "none" },
    farmer: { suit: "#15803D", tie: "var(--theme-accent, #FACC15)", skin: "#D99B66", hair: "#111827", badge: "turban" },
    entrepreneur: { suit: "#0F766E", tie: "var(--theme-accent, #F59E0B)", skin: "#E5B285", hair: "#1E293B", badge: "glasses" },
    officer: { suit: "#1E293B", tie: "var(--theme-accent, #38BDF8)", skin: "#E0AC69", hair: "#0F172A", badge: "lapel" },
  };

  function getCharacterSVG(type) {
    const p = CHAR_PALETTES[type] || CHAR_PALETTES.advisor;
    const headAccessory =
      p.badge === "turban"
        ? `<path d="M98,74 C98,42 182,42 182,74 L176,84 C155,76 125,76 104,84 Z" fill="var(--theme-accent, #F59E0B)" stroke="#0F172A" stroke-width="3"/>`
        : p.badge === "glasses"
        ? `<g stroke="#0F172A" stroke-width="3" fill="rgba(255,255,255,0.22)"><rect x="112" y="96" width="22" height="14" rx="4"/><rect x="146" y="96" width="22" height="14" rx="4"/><line x1="134" y1="103" x2="146" y2="103"/></g>`
        : `<path d="M102,78 C104,50 176,50 178,78 C166,64 114,64 102,78 Z" fill="${p.hair}"/>`;

    const lapelPin =
      p.badge === "lapel"
        ? `<circle cx="164" cy="186" r="6" fill="var(--theme-accent, #F59E0B)" stroke="#FFF" stroke-width="2"/>`
        : "";

    return `
<svg viewBox="0 0 280 340" width="100%" height="100%" xmlns="http://www.w3.org/2000/svg">
  <g id="char-root">
    <!-- Shadow -->
    <ellipse cx="140" cy="322" rx="68" ry="12" fill="rgba(0,0,0,0.32)"/>

    <!-- Left Arm (shoulder pivot at 90, 168) -->
    <g id="arm-left" style="transform-origin: 90px 168px;">
      <path d="M90,168 C68,194 62,226 68,248" fill="none" stroke="${p.suit}" stroke-width="24" stroke-linecap="round"/>
      <circle cx="68" cy="252" r="12" fill="${p.skin}"/>
    </g>

    <!-- Right Arm (shoulder pivot at 190, 168) -->
    <g id="arm-right" style="transform-origin: 190px 168px;">
      <path d="M190,168 C216,192 226,216 232,238" fill="none" stroke="${p.suit}" stroke-width="24" stroke-linecap="round"/>
      <circle cx="234" cy="242" r="12" fill="${p.skin}"/>
    </g>

    <!-- Body / Torso -->
    <g id="char-body">
      <rect x="88" y="152" width="104" height="132" rx="34" fill="${p.suit}" stroke="rgba(255,255,255,0.18)" stroke-width="3"/>
      <!-- Shirt V-neck & Tie/Scarf -->
      <polygon points="122,152 158,152 140,204" fill="#F8FAFC"/>
      <polygon points="134,158 146,158 148,224 140,236 132,224" fill="${p.tie}"/>
      ${lapelPin}
      <!-- Legs -->
      <rect x="108" y="276" width="24" height="44" rx="10" fill="#1E293B"/>
      <rect x="148" y="276" width="24" height="44" rx="10" fill="#1E293B"/>
    </g>

    <!-- Head -->
    <g id="char-head" style="transform-origin: 140px 142px;">
      <!-- Neck -->
      <rect x="128" y="132" width="24" height="26" rx="8" fill="${p.skin}"/>
      <!-- Face -->
      <rect x="102" y="64" width="76" height="82" rx="36" fill="${p.skin}" stroke="rgba(0,0,0,0.12)" stroke-width="2"/>
      <!-- Ears -->
      <circle cx="100" cy="106" r="8" fill="${p.skin}"/>
      <circle cx="180" cy="106" r="8" fill="${p.skin}"/>
      <!-- Eyes -->
      <circle cx="123" cy="103" r="5.5" fill="#0F172A"/>
      <circle cx="157" cy="103" r="5.5" fill="#0F172A"/>
      <circle cx="125" cy="101" r="1.8" fill="#FFFFFF"/>
      <circle cx="159" cy="101" r="1.8" fill="#FFFFFF"/>
      <!-- Blinking Eyelids -->
      <g id="char-eyelids" opacity="0">
        <rect x="115" y="96" width="16" height="14" rx="6" fill="${p.skin}"/>
        <rect x="149" y="96" width="16" height="14" rx="6" fill="${p.skin}"/>
      </g>
      <!-- Brows -->
      <path d="M114,91 Q123,87 132,91" fill="none" stroke="#1E293B" stroke-width="3" stroke-linecap="round"/>
      <path d="M148,91 Q157,87 166,91" fill="none" stroke="#1E293B" stroke-width="3" stroke-linecap="round"/>

      <!-- 3 Lip-Sync Mouth States -->
      <path id="mouth-0" d="M128,125 Q140,131 152,125" fill="none" stroke="#7C2D12" stroke-width="3.5" stroke-linecap="round"/>
      <ellipse id="mouth-1" cx="140" cy="126" rx="10" ry="5.5" fill="#7C2D12" opacity="0"/>
      <ellipse id="mouth-2" cx="140" cy="127" rx="12" ry="9.5" fill="#7C2D12" opacity="0"/>

      ${headAccessory}
    </g>
  </g>
</svg>`;
  }

  global.MahapreneurCharacters = { getCharacterSVG };
})(window);
