(function (global) {
  "use strict";

  var SUBJECTS = {
    vault_finance: {
      hotspots: [
        { x: 28, y: 38, label: "१०% स्वतःचा वाटा" },
        { x: 52, y: 52, label: "५५% बँक कर्ज" },
        { x: 74, y: 36, label: "३५% सरकारी अनुदान" },
      ],
      shell:
        '<g id="layer-shell">' +
          '<rect x="70" y="60" width="260" height="240" rx="26" fill="#1E293B" stroke="#64748B" stroke-width="6"/>' +
          '<circle cx="200" cy="180" r="64" fill="#0F172A" stroke="#94A3B8" stroke-width="8"/>' +
          '<line x1="200" y1="130" x2="200" y2="230" stroke="#CBD5E1" stroke-width="6" stroke-linecap="round"/>' +
          '<line x1="150" y1="180" x2="250" y2="180" stroke="#CBD5E1" stroke-width="6" stroke-linecap="round"/>' +
        '</g>',
      core:
        '<g id="layer-xray-core">' +
          '<rect x="86" y="76" width="228" height="208" rx="18" fill="#082F49" stroke="#22D3EE" stroke-width="4" stroke-dasharray="10 6"/>' +
          '<rect x="112" y="195" width="44" height="65" rx="6" fill="#F59E0B"/>' +
          '<rect x="176" y="155" width="44" height="105" rx="6" fill="#22C55E"/>' +
          '<rect x="240" y="115" width="44" height="145" rx="6" fill="#38BDF8"/>' +
          '<text x="200" y="106" text-anchor="middle" fill="#22D3EE" font-size="28" font-weight="800">₹ निधी रचना</text>' +
        '</g>',
    },
    agri_farm_shed: {
      hotspots: [
        { x: 30, y: 40, label: "शेड व पायाभूत सुविधा" },
        { x: 55, y: 58, label: "दुग्ध / कृषी प्रकल्प" },
        { x: 72, y: 35, label: "नाबार्ड / अनुदान" },
      ],
      shell:
        '<g id="layer-shell">' +
          '<polygon points="60,150 200,65 340,150" fill="#14532D" stroke="#4ADE80" stroke-width="5"/>' +
          '<rect x="85" y="150" width="230" height="140" rx="10" fill="#1E293B" stroke="#64748B" stroke-width="5"/>' +
          '<rect x="165" y="200" width="70" height="90" rx="6" fill="#0F172A" stroke="#94A3B8" stroke-width="4"/>' +
        '</g>',
      core:
        '<g id="layer-xray-core">' +
          '<polygon points="72,152 200,76 328,152" fill="#064E3B" stroke="#22D3EE" stroke-width="3" stroke-dasharray="8 6"/>' +
          '<rect x="102" y="168" width="56" height="96" rx="8" fill="#22C55E" opacity="0.85"/>' +
          '<rect x="174" y="168" width="56" height="96" rx="8" fill="#F59E0B" opacity="0.85"/>' +
          '<rect x="246" y="168" width="56" height="96" rx="8" fill="#38BDF8" opacity="0.85"/>' +
        '</g>',
    },
    document_stack: {
      hotspots: [
        { x: 32, y: 34, label: "आधार व पॅन पडताळणी" },
        { x: 54, y: 54, label: "प्रकल्प अहवाल (DPR)" },
        { x: 70, y: 74, label: "पात्रता प्रमाणपत्र" },
      ],
      shell:
        '<g id="layer-shell">' +
          '<rect x="95" y="55" width="210" height="250" rx="18" fill="#1E293B" stroke="#94A3B8" stroke-width="5"/>' +
          '<line x1="130" y1="115" x2="270" y2="115" stroke="#64748B" stroke-width="8" stroke-linecap="round"/>' +
          '<line x1="130" y1="155" x2="250" y2="155" stroke="#64748B" stroke-width="8" stroke-linecap="round"/>' +
          '<line x1="130" y1="195" x2="265" y2="195" stroke="#64748B" stroke-width="8" stroke-linecap="round"/>' +
        '</g>',
      core:
        '<g id="layer-xray-core">' +
          '<rect x="105" y="65" width="190" height="230" rx="14" fill="#082F49" stroke="#22D3EE" stroke-width="4"/>' +
          '<circle cx="145" cy="120" r="14" fill="#22C55E"/><rect x="172" y="112" width="98" height="16" rx="8" fill="#38BDF8"/>' +
          '<circle cx="145" cy="175" r="14" fill="#22C55E"/><rect x="172" y="167" width="98" height="16" rx="8" fill="#F59E0B"/>' +
          '<circle cx="145" cy="230" r="14" fill="#22C55E"/><rect x="172" y="222" width="98" height="16" rx="8" fill="#22D3EE"/>' +
        '</g>',
    },
    factory_process: {
      hotspots: [
        { x: 26, y: 45, label: "कच्चा माल" },
        { x: 52, y: 42, label: "उत्पादन युनिट" },
        { x: 76, y: 58, label: "बाजारपेठ विक्री" },
      ],
      shell:
        '<g id="layer-shell">' +
          '<path d="M60 280 V140 L140 180 V140 L220 180 V140 L340 180 V280 Z" fill="#1E293B" stroke="#64748B" stroke-width="5"/>' +
          '<rect x="275" y="75" width="32" height="90" fill="#334155" stroke="#94A3B8" stroke-width="4"/>' +
        '</g>',
      core:
        '<g id="layer-xray-core">' +
          '<rect x="85" y="195" width="230" height="65" rx="12" fill="#082F49" stroke="#22D3EE" stroke-width="4"/>' +
          '<circle cx="135" cy="227" r="20" fill="#F59E0B"/><circle cx="200" cy="227" r="20" fill="#22C55E"/><circle cx="265" cy="227" r="20" fill="#38BDF8"/>' +
        '</g>',
    },
    bank_flow: {
      hotspots: [
        { x: 28, y: 38, label: "अर्ज तपासणी" },
        { x: 52, y: 55, label: "कर्ज वितरण" },
        { x: 74, y: 40, label: "सबसिडी लॉक-इन" },
      ],
      shell:
        '<g id="layer-shell">' +
          '<polygon points="70,130 200,60 330,130" fill="#1E293B" stroke="#94A3B8" stroke-width="5"/>' +
          '<rect x="85" y="130" width="230" height="150" rx="8" fill="#0F172A" stroke="#64748B" stroke-width="5"/>' +
        '</g>',
      core:
        '<g id="layer-xray-core">' +
          '<rect x="105" y="148" width="36" height="110" rx="6" fill="#38BDF8"/>' +
          '<rect x="182" y="148" width="36" height="110" rx="6" fill="#22C55E"/>' +
          '<rect x="259" y="148" width="36" height="110" rx="6" fill="#F59E0B"/>' +
          '<path d="M123 140 L200 100 L277 140" fill="none" stroke="#22D3EE" stroke-width="5" stroke-dasharray="8 6"/>' +
        '</g>',
    },
    machine_gear: {
      hotspots: [
        { x: 34, y: 42, label: "मुख्य मोटर" },
        { x: 58, y: 52, label: "गियर प्रणाली" },
        { x: 74, y: 36, label: "ऊर्जा बचत" },
      ],
      shell:
        '<g id="layer-shell">' +
          '<rect x="75" y="75" width="250" height="210" rx="28" fill="#1E293B" stroke="#64748B" stroke-width="6"/>' +
          '<circle cx="200" cy="180" r="56" fill="#0F172A" stroke="#94A3B8" stroke-width="6"/>' +
        '</g>',
      core:
        '<g id="layer-xray-core">' +
          '<circle cx="165" cy="175" r="46" fill="none" stroke="#22D3EE" stroke-width="12" stroke-dasharray="16 10"/>' +
          '<circle cx="242" cy="195" r="34" fill="none" stroke="#F59E0B" stroke-width="10" stroke-dasharray="12 8"/>' +
          '<circle cx="165" cy="175" r="14" fill="#22C55E"/>' +
        '</g>',
    },
  };

  function getCutawayAssembly(subject) {
    var key = SUBJECTS[subject] ? subject : "vault_finance";
    var item = SUBJECTS[key];
    return {
      key: key,
      hotspots: item.hotspots,
      shellSvg: '<svg viewBox="0 0 400 360" width="100%" height="100%">' + item.shell + "</svg>",
      coreSvg: '<svg viewBox="0 0 400 360" width="100%" height="100%">' + item.core + "</svg>",
      fullSvg: '<svg viewBox="0 0 400 360" width="100%" height="100%">' + item.core + item.shell + "</svg>",
    };
  }

  global.MahapreneurCutaways = {
    getCutawayAssembly: getCutawayAssembly,
    SUBJECTS: Object.keys(SUBJECTS),
  };
})(window);
