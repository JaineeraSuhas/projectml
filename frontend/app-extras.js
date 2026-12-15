/* IDCFSS extras: column types, undo/redo, saved settings, before/after charts, split + baseline model */

const COLUMN_TYPES = ['numeric', 'categorical', 'datetime', 'text'];
const fmt = n => (n === null || n === undefined) ? '—' : Number(n).toLocaleString(undefined, { maximumFractionDigits: 3 });
const pct = n => (n === null || n === undefined) ? '—' : (n * 100).toFixed(1) + '%';

/* ------------------------------------------------------------------ column types (Profile step) */
function typeSelect(col, info) {
  const opts = COLUMN_TYPES.map(t => `<option value="${t}" ${info.inferred_type === t ? 'selected' : ''}>${t}</option>`).join('');
  return `<select class="type-select" data-col="${esc(col)}" onchange="retype(this.dataset.col, this.value)" title="What kind of column is this?">${opts}</select>` +
    (info.type_overridden ? '<span class="text-muted" style="font-size:10px;margin-left:6px;">SET BY YOU</span>' : '');
}

async function retype(col, type) {
  showLoading('UPDATING COLUMN', 'RE-READING THE COLUMN AS ' + type.toUpperCase());
  try {
    const d = await apiPost('/retype', { session_id: S.sessionId, column: col, type });
    S.profile = d.profile; S.columns = d.columns; S.preview = d.preview;
    S.cleanedProfile = null; S.split = null; S.baseline = null; S.featureImportance = {}; S.selectedFeatures = [];
    autoConfig();
    hideLoading();
    snack(d.values_lost ? `${col} is now ${type}; ${d.values_lost} value(s) could not be read and became empty` : `${col} is now ${type}`,
          d.values_lost ? 'info' : 'success');
  } catch (e) {
    hideLoading();
    snack(e.message, 'error');
  }
  render();
}

/* ------------------------------------------------------------------ undo / redo for the cleaning settings */
const Hist = { past: [], future: [] };
const snapConfig = () => JSON.stringify({ m: S.missingConfig, o: S.outlierConfig, e: S.encodingConfig, s: S.scalingConfig,
                                          d: S.dropDuplicates, dt: S.datetimeCols, t: S.textConfig });
function restoreConfig(json) {
  const x = JSON.parse(json);
  S.missingConfig = x.m; S.outlierConfig = x.o; S.encodingConfig = x.e; S.scalingConfig = x.s;
  S.dropDuplicates = x.d; S.datetimeCols = x.dt; S.textConfig = x.t;
}
function pushHist() { Hist.past.push(snapConfig()); if (Hist.past.length > 100) Hist.past.shift(); Hist.future = []; refreshToolbar(); }
function undo() { if (!Hist.past.length) return; Hist.future.push(snapConfig()); restoreConfig(Hist.past.pop()); render(); }
function redo() { if (!Hist.future.length) return; Hist.past.push(snapConfig()); restoreConfig(Hist.future.pop()); render(); }
function resetHistory() { Hist.past = []; Hist.future = []; }
function refreshToolbar() {
  const u = document.getElementById('btn-undo'), r = document.getElementById('btn-redo');
  if (u) u.disabled = !Hist.past.length;
  if (r) r.disabled = !Hist.future.length;
}

// every change the user makes goes through the history
['updateMissing', 'updateOutlier', 'updateEncoding'].forEach(name => {
  const original = window[name];
  window[name] = function (...args) { pushHist(); return original.apply(this, args); };
});
(function () {
  const original = window.autoConfig;
  window.autoConfig = function () { original(); resetHistory(); };
})();
function setScalingMethod(v) { pushHist(); S.scalingConfig.method = v; }
function toggleDuplicates(on) { pushHist(); S.dropDuplicates = on; }
function toggleDate(col, on) {
  pushHist();
  S.datetimeCols = S.datetimeCols.filter(c => c !== col);
  if (on) S.datetimeCols.push(col);
}
function setTextMode(col, mode) {
  pushHist();
  if (mode === 'none') delete S.textConfig[col]; else S.textConfig[col] = mode;
}
function resetSuggestions() {
  const keep = Hist.past.concat([snapConfig()]);
  window.autoConfig();
  Hist.past = keep; Hist.future = [];
  render();
  snack('Settings reset to the suggested ones', 'info');
}

