'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), os = require('node:os');
const {spawnSync} = require('node:child_process');
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'pi-monitor-test-'));
const bin = path.join(__dirname, '..', 'bin', 'pimon');
const env = {...process.env, PATH:dir, XDG_STATE_HOME:path.join(dir,'state'), XDG_CACHE_HOME:path.join(dir,'cache'), PIMON_HOST:'fixture', PIMON_STATUS_FILE:path.join(dir,'status.json')};
function run(...args) {return spawnSync(process.execPath,[bin,...args],{env,encoding:'utf8',timeout:10000});}
try {
  // The only SSH executable on PATH here is a fixture. No packets are sent.
  const ssh = path.join(dir, 'ssh');
  fs.writeFileSync(ssh, '#!/bin/sh\nwhile read -r line; do :; done\nprintf "%s\\n" "##TEMP##temp=48.0" "##UPTIME##3600" "##CORES##4" "##THROTTLE##throttled=0x0"\n',{mode:0o700});
  assert.equal(run('--help').status,0);
  assert.equal(run('--version').status,0);
  assert.equal(run('unknown-command').status,1);
  assert.equal(run('status-file').stdout.trim(),env.PIMON_STATUS_FILE);
  const raw=run('raw','--json'); assert.equal(typeof JSON.parse(raw.stdout).summary.worst,'string');
  const hist=run('history','--json'); assert.ok(Array.isArray(JSON.parse(hist.stdout).samples));
  fs.writeFileSync(ssh,'#!/bin/sh\nexit 1\n');
  assert.equal(run('raw','--json').status,3);
  console.log('PiMon CLI: 7 offline checks passed');
} finally {fs.rmSync(dir,{recursive:true,force:true});}
