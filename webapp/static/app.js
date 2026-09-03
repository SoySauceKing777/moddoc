const STAGE_LABELS = {
  product: "Product Agent",
  retrieval: "Retrieval Agent",
  model: "Model Agent",
  planner: "Planner Agent",
  input: "Input Agent",
  market_data: "Market Data Agent",
  assumptions: "Assumption Agent",
  pricing: "Pricing Agent",
  sensitivity: "Sensitivity Agent",
  validation: "Validation Agent",
  documentation: "Documentation Agent",
};

const STAGE_ORDER = ["product", "retrieval", "model", "input", "market_data", "assumptions", "pricing", "sensitivity", "validation", "documentation"];

let runId = null;
let sensitivityChart = null;

const el = (id) => document.getElementById(id);

function show(id) { el(id).classList.remove("hidden"); }

function buildStageTile(stage) {
  const li = document.createElement("li");
  li.className = "stage pending";
  li.id = `stage-${stage}`;
  li.innerHTML = `
    <div class="stage-header"><span class="stage-status"></span>${STAGE_LABELS[stage]}</div>
    <div class="stage-body" id="stage-body-${stage}"></div>
  `;
  return li;
}

function ensureStageList() {
  const list = el("stage-list");

  if (list.dataset.built) return;

  for (const stage of STAGE_ORDER) {
    list.appendChild(buildStageTile(stage));
  }

  list.dataset.built = "1";
}

// The Planner Agent only runs when Model Agent found no exact match, so
// its tile isn't pre-built like STAGE_ORDER's - it's created on demand,
// right before the Input Agent tile, the first time it actually starts.
// That way a normal run (Model Agent matches directly) never shows an
// always-pending, never-completing tile for a stage that didn't run.
function ensurePlannerTile() {
  if (el("stage-planner")) return;

  const list = el("stage-list");
  list.insertBefore(buildStageTile("planner"), el("stage-input"));
}

function setStage(stage, status) {
  if (stage === "planner") ensurePlannerTile();

  const node = el(`stage-${stage}`);
  if (!node) return;
  node.classList.remove("pending", "running", "complete", "error");
  node.classList.add(status);
}

function setStageBody(stage, html) {
  const node = el(`stage-body-${stage}`);
  if (node) node.innerHTML = html;
}