document.addEventListener('keydown', e => {
  if (S.step !== 2 || !(e.ctrlKey || e.metaKey)) return;
  if (/^(INPUT|SELECT|TEXTAREA)$/.test((e.target.tagName || ''))) return;
  if (e.key === 'z' && !e.shiftKey) { e.preventDefault(); undo(); }
  else if (e.key === 'y' || (e.key === 'z' && e.shiftKey)) { e.preventDefault(); redo(); }
});

/* ------------------------------------------------------------------ save / load settings */
function saveSettings() {
  const body = JSON.stringify({ idcfss: 'settings', version: 1, file: S.filename, config: JSON.parse(snapConfig()) }, null, 2);
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([body], { type: 'application/json' }));
  a.download = 'idcfss_settings.json';
  document.body.appendChild(a); a.click(); a.remove();
  URL.revokeObjectURL(a.href);
  snack('Settings saved to your computer');
}
function loadSettings(file) {
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    try {
      const j = JSON.parse(reader.result);
      if (j.idcfss !== 'settings' || !j.config) throw new Error('This is not an IDCFSS settings file');
      const cols = new Set(Object.keys(S.profile.columns));
      let skipped = 0;
      const keep = o => Object.fromEntries(Object.entries(o || {}).filter(([k]) => { if (!cols.has(k)) skipped++; return cols.has(k); }));
      const c = j.config;
      pushHist();
      S.missingConfig = keep(c.m); S.outlierConfig = keep(c.o); S.encodingConfig = keep(c.e); S.textConfig = keep(c.t);
      S.scalingConfig = { method: (c.s && c.s.method) || 'standard', columns: ((c.s && c.s.columns) || []).filter(k => cols.has(k)) };
      S.dropDuplicates = !!c.d;
      S.datetimeCols = (c.dt || []).filter(k => cols.has(k));
      render();
      snack(skipped ? `Settings loaded; ${skipped} setting(s) for columns that are not in this file were skipped` : 'Settings loaded', skipped ? 'info' : 'success');
    } catch (e) {
      snack(e.message || 'Could not read the settings file', 'error');
    }
  };
  reader.readAsText(file);
}

/* ------------------------------------------------------------------ extra blocks on the Clean screen */
function cleanToolbar() {
  return `
    <div class="toolbar">
      <button class="btn btn-small" id="btn-undo" onclick="undo()" ${Hist.past.length ? '' : 'disabled'} title="Ctrl+Z">UNDO</button>
      <button class="btn btn-small" id="btn-redo" onclick="redo()" ${Hist.future.length ? '' : 'disabled'} title="Ctrl+Y">REDO</button>
      <button class="btn btn-small" onclick="resetSuggestions()">RESET TO SUGGESTIONS</button>
      <span class="toolbar-gap"></span>
      <button class="btn btn-small" onclick="saveSettings()">SAVE SETTINGS</button>
      <button class="btn btn-small" onclick="document.getElementById('settings-file').click()">LOAD SETTINGS</button>
      <input type="file" id="settings-file" accept=".json,application/json" style="display:none"
             onchange="loadSettings(this.files[0]); this.value=''"/>
    </div>`;
}

function cleanDuplicatesCard() {
  const n = S.profile.duplicate_rows || 0;
  return `
    <div class="aesthetic-card mb-32">
      <div class="aesthetic-card-header">
        <div class="aesthetic-card-title">DUPLICATE ROWS</div>
        <div class="aesthetic-card-subtitle">${n} DUPLICATE ROW${n === 1 ? '' : 'S'} FOUND</div>
      </div>
      <label class="check-row"><input type="checkbox" ${S.dropDuplicates ? 'checked' : ''} onchange="toggleDuplicates(this.checked)"/> Remove duplicate rows</label>
    </div>`;
}

