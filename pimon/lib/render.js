'use strict';
/**
 * All terminal rendering: colors, sectioned snapshot table, live TUI with
 * sparklines, and the history report. Honors NO_COLOR and non-TTY stdout.
 */

const { bytes, secs, STATUS_LABEL } = require('./evaluate.js');

// Start from the environment rather than assuming colour. A library consumer
// that requires this file without calling initColor() would otherwise emit ANSI
// escapes into a pipe, a log file, or a test assertion.
let COLOR = !(process.env.NO_COLOR || process.env.TERM === 'dumb' || !process.stdout.isTTY);

function initColor(opts = {}) {
  const noColor = opts.noColor
    || process.env.NO_COLOR
    || process.env.TERM === 'dumb'
    || !process.stdout.isTTY;
  COLOR = !noColor;
}

const c = {
  reset: (s) => (COLOR ? `\x1b[0m${s}\x1b[0m` : s),
  bold: (s) => (COLOR ? `\x1b[1m${s}\x1b[0m` : s),
  dim: (s) => (COLOR ? `\x1b[2m${s}\x1b[0m` : s),
  red: (s) => (COLOR ? `\x1b[31m${s}\x1b[0m` : s),
  green: (s) => (COLOR ? `\x1b[32m${s}\x1b[0m` : s),
  yellow: (s) => (COLOR ? `\x1b[33m${s}\x1b[0m` : s),
  blue: (s) => (COLOR ? `\x1b[36m${s}\x1b[0m` : s),
  magenta: (s) => (COLOR ? `\x1b[35m${s}\x1b[0m` : s),
};

const paint = (status, s) =>
  ({ ok: c.green, warn: c.yellow, crit: c.red, unknown: c.dim }[status] || String)(s);

// A filled dot is 'critical' and the ring is 'ok', consistently. A given shape
// must never mean two different things across the surfaces that render it.
const MARK = { ok: '◉', warn: '▲', crit: '■', unknown: '·' };

const BLOCKS = '▁▂▃▄▅▆▇█';

/** Sparkline from an array of numbers; scales to the given width. */
function sparkline(values, width = 40) {
  const vals = values.filter((v) => Number.isFinite(v));
  if (vals.length < 2) return c.dim('·'.repeat(Math.min(width, vals.length || width)));
  const data = vals.length > width ? vals.slice(-width) : vals;
  const min = Math.min(...data);
  const max = Math.max(...data);
  const span = max - min || 1;
  return data
    .map((v) => BLOCKS[Math.min(BLOCKS.length - 1, Math.floor(((v - min) / span) * (BLOCKS.length - 1)))])
    .join('');
}

const rate = (bytesPerSec) => (bytesPerSec == null || !Number.isFinite(bytesPerSec)
  ? '--'
  : `${bytes(bytesPerSec)}/s`);

const SECTIONS = [
  { title: 'POWER & THERMAL', match: (k) => ['throttle', 'temp', 'volts'].includes(k) },
  { title: 'CPU & MEMORY', match: (k) => ['load', 'mem', 'swap'].includes(k) },
  { title: 'STORAGE', match: (k) => k.startsWith('disk:') },
  { title: 'SERVICES', match: (k) => ['units', 'docker'].includes(k) },
  { title: 'NETWORK', match: (k) => k === 'net' },
];

function header(snapshot, evaluated, meta = {}) {
  const net = snapshot.net || {};
  const left = c.bold('Pi');
  const bits = [
    `${net.tailscale || net.ipv4 || 'no ip'}`,
    c.dim(`via ${meta.host || 'raspberrypi'}`),
    `up ${secs(snapshot.uptimeSec)}`,
  ];
  if (meta.pollMs != null) bits.push(c.dim(`${meta.pollMs}ms`));
  if (meta.ts) bits.push(c.dim(new Date(meta.ts).toLocaleTimeString()));
  return `${left}  ${c.dim('·')}  ${bits.join(c.dim(' · '))}`;
}

function overallBadge(worst) {
  return paint(worst, c.bold(` ${STATUS_LABEL[worst]} `));
}

/** One-shot human-readable snapshot. */
function snapshot(snap, ev, meta = {}) {
  const out = [header(snap, ev, meta), ''];

  const labelW = Math.max(...ev.checks.map((k) => k.label.length));
  const valueW = Math.max(...ev.checks.map((k) => k.value.length));

  for (const sec of SECTIONS) {
    const rows = ev.checks.filter((k) => sec.match(k.key));
    if (!rows.length) continue;
    out.push(c.dim(sec.title));
    for (const r of rows) {
      const mark = paint(r.status, MARK[r.status]);
      const label = r.label.padEnd(labelW);
      const value = r.value.padStart(valueW);
      const line = `  ${mark} ${label}  ${paint(r.status, value)}`;
      out.push(r.note ? `${line}  ${c.dim(r.note)}` : line);
    }
    out.push('');
  }

  const alerts = ev.checks.filter((k) => k.status === 'crit' || k.status === 'warn');
  if (alerts.length) {
    out.push(c.dim('NEEDS ATTENTION'));
    for (const a of alerts) out.push(`  ${paint(a.status, MARK[a.status])} ${a.label} — ${c.dim(a.note || a.value)}`);
    out.push('');
  }

  return out.join('\n');
}

