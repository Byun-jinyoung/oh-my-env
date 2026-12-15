#!/usr/bin/env node
// Antigravity (agy) lifecycle hook adapter for Ponytail 5.4.0.
// Emits strict protojson ({ injectSteps: [{ systemMessage: { systemMessage } }] }).

const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');
const {
  DEFAULT_MODE,
  getDefaultMode,
  isDeactivationCommand,
  normalizePersistedMode,
  writeDefaultMode,
} = require('./ponytail-config');
const { getPonytailInstructions } = require('./ponytail-instructions');

const eventArg = process.argv[2] || '';

function modeStateFile() {
  const base = process.env.PLUGIN_DATA || path.join(process.env.HOME || '', '.gemini', 'antigravity-cli', 'plugin_data', 'ponytail');
  return path.join(base, 'mode');
}

function readSessionMode() {
  try {
    const raw = fs.readFileSync(modeStateFile(), 'utf8').trim().toLowerCase();
    return normalizePersistedMode(raw);
  } catch {
    return null;
  }
}

function writeSessionMode(mode) {
  try {
    const file = modeStateFile();
    fs.mkdirSync(path.dirname(file), { recursive: true });
    if (mode === 'off') {
      fs.writeFileSync(file, 'off\n');
    } else {
      fs.writeFileSync(file, mode + '\n');
    }
  } catch {
    // Best-effort; never break the agent loop.
  }
}

function emit(message) {
  if (!message) {
    process.stdout.write('{}\n');
    return;
  }
  process.stdout.write(JSON.stringify({
    injectSteps: [{ systemMessage: { systemMessage: message } }],
  }) + '\n');
}

function readMap(cwd) {
  if (process.env.PONYTAIL_MAP === '0') return '';
  try {
    return execFileSync(process.execPath, [path.join(__dirname, 'ponytail-map.js')], {
      cwd: cwd && fs.existsSync(cwd) ? cwd : process.cwd(),
      encoding: 'utf8',
      timeout: 2500,
      maxBuffer: 64 * 1024,
      stdio: ['ignore', 'pipe', 'ignore'],
    }).trimEnd();
  } catch {
    return '';
  }
}

function handleSessionStart(payload) {
  const mode = getDefaultMode();
  writeSessionMode(mode);
  if (mode === 'off') return emit('');
  let text = getPonytailInstructions(mode);
  const map = readMap(payload.cwd);
  if (map) text += '\n\n' + map;
  return emit(text);
}

function handlePreInvocation(payload) {
  if (Number(payload.invocationNum || 0) !== 0) return emit('');
  const prompt = String(payload.lastUserInput || '').trim().toLowerCase();
  if (!prompt) return emit('');

  if (isDeactivationCommand(prompt)) {
    writeSessionMode('off');
    return emit('PONYTAIL MODE OFF — normal mode restored for this session.');
  }
  if (!/^[/@$]ponytail(?:\s|$)/.test(prompt)) return emit('');

  const parts = prompt.split(/\s+/);
  const cmd = parts[0].replace(/^[@$]/, '/');
  const arg = parts[1] || '';
  if (cmd !== '/ponytail' && cmd !== '/ponytail:ponytail') return emit('');

  if (arg === 'default') {
    const dmode = parts[2];
    if (dmode === 'off' || dmode === 'lite' || dmode === 'full' || dmode === 'ultra') {
      try {
        writeDefaultMode(dmode);
        return emit('PONYTAIL DEFAULT SET — new sessions start in ' + dmode + '.');
      } catch (err) {
        return emit('PONYTAIL DEFAULT NOT SAVED. ' + err.message);
      }
    }
    return emit('');
  }

  let next = null;
  if (arg === 'lite' || arg === 'full' || arg === 'ultra' || arg === 'off') {
    next = arg;
  } else if (arg === '') {
    const live = readSessionMode();
    if (live && live !== 'off') {
      return emit('PONYTAIL MODE ACTIVE — current level: ' + live + '.');
    }
    const def = getDefaultMode();
    next = def === 'off' ? DEFAULT_MODE : def;
  } else {
    return emit('');
  }

  writeSessionMode(next);
  if (next === 'off') {
    return emit('PONYTAIL MODE OFF — normal mode restored for this session.');
  }
  return emit(getPonytailInstructions(next));
}

let raw = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (chunk) => { raw += chunk; });
process.stdin.on('end', () => {
  try {
    const payload = raw.trim() ? JSON.parse(raw.replace(/^\uFEFF/, '')) : {};
    const ev = eventArg || payload.hookEventName || '';
    if (ev === 'SessionStart') handleSessionStart(payload);
    else if (ev === 'PreInvocation') handlePreInvocation(payload);
    else emit('');
  } catch {
    emit('');
  }
});