function cleanDatesTextCards() {
  const entries = Object.entries(S.profile.columns);
  const dates = entries.filter(([, i]) => i.inferred_type === 'datetime');
  const texts = entries.filter(([, i]) => i.inferred_type === 'text');
  let html = '';
  if (dates.length) {
    const rows = dates.map(([col, i]) => `
      <tr>
        <td style="font-weight:600">${esc(col)}</td>
        <td>${i.missing} missing</td>
        <td><label class="check-row"><input type="checkbox" data-col="${esc(col)}" ${S.datetimeCols.includes(col) ? 'checked' : ''}
            onchange="toggleDate(this.dataset.col, this.checked)"/> Turn into year, month, day, weekday columns</label></td>
      </tr>`).join('');
    html += `
    <div class="aesthetic-card mb-32">
      <div class="aesthetic-card-header">
        <div class="aesthetic-card-title">DATE COLUMNS</div>
        <div class="aesthetic-card-subtitle">FOR ML ONLY — EXPORTED FILE KEEPS THE ORIGINAL DATES</div>
      </div>
      <div class="table-wrap"><table><thead><tr><th>COLUMN</th><th>MISSING</th><th>FEATURES</th></tr></thead><tbody>${rows}</tbody></table></div>
    </div>`;
  }
  if (texts.length) {
    const rows = texts.map(([col, i]) => `
      <tr>
        <td style="font-weight:600">${esc(col)}</td>
        <td>${i.unique} unique</td>
        <td>
          <select data-col="${esc(col)}" onchange="setTextMode(this.dataset.col, this.value)">
            <option value="none" ${!S.textConfig[col] ? 'selected' : ''}>Ignore (leave out of the ML data)</option>
            <option value="basic" ${S.textConfig[col] === 'basic' ? 'selected' : ''}>Length and word count</option>
            <option value="tfidf" ${S.textConfig[col] === 'tfidf' ? 'selected' : ''}>Length, word count and top 20 words</option>
          </select>
        </td>
      </tr>`).join('');
    html += `
    <div class="aesthetic-card mb-32">
      <div class="aesthetic-card-header">
        <div class="aesthetic-card-title">FREE TEXT COLUMNS</div>
        <div class="aesthetic-card-subtitle">FOR ML ONLY — EXPORTED FILE KEEPS THE ORIGINAL TEXT</div>
      </div>
      <div class="table-wrap"><table><thead><tr><th>COLUMN</th><th>UNIQUE VALUES</th><th>TURN INTO NUMBERS</th></tr></thead><tbody>${rows}</tbody></table></div>
    </div>`;
  }
  return html;
}

/* ------------------------------------------------------------------ before / after (top of Features screen) */
function pairBar(name, before, after, goal) {
  const max = Math.max(before, after, 1);
  const good = goal === 'lower' ? after < before : goal === 'higher' ? after > before : false;
  const bad = goal === 'lower' ? after > before : goal === 'higher' ? after < before : false;
  return `
    <div class="cmp-row">
      <div class="cmp-name">${name}</div>
      <div>
        <div class="cmp-line"><span>Before</span><div class="cmp-track"><div class="cmp-fill before" style="width:${Math.max(1, before / max * 100)}%"></div></div><b>${fmt(before)}</b></div>
        <div class="cmp-line"><span>After</span><div class="cmp-track"><div class="cmp-fill after ${good ? 'good' : bad ? 'bad' : ''}" style="width:${Math.max(1, after / max * 100)}%"></div></div><b>${fmt(after)}</b></div>
      </div>
    </div>`;
}

