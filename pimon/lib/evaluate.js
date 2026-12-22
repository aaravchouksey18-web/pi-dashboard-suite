'use strict';
/**
 * Applies thresholds to a parsed snapshot and produces a flat list of checks.
 * This is the single source of truth for "is the Pi healthy?" — the CLI and the
 * Option-P popup both render this same structure, so they cannot disagree.
 *
 * Thresholds are tuned to a Pi 4B under 1.8GHz with the PSU already verified
 * good: 0.84V idle / 0.906V under load, ~59C idle, 72C peak under a 4-core
 * stress, throttle kicking in around 80-85C.
 */

const SEVERITY = { unknown: 0, ok: 1, warn: 2, crit: 3 };
const STATUS_LABEL = { ok: 'OK', warn: 'WARN', crit: 'CRIT', unknown: '--' };

const THRESHOLDS = {
  tempC:       { warn: 70, crit: 80 },   // SoC; throttle point ~80-85
  volts:       { warn: 0.85, crit: 0.80 }, // below warn = marginal brownout
  loadPerCore: { warn: 0.75, crit: 1.5 },
  memPct:      { warn: 85, crit: 95 },
  diskPct:     { warn: 80, crit: 90 },
};

const bytes = (n) => {
  if (n == null || !Number.isFinite(n)) return '--';
  const u = ['B', 'K', 'M', 'G', 'T'];
  let i = 0;
  let v = n;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return `${v < 10 && i > 0 ? v.toFixed(1) : Math.round(v)}${u[i]}`;
};

