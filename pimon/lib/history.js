'use strict';
/**
 * Append-only metric history so trends survive restarts.
 * One JSON object per line in $XDG_STATE_HOME/pimon/history.jsonl.
 * Appended at most once per poll, pruned by age and by a hard size cap.
 */

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const RETENTION_DAYS = 7;
const MAX_BYTES = 8 * 1024 * 1024;
const MIN_INTERVAL_MS = 5_000; // never write more than one sample per 5s

function stateDir() {
  const base = process.env.XDG_STATE_HOME || path.join(os.homedir(), '.local', 'state');
  return path.join(base, 'pimon');
}

const file = () => path.join(stateDir(), 'history.jsonl');

/** Trim to the fields worth keeping a time series on. */
function sample(snapshot, evaluated, at = Date.now()) {
  const s = evaluated.summary;
  return {
    t: at,
    temp: s.tempC,
    load: s.load,
    mem: s.memPct,
    disk: s.diskRoot,
    thr: s.throttle,
    worst: s.worst,
    // Which checks were not ok. Without this a stored 'warn' is undiagnosable
    // after the fact: the numbers all look fine, so there is no way to tell a
    // transient blip from a check that has been quietly failing.
    why: evaluated.checks.filter((c) => c.status !== 'ok').map((c) => c.key),
    // Raw network counters let a later run compute throughput deltas.
    rx: snapshot?.net?.rxBytes ?? null,
    tx: snapshot?.net?.txBytes ?? null,
  };
}

function append(entry) {
  try {
    fs.mkdirSync(stateDir(), { recursive: true, mode: 0o700 });
    // Throttle writes when a fast poll loop is running.
    if (fs.existsSync(file())) {
      const stat = fs.statSync(file());
      if (stat.size > 0) {
        const last = lastEntry();
        if (last && entry.t - last.t < MIN_INTERVAL_MS) return false;
      }
      if (stat.size > MAX_BYTES) prune();
    }
    fs.appendFileSync(file(), JSON.stringify(entry) + '\n', {mode: 0o600});
    return true;
  } catch {
    return false; // history is a nice-to-have; never break the monitor over it
  }
}

function readAll() {
  try {
    return fs.readFileSync(file(), 'utf8')
      .split('\n')
      .filter(Boolean)
      .map((l) => { try { return JSON.parse(l); } catch { return null; } })
      .filter(Boolean);
  } catch {
    return [];
  }
}

function lastEntry() {
  const all = readAll();
  return all.length ? all[all.length - 1] : null;
}

/** Rewrite the file keeping only samples newer than the retention window. */
function prune(days = RETENTION_DAYS) {
  const cutoff = Date.now() - days * 86_400_000;
  const kept = readAll().filter((e) => e.t >= cutoff);
  try {
    fs.writeFileSync(file(), kept.map((e) => JSON.stringify(e)).join('\n') + (kept.length ? '\n' : ''));
  } catch { /* best effort */ }
  return kept.length;
}

module.exports = { append, readAll, lastEntry, prune, sample, stateDir, file, RETENTION_DAYS };