function tplBeforeAfter() {
  const b = S.profile, a = S.cleanedProfile;
  if (!a) return '';
  const summary = [
    pairBar('Rows', b.shape.rows, a.shape.rows),
    pairBar('Columns', b.shape.cols, a.shape.cols),
    pairBar('Missing cells', b.missing_cells, a.missing_cells, 'lower'),
    pairBar('Duplicate rows', b.duplicate_rows, a.duplicate_rows, 'lower'),
    pairBar('Quality score', b.quality_score, a.quality_score, 'higher'),
  ].join('');
  const cols = Object.keys(b.columns);
  const changed = cols.find(c => a.columns[c] && (a.columns[c].missing !== b.columns[c].missing)) || cols[0];
  const sel = S.compareCol && cols.includes(S.compareCol) ? S.compareCol : changed;
  setTimeout(() => loadCompare(sel), 0);
  return `
    <div class="aesthetic-card mb-32">
      <div class="aesthetic-card-header">
        <div class="aesthetic-card-title">WHAT CLEANING CHANGED</div>
        <div class="aesthetic-card-subtitle">BEFORE AND AFTER</div>
      </div>
      <div class="cmp-grid">${summary}</div>
      <div class="form-group" style="margin-top:24px; max-width:360px;">
        <label>Look at one column</label>
        <select onchange="S.compareCol = this.value; loadCompare(this.value)">
          ${cols.map(c => `<option value="${esc(c)}" ${c === sel ? 'selected' : ''}>${esc(c)}</option>`).join('')}
        </select>
      </div>
      <div id="compare-chart" class="cmp-chart"><span class="text-muted">LOADING…</span></div>
    </div>`;
}

async function loadCompare(col) {
  const box = document.getElementById('compare-chart');
  if (!box) return;
  S.compareCol = col;
  try {
    const r = await fetch(S.apiBase + '/compare/' + S.sessionId + '?column=' + encodeURIComponent(col));
    const d = await r.json();
    if (!r.ok) throw new Error(d.detail);
    const target = document.getElementById('compare-chart');
    if (target) target.innerHTML = compareChart(d);
  } catch (e) {
    box.innerHTML = `<span class="text-muted">${esc(e.message)}</span>`;
  }
}

function compareChart(d) {
  if (d.removed) return `<span class="text-muted">THIS COLUMN WAS REMOVED BY CLEANING.</span>`;
  const note = `Missing: ${fmt(d.missing_before)} → ${fmt(d.missing_after)} &nbsp;·&nbsp; Rows: ${fmt(d.rows_before)} → ${fmt(d.rows_after)}`;
  const legend = `<div class="cmp-legend"><i class="sw before"></i>Before <i class="sw after"></i>After</div>`;
  if (d.type === 'numeric') {
    if (!d.before.length) return `<span class="text-muted">NO VALUES TO SHOW.</span>`;
    const W = 640, H = 170, P = 22, n = d.before.length, bw = (W - 2 * P) / n;
    const max = Math.max(...d.before, ...d.after, 1), h = v => v / max * (H - 2 * P);
    const bars = d.before.map((v, i) => {
      const x = P + i * bw;
      return `<rect class="b" x="${x + 1}" y="${H - P - h(v)}" width="${bw - 2}" height="${h(v)}"/>
              <rect class="a" x="${x + bw * 0.2}" y="${H - P - h(d.after[i])}" width="${bw * 0.6}" height="${h(d.after[i])}"/>`;
    }).join('');
    const st = (s) => s && s.mean !== null ? `mean ${fmt(s.mean)}${s.std !== null ? `, spread ${fmt(s.std)}` : ''}` : '—';
    return `<svg class="cmp-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Distribution of ${esc(d.column)} before and after cleaning">
        <line x1="${P}" y1="${H - P}" x2="${W - P}" y2="${H - P}" class="axis"/>${bars}
        <text x="${P}" y="${H - 6}" class="tick">${fmt(d.edges[0])}</text>
        <text x="${W - P}" y="${H - 6}" class="tick" text-anchor="end">${fmt(d.edges[d.edges.length - 1])}</text></svg>
      ${legend}<div class="text-muted" style="font-size:12px;">${note}<br>Before: ${st(d.stats_before)} &nbsp;→&nbsp; After: ${st(d.stats_after)}</div>`;
  }
  const max = Math.max(...d.before, ...d.after, 1);
  const rows = d.labels.map((l, i) => `
    <div class="cmp-line"><span class="cat-label" title="${esc(l)}">${esc(l)}</span>
      <div class="cmp-track"><div class="cmp-fill before" style="width:${Math.max(1, d.before[i] / max * 100)}%"></div></div><b>${fmt(d.before[i])}</b></div>
    <div class="cmp-line"><span></span>
      <div class="cmp-track"><div class="cmp-fill after" style="width:${Math.max(1, d.after[i] / max * 100)}%"></div></div><b>${fmt(d.after[i])}</b></div>`).join('');
  return `${rows}${legend}<div class="text-muted" style="font-size:12px;">${note}</div>`;
}

