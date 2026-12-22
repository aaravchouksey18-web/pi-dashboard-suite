'use strict';
/**
 * Turn `##TAG##value` output from lib/collect.sh into a typed snapshot.
 * Every field is defensive: a missing tag yields null rather than throwing,
 * so a partially-degraded Pi still produces a renderable snapshot.
 */

const num = (s) => {
  if (s === undefined || s === null || s === '') return null;
  const n = Number(s);
  return Number.isFinite(n) ? n : null;
};

/** `temp=57.9'C` -> 57.9 | `volt=0.9060V` -> 0.906 | `throttled=0x0` -> 0 */
const extract = (s, re) => {
  const m = s == null ? null : String(s).match(re);
  return m ? m[1] : null;
};

/**
 * Pi `get_throttled` bitfield. Bits 0-3 are "right now"; bits 16-19 are
 * sticky, meaning "has happened at some point since boot". The sticky set is
 * the interesting one: a transient brown-out that already recovered still
 * points at a marginal PSU, so we never clear it.
 */
const THROTTLE_BITS = [
  [0x00001, 'under-voltage', false],
  [0x00002, 'ARM freq capped', false],
  [0x00004, 'throttled now', false],
  [0x00008, 'soft temp limit', false],
  [0x00010, 'freq capped (past)', true],
  [0x10000, 'under-voltage (past)', true],
  [0x20000, 'freq capped (past)', true],
  [0x40000, 'throttled (past)', true],
  [0x80000, 'soft temp limit (past)', true],
];

function parseThrottle(raw) {
  const hex = extract(raw, /^throttled=(0x[0-9a-f]+)/i);
  // A missing or unparseable tag is "unknown", not "clean" — a monitor that
  // cannot read its primary sensor must not report an all-clear.
  if (hex === null) return { raw: null, value: null, active: [], sticky: [], ok: null };
  const value = parseInt(hex, 16);
  const active = [];
  const sticky = [];
  for (const [bit, label, isSticky] of THROTTLE_BITS) {
    if (value & bit) (isSticky ? sticky : active).push(label);
  }
  return { raw: hex, value, active, sticky, ok: value === 0 };
}

function parse(snapshotText) {
  const tags = Object.create(null);
  const df = [];
  const inode = [];
  const docker = [];

  for (const line of String(snapshotText ?? '').split('\n')) {
    if (!line.startsWith('##')) continue;
    const end = line.indexOf('##', 2);
    if (end === -1) continue;
    const key = line.slice(2, end);
    const value = line.slice(end + 2).trim();

    if (key === 'DF') { df.push(value); continue; }
    if (key === 'INODE') { inode.push(value); continue; }
    if (key === 'DOCKER') { docker.push(value); continue; }
    if (tags[key] !== undefined) continue; // first wins
    tags[key] = value;
  }
  tags.INODE_RECS = inode;

  const [memTotal, memUsed, memAvail] = (tags.MEM || '').split(',');
  const [swapTotal, swapUsed] = (tags.SWAP || '').split(',');
  const load = (tags.LOAD || '').split(/\s+/).filter(Boolean).map(Number);

  // df omits a mount that is not attached, so join against the requested list
  // to surface absent `nofail` mounts explicitly rather than hiding them.
  const inodeByMount = new Map();
  for (const rec of tags.INODE_RECS || []) {
    const [mount, used] = rec.split('|');
    inodeByMount.set(mount, num(used));
  }

  const diskByMount = new Map();
  for (const rec of df) {
    const [mount, used, total, pct] = rec.split('|');
    diskByMount.set(mount, {
      mount,
      usedBytes: num(used),
      totalBytes: num(total),
      pct: num(pct),
      inodesUsed: inodeByMount.get(mount) ?? 0,
    });
  }

  const requested = (tags.MOUNTS || '').split(',').map((m) => m.trim()).filter(Boolean);
  const disks = requested.map((mount) => diskByMount.get(mount) || {
    mount, usedBytes: null, totalBytes: null, pct: null, inodesUsed: 0,
    mounted: false,
  });
  for (const d of disks) {
    if (d.mounted === undefined) d.mounted = d.pct !== null && d.pct >= 0;
  }

  const containers = docker.map((rec) => {
    const [name, ...rest] = rec.split('|');
    const status = rest.join('|');
    return {
      name,
      status,
      healthy: !/unhealthy/i.test(status),
      restarting: /restarting/i.test(status),
      uptime: (status.match(/Up\s+(.+?)\s*(\(|$)/) || [])[1] || null,
    };
  });

  const clockHz = num(extract(tags.CLOCK, /=(\d+)/));

  return {
    // thermal / power
    tempC: num(extract(tags.TEMP, /temp=([\d.]+)/)),
    volts: num(extract(tags.VOLTS, /volt=([\d.]+)/)),
    clockHz,
    throttle: parseThrottle(tags.THROTTLE),
    // cpu
    load,
    cores: num(tags.CORES),
    procs: num(tags.PROCS),
    governor: tags.GOVERNOR || null,
    cpuKhz: num(tags.CPUFREQ),
    // memory
    mem: { total: num(memTotal), used: num(memUsed), available: num(memAvail) },
    swap: { total: num(swapTotal), used: num(swapUsed) },
    // storage
    disks,
    // services / containers
    containers,
    containersRunning: num(tags.DOCKERRUNNING),
    failedUnits: num(tags.FAILED),
    // network
    net: {
      iface: tags.DEFIF || null,
      state: tags.NETLINK || null,
      rxBytes: num(tags.NETRX),
      txBytes: num(tags.NETTX),
      ipv4: tags.IPV4 || null,
      tailscale: tags.TSIP || null,
    },
    // misc
    uptimeSec: num(tags.UPTIME),
    topCpu: (tags.TOPCPU || '').split(';').filter(Boolean).map((s) => {
      const i = s.lastIndexOf(':');
      return { name: s.slice(0, i), pct: Number(s.slice(i + 1)) };
    }).filter((p) => Number.isFinite(p.pct)).sort((a, b) => b.pct - a.pct),
    topMem: (tags.TOPMEM || '').split(';').filter(Boolean).map((s) => {
      const i = s.lastIndexOf(':');
      return { name: s.slice(0, i), pct: Number(s.slice(i + 1)) };
    }).filter((p) => Number.isFinite(p.pct)).sort((a, b) => b.pct - a.pct),
    // True when docker ps was skipped, so the caller knows containers[] is
    // carried over from its cache rather than freshly read.
    dockerStale: tags.DOCKERRUNNING === undefined,
    // False when container data is simply absent (docker daemon down), which
    // must not be read as "zero containers running".
    dockerKnown: tags.DOCKERRUNNING !== undefined || docker.length > 0,
  };
}

module.exports = { parse, parseThrottle, THROTTLE_BITS };
