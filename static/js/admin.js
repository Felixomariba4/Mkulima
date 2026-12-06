// Shared Admin Helpers: Live 160-char SMS counters, Leaf Weighing live Net KG & Hardcopy Preview

function initCharCounters() {
  document.querySelectorAll("[data-sms-counter]").forEach((textarea) => {
    const targetId = textarea.getAttribute("data-sms-counter");
    const counterEl = document.getElementById(targetId);
    if (!counterEl) return;

    const update = () => {
      const len = textarea.value.replace(/\s+/g, " ").trim().length;
      counterEl.textContent = `${len} / 160 chars`;
      if (len > 160) {
        counterEl.classList.add("over");
      } else {
        counterEl.classList.remove("over");
      }
    };
    textarea.addEventListener("input", update);
    update();
  });
}

function initLeafWeighingPreview() {
  const grossEl = document.getElementById("gross_kg");
  const tareEl = document.getElementById("tare_kg");
  const rejectEl = document.getElementById("reject_kg");
  const netOut = document.getElementById("net_kg_display");
  const farmerEl = document.getElementById("farmer_id");
  const bcEl = document.getElementById("buying_center_id");
  const previewEl = document.getElementById("hardcopy_sms_preview");
  const charEl = document.getElementById("hardcopy_sms_chars");

  if (!grossEl || !netOut) return;

  const update = () => {
    const g = parseFloat(grossEl.value) || 0;
    const t = parseFloat(tareEl.value) || 0;
    const r = parseFloat(rejectEl.value) || 0;
    const net = Math.max(0, g - t - r);
    netOut.textContent = `${net.toFixed(2)} kg`;

    if (previewEl && farmerEl && bcEl) {
      const opt = farmerEl.options[farmerEl.selectedIndex];
      const gno = opt ? (opt.getAttribute("data-grower") || "KTDA-000000") : "KTDA-000000";
      const lang = opt ? (opt.getAttribute("data-lang") || "SW") : "SW";
      const bcOpt = bcEl.options[bcEl.selectedIndex];
      const bcName = (bcOpt ? bcOpt.textContent.split("—")[0].trim() : "Buying Center").slice(0, 14);
      const now = new Date();
      const dt = `${String(now.getDate()).padStart(2, "0")}/${String(now.getMonth() + 1).padStart(2, "0")}/${String(now.getFullYear()).slice(-2)} ${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;

      const msg = lang === "EN"
        ? `KTDA RECEIPT GL261206XXXX ${dt} ${bcName} Grw:${gno} Gross:${g.toFixed(2)}kg Tare:${t.toFixed(2)}kg Ded:${r.toFixed(2)}kg Net:${net.toFixed(2)}kg. Retain slip.`
        : `RISITI KTDA GL261206XXXX ${dt} ${bcName} Mkl:${gno} Jum:${g.toFixed(2)}kg Gunia:${t.toFixed(2)}kg Kata:${r.toFixed(2)}kg Halisi:${net.toFixed(2)}kg. Hifadhi.`;

      previewEl.textContent = msg;
      if (charEl) {
        charEl.textContent = `${msg.length} / 160 chars (${lang}) — Strictly No Balance / No KES`;
        charEl.classList.toggle("over", msg.length > 160);
      }
    }
  };

  [grossEl, tareEl, rejectEl, farmerEl, bcEl].forEach((el) => {
    if (el) el.addEventListener("input", update);
    if (el) el.addEventListener("change", update);
  });
  update();
}

function initFactoryCalculator() {
  const facGl = document.getElementById("factory_green_leaf_kg");
  const gradeInputs = document.querySelectorAll(".grade-input");
  const madeOut = document.getElementById("calc_made_tea");
  const outTurnOut = document.getElementById("calc_out_turn");
  const pdateEl = document.getElementById("production_date");
  const bcTotalBox = document.getElementById("bc_total_hint");

  if (!facGl || !madeOut) return;

  const recalc = () => {
    let made = 0;
    gradeInputs.forEach((inp) => {
      made += parseFloat(inp.value) || 0;
    });
    const gl = parseFloat(facGl.value) || 0;
    const ratio = gl > 0 ? (made / gl) * 100 : 0;
    madeOut.textContent = `${made.toFixed(2)} kg`;
    outTurnOut.textContent = `${ratio.toFixed(2)}%`;
  };

  facGl.addEventListener("input", recalc);
  gradeInputs.forEach((inp) => inp.addEventListener("input", recalc));
  recalc();

  if (pdateEl && bcTotalBox) {
    const fetchBcTotal = async () => {
      if (!pdateEl.value) return;
      try {
        const res = await fetch(`/api/buying-center-total?date=${encodeURIComponent(pdateEl.value)}`);
        if (!res.ok) return;
        const data = await res.json();
        bcTotalBox.textContent = `Buying Centers Reported on ${data.date}: ${data.total_net_kg} kg (${data.delivery_count} slips)`;
      } catch (e) {
        // ignore network error
      }
    };
    pdateEl.addEventListener("change", fetchBcTotal);
    fetchBcTotal();
  }
}

document.addEventListener("DOMContentLoaded", () => {
  initCharCounters();
  initLeafWeighingPreview();
  initFactoryCalculator();
});