/* ------------------------------------------------------------------ split + baseline (bottom of Features screen) */
function tplMLPanel() {
  if (!S.cleanedProfile) return '';
  const c = S.splitCfg, cols = Object.keys((S.cleanedProfile || S.profile).columns);
  const opt = (v, label, cur) => `<option value="${v}" ${String(cur) === String(v) ? 'selected' : ''}>${label}</option>`;
  return `
    <div class="aesthetic-card mt-32" id="ml-panel">
      <div class="aesthetic-card-header">
        <div class="aesthetic-card-title">TRAIN / TEST SPLIT AND QUICK BASELINE MODEL</div>
        <div class="aesthetic-card-subtitle">THE CLEANING RULES ARE LEARNED FROM THE TRAINING ROWS ONLY — NOTHING LEAKS FROM THE TEST ROWS</div>
      </div>
      <div class="ml-form">
        <div class="form-group"><label>Target to predict</label>
          <select onchange="S.targetColumn = this.value || null">
            <option value="">-- choose --</option>
            ${cols.map(col => `<option value="${esc(col)}" ${S.targetColumn === col ? 'selected' : ''}>${esc(col)}</option>`).join('')}
          </select></div>
        <div class="form-group"><label>Rows kept for testing</label>
          <select onchange="S.splitCfg.test_size = parseFloat(this.value)">
            ${[0.1, 0.2, 0.25, 0.3, 0.4].map(v => opt(v, Math.round(v * 100) + '%', c.test_size)).join('')}
          </select></div>
        <div class="form-group"><label>If one class is rare</label>
          <select onchange="S.splitCfg.imbalance = this.value">
            ${opt('none', 'Do nothing', c.imbalance)}${opt('class_weight', 'Weight the rare class more', c.imbalance)}
            ${opt('oversample', 'Repeat rare rows (training only)', c.imbalance)}${opt('undersample', 'Drop common rows (training only)', c.imbalance)}
          </select></div>
        <div class="form-group"><label>Model</label>
          <select onchange="S.splitCfg.model = this.value">
            ${opt('random_forest', 'Random forest', c.model)}${opt('linear', 'Linear / logistic', c.model)}
          </select></div>
      </div>
      <div class="toolbar" style="margin-top:8px;">
        <button class="btn" onclick="runSplit()">CREATE SPLIT</button>
        <button class="btn" onclick="runBaseline()">RUN BASELINE MODEL</button>
      </div>
      ${splitResultHtml()}${baselineResultHtml()}
    </div>`;
}

function mlConfig() {
  return { target_column: S.targetColumn, test_size: S.splitCfg.test_size, imbalance: S.splitCfg.imbalance,
           model: S.splitCfg.model, stratify: true };
}
async function runSplit() {
  if (!S.targetColumn) { snack('Choose the column you want to predict first', 'error'); return; }
  showLoading('SPLITTING DATA', 'LEARNING THE CLEANING RULES FROM THE TRAINING ROWS');
  try {
    S.split = await apiPost('/split', { session_id: S.sessionId, config: mlConfig() });
    S.baseline = null;
    hideLoading(); snack('Train / test split created'); render();
  } catch (e) { hideLoading(); snack(e.message, 'error'); }
}
async function runBaseline() {
  if (!S.targetColumn) { snack('Choose the column you want to predict first', 'error'); return; }
  showLoading('TRAINING BASELINE MODEL', 'THIS TAKES A FEW SECONDS');
  try {
    const d = await apiPost('/baseline', { session_id: S.sessionId, config: mlConfig() });
    S.baseline = d; S.split = d.split;
    hideLoading(); snack('Baseline model trained'); render();
  } catch (e) { hideLoading(); snack(e.message, 'error'); }
}

