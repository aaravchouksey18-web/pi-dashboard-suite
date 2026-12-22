'use strict';
/**
 * SSH transport. Runs lib/collect.sh on the Pi via stdin, so nothing is ever
 * written to the Pi's filesystem.
 *
 * Connection reuse: a full TCP+auth round trip to the Pi costs ~350ms, which
 * dominates a 3s poll interval. We enable ControlMaster so the first poll pays
 * that cost and every subsequent one reuses the authenticated socket (~40ms).
 * These are passed per-invocation, so ~/.ssh/config is never modified.
 */

const { spawn } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const SCRIPT_PATH = path.join(__dirname, 'collect.sh');

const DEFAULT_HOST = process.env.PIMON_HOST || 'raspberrypi';
const DEFAULT_TIMEOUT_MS = 10_000;

function cacheDir() {
  const base = process.env.XDG_CACHE_HOME || path.join(os.homedir(), '.cache');
  return path.join(base, 'pimon');
}

/** ControlPath must be short: ssh refuses paths over ~104 bytes. */
function controlPath(host) {
  const safe = host.replace(/[^a-zA-Z0-9._-]/g, '_');
  return path.join(cacheDir(), `cm-${safe}`);
}

function ensureCacheDir() {
  try { fs.mkdirSync(cacheDir(), { recursive: true, mode: 0o700 }); } catch { /* best effort */ }
}

/** Remove a stale control socket left behind by an unclean exit. */
function clearStaleSocket(host) {
  const p = controlPath(host);
  try {
    if (fs.existsSync(p)) fs.unlinkSync(p);
  } catch { /* best effort */ }
}

const MOUNTS = ['/', '/boot/firmware'];

function buildArgs({ host, skipDocker }) {
  const remote = `bash -s --${skipDocker ? ' --no-docker' : ''} ${MOUNTS.join(' ')}`;
  return [
    '-o', 'BatchMode=yes',              // never block on a password prompt
    '-o', 'ConnectTimeout=8',
    '-o', 'ServerAliveInterval=5',
    '-o', 'ServerAliveCountMax=2',      // notice a dead master instead of hanging
    '-o', 'ControlMaster=auto',
    '-o', 'ControlPersist=60',
    '-o', 'ControlPath=' + controlPath(host),
    '-o', 'LogLevel=ERROR',
    '--', host,
    remote,
  ];
}

/**
 * Execute the collector. Resolves with raw stdout, rejects with an Error whose
 * .code is 'unreachable' when the Pi cannot be reached at all.
 */
function run({ host = DEFAULT_HOST, timeoutMs = DEFAULT_TIMEOUT_MS, skipDocker = false } = {}) {
  ensureCacheDir();

  const script = fs.readFileSync(SCRIPT_PATH);
  const started = Date.now();

  return new Promise((resolve, reject) => {
    const child = spawn('ssh', buildArgs({ host, skipDocker }), {
      stdio: ['pipe', 'pipe', 'pipe'],
    });

    let stdout = Buffer.alloc(0);
    let stderr = '';
    let settled = false;

    const timer = setTimeout(() => {
      finish(new Error(`timed out after ${timeoutMs}ms`), 'unreachable');
      child.kill('SIGKILL');
    }, timeoutMs);

    function finish(err, code) {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      if (err) { err.code = err.code || code; reject(err); }
      else resolve({ stdout: stdout.toString('utf8'), ms: Date.now() - started, host });
    }

    child.stdout.on('data', (d) => { stdout = Buffer.concat([stdout, d]); });
    child.stderr.on('data', (d) => { stderr += d.toString(); });

    child.on('error', (e) => {
      finish(new Error(e.code === 'ENOENT' ? 'ssh binary not found' : e.message), 'unreachable');
    });

    child.on('close', (code) => {
      if (code !== 0) {
        const hint = /Permission denied|Host key verification failed/i.test(stderr)
          ? ' — check key auth or known_hosts for this host'
          : '';
        return finish(new Error(`ssh exited ${code}${hint}: ${stderr.trim() || 'no stderr'}`), 'unreachable');
      }
      if (!stdout.length) {
        return finish(new Error('collector returned no data'), 'unreachable');
      }
      finish(null);
    });

    // Feed the script on stdin, then close it so bash sees EOF.
    child.stdin.on('error', () => { /* ssh may exit before we finish writing */ });
    child.stdin.end(script);
  });
}

module.exports = { run, DEFAULT_HOST, DEFAULT_TIMEOUT_MS, controlPath, clearStaleSocket, cacheDir };
