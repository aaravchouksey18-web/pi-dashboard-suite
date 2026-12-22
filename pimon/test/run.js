#!/usr/bin/env node
'use strict';

const path = require('node:path');
/**
 * Tests for the logic a healthy Pi never exercises: throttle bit decoding,
 * threshold breaches, absent `nofail` mounts, and degraded/dead sensors.
 * Run: node test/run.js
 */

const { parse, parseThrottle } = require('../lib/parse.js');
const { evaluate } = require('../lib/evaluate.js');
const history = require('../lib/history.js');
const render = require('../lib/render.js');

let pass = 0;
let fail = 0;

function eq(actual, expected, label) {
  if (actual === expected) { pass++; console.log(`  ok   ${label}`); }
  else {
    fail++;
    console.log(`  FAIL ${label}\n         expected: ${JSON.stringify(expected)}\n         actual:   ${JSON.stringify(actual)}`);
  }
}

/** Truthiness assertion, for predicates like regex matches. */
function yes(value, label) {
  if (value) { pass++; console.log(`  ok   ${label}`); }
  else { fail++; console.log(`  FAIL ${label}\n         got: ${JSON.stringify(value)}`); }
}

const statusOf = (snap, key) => evaluate(snap).checks.find((k) => k.key === key)?.status;
const worstOf = (snap) => evaluate(snap).worst;

const ROOT_TOTAL = 30804262912;
const diskRow = (mount, pct) => `${mount}|${Math.round(ROOT_TOTAL * pct / 100)}|${ROOT_TOTAL}|${pct}`;

const BASELINE = [
  "##TEMP##temp=58.0'C",
  '##VOLTS##volt=0.9050V',
  '##CLOCK##frequency(48)=1800000000',
  '##THROTTLE##throttled=0x0',
  '##LOAD##0.10 0.20 0.30',
  '##CORES##4',
  '##MEM##8200626176,838860800,7361970176',
  '##SWAP##536866816,0',
  '##UPTIME##297000',
  '##MOUNTS##/,/mnt/data1,/mnt/data2',
  '##DF##/|10737418240|30804262912|35',
  '##DF##/mnt/data1|1073741824|60636983296|2',
  '##DF##/mnt/data2|1024|60687314944|0',
  '##DOCKER##mosquitto|Up 3 days',
  '##DOCKERRUNNING##1',
  '##FAILED##0',
  '##DEFIF##wlan0',
  '##NETLINK##up',
  '##IPV4##192.0.2.14',
  '##TSIP##198.51.100.92',
];

/**
 * Healthy baseline with individual tags overridden. Overrides REPLACE every
 * baseline line carrying that tag (the parser is "first wins", so appending
 * would be ignored). A null value drops the tag, simulating degradation.
 */