function countsBars(counts) {
  const max = Math.max(...Object.values(counts), 1);
  return Object.entries(counts).map(([k, v]) =>
    `<div class="cmp-line"><span class="cat-label" title="${esc(k)}">${esc(k)}</span><div class="cmp-track"><div class="cmp-fill after" style="width:${Math.max(1, v / max * 100)}%"></div></div><b>${fmt(v)}</b></div>`).join('');
}

function splitResultHtml() {
  const s = S.split;
  if (!s) return '';
  const balanced = s.class_counts_before && s.imbalance !== 'none' && s.imbalance !== 'class_weight';
  return `
    <div class="ml-result">
      <div class="label-small" style="margin:24px 0 12px;">SPLIT RESULT</div>
      <table><tbody>
        <tr><td>Training rows</td><td><b>${fmt(s.train_rows)}</b>${balanced ? ` <span class="text-muted">(${fmt(s.train_rows_before_balancing)} before balancing)</span>` : ''}</td></tr>
        <tr><td>Test rows</td><td><b>${fmt(s.test_rows)}</b></td></tr>
        ${s.rows_dropped_from_training ? `<tr><td>Rows removed from training by cleaning</td><td>${fmt(s.rows_dropped_from_training)}</td></tr>` : ''}
        ${s.rows_without_target ? `<tr><td>Rows without a target value (left out)</td><td>${fmt(s.rows_without_target)}</td></tr>` : ''}
        <tr><td>Kind of problem</td><td>${esc(s.task)}${s.stratified ? ', classes split in equal proportions' : ''}</td></tr>
      </tbody></table>
      ${s.class_counts_before ? `<div class="cmp-grid" style="margin-top:16px;">
        <div><div class="label-small">CLASSES IN TRAINING (BEFORE)</div>${countsBars(s.class_counts_before)}</div>
        ${balanced ? `<div><div class="label-small">CLASSES IN TRAINING (AFTER)</div>${countsBars(s.class_counts_after)}</div>` : ''}</div>` : ''}
      <div class="text-muted" style="font-size:12px;margin-top:12px;">${esc(s.note)}</div>
    </div>`;
}

function baselineResultHtml() {
  const b = S.baseline;
  if (!b) return '';
  const labels = b.task === 'classification'
    ? [['accuracy', 'Accuracy'], ['balanced_accuracy', 'Balanced accuracy'], ['f1_macro', 'F1 (average over classes)'], ['roc_auc', 'ROC AUC']]
    : [['r2', 'R²'], ['mae', 'Average error (MAE)'], ['rmse', 'Typical error (RMSE)']];
  const asPct = b.task === 'classification';
  const show = v => v === undefined || v === null ? '—' : (asPct ? pct(v) : fmt(v));
  const metricRows = labels.filter(([k]) => b.metrics[k] !== undefined).map(([k, l]) =>
    `<tr><td>${l}</td><td><b>${show(b.metrics[k])}</b></td><td class="text-muted">${show(b.dummy_metrics[k])}</td></tr>`).join('');
  const conf = b.confusion ? `
    <div class="label-small" style="margin:24px 0 12px;">CONFUSION MATRIX <span class="text-muted">(ROWS = TRUE CLASS, COLUMNS = PREDICTED)</span></div>
    <table class="matrix"><thead><tr><th></th>${b.confusion.labels.map(l => `<th>${esc(l)}</th>`).join('')}</tr></thead>
    <tbody>${b.confusion.matrix.map((row, i) => `<tr><th>${esc(b.confusion.labels[i])}</th>${row.map((v, j) => `<td class="${i === j ? 'diag' : ''}">${fmt(v)}</td>`).join('')}</tr>`).join('')}</tbody></table>` : '';
  const maxImp = Math.max(...b.top_features.map(f => f.importance || 0), 0.0001);
  const feats = b.top_features.map(f =>
    `<div class="cmp-line"><span class="cat-label" title="${esc(f.feature)}">${esc(f.feature)}</span><div class="cmp-track"><div class="cmp-fill after" style="width:${Math.max(1, (f.importance || 0) / maxImp * 100)}%"></div></div><b>${pct(f.importance)}</b></div>`).join('');
  const warn = [];
  if (b.features_left_out.length) warn.push(`These columns were left out because they are still text: <b>${b.features_left_out.map(esc).join(', ')}</b>. Encode them in step 3 to include them.`);
  if (b.missing_values_filled) warn.push(`${fmt(b.missing_values_filled)} empty value(s) were filled with the training median for this test.`);
  return `
    <div class="ml-result">
      <div class="label-small" style="margin:24px 0 12px;">BASELINE MODEL: ${esc(b.model.replace('_', ' ')).toUpperCase()} PREDICTING “${esc(b.target)}”</div>
      <div class="verdict">${esc(b.verdict)}</div>
      <table style="margin-top:12px;"><thead><tr><th>MEASURE (ON THE TEST ROWS)</th><th>THIS MODEL</th><th>${b.task === 'classification' ? 'ALWAYS GUESS THE COMMON CLASS' : 'ALWAYS GUESS THE AVERAGE'}</th></tr></thead>
        <tbody>${metricRows}</tbody></table>
      ${conf}
      <div class="label-small" style="margin:24px 0 12px;">WHAT THE MODEL RELIED ON MOST</div>${feats}
      ${warn.map(w => `<div class="notice">${w}</div>`).join('')}
    </div>`;
}