/** Live frame for `watch`: snapshot plus trailing sparklines. */
function frame(state) {
  const { snap, ev, series, meta } = state;
  const out = [header(snap, ev, meta), ''];

  const labelW = Math.max(...ev.checks.map((k) => k.label.length));
  const valueW = Math.max(...ev.checks.map((k) => k.value.length));
  const sparkW = Math.min(30, Math.max(10, (process.stdout.columns || 80) - labelW - valueW - 26));
  const showSpark = series && Object.keys(series).length > 1;

  for (const sec of SECTIONS) {
    const rows = ev.checks.filter((k) => sec.match(k.key));
    if (!rows.length) continue;
    out.push(c.dim(sec.title));
    for (const r of rows) {
      const mark = paint(r.status, MARK[r.status]);
      const line = `  ${mark} ${r.label.padEnd(labelW)}  ${paint(r.status, r.value.padStart(valueW))}`;
      const sp = showSpark && series[r.key] ? sparkline(series[r.key], sparkW) : '';
      out.push(sp ? `${line}  ${c.blue(sp)}` : line);
    }
    out.push('');
  }

  const net = snap.net || {};
  if (meta.rxRate != null || meta.txRate != null) {
    out.push(`${c.dim('NET I/O')}   ${c.dim('down')} ${rate(meta.rxRate)}   ${c.dim('up')} ${rate(meta.txRate)}`);
    out.push('');
  }

  if (snap.topCpu?.length) {
    out.push(c.dim('TOP CPU') + '  ' + snap.topCpu.map((p) => `${p.name} ${p.pct.toFixed(1)}%`).join(c.dim(' · ')));
  }
  if (snap.topMem?.length) {
    out.push(c.dim('TOP MEM') + '  ' + snap.topMem.map((p) => `${p.name} ${p.pct.toFixed(1)}%`).join(c.dim(' · ')));
  }

  out.push('');
  out.push(c.dim(`every ${meta.intervalMs / 1000}s · ${STATUS_LABEL[ev.worst]} overall · Ctrl-C to quit`));
  return out.join('\n');
}

/** Aggregate the retained history into a trend report. */
function historyReport(entries, hours) {
  if (!entries.length) return c.dim('no history yet — run `pimon watch` for a while, or `pimon` to seed it.');

  const cutoff = Date.now() - hours * 3_600_000;
  const win = entries.filter((e) => e.t >= cutoff);
  if (!win.length) return c.dim(`no samples in the last ${hours}h`);

  const stat = (key) => {
    const v = win.map((e) => e[key]).filter((n) => Number.isFinite(n));
    if (!v.length) return null;
    return {
      min: Math.min(...v), max: Math.max(...v),
      avg: v.reduce((a, b) => a + b, 0) / v.length,
      now: v[v.length - 1],
    };
  };

  // Aligned min/avg/max columns; the unit is stated once at the end so the
  // numbers stay readable when their widths differ.
  const bar = (st, unit, digits = 1) => {
    if (!st) return '';
    const f = (n) => n.toFixed(digits).padStart(6);
    return `min ${f(st.min)}   avg ${f(st.avg)}   max ${f(st.max)}${unit ? '  ' + unit : ''}`;
  };

  const out = [];
  const span = `${win.length} samples over ${hours}h  (${new Date(win[0].t).toLocaleString()} → ${new Date(win[win.length - 1].t).toLocaleTimeString()})`;
  out.push(c.bold('Pi history') + c.dim(`  ${span}`));
  out.push('');

  const line = (label, st, unit, values, digits) =>
    `  ${label.padEnd(9)}${bar(st, unit, digits)}   ${c.blue(sparkline(values, 44))}`;

  out.push(line('Temp', stat('temp'), '°C', win.map((e) => e.temp), 1));
  out.push(line('Load 1m', stat('load'), '', win.map((e) => e.load), 2));
  out.push(line('Mem %', stat('mem'), '%', win.map((e) => e.mem), 0));
  out.push(line('SD / %', stat('disk'), '%', win.map((e) => e.disk), 0));
  out.push('');

  const throttled = win.filter((e) => e.thr && e.thr !== 'ok');
  if (throttled.length) {
    out.push(`  ${c.red('■')} ${throttled.length} sample(s) recorded throttle: ` +
      c.dim(throttled.slice(0, 5).map((e) => `${e.thr} @ ${new Date(e.t).toLocaleTimeString()}`).join(', ')));
  } else {
    out.push(`  ${c.green('◉')} No throttling recorded in this window`);
  }

  // Name the checks behind any non-ok verdict. A bare count says something was
  // wrong; naming it says what, which is the difference between a report you
  // can act on and one you have to go re-poll for.
  const blamed = new Map();
  for (const e of win) {
    for (const k of e.why || []) blamed.set(k, (blamed.get(k) || 0) + 1);
  }
  if (blamed.size) {
    const ranked = [...blamed].sort((a, b) => b[1] - a[1]);
    out.push(`  ${c.yellow('▲')} Non-ok checks: ` +
      c.dim(ranked.map(([k, n]) => `${k} (${n})`).join(', ')));
  }

  const crits = win.filter((e) => e.worst === 'crit').length;
  const warns = win.filter((e) => e.worst === 'warn').length;
  out.push(`  ${c.dim(`${crits} crit · ${warns} warn samples`)}`);
  return out.join('\n');
}

module.exports = { initColor, snapshot, frame, historyReport, sparkline, c, paint, MARK };