const secs = (s) => {
  if (s == null || !Number.isFinite(s)) return '--';
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${m}m`;
  return `${m}m`;
};

const pct = (a, b) => (a != null && b ? (a / b) * 100 : null);

/** Pick a status by a value where *lower is worse* (volts) or *higher is worse*. */
function band(value, { warn, crit }, dir) {
  if (value == null || !Number.isFinite(value)) return 'unknown';
  if (dir === 'low') {
    if (value <= crit) return 'crit';
    if (value <= warn) return 'warn';
    return 'ok';
  }
  if (value >= crit) return 'crit';
  if (value >= warn) return 'warn';
  return 'ok';
}

function check(key, label, value, status, extra = {}) {
  return { key, label, value: String(value), status, ...extra };
}

/**
 * @param {object} s  parsed snapshot from lib/parse.js
 * @returns {{checks: Array, worst: string, summary: object}}
 */
function evaluate(s) {
  const checks = [];
  const T = THRESHOLDS;

  // --- power / thermal: the headline block --------------------------------
  const th = s.throttle || { active: [], sticky: [] };
  const throttledNow = (th.active || []).length > 0;
  const throttledPast = (th.sticky || []).length > 0;
  const throttleKnown = th.value !== null && th.value !== undefined;
  checks.push(check(
    'throttle',
    'Throttle',
    th.raw ?? '--',
    !throttleKnown ? 'unknown' : throttledNow ? 'crit' : throttledPast ? 'warn' : 'ok',
    {
      note: throttledNow
        ? `NOW: ${th.active.join(', ')}`
        : throttledPast ? `since boot: ${th.sticky.join(', ')}`
        : throttleKnown ? 'clean since boot'
        : 'unavailable — vcgencmd not responding',
      numeric: th.value,
    },
  ));

  checks.push(check('temp', 'SoC temp',
    s.tempC != null ? `${s.tempC.toFixed(1)}°C` : '--',
    band(s.tempC, T.tempC, 'high'),
    { numeric: s.tempC }));

  // --- cpu load, needed by the power checks below --------------------------
  const load1 = s.load?.[0] ?? null;
  const cores = s.cores || 4;
  const loadPerCore = load1 != null ? load1 / cores : null;

  // Core voltage naturally sits near 0.84V at idle and climbs toward 0.90V
  // under load, so a static threshold would warn forever on a healthy Pi.
  // Only escalate when the SoC is actually drawing power; the authoritative
  // under-voltage signal remains the throttle bit above.
  const busy = loadPerCore != null && loadPerCore > 0.25;
  const voltsStatus = s.volts == null ? 'unknown'
    : busy && s.volts <= T.volts.crit ? 'crit'
    : busy && s.volts <= T.volts.warn ? 'warn'
    : 'ok';
  checks.push(check('volts', 'Core volts',
    s.volts != null ? `${s.volts.toFixed(3)}V` : '--',
    voltsStatus,
    {
      note: busy
        ? 'under load — low here means brownout (idle ~0.84V is normal)'
        : 'idle — normal range is 0.84-0.90V',
      numeric: s.volts,
    }));

  // --- cpu / memory -------------------------------------------------------
  checks.push(check('load', `Load (${cores}c)`,
    s.load?.length ? s.load.map((n) => n.toFixed(2)).join(' ') : '--',
    band(loadPerCore, T.loadPerCore, 'high'),
    { note: `1m ${loadPerCore?.toFixed(2) ?? '--'}/core · gov ${s.governor ?? '?'}`, numeric: load1 }));

  const memPct = pct(s.mem.used, s.mem.total);
  checks.push(check('mem', 'Memory',
    memPct != null ? `${memPct.toFixed(0)}%  ${bytes(s.mem.used)}/${bytes(s.mem.total)}` : '--',
    band(memPct, T.memPct, 'high'),
    { note: `${bytes(s.mem.available)} available`, numeric: memPct }));

  // A missing reading is 'unknown', never a default of 0 — otherwise a broken
  // systemctl or a down dockerd would read as "nothing wrong".
  const swapTotalKnown = s.swap.total !== null && s.swap.total !== undefined;
  const swapUsed = s.swap.used ?? 0;
  checks.push(check('swap', 'Swap',
    swapTotalKnown ? bytes(swapUsed) : '--',
    !swapTotalKnown ? 'unknown' : swapUsed > 0 ? 'warn' : 'ok',
    {
      note: !swapTotalKnown ? 'unavailable'
        : swapUsed > 0 ? 'swapping — memory pressure'
        : `none used of ${bytes(s.swap.total)}`,
      numeric: swapUsed,
    }));

  // --- storage ------------------------------------------------------------
  for (const d of s.disks || []) {
    if (!d.mounted) {
      // `nofail` mounts may be unplugged; that is not itself a fault.
      checks.push(check(`disk:${d.mount}`, d.mount, 'not mounted', 'unknown',
        { note: 'nofail mount absent', numeric: null }));
      continue;
    }
    const isRoot = d.mount === '/';
    // vfat reports 0 inodes; don't render a misleading "inodes 0".
    const note = isRoot
      ? 'SD card — wear out leads to failure'
      : d.inodesUsed > 0 ? `inodes ${d.inodesUsed}` : '';
    checks.push(check(`disk:${d.mount}`, d.mount,
      `${d.pct}%  ${bytes(d.usedBytes)}/${bytes(d.totalBytes)}`,
      band(d.pct, T.diskPct, 'high'),
      { note, numeric: d.pct }));
  }

  // --- services / containers ---------------------------------------------
  const failed = s.failedUnits;
  const unitsKnown = failed !== null && failed !== undefined;
  checks.push(check('units', 'Failed units', unitsKnown ? failed : '--',
    !unitsKnown ? 'unknown' : failed > 0 ? 'crit' : 'ok',
    {
      note: !unitsKnown ? 'unavailable'
        : failed > 0 ? 'systemctl --failed is non-empty'
        : 'all systemd units healthy',
      numeric: failed,
    }));

  const containers = s.containers || [];
  const bad = containers.filter((c) => !c.healthy);
  const restarting = containers.filter((c) => c.restarting);
  const dockerKnown = s.dockerKnown !== false;
  checks.push(check('docker', 'Containers', dockerKnown ? containers.length : '--',
    !dockerKnown ? 'unknown' : bad.length ? 'crit' : restarting.length ? 'warn' : 'ok',
    {
      note: !dockerKnown ? 'unavailable'
        : bad.length ? `unhealthy: ${bad.map((c) => c.name).join(', ')}`
        : containers.length ? containers.map((c) => c.name).join(', ')
        : 'none running',
      numeric: containers.length,
    }));

  // --- network ------------------------------------------------------------
  const netUp = s.net.state === 'up';
  checks.push(check('net', `Net (${s.net.iface ?? '?'})`, s.net.ipv4 ?? '--',
    s.net.iface ? (netUp ? 'ok' : 'warn') : 'unknown',
    { note: s.net.tailscale ? `tailscale ${s.net.tailscale}` : 'no tailscale' }));

  // Overall verdict. Two rules prevent a false all-clear:
  //  1. If nothing at all could be read, the verdict is 'unknown' — we have
  //     no basis to call the Pi healthy.
  //  2. Otherwise, if the throttle bit is unreadable, never report below
  //     'warn' — it is the primary health signal, and a dead sensor is itself
  //     a reason to look.
  const known = checks.filter((k) => k.status !== 'unknown');
  let worst;
  if (known.length === 0) {
    worst = 'unknown';
  } else {
    worst = known.reduce((acc, k) => (SEVERITY[k.status] > SEVERITY[acc] ? k.status : acc), 'ok');
    if (!throttleKnown && SEVERITY[worst] < SEVERITY.warn) worst = 'warn';
  }

  return {
    checks,
    worst,
    summary: {
      tempC: s.tempC,
      load: load1,
      cores,
      memPct: memPct != null ? Number(memPct.toFixed(0)) : null,
      diskRoot: (s.disks || []).find((d) => d.mount === '/')?.pct ?? null,
      throttle: throttledNow ? 'now' : throttledPast ? 'past' : 'ok',
      uptimeSec: s.uptimeSec,
      containers: containers.length,
      failedUnits: failed,
      worst,
    },
  };
}

module.exports = { evaluate, THRESHOLDS, SEVERITY, STATUS_LABEL, bytes, secs, pct };