/* ------------------------------------------------------------------ extra downloads on the Export screen */
function tplExportExtras() {
  const base = S.apiBase + '/download/' + S.sessionId;
  const pipe = S.apiBase + '/pipeline/' + S.sessionId;
  const split = S.split
    ? `<a href="${base}?part=train" class="btn" style="justify-content:center;">DOWNLOAD TRAIN SET (ML-READY CSV)</a>
       <a href="${base}?part=test" class="btn" style="justify-content:center;">DOWNLOAD TEST SET (ML-READY CSV)</a>`
    : `<div class="text-muted" style="font-size:12px;">CREATE A TRAIN / TEST SPLIT IN STEP 4 TO DOWNLOAD ML-READY TRAIN AND TEST FILES.</div>`;
  return `
    <div class="grid-2" style="margin-top:32px;">
      <div class="aesthetic-card">
        <div class="aesthetic-card-header">
          <div class="aesthetic-card-title">TRAIN AND TEST FILES</div>
          <div class="aesthetic-card-subtitle">ENCODED AND SCALED USING TRAINING ROWS ONLY</div>
        </div>
        <div style="display:flex; flex-direction:column; gap:16px;">${split}</div>
      </div>
      <div class="aesthetic-card">
        <div class="aesthetic-card-header">
          <div class="aesthetic-card-title">CLEAN NEW DATA LATER</div>
          <div class="aesthetic-card-subtitle">THE PYTHON SCRIPT CAN LEARN FROM TRAINING DATA AND APPLY THE SAME RULES</div>
        </div>
        <pre class="code">python idcfss_pipeline.py fit train.csv --save model.joblib
python idcfss_pipeline.py transform new.csv \\
       --model model.joblib --out new_clean.csv</pre>
        <div style="display:flex; flex-direction:column; gap:12px; margin-top:16px;">
          <a href="${pipe}?format=json" class="btn" style="justify-content:center;">DOWNLOAD PIPELINE AS JSON</a>
        </div>
      </div>
    </div>
    <div class="text-muted" style="font-size:12px; margin-top:16px; text-align:center;">
      SPREADSHEET-SAFE DOWNLOADS: TEXT STARTING WITH = + - @ GETS A LEADING ' SO EXCEL SHOWS IT AS TEXT, NOT A FORMULA.
      <a href="${base}?format=csv&safe=false" style="text-decoration:underline;">DOWNLOAD THE RAW CSV INSTEAD</a>
    </div>`;
}

/* ------------------------------------------------------------------ delete the data when the visitor is done */
function forgetSession(id) {
  if (!id) return;
  // keepalive lets the request finish even while the page is closing
  fetch(S.apiBase + '/session/' + encodeURIComponent(id), { method: 'DELETE', keepalive: true }).catch(() => {});
}
window.addEventListener('pagehide', () => forgetSession(S.sessionId));
(function () {
  const original = window.startOver;
  window.startOver = function () { forgetSession(S.sessionId); return original.apply(this, arguments); };
})();