function base(overrides = {}) {
  const out = [];
  const done = new Set();
  for (const line of BASELINE) {
    const key = (line.match(/^##([A-Z]+)##/) || [])[1];
    if (key && Object.prototype.hasOwnProperty.call(overrides, key)) {
      if (!done.has(key)) {
        for (const v of [].concat(overrides[key])) if (v !== null) out.push(`##${key}##${v}`);
        done.add(key);
      }
      continue;
    }
    out.push(line);
  }
  for (const [k, v] of Object.entries(overrides)) {
    if (done.has(k)) continue;
    for (const item of [].concat(v)) if (item !== null) out.push(`##${k}##${item}`);
  }
  return parse(out.join('\n'));
}

/** Baseline with the root partition at a given fill percentage. */
const withRootDisk = (p) => base({
  DF: [diskRow('/', p), '/mnt/data1|1073741824|60636983296|2', '/mnt/data2|1024|60687314944|0'],
});

// ---------------------------------------------------------------- throttle
console.log('\nthrottle bit decoding');
{
  const clean = parseThrottle('throttled=0x0');
  eq(clean.ok, true, '0x0 is clean');
  eq(clean.value, 0, '0x0 parses to 0');

  // The classic under-voltage signature from a marginal PSU.
  const uv = parseThrottle('throttled=0x50005');
  eq(uv.ok, false, '0x50005 is not clean');
  eq(uv.active.includes('under-voltage'), true, '0x50005 flags current under-voltage');
  eq(uv.active.includes('throttled now'), true, '0x50005 flags current throttling');

  // Sticky bits must survive: a past brownout still implicates the PSU.
  const past = parseThrottle('throttled=0x10000');
  eq(past.active.length, 0, '0x10000 has no active bits');
  eq(past.sticky.includes('under-voltage (past)'), true, '0x10000 is recorded as sticky');

  // Missing data is unknown, never silently clean.
  eq(parseThrottle(null).ok, null, 'a missing throttle tag is unknown, not clean');
  eq(parseThrottle('garbage').ok, null, 'an unparseable throttle tag is unknown');
}

// ---------------------------------------------------------------- thermal
console.log('\nthermal thresholds');
{
  eq(statusOf(base(), 'temp'), 'ok', '58C is ok');
  eq(statusOf(base({ TEMP: "temp=75.0'C" }), 'temp'), 'warn', '75C is warn');
  eq(statusOf(base({ TEMP: "temp=84.0'C" }), 'temp'), 'crit', '84C is crit');
  eq(statusOf(base({ TEMP: null }), 'temp'), 'unknown', 'a missing temp is unknown, not ok');
}

// ---------------------------------------------------------------- volts
console.log('\ncore volts only escalate under load');
{
  // A healthy Pi sits at ~0.84V idle and pulls ~0.90V under load, so a static
  // threshold would warn forever. Under load, dropping below 0.85V is a
  // brownout warning; below 0.80V is a critical supply fault.
  eq(statusOf(base({ VOLTS: 'volt=0.8400V', LOAD: '0.02 0.03 0.04' }), 'volts'), 'ok',
    '0.840V at idle is ok');
  eq(statusOf(base({ VOLTS: 'volt=0.8400V', LOAD: '3.00 3.00 3.00' }), 'volts'), 'warn',
    '0.840V under load is warn');
  eq(statusOf(base({ VOLTS: 'volt=0.7800V', LOAD: '3.00 3.00 3.00' }), 'volts'), 'crit',
    '0.780V under load is crit');
  eq(statusOf(base({ VOLTS: 'volt=0.9060V', LOAD: '3.00 3.00 3.00' }), 'volts'), 'ok',
    '0.906V under load is ok');
}

// ---------------------------------------------------------------- cpu
console.log('\nload is judged per core');
{
  eq(statusOf(base({ LOAD: '2.50 2.50 2.50' }), 'load'), 'ok', '2.5 across 4 cores is ok');
  eq(statusOf(base({ LOAD: '3.60 3.60 3.60' }), 'load'), 'warn', '3.6 across 4 cores is warn');
  eq(statusOf(base({ LOAD: '7.00 7.00 7.00' }), 'load'), 'crit', '7.0 across 4 cores is crit');
}

// ---------------------------------------------------------------- storage
console.log('\nstorage');
{
  eq(statusOf(withRootDisk(80), 'disk:/'), 'warn', 'SD card at 80% is warn');
  eq(statusOf(withRootDisk(85), 'disk:/'), 'warn', 'SD card at 85% is warn');
  eq(statusOf(withRootDisk(90), 'disk:/'), 'crit', 'SD card at 90% is crit');
  eq(statusOf(withRootDisk(95), 'disk:/'), 'crit', 'SD card at 95% is crit');

  // A `nofail` USB drive that is unplugged is not itself a fault.
  const present = base().disks.find((d) => d.mount === '/mnt/data2');
  eq(present.mounted, true, 'data2 is mounted when df returns a row');

  const absent = parse([
    '##MOUNTS##/,/mnt/data2',
    '##DF##/|10737418240|30804262912|35',
  ].join('\n'));
  const a2 = absent.disks.find((d) => d.mount === '/mnt/data2');
  eq(a2.mounted, false, 'a requested mount with no df row is marked not-mounted');
  eq(statusOf(absent, 'disk:/mnt/data2'), 'unknown', 'an absent nofail mount is unknown, not crit');
  eq(statusOf(absent, 'disk:/'), 'ok', 'the still-mounted root is unaffected');
}

// ---------------------------------------------------------------- services
console.log('\nservices and containers');
{
  eq(statusOf(base({ FAILED: '1' }), 'units'), 'crit', 'a failed unit is crit');
  eq(statusOf(base({ FAILED: '3' }), 'units'), 'crit', 'multiple failed units are crit');
  eq(statusOf(base(), 'units'), 'ok', 'no failed units is ok');
  eq(statusOf(base({ DOCKER: 'presence-vigil|Up 2 days (unhealthy)' }), 'docker'), 'crit',
    'an unhealthy container is crit');
  eq(statusOf(base({ DOCKER: 'mosquitto|Up 2 days (healthy)' }), 'docker'), 'ok',
    'a healthy container is ok');
  eq(statusOf(base({ DOCKER: 'mosquitto|Restarting (1) 3 seconds ago' }), 'docker'), 'warn',
    'a restarting container is warn');
}

// ---------------------------------------------------------------- verdict
console.log('\noverall verdict and exit mapping');
{
  const EXIT = { ok: 0, warn: 1, crit: 2, unknown: 3 };
  eq(EXIT[worstOf(base())], 0, 'healthy snapshot maps to exit 0');
  eq(EXIT[worstOf(base({ TEMP: "temp=84.0'C" }))], 2, 'hot snapshot maps to exit 2');
  eq(EXIT[worstOf(base({ FAILED: '1' }))], 2, 'failed unit maps to exit 2');
  eq(EXIT[worstOf(base({ THROTTLE: 'throttled=0x50005' }))], 2, 'active throttle maps to exit 2');
  eq(EXIT[worstOf(base({ THROTTLE: 'throttled=0x10000' }))], 1, 'past under-voltage maps to exit 1');
  eq(EXIT[worstOf(base({ DOCKER: 'x|Up 1 hour (unhealthy)' }))], 2, 'unhealthy container maps to exit 2');
}

// ------------------------------------------------- no false all-clear
console.log('\ndegraded sensors never read as healthy');
{
  // Nothing at all came back: there is no basis to call the Pi healthy.
  eq(worstOf(parse('')), 'unknown', 'empty output is unknown, not ok');
  eq(worstOf(parse(undefined)), 'unknown', 'undefined output is unknown, not ok');
  eq(statusOf(parse(''), 'temp'), 'unknown', 'absent temp is unknown');
  eq(statusOf(parse(''), 'throttle'), 'unknown', 'absent throttle is unknown');
  eq(evaluate(parse('')).checks.length > 0, true, 'empty output still yields a renderable check list');

  // A missing reading must never default to a healthy zero.
  eq(statusOf(parse('##LOAD##0.00 0.00 0.00\n'), 'units'), 'unknown',
    'a missing systemctl reading is unknown, not "0 failed"');
  eq(statusOf(parse('##LOAD##0.00 0.00 0.00\n'), 'docker'), 'unknown',
    'a missing docker reading is unknown, not "no containers"');
  eq(statusOf(parse('##LOAD##0.00 0.00 0.00\n'), 'swap'), 'unknown',
    'a missing swap reading is unknown');

  // Partial data with the primary sensor dead: actionable, but never all-clear.
  const blind = parse('##LOAD##0.00 0.00 0.00\n##FAILED##0\n');
  eq(worstOf(blind), 'warn', 'partial data with a dead throttle sensor is warn');
  eq(worstOf(blind) === 'ok', false, 'partial data is never reported healthy');

  // Everything else healthy but the primary sensor is missing: never all-clear.
  eq(worstOf(base({ THROTTLE: null })), 'warn', 'a missing throttle flag caps the verdict at warn');

  // The healthy case must still be genuinely ok, or the rules are too blunt.
  eq(worstOf(base()), 'ok', 'a complete healthy snapshot is ok');
}

// ---------------------------------------------------------------- history
console.log('\nhistory sample shape');
{
  const s = history.sample(base(), evaluate(base()), 1700000000000);
  eq(s.t, 1700000000000, 'sample carries its timestamp');
  eq(typeof s.temp, 'number', 'sample carries temp');
  eq(s.worst, 'ok', 'sample carries the verdict');
  eq(s.rx, null, 'sample tolerates absent net counters');
  eq(history.sample(base(), evaluate(base({ FAILED: '1' })), 1).worst, 'crit', 'sample carries a crit verdict');
}

// ----------------------------------------------------- cross-surface contract
console.log('\nstatus vocabulary agrees across surfaces');
{
  const fs = require('node:fs');
  const popup = fs.readFileSync(
    path.join(__dirname, '..', 'widget', 'pi-popup.lua'), 'utf8');

  // The popup must have a colour and a headline for every verdict the core can
  // produce, including 'unknown' and 'stale'. A missing entry would silently
  // fall back to the default colour, which is how a stale reading ends up
  // looking healthy.
  const verdicts = ['ok', 'warn', 'crit', 'unknown', 'stale'];
  const colorBlock = popup.match(/local COLOR = \{([\s\S]*?)\n\}/)?.[1] || '';
  const headlineBlock = popup.match(/local map = \{([\s\S]*?)\n  \}/)?.[1] || '';

  for (const v of verdicts) {
    yes(new RegExp(`\\n  ${v}\\s*=`).test(colorBlock), `popup has a colour for '${v}'`);
    yes(new RegExp(`\\b${v}\\s*=`).test(headlineBlock), `popup has a headline for '${v}'`);
  }

  // Only 'ok' may claim health, and only for a verdict that is actually ok.
  const headlines = [...headlineBlock.matchAll(/(\w+)\s*=\s*"([^"]+)"/g)]
    .map((m) => [m[1], m[2]]);
  const saysHealthy = headlines.filter(([, t]) => /healthy/i.test(t)).map(([k]) => k);
  eq(saysHealthy.join(','), 'ok', 'only the ok verdict is allowed to say healthy');
  yes(headlines.some(([k, t]) => k === 'stale' && /stale/i.test(t)),
    'a stale reading is labelled as stale, never as healthy');

  // The CLI side: a filled dot is critical, and must never mark a healthy row.
  const snap = base();
  const cli = render.snapshot(snap, evaluate(snap), { t: Date.now() });
  yes(/◉\s+SoC temp/.test(cli), 'CLI marks a healthy reading with the ring, not the filled dot');
  yes(!/●/.test(cli), 'the filled dot is reserved for critical, so it never appears on a healthy row');

  const hot = base({ THROTTLE: 'throttled=0x4' });
  eq(worstOf(hot), 'crit', 'a live throttle bit is a crit verdict');
  const critOut = render.snapshot(hot, evaluate(hot), { t: Date.now() });
  yes(/■\s+Throttle/.test(critOut), 'the crit mark lands on the throttle row');

  // The popup renders whatever the core decides, from the same checks array.
  yes(popup.includes('d.checks'), 'popup renders the core check list rather than recomputing it');
  yes(popup.includes('state.stale then return "stale"'),
    'popup promotes a stale reading above whatever verdict was last recorded');
}

// ------------------------------------------------------- diagnosable history
console.log('\nhistory records why, not just that');
{
  const s = history.sample(base({ THROTTLE: 'throttled=0x4' }), evaluate(base({ THROTTLE: 'throttled=0x4' })), 1700000000000);
  eq(s.worst, 'crit', 'the sample carries the verdict');
  eq(Array.isArray(s.why), true, 'the sample carries a why array');
  yes(s.why.includes('throttle'), 'a throttle failure names the throttle check');

  const clean = history.sample(base(), evaluate(base()), 1);
  eq(clean.why.length, 0, 'a healthy sample blames nothing');

  // The report has to actually name it, or the stored reason is not much use.
  const entries = [
    { t: Date.now() - 60_000, temp: 58, load: 0.1, mem: 8, disk: 35, thr: 'ok', worst: 'warn', why: ['mem'] },
    { t: Date.now() - 30_000, temp: 58, load: 0.1, mem: 8, disk: 35, thr: 'ok', worst: 'ok', why: [] },
    { t: Date.now(), temp: 58, load: 0.1, mem: 8, disk: 35, thr: 'ok', worst: 'warn', why: ['mem'] },
  ];
  const rep = render.historyReport(entries, 1);
  yes(/mem \(2\)/.test(rep), 'the report names the offending check and how often it fired');
  yes(/0 crit · 2 warn samples/.test(rep), 'the report still counts verdicts');

  // A window of pure health must not invent a problem line.
  const cleanRep = render.historyReport(
    [{ t: Date.now(), temp: 58, load: 0.1, mem: 8, disk: 35, thr: 'ok', worst: 'ok', why: [] }], 1);
  yes(!/Non-ok checks/.test(cleanRep), 'a clean window shows no blame line');
  yes(/◉ No throttling/.test(cleanRep), 'the clean throttle line uses the ok ring, not the crit dot');
}

console.log(`\n${fail === 0 ? 'PASS' : 'FAIL'} — ${pass} passed, ${fail} failed\n`);
process.exit(fail === 0 ? 0 : 1);