function renderStageData(stage, data) {
  switch (stage) {
    case "product":
      setStageBody(stage, `<b>Product:</b> ${escapeHtml(data.product)}<br><b>Underlying:</b> ${escapeHtml(data.underlying)}`);
      break;
    case "retrieval": {
      const sources = (data.sources || []).map((s) => {
        if (s.type === "consensus") {
          return `${escapeHtml(s.source)} (Consensus, ${s.citations} citations)`;
        }
        if (s.type === "web") {
          return `${escapeHtml(s.source)} (ORE web search)`;
        }
        return `${escapeHtml(s.source)} p.${s.page}`;
      }).join(", ");
      setStageBody(stage, `<b>Sources:</b> ${sources || "none"}`);
      break;
    }
    case "model":
      setStageBody(stage, `<b>Model:</b> ${escapeHtml(data.model)}<br><b>Reason:</b> ${escapeHtml(data.model_reason || "")}`);
      break;
    case "planner": {
      const body = data.engine_adaptation_note
        ? `<b>Adapted to:</b> ${escapeHtml(data.model)}<br><b>Mapping:</b> ${escapeHtml(data.engine_adaptation_note)}`
        : `<b>No adaptation found.</b><br>${escapeHtml(data.model_reason || "")}`;
      setStageBody(stage, body);
      break;
    }
    case "input":
      setStageBody(stage, `<b>Required inputs:</b> ${(data.inputs || []).map((i) => i.symbol || i.name).join(", ")}`);
      break;
    case "market_data": {
      const fetched = Object.entries(data.autofetched_inputs || {});
      const summary = fetched.length
        ? fetched.map(([symbol, info]) => `${symbol}=${Number(info.value).toFixed(4)} (${escapeHtml(info.source)})`).join(", ")
        : "No inputs could be autofetched; all values require manual entry.";
      setStageBody(stage, `<b>Autofetched:</b> ${summary}`);
      break;
    }
    case "assumptions":
      setStageBody(stage, (data.assumptions || []).map((a) => `- ${escapeHtml(a)}`).join("<br>"));
      break;
    case "pricing":
      if (data.pricing_supported) {
        const result = data.pricing_result;
        if ("npv" in result) {
          setStageBody(stage, `<b>NPV:</b> ${result.npv.toFixed(2)}`);
          renderIrsPricing(result);
        } else {
          setStageBody(stage, `<b>Price:</b> ${result.price.toFixed(4)}`);
          renderPricing(result);
        }
      } else {
        setStageBody(stage, `<span class="error-text">${escapeHtml(data.pricing_error || "Not supported")}</span>`);
      }
      break;
    case "sensitivity":
      if (data.sensitivity && data.sensitivity.dv01) {
        setStageBody(stage, `DV01: ${data.sensitivity.dv01.dv01.toFixed(2)} per bp.`);
        renderIrsSensitivity(data.sensitivity);
      } else if (data.sensitivity) {
        setStageBody(stage, `Computed ${data.sensitivity.spot_curve.spots.length} spot scenarios.`);
        renderSensitivity(data.sensitivity);
      }
      break;
    case "validation": {
      const results = data.validation_results || [];
      const gating = results.filter((c) => c.status === "pass" || c.status === "fail" || c.status === "error");
      const info = results.filter((c) => c.status === "info");
      const passed = gating.filter((c) => c.status === "pass").length;
      const failed = gating.filter((c) => c.status !== "pass");

      let summary = gating.length
        ? `<b>${passed}/${gating.length} checks passed.</b>`
        : "No gating checks defined for this model.";

      if (failed.length) {
        summary += `<br><span class="error-text">Did not pass: ${failed.map((c) => escapeHtml(`${c.name} (${c.status})`)).join(", ")}</span>`;
      }

      if (info.length) {
        summary += `<br>${info.length} informational check${info.length === 1 ? "" : "s"} (see documentation below).`;
      }

      setStageBody(stage, summary);
      break;
    }
    case "documentation":
      setStageBody(stage, "Documentation generated below.");
      break;
  }
}

