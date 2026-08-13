const STAGE_LABELS = {
  product: "Product Agent",
  retrieval: "Retrieval Agent",
  model: "Model Agent",
  input: "Input Agent",
  assumptions: "Assumption Agent",
  pricing: "Pricing Agent",
  sensitivity: "Sensitivity Agent",
  documentation: "Documentation Agent",
};

const STAGE_ORDER = ["product", "retrieval", "model", "input", "assumptions", "pricing", "sensitivity", "documentation"];

let runId = null;
let sensitivityChart = null;

const el = (id) => document.getElementById(id);

function show(id) { el(id).classList.remove("hidden"); }

function ensureStageList() {
  const list = el("stage-list");

  if (list.dataset.built) return;

  for (const stage of STAGE_ORDER) {
    const li = document.createElement("li");
    li.className = "stage pending";
    li.id = `stage-${stage}`;
    li.innerHTML = `
      <div class="stage-header"><span class="stage-status"></span>${STAGE_LABELS[stage]}</div>
      <div class="stage-body" id="stage-body-${stage}"></div>
    `;
    list.appendChild(li);
  }

  list.dataset.built = "1";
}

function setStage(stage, status) {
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
      const sources = (data.sources || []).map((s) => `${escapeHtml(s.source)} p.${s.page}`).join(", ");
      setStageBody(stage, `<b>Sources:</b> ${sources || "none"}`);
      break;
    }
    case "model":
      setStageBody(stage, `<b>Model:</b> ${escapeHtml(data.model)}<br><b>Reason:</b> ${escapeHtml(data.model_reason || "")}`);
      break;
    case "input":
      setStageBody(stage, `<b>Required inputs:</b> ${(data.inputs || []).map((i) => i.symbol || i.name).join(", ")}`);
      break;
    case "assumptions":
      setStageBody(stage, (data.assumptions || []).map((a) => `- ${escapeHtml(a)}`).join("<br>"));
      break;
    case "pricing":
      if (data.pricing_supported) {
        setStageBody(stage, `<b>Price:</b> ${data.pricing_result.price.toFixed(4)}`);
        renderPricing(data.pricing_result);
      } else {
        setStageBody(stage, `<span class="error-text">${escapeHtml(data.pricing_error || "Not supported")}</span>`);
      }
      break;
    case "sensitivity":
      if (data.sensitivity) {
        setStageBody(stage, `Computed ${data.sensitivity.spot_curve.spots.length} spot scenarios.`);
        renderSensitivity(data.sensitivity);
      }
      break;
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

function renderSensitivity(sensitivity) {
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

function buildInputForm(inputs) {
  const form = el("input-form");
  form.innerHTML = "";

  for (const item of inputs) {
    const wrapper = document.createElement("div");
    wrapper.className = "field";

    const label = document.createElement("label");
    label.textContent = `${item.name} (${item.symbol})`;
    label.setAttribute("for", `field-${item.symbol}`);
    wrapper.appendChild(label);

    let control;

    if (item.type === "select") {
      control = document.createElement("select");
      for (const opt of item.options || []) {
        const o = document.createElement("option");
        o.value = opt;
        o.textContent = opt;
        control.appendChild(o);
      }
    } else {
      control = document.createElement("input");
      control.type = "number";
      control.step = "any";
    }

    control.id = `field-${item.symbol}`;
    control.name = item.symbol;
    control.required = !!item.required;
    wrapper.appendChild(control);

    if (item.description) {
      const hint = document.createElement("div");
      hint.className = "field-hint";
      hint.textContent = item.description;
      wrapper.appendChild(hint);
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
    buildInputForm(data.inputs || []);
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
    inputValues[key] = isNaN(Number(value)) || value === "" ? value : Number(value);
  }

  e.target.querySelector("button[type=submit]").disabled = true;

  await fetch(`/api/runs/${runId}/inputs`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ input_values: inputValues }),
  });

  openStream(runId);
});
