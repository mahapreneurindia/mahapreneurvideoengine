// Reusable 9-Prop Vector Icon Kit bound to CSS theme variables

(function (global) {
  const PROPS = {
    rupee: `
      <circle cx="60" cy="60" r="50" fill="var(--theme-surface, #0F172A)" stroke="var(--theme-accent, #F59E0B)" stroke-width="4"/>
      <path d="M42,38 H78 M42,52 H78 M52,38 C66,38 68,62 50,64 L74,88" fill="none" stroke="var(--theme-accent, #F59E0B)" stroke-width="6" stroke-linecap="round" stroke-linejoin="round"/>`,
    document: `
      <rect x="26" y="16" width="68" height="88" rx="10" fill="var(--theme-surface, #0F172A)" stroke="var(--theme-accent, #F59E0B)" stroke-width="4"/>
      <line x1="40" y1="42" x2="80" y2="42" stroke="var(--theme-text, #F8FAFC)" stroke-width="4" stroke-linecap="round"/>
      <line x1="40" y1="58" x2="80" y2="58" stroke="var(--theme-text, #F8FAFC)" stroke-width="4" stroke-linecap="round"/>
      <line x1="40" y1="74" x2="66" y2="74" stroke="var(--theme-accent, #F59E0B)" stroke-width="4" stroke-linecap="round"/>`,
    bank: `
      <polygon points="60,18 16,44 104,44" fill="var(--theme-accent, #F59E0B)"/>
      <rect x="24" y="48" width="12" height="42" fill="var(--theme-text, #F8FAFC)"/>
      <rect x="54" y="48" width="12" height="42" fill="var(--theme-text, #F8FAFC)"/>
      <rect x="84" y="48" width="12" height="42" fill="var(--theme-text, #F8FAFC)"/>
      <rect x="16" y="92" width="88" height="10" rx="4" fill="var(--theme-accent, #F59E0B)"/>`,
    farm: `
      <path d="M16,88 Q60,64 104,88 L104,104 L16,104 Z" fill="#16A34A"/>
      <path d="M60,82 L60,36" stroke="#22C55E" stroke-width="5" stroke-linecap="round"/>
      <path d="M60,54 C42,46 38,30 56,30 C60,38 60,46 60,54 Z" fill="#4ADE80"/>
      <path d="M60,64 C78,56 82,40 64,40 C60,48 60,56 60,64 Z" fill="#22C55E"/>`,
    dairy: `
      <path d="M44,20 L76,20 L82,42 L82,96 C82,100 78,104 74,104 L46,104 C42,104 38,100 38,96 L38,42 Z" fill="#F8FAFC" stroke="var(--theme-accent, #22C55E)" stroke-width="4"/>
      <rect x="42" y="54" width="36" height="24" fill="var(--theme-accent, #22C55E)" opacity="0.85"/>`,
    poultry: `
      <ellipse cx="60" cy="68" rx="28" ry="22" fill="#FEF3C7" stroke="var(--theme-accent, #F59E0B)" stroke-width="4"/>
      <circle cx="78" cy="44" r="14" fill="#FEF3C7" stroke="var(--theme-accent, #F59E0B)" stroke-width="4"/>
      <polygon points="92,42 104,46 92,50" fill="#EA580C"/>`,
    shield: `
      <path d="M60,16 L96,30 V60 C96,82 78,98 60,106 C42,98 24,82 24,60 V30 Z" fill="var(--theme-surface, #0F172A)" stroke="var(--theme-accent, #22C55E)" stroke-width="4"/>
      <path d="M44,60 L55,72 L78,48" fill="none" stroke="#22C55E" stroke-width="6" stroke-linecap="round" stroke-linejoin="round"/>`,
    chart: `
      <rect x="20" y="70" width="16" height="30" rx="4" fill="var(--theme-accent, #14B8A6)"/>
      <rect x="50" y="50" width="16" height="50" rx="4" fill="var(--theme-accent, #14B8A6)"/>
      <rect x="80" y="28" width="16" height="72" rx="4" fill="#F59E0B"/>
      <path d="M22,58 L56,38 L88,18" fill="none" stroke="#FFFFFF" stroke-width="4" stroke-linecap="round"/>`,
    megaphone: `
      <path d="M24,52 L82,28 V86 L24,62 Z" fill="var(--theme-accent, #DC2626)" stroke="#FFFFFF" stroke-width="3"/>
      <rect x="34" y="68" width="12" height="26" rx="4" fill="#FACC15"/>`,
  };

  function getPropSVG(name) {
    const inner = PROPS[name] || PROPS.document;
    return `<svg viewBox="0 0 120 120" width="100%" height="100%" xmlns="http://www.w3.org/2000/svg">${inner}</svg>`;
  }

  global.MahapreneurProps = { getPropSVG };
})(window);