function escapeHtml(value) {
  if (value === null || value === undefined) return "";
  return String(value).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function renderPricing(result) {
  show("results-section");
  const greeksRows = Object.entries(result.greeks)
    .map(([name, value]) => `<tr><td>${name}</td><td>${value.toFixed(6)}</td></tr>`)
    .join("");

  el("pricing-output").innerHTML = `
    <table>
      <tr><th>Price</th><td>${result.price.toFixed(4)}</td></tr>
      ${greeksRows}
      <tr><th>Engine</th><td>${escapeHtml(result.engine)}</td></tr>
    </table>
  `;
}

function renderIrsPricing(result) {
  show("results-section");

  el("pricing-output").innerHTML = `
    <table>
      <tr><th>NPV</th><td>${result.npv.toFixed(2)}</td></tr>
      <tr><th>Fair/Par Rate</th><td>${(result.fair_rate * 100).toFixed(4)}%</td></tr>
      <tr><th>Fixed Leg NPV</th><td>${result.fixed_leg_npv.toFixed(2)}</td></tr>
      <tr><th>Floating Leg NPV</th><td>${result.floating_leg_npv.toFixed(2)}</td></tr>
      <tr><th>Engine</th><td>${escapeHtml(result.engine)}</td></tr>
    </table>
  `;
}

function renderIrsSensitivity(sensitivity) {
  show("results-section");

  // No spot-vs-price curve for a swap - hide the option chart canvas
  // rather than leaving a stale/empty chart from a prior Black-Scholes run.
  if (sensitivityChart) {
    sensitivityChart.destroy();
    sensitivityChart = null;
  }
  el("sensitivity-chart").classList.add("hidden");

  const dv01 = sensitivity.dv01;
  el("greeks-table").innerHTML = `
    <table>
      <tr><th>Base NPV</th><td>${dv01.base_npv.toFixed(2)}</td></tr>
      <tr><th>Bumped NPV (+${dv01.bump_bps.toFixed(0)}bp parallel shift)</th><td>${dv01.bumped_npv.toFixed(2)}</td></tr>
      <tr><th>DV01 (NPV change)</th><td>${dv01.dv01.toFixed(2)}</td></tr>
    </table>
    <p class="hint">Parallel shift only - key-rate/bucketed durations are not computed in this build.</p>
  `;
}

function renderSensitivity(sensitivity) {
  el("sensitivity-chart").classList.remove("hidden");
  show("results-section");

  const ctx = el("sensitivity-chart").getContext("2d");
  const { spots, prices } = sensitivity.spot_curve;

  if (sensitivityChart) sensitivityChart.destroy();

  sensitivityChart = new Chart(ctx, {
    type: "line",
    data: {
      labels: spots.map((s) => s.toFixed(2)),
      datasets: [{ label: "Price vs Spot", data: prices, borderColor: "#5b8cff", tension: 0.2, pointRadius: 0 }],
    },
    options: {
      scales: {
        x: { title: { display: true, text: "Spot Price" } },
        y: { title: { display: true, text: "Option Price" } },
      },
    },
  });

  const rows = sensitivity.greeks_table.vol_scenarios
    .map((row) => `<tr><td>${(row.volatility * 100).toFixed(1)}%</td><td>${row.price.toFixed(4)}</td><td>${row.delta.toFixed(4)}</td><td>${row.vega.toFixed(4)}</td></tr>`)
    .join("");

  el("greeks-table").innerHTML = `
    <table>
      <tr><th>Volatility</th><th>Price</th><th>Delta</th><th>Vega</th></tr>
      ${rows}
    </table>
  `;
}

// CommonMark treats a backslash before ASCII punctuation as an escape and
// strips it - so \( \) \[ \] (all backslash+punctuation) get silently
// turned into plain ( ) [ ] by marked.parse(), before MathJax ever sees
// them. Protect those exact sequences with placeholder tokens (letters
// only, so markdown/backslash-escaping can't touch them), run markdown,
// then restore them so MathJax gets intact delimiters to typeset.
const MATH_DELIMITER_PLACEHOLDERS = [
  ["\\(", "MATHJAXOPENPAREN"],
  ["\\)", "MATHJAXCLOSEPAREN"],
  ["\\[", "MATHJAXOPENBRACKET"],
  ["\\]", "MATHJAXCLOSEBRACKET"],
];

function protectMathDelimiters(markdown) {
  let protectedText = markdown;
  for (const [delimiter, placeholder] of MATH_DELIMITER_PLACEHOLDERS) {
    protectedText = protectedText.split(delimiter).join(placeholder);
  }
  return protectedText;
}

function restoreMathDelimiters(html) {
  let restored = html;
  for (const [delimiter, placeholder] of MATH_DELIMITER_PLACEHOLDERS) {
    restored = restored.split(placeholder).join(delimiter);
  }
  return restored;
}

function renderDocumentation(markdown) {
  const container = el("documentation-output");

  // Parse markdown to HTML first (headings/bold/tables/rules), protecting
  // \( \)/\[ \] math delimiters from markdown's backslash-escaping along
  // the way, then let MathJax typeset the (now intact) delimiters in the
  // final DOM. Order matters: MathJax has to run on the final DOM, not on
  // the raw markdown string.
  if (window.marked) {
    const protectedMarkdown = protectMathDelimiters(markdown);
    const html = marked.parse(protectedMarkdown);
    container.innerHTML = restoreMathDelimiters(html);
  } else {
    container.innerHTML = escapeHtml(markdown);
  }

  if (window.MathJax && MathJax.typesetPromise) {
    MathJax.typesetPromise([container]);
  }
}

// Populated by buildInputForm with {symbol: rowsContainerElement} for
// every "curve" type input, so the submit handler can read the rows back
// out - a repeatable tenor/rate group can't be expressed as a single named
// FormData field the way every other input type can.
let curveFieldContainers = {};

function buildCurveRow(container, tenor = "", rate = "") {
  const row = document.createElement("div");
  row.className = "curve-row";

  const tenorInput = document.createElement("input");
  tenorInput.type = "text";
  tenorInput.placeholder = "Tenor (e.g. 1Y)";
  tenorInput.className = "curve-tenor";
  tenorInput.value = tenor;

  const rateInput = document.createElement("input");
  rateInput.type = "number";
  rateInput.step = "any";
  rateInput.placeholder = "Rate (e.g. 0.045)";
  rateInput.className = "curve-rate";
  rateInput.value = rate;

  const removeBtn = document.createElement("button");
  removeBtn.type = "button";
  removeBtn.className = "curve-remove";
  removeBtn.textContent = "−";
  removeBtn.addEventListener("click", () => row.remove());

  row.appendChild(tenorInput);
  row.appendChild(rateInput);
  row.appendChild(removeBtn);
  container.appendChild(row);
}

function buildInputForm(inputs, inputValues = {}, autofetchedInputs = {}) {
  const form = el("input-form");
  form.innerHTML = "";
  curveFieldContainers = {};

  for (const item of inputs) {
    const wrapper = document.createElement("div");
    wrapper.className = item.type === "curve" ? "field field-wide" : "field";

    const label = document.createElement("label");
    label.textContent = `${item.name} (${item.symbol})`;
    label.setAttribute("for", `field-${item.symbol}`);
    wrapper.appendChild(label);

    if (item.type === "curve") {
      const rowsContainer = document.createElement("div");
      rowsContainer.className = "curve-rows";
      curveFieldContainers[item.symbol] = rowsContainer;

      const existing = inputValues[item.symbol];
      if (Array.isArray(existing) && existing.length) {
        for (const point of existing) buildCurveRow(rowsContainer, point.tenor, point.rate);
      } else {
        for (let i = 0; i < 3; i++) buildCurveRow(rowsContainer);
      }

      wrapper.appendChild(rowsContainer);

      const addBtn = document.createElement("button");
      addBtn.type = "button";
      addBtn.className = "curve-add";
      addBtn.textContent = "+ Add curve point";
      addBtn.addEventListener("click", () => buildCurveRow(rowsContainer));
      wrapper.appendChild(addBtn);

      if (item.description) {
        const hint = document.createElement("div");
        hint.className = "field-hint";
        hint.textContent = item.description;
        wrapper.appendChild(hint);
      }

      form.appendChild(wrapper);
      continue;
    }

    let control;

    if (item.type === "select" || item.type === "boolean") {
      control = document.createElement("select");
      const options = item.type === "boolean" ? ["true", "false"] : (item.options || []);
      for (const opt of options) {
        const o = document.createElement("option");
        o.value = opt;
        o.textContent = opt;
        control.appendChild(o);
      }
    } else if (item.type === "date") {
      control = document.createElement("input");
      control.type = "date";
    } else if (item.type === "text") {
      control = document.createElement("input");
      control.type = "text";
    } else {
      control = document.createElement("input");
      control.type = "number";
      control.step = "any";
    }

    control.id = `field-${item.symbol}`;
    control.name = item.symbol;
    control.dataset.type = item.type || "number";
    control.required = !!item.required;

    if (item.symbol in inputValues) {
      const value = inputValues[item.symbol];
      control.value = typeof value === "boolean" ? String(value) : value;
    }

    wrapper.appendChild(control);

    if (item.description) {
      const hint = document.createElement("div");
      hint.className = "field-hint";
      hint.textContent = item.description;
      wrapper.appendChild(hint);
    }

    const fetched = autofetchedInputs[item.symbol];
    if (fetched) {
      const badge = document.createElement("div");
      badge.className = "field-hint field-autofetched";
      badge.textContent = `Autofetched: ${fetched.source}${fetched.ticker ? ` for ${fetched.ticker}` : ""} — review before submitting.`;
      wrapper.appendChild(badge);
    }

    form.appendChild(wrapper);
  }

  const submit = document.createElement("button");
  submit.type = "submit";
  submit.textContent = "Price & Document";
  form.appendChild(submit);

  show("input-form-section");
}

function openStream(id, onDone) {
  const es = new EventSource(`/api/runs/${id}/stream`);

  es.addEventListener("stage_start", (e) => {
    const data = JSON.parse(e.data);
    setStage(data.stage, "running");
  });

  es.addEventListener("stage_complete", (e) => {
    const data = JSON.parse(e.data);
    setStage(data.stage, "complete");
    renderStageData(data.stage, data);
  });

  es.addEventListener("stage_error", (e) => {
    const data = JSON.parse(e.data);
    setStage(data.stage, "error");
    setStageBody(data.stage, `<span class="error-text">${escapeHtml(data.error)}</span>`);
  });

  es.addEventListener("awaiting_input", (e) => {
    const data = JSON.parse(e.data);
    // Close before the frontend triggers any reconnect attempt against a
    // now-paused run - EventSource auto-reconnects on a closed stream by
    // default.
    es.close();
    buildInputForm(data.inputs || [], data.input_values || {}, data.autofetched_inputs || {});
  });

  es.addEventListener("unsupported", (e) => {
    const data = JSON.parse(e.data);
    es.close();
    el("unsupported-message").innerHTML =
      `<b>Product:</b> ${escapeHtml(data.product)}<br>` +
      `<b>Model:</b> ${escapeHtml(data.model)}<br><br>` +
      `${escapeHtml(data.model_reason || "No pricing engine is available for this product.")}`;
    show("unsupported-section");
  });

  es.addEventListener("run_complete", (e) => {
    const data = JSON.parse(e.data);
    es.close();
    show("documentation-section");
    renderDocumentation(data.documentation || "");

    if (data.pricing_supported) {
      el("download-excel-link").href = `/api/runs/${runId}/export.xlsx`;
      show("download-excel-section");
    }

    if (onDone) onDone(data);
  });

  es.addEventListener("run_error", (e) => {
    const data = JSON.parse(e.data);
    es.close();
    alert(`Run failed: ${data.error || "unknown error"}`);
  });
}

el("run-button").addEventListener("click", async () => {
  const query = el("query-input").value.trim();
  if (!query) return;

  el("run-button").disabled = true;
  show("pipeline");
  ensureStageList();

  const res = await fetch("/api/runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query }),
  });
  const data = await res.json();
  runId = data.run_id;

  openStream(runId);
});

el("input-form").addEventListener("submit", async (e) => {
  e.preventDefault();

  const formData = new FormData(e.target);
  const inputValues = {};

  for (const [key, value] of formData.entries()) {
    const control = e.target.querySelector(`[name="${CSS.escape(key)}"]`);
    const type = control ? control.dataset.type : undefined;

    if (type === "boolean") {
      inputValues[key] = value === "true";
    } else if (type === "date" || type === "select") {
      inputValues[key] = value;
    } else {
      inputValues[key] = isNaN(Number(value)) || value === "" ? value : Number(value);
    }
  }

  for (const [symbol, container] of Object.entries(curveFieldContainers)) {
    const points = [];
    for (const row of container.querySelectorAll(".curve-row")) {
      const tenor = row.querySelector(".curve-tenor").value.trim();
      const rate = row.querySelector(".curve-rate").value.trim();
      if (tenor && rate !== "") points.push({ tenor, rate: Number(rate) });
    }
    inputValues[symbol] = points;
  }

  e.target.querySelector("button[type=submit]").disabled = true;

  await fetch(`/api/runs/${runId}/inputs`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ input_values: inputValues }),
  });

  openStream(runId);
});
