// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

// First-run setup: the checks and installs driven from the app.
//
// A step reports one status and offers zero or more named actions. Everything is
// idempotent, so an interrupted run can simply be started again. The renderer can
// only name a step and an action defined here; it never supplies a command line.

const fs = require('fs');
const os = require('os');
const path = require('path');
const { spawn, execFile } = require('child_process');
const { EventEmitter } = require('events');

const paths = require('./paths.cjs');
const config = require('./config-store.cjs');
const registry = require('./registry.cjs');
const proc = require('./win-proc.cjs');
const winEnv = require('./win-env.cjs');
const elevation = require('./elevation.cjs');
const { PROGRESS_ENV, isProgressLine, parseProgressLine } = require('./download-progress.cjs');

// RAM, Windows build, Python and DL Streamer are checked by the backend too
// (utils/system_checker.py), so they come from a generated copy of
// utils/requirements.py. Everything below is this screen's alone.
const {
  MIN_MEMORY_GB: MIN_RAM_GB,
  MIN_WINDOWS_BUILD,
  PYTHON_TARGET,
  REQUIRED_DLSTREAMER,
} = require('./requirements-catalog.cjs');

const LOG_ID = 'setup';
// Slack for firmware-reserved RAM, so a 32 GB machine reporting 31.9 still passes.
const RAM_TOLERANCE = 0.95;
const MIN_DISK_GB = 50;
const LATEST_GPU_DRIVER = '32.0.101.8826';
const LATEST_NPU_DRIVER = '32.0.100.4778';
const NPU_DRIVER_URL = 'https://www.intel.com/content/www/us/en/download/794734/intel-npu-driver-windows.html';

// Derived, so bumping the version in utils/requirements.py carries the label,
// the winget id and the download URL with it.
const PYTHON_VERSION = PYTHON_TARGET.join('.');
const PYTHON_WINGET_ID = `Python.Python.${PYTHON_VERSION}`;
const PYTHON_WINGET_HINT = `winget install -e --id ${PYTHON_WINGET_ID} --source winget --scope user`;
const DLSTREAMER_URL =
  `https://github.com/open-edge-platform/dlstreamer/releases/download/v${REQUIRED_DLSTREAMER}/dlstreamer-${REQUIRED_DLSTREAMER}-win64.exe`;

const STATUS = {
  UNKNOWN: 'unknown',
  OK: 'ok',
  WARN: 'warn',
  OUTDATED: 'outdated',
  MISSING: 'missing',
  RUNNING: 'running',
  FAILED: 'failed',
};

// Statuses with something to run. OUTDATED belongs here and WARN does not: that
// is the whole distinction between them.
const REPAIRABLE = [STATUS.MISSING, STATUS.FAILED, STATUS.OUTDATED];

// A step whose `requires` are in one of these can run. Neither a warning nor an
// outdated row blocks the step below it. Mirrors blockedBy in SetupScreen.tsx.
const SATISFIED = [STATUS.OK, STATUS.WARN, STATUS.OUTDATED];

// Failures the Setup screen can offer a way out of. The code crosses IPC with
// the message (see fail() in ipc.cjs), so the screen decides what to offer from
// this rather than by matching on English prose that translation would break.
// Mirrored in ui/src/types/setup.ts.
const SETUP_ERROR = { BACKEND_RUNNING: 'backend-running' };

const setupError = (message, code) => Object.assign(new Error(message), { code });

const SECTIONS = [
  { id: 'system', label: 'System and drivers' },
  { id: 'software', label: 'Software and environment' },
];

// Most actions install or create something, so they are pointless once the step
// is satisfied. Actions that stay useful afterwards override this.
const visibleUnlessOk = (status) => status !== STATUS.OK;

/**
 * The action that clears this result, which the screen offers as one click and
 * bulk-runs from its "Fix" button.
 *
 * A check can name its own, because the condition it found decides the cure: a
 * venv whose packages have drifted is upgraded, but one built on the wrong
 * interpreter can only be rebuilt, and upgrading it would run pip for minutes
 * and change nothing. Checks that name nothing keep the old rule — a broken
 * step is repaired by its first non-destructive action.
 */
function repairFor(step, result) {
  if (result.repair !== undefined) return result.repair;
  if (!REPAIRABLE.includes(result.status)) return null;
  return (step.actions ?? []).find((action) => !action.destructive)?.id ?? null;
}

/**
 * How a repair runs unattended: `auto` needs no one; `elevated` raises a UAC
 * prompt, so it runs only once someone has approved it; `manual` — destructive,
 * or no such action — is left for the Setup screen.
 */
function kindOf(action) {
  if (!action || action.destructive) return 'manual';
  return action.elevates ? 'elevated' : 'auto';
}

function run(file, args, timeout = 20000) {
  return new Promise((resolve) => {
    execFile(file, args, { timeout, windowsHide: true }, (error, stdout, stderr) => {
      resolve({ ok: !error, stdout: (stdout || '').trim(), stderr: (stderr || '').trim() });
    });
  });
}

const gb = (bytes) => Math.round((bytes / 1024 ** 3) * 10) / 10;

/**
 * A step detail: the English text, plus a key and the values in it so the
 * renderer can say it in the UI language (setup.details in src/i18n). The
 * English stays the fallback, and is what diagnostics and logs read.
 */
const detail = (key, params, text) => ({ detail: text, detailKey: key, detailParams: params });

/** -1, 0 or 1, comparing dotted numeric versions of any length. */
function compareVersions(a, b) {
  const left = String(a).split('.').map(Number);
  const right = String(b).split('.').map(Number);
  for (let i = 0; i < Math.max(left.length, right.length); i += 1) {
    const diff = (left[i] || 0) - (right[i] || 0);
    if (diff) return diff > 0 ? 1 : -1;
  }
  return 0;
}

// ---------------------------------------------------------------------------
// Detection helpers
// ---------------------------------------------------------------------------

// pnputil localises its field labels, so match on the values (Intel device names,
// oemNN.inf, dotted versions) rather than on label text.
async function pnputilDevice(className, pattern) {
  const result = await run('pnputil.exe', ['/enum-devices', '/class', className, '/connected'], 30000);
  if (!result.ok) return null;
  for (const block of result.stdout.split(/\r?\n\s*\r?\n/)) {
    const name = block.match(pattern);
    if (!name) continue;
    return { name: name[0].trim(), inf: (block.match(/oem\d+\.inf/i) || [])[0] ?? null };
  }
  return null;
}

async function driverVersionFor(inf) {
  if (!inf) return null;
  const result = await run('pnputil.exe', ['/enum-drivers'], 30000);
  if (!result.ok) return null;
  for (const block of result.stdout.split(/\r?\n\s*\r?\n/)) {
    if (!block.toLowerCase().includes(inf.toLowerCase())) continue;
    const version = block.match(/\b(\d+\.\d+\.\d+\.\d+)\b/);
    if (version) return version[1];
  }
  return null;
}

function describeDriver(label, installed, latest) {
  if (!installed) {
    return { status: STATUS.OK, ...detail('driverUnknown', { device: label }, `${label} (driver version unavailable)`) };
  }
  if (compareVersions(installed, latest) >= 0) {
    return { status: STATUS.OK, ...detail('driverOk', { device: label, installed }, `${label}, driver ${installed}`) };
  }
  return {
    status: STATUS.WARN,
    ...detail('driverOld', { device: label, installed, latest }, `${label}, driver ${installed}; ${latest} is newer`),
  };
}

async function pythonCandidates() {
  const found = [];
  const launcher = await run('py.exe', ['-0p']);
  if (launcher.ok) {
    for (const line of launcher.stdout.split(/\r?\n/)) {
      const match = line.match(/(\S:\\[^\r\n]*python\.exe)/i);
      if (match) found.push(match[1]);
    }
  }
  const where = await run('where.exe', ['python']);
  if (where.ok) {
    for (const line of where.stdout.split(/\r?\n/)) {
      // The Microsoft Store alias is a stub that opens the Store instead of running.
      if (line.trim() && !line.includes('WindowsApps')) found.push(line.trim());
    }
  }
  // Where the per-user install the Python step runs puts it. Named directly,
  // because neither the launcher nor PATH is guaranteed to see an install made
  // a moment ago in this session.
  if (process.env.LOCALAPPDATA) {
    const perUser = path.join(
      process.env.LOCALAPPDATA, 'Programs', 'Python', `Python${PYTHON_TARGET[0]}${PYTHON_TARGET[1]}`, 'python.exe'
    );
    if (fs.existsSync(perUser)) found.push(perUser);
  }
  return [...new Set(found.map((exe) => path.normalize(exe)))];
}

async function pythonVersion(exe) {
  const result = await run(exe, ['-c', 'import sys;print("%d.%d.%d" % sys.version_info[:3])']);
  return result.ok ? result.stdout : null;
}

/** The interpreter used to create the venv: prefers an exact PYTHON_TARGET match. */
async function findPython() {
  for (const exe of await pythonCandidates()) {
    const version = await pythonVersion(exe);
    if (!version) continue;
    const [major, minor] = version.split('.').map(Number);
    if (major === PYTHON_TARGET[0] && minor === PYTHON_TARGET[1]) return { exe, version, exact: true };
  }
  for (const exe of await pythonCandidates()) {
    const version = await pythonVersion(exe);
    if (version) return { exe, version, exact: false };
  }
  return null;
}

async function longPathsEnabled() {
  const result = await run('reg.exe', [
    'query',
    'HKLM\\System\\CurrentControlSet\\Control\\FileSystem',
    '/v',
    'LongPathsEnabled',
  ]);
  if (!result.ok) return false;
  return /LongPathsEnabled\s+REG_DWORD\s+0x1/i.test(result.stdout);
}

/**
 * Shorten a path for display: relative to the project when it lives inside it,
 * absolute otherwise. Keeps the in-repo model and venv_convert paths readable
 * without hiding where a third-party install actually sits.
 */
function displayPath(target) {
  const relative = path.relative(paths.home(), target);
  return relative && !relative.startsWith('..') && !path.isAbsolute(relative) ? relative : target;
}

/**
 * Name the reason a core-package import failed, for the step detail.
 *
 * A missing package is the common case, but on Windows a present-but-unloadable
 * openvino ("DLL load failed while importing _pyopenvino") is the one worth
 * reading.
 */
function importFailure(stderr) {
  const missing = (stderr.match(/No module named '([^']+)'/) || [])[1];
  if (missing) return { key: 'venvModuleMissing', params: { module: missing }, text: `${missing} is not installed` };
  const last = stderr.split(/\r?\n/).filter((line) => line.trim()).pop();
  if (!last) return { key: 'venvNoImport', params: {}, text: 'the core packages do not import' };
  const text = last.trim();
  const error = text.length > 140 ? `${text.slice(0, 139)}…` : text;
  return { key: 'venvImportError', params: { error }, text: error };
}

/**
 * Compare requirements.txt against what the environment actually has, printing
 * one JSON object: `{checked, missing, mismatched}`.
 *
 * Run by the venv's own interpreter with the requirements file as argv[1], so
 * the versions read are the ones the backend will import.
 *
 * Top-level lines only. What an extra or a transitive dependency drags in is
 * pip's business; this answers the narrower question of whether the file has
 * moved on without the environment.
 */
const REQUIREMENTS_PROBE = `
import importlib.metadata as metadata
import json
import re
import sys

try:
    from packaging.requirements import Requirement
except Exception:
    # An environment too bare to parse its own requirements; the caller reports
    # that through the import check instead of guessing here.
    print(json.dumps({"checked": 0, "missing": [], "mismatched": []}))
    raise SystemExit(0)

BACKSLASH = chr(92)

entries = []
pending = ""
with open(sys.argv[1], encoding="utf-8") as handle:
    for raw in handle:
        # The leading space makes one pattern strip a trailing comment and a
        # whole-line one alike, and matches pip's rule that an inline comment
        # must be preceded by whitespace.
        text = pending + re.sub(r"\\s#.*$", "", " " + raw.strip()).strip()
        if text.endswith(BACKSLASH):
            pending = text[:-1]
            continue
        pending = ""
        if text:
            entries.append(text)
if pending.strip():
    entries.append(pending.strip())

checked = 0
missing = []
mismatched = []
for text in entries:
    # -r, --index-url and friends: pip's to act on, not ours to verify.
    if text.startswith("-"):
        continue
    try:
        requirement = Requirement(text)
    except Exception:
        continue
    if requirement.marker and not requirement.marker.evaluate():
        continue
    checked += 1
    try:
        installed = metadata.version(requirement.name)
    except metadata.PackageNotFoundError:
        missing.append(requirement.name)
        continue
    if requirement.specifier and not requirement.specifier.contains(installed, prereleases=True):
        mismatched.append({
            "name": requirement.name,
            "installed": installed,
            "wanted": str(requirement.specifier),
        })

print(json.dumps({"checked": checked, "missing": missing, "mismatched": mismatched}))
`;

/**
 * What the environment is missing or has at the wrong version, or null when the
 * comparison could not be made — no requirements file, an interpreter that will
 * not run it, or nothing parseable in it. Null means "unknown", never "clean":
 * the caller must not report a match it did not verify.
 */
async function requirementsDrift(exe, requirements) {
  if (!fs.existsSync(requirements)) return null;
  const result = await run(exe, ['-c', REQUIREMENTS_PROBE, requirements], 60000);
  if (!result.ok) return null;
  try {
    const report = JSON.parse(result.stdout);
    return report.checked > 0 ? report : null;
  } catch {
    return null;
  }
}

/** Name the drift for the step detail, listing a few and counting the rest. */
function describeDrift({ missing, mismatched }, limit = 3) {
  const items = [
    ...missing.map((name) => `${name} is not installed`),
    ...mismatched.map((entry) => `${entry.name} is ${entry.installed}, not ${entry.wanted}`),
  ];
  const shown = items.slice(0, limit).join('; ');
  const rest = items.length - limit;
  return rest > 0 ? `${shown}; and ${rest} more` : shown;
}

function freeDiskGb(target) {
  try {
    const stat = fs.statfsSync(target);
    return gb(stat.bavail * stat.bsize);
  } catch {
    return null;
  }
}

// ---------------------------------------------------------------------------
// Shared actions
// ---------------------------------------------------------------------------

let activeChild = null;

/**
 * Run a child process, forwarding its output line by line. Resolves with the
 * exit code; codes outside `okCodes` reject, so callers that distinguish
 * failure modes can widen the set and inspect the code themselves.
 */
function stream(emit, file, args, options, okCodes = [0]) {
  return new Promise((resolve, reject) => {
    const child = spawn(file, args, {
      ...options,
      shell: false,
      windowsHide: true,
      // PROGRESS_ENV: a model download reports byte-level progress (runStep).
      env: { ...process.env, ...config.proxyEnv(), ...PROGRESS_ENV, PYTHONUNBUFFERED: '1', PYTHONIOENCODING: 'utf-8' },
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    activeChild = child;

    // Each stream holds its own unfinished line: one shared between them
    // would splice a stderr line into the middle of a stdout one.
    const tails = { stdout: '', stderr: '' };
    const reader = (name) => (chunk) => {
      const text = tails[name] + chunk.toString('utf8').replace(/\r(?!\n)/g, '\n');
      const lines = text.split(/\r?\n/);
      tails[name] = lines.pop() ?? '';
      for (const line of lines) if (line.trim()) emit(line);
    };
    child.stdout.on('data', reader('stdout'));
    child.stderr.on('data', reader('stderr'));

    child.on('error', (error) => {
      activeChild = null;
      reject(new Error(`${path.basename(file)} could not be started: ${error.message}`));
    });
    child.on('exit', (code, signal) => {
      activeChild = null;
      for (const tail of Object.values(tails)) if (tail.trim()) emit(tail);
      if (signal) return reject(new Error(`Cancelled (${signal}).`));
      if (!okCodes.includes(code)) return reject(new Error(`${path.basename(file)} exited with code ${code}.`));
      resolve(code);
    });
  });
}

async function ensureVenv(emit, { dir, interpreter, cwd }) {
  if (fs.existsSync(dir) && !fs.existsSync(paths.venvPython(dir))) {
    emit(`Removing incomplete environment at ${dir}`);
    fs.rmSync(dir, { recursive: true, force: true });
  }
  if (fs.existsSync(paths.venvPython(dir))) {
    emit('Environment already exists.');
    return;
  }
  emit(`Creating virtual environment with ${interpreter}`);
  await stream(emit, interpreter, ['-m', 'venv', dir], { cwd });
}

async function installRequirements(emit, { dir, requirements, cwd, upgrade = false, obsolete = [] }) {
  const python = paths.venvPython(dir);
  if (!fs.existsSync(python)) throw new Error('Create the environment first.');
  emit('Upgrading pip…');
  await stream(emit, python, ['-m', 'pip', 'install', '--upgrade', 'pip', '--no-input'], { cwd });
  emit(`Installing ${path.basename(requirements)}${upgrade ? ' (upgrading)' : ''} — this takes a while…`);
  const args = ['-m', 'pip', 'install', ...(upgrade ? ['--upgrade'] : []), '-r', requirements, '--no-input'];
  await stream(emit, python, args, { cwd });
  // pip install never removes what requirements.txt dropped. An upgraded
  // environment would keep it, and a vulnerability scan would still find it.
  if (upgrade && obsolete.length) {
    emit(`Removing packages no longer used: ${obsolete.join(', ')}`);
    await stream(emit, python, ['-m', 'pip', 'uninstall', '-y', ...obsolete], { cwd });
  }
}

// Packages earlier releases installed into the backend environment and this
// one no longer uses. chromadb: replaced by LanceDB (unfixed CVEs).
const OBSOLETE_BACKEND_PACKAGES = ['chromadb'];

/**
 * Create / Upgrade / Recreate for one virtual environment. Every option is a
 * zero-arg function because SMART_CLASSROOM_HOME can change at runtime.
 */
function venvActions({ dir, requirements, cwd, interpreter, obsolete = [] }) {
  const target = async () => ({ dir: dir(), requirements: requirements(), cwd: cwd(), interpreter: await interpreter() });

  return [
    {
      id: 'create',
      label: 'Create',
      requiresBackendStopped: true,
      // Only while there is nothing to create.
      visible: () => !fs.existsSync(paths.venvPython(dir())),
      async run(emit) {
        const options = await target();
        await ensureVenv(emit, options);
        await installRequirements(emit, options);
      },
    },
    {
      id: 'upgrade',
      label: 'Upgrade',
      requiresBackendStopped: true,
      visible: () => fs.existsSync(paths.venvPython(dir())),
      async run(emit) {
        await installRequirements(emit, { ...(await target()), upgrade: true, obsolete });
      },
    },
    {
      id: 'recreate',
      label: 'Recreate',
      destructive: true,
      requiresBackendStopped: true,
      // What the confirmation prompt has to name.
      deletes: () => dir(),
      visible: () => fs.existsSync(dir()),
      async run(emit) {
        const options = await target();
        if (fs.existsSync(options.dir)) {
          emit(`Deleting ${options.dir}`);
          fs.rmSync(options.dir, { recursive: true, force: true });
        }
        await ensureVenv(emit, options);
        await installRequirements(emit, options);
      },
    },
  ];
}

async function wingetInstall(emit, id, label, { scope } = {}) {
  const winget = await run('where.exe', ['winget']);
  if (!winget.ok) throw new Error(`winget is not available; install ${label} manually.`);
  await stream(
    emit,
    'winget.exe',
    [
      'install', '-e', '--id', id, '--source', 'winget',
      ...(scope ? ['--scope', scope] : []),
      '--accept-source-agreements', '--accept-package-agreements',
    ],
    { cwd: paths.home() }
  );
}

// ---------------------------------------------------------------------------
// Steps
// ---------------------------------------------------------------------------

const STEPS = [
  {
    id: 'os',
    label: 'Operating system',
    section: 'system',
    async check() {
      const build = Number(os.release().split('.')[2] || 0);
      if (process.platform !== 'win32') {
        const platform = process.platform;
        return { status: STATUS.FAILED, ...detail('osUnsupported', { platform }, `${platform} is not supported`) };
      }
      // The release string carries no marketing version, so test the build.
      return build >= MIN_WINDOWS_BUILD
        ? { status: STATUS.OK, ...detail('osOk', { build }, `Windows 11 (build ${build})`) }
        : { status: STATUS.WARN, ...detail('osOld', { build }, `Windows build ${build}; Windows 11 is recommended`) };
    },
  },
  {
    id: 'cpu',
    label: 'Processor',
    section: 'system',
    async check() {
      const model = (os.cpus()[0]?.model ?? '').trim();
      return /Intel.*Core.*Ultra/i.test(model)
        ? { status: STATUS.OK, detail: model }
        : model
          ? { status: STATUS.WARN, ...detail('cpuOther', { model }, `${model}; Intel Core Ultra is recommended`) }
          : { status: STATUS.WARN, ...detail('cpuUnknown', {}, 'Unknown; Intel Core Ultra is recommended') };
    },
  },
  {
    id: 'memory',
    label: 'System memory',
    section: 'system',
    async check() {
      const total = gb(os.totalmem());
      return total >= MIN_RAM_GB * RAM_TOLERANCE
        ? { status: STATUS.OK, detail: `${total} GB` }
        : { status: STATUS.WARN, ...detail('memoryLow', { total, min: MIN_RAM_GB }, `${total} GB; ${MIN_RAM_GB} GB recommended`) };
    },
  },
  {
    id: 'disk',
    label: 'Free disk space',
    section: 'system',
    async check() {
      const free = freeDiskGb(paths.home());
      if (free === null) return { status: STATUS.UNKNOWN, ...detail('diskUnknown', {}, 'Could not determine free space') };
      return free >= MIN_DISK_GB
        ? { status: STATUS.OK, ...detail('diskOk', { free }, `${free} GB free`) }
        : {
            status: STATUS.WARN,
            ...detail('diskLow', { free, min: MIN_DISK_GB }, `${free} GB free; ${MIN_DISK_GB} GB recommended`),
          };
    },
  },
  {
    id: 'gpu',
    label: 'Intel GPU',
    section: 'system',
    async check() {
      const device = await pnputilDevice('Display', /Intel\(R\)[^\r\n]*?(Arc|Iris|UHD|Graphics|GPU)[^\r\n]*/i);
      if (!device) {
        return { status: STATUS.WARN, ...detail('gpuNone', {}, 'No Intel GPU detected') };
      }
      return describeDriver(device.name, await driverVersionFor(device.inf), LATEST_GPU_DRIVER);
    },
  },
  {
    id: 'npu',
    label: 'Intel NPU',
    section: 'system',
    async check() {
      const device = await pnputilDevice('ComputeAccelerator', /Intel\(R\)[^\r\n]*?(AI Boost|NPU|Neural)[^\r\n]*/i);
      if (!device) {
        return { status: STATUS.WARN, ...detail('npuNone', {}, 'No Intel NPU detected'), hint: NPU_DRIVER_URL };
      }
      const result = describeDriver(device.name, await driverVersionFor(device.inf), LATEST_NPU_DRIVER);
      if (result.status === STATUS.WARN) result.hint = NPU_DRIVER_URL;
      return result;
    },
  },
  {
    id: 'longPaths',
    label: 'Windows long paths',
    section: 'system',
    async check() {
      return (await longPathsEnabled())
        ? { status: STATUS.OK, ...detail('longPathsOn', {}, 'Enabled') }
        : {
            status: STATUS.MISSING,
            ...detail('longPathsOff', {}, 'Disabled; model downloads with deep paths can fail'),
            hint: 'Requires an administrator prompt',
          };
    },
    actions: [
      {
        id: 'enable',
        label: 'Enable',
        // Raises a UAC prompt, so runAutomatic() leaves it to the user.
        elevates: true,
        // Run by the administrator helper, with any other such task, behind
        // one prompt: see runAdmin().
        adminTask: () => ({ id: 'longPaths' }),
      },
    ],
  },

  {
    id: 'python',
    label: `Python ${PYTHON_VERSION}`,
    section: 'software',
    async check() {
      const found = await findPython();
      if (!found) {
        return {
          status: STATUS.MISSING,
          ...detail('pythonNone', {}, 'No interpreter found; needed to create the Python environment'),
          hint: PYTHON_WINGET_HINT,
        };
      }
      return found.exact
        ? { status: STATUS.OK, ...detail('pythonOk', { version: found.version, exe: found.exe }, `${found.version} (${found.exe})`) }
        : {
            status: STATUS.OUTDATED,
            ...detail(
              'pythonOther',
              { version: found.version, exe: found.exe, verified: PYTHON_VERSION },
              `${found.version} (${found.exe}); ${PYTHON_VERSION}.x is the verified version, others may fail to build the environment`
            ),
            hint: PYTHON_WINGET_HINT,
          };
    },
    actions: [
      {
        id: 'install',
        label: 'Install',
        async run(emit) {
          // Per-user: winget may otherwise pick the all-users installer, whose
          // UAC prompt stalls the unattended first-launch run, and --setup-only
          // with nobody at the screen. The environment is per-user anyway.
          await wingetInstall(emit, PYTHON_WINGET_ID, `Python ${PYTHON_VERSION}`, { scope: 'user' });
          emit('Installed.');
        },
      },
    ],
  },
  {
    id: 'node',
    label: 'Node.js',
    section: 'software',
    async check() {
      const version = process.versions.node;
      return { status: STATUS.OK, ...detail('nodeOk', { version }, `${version} (bundled with this app)`) };
    },
  },
  {
    id: 'ffmpeg',
    label: 'FFmpeg',
    section: 'software',
    async check() {
      const result = await run('where.exe', ['ffmpeg']);
      if (!result.ok) {
        return {
          status: STATUS.MISSING,
          ...detail('ffmpegNone', {}, 'Not found on PATH; audio extraction and video pipelines need it'),
          hint: 'winget install -e --id Gyan.FFmpeg --source winget',
        };
      }
      const exe = result.stdout.split(/\r?\n/)[0].trim();
      const version = await run(exe, ['-version']);
      // The banner reads "ffmpeg version <build> Copyright (c) …"; keep the build.
      const banner = version.stdout.split(/\r?\n/)[0] ?? '';
      const build = (banner.match(/^ffmpeg version (\S+)/i) || [])[1];
      // Which ffmpeg matters: a second copy earlier on PATH is a common surprise.
      return { status: STATUS.OK, detail: build ? `${build} (${exe})` : banner || exe };
    },
    actions: [{ id: 'install', label: 'Install', run: (emit) => wingetInstall(emit, 'Gyan.FFmpeg', 'FFmpeg') }],
  },
  {
    id: 'dlStreamer',
    label: 'DL Streamer',
    section: 'software',
    // Only video analytics uses it, so it is not asked for — nor its UAC prompt
    // raised — on a machine where video analytics will not run. "Effectively":
    // board OCR and the report drag video analytics in at startup.
    enabled: () => registry.effectivelyEnabled('video_analytics'),
    async check() {
      // Its installer records both values under this key.
      const install = await winEnv.dlStreamerInstall();
      if (!install) {
        return {
          status: STATUS.MISSING,
          ...detail('dlStreamerNone', {}, 'Not installed; video analytics pipelines cannot run without it'),
          hint: DLSTREAMER_URL,
        };
      }
      // Check installDir
      if (!install.installDir || !fs.existsSync(install.installDir)) {
        return {
          status: STATUS.MISSING,
          ...(install.version
            ? detail(
                'dlStreamerFilesGone',
                { version: install.version },
                `${install.version} is registered but its files are missing; reinstall to run video pipelines`
              )
            : detail('dlStreamerFilesGoneUnversioned', {}, 'Registered but its files are missing; reinstall to run video pipelines')),
          hint: DLSTREAMER_URL,
        };
      }
      const { version, installDir } = install;
      if (!version) {
        return {
          status: STATUS.WARN,
          ...detail('dlStreamerNoVersion', { dir: installDir }, `Version unknown (${installDir})`),
          hint: DLSTREAMER_URL,
        };
      }

      return compareVersions(version, REQUIRED_DLSTREAMER) >= 0
        ? { status: STATUS.OK, ...detail('dlStreamerOk', { version, dir: installDir }, `${version} (${installDir})`) }
        : {
            status: STATUS.OUTDATED,
            ...detail(
              'dlStreamerOld',
              { version, dir: installDir, required: REQUIRED_DLSTREAMER },
              `${version} (${installDir}); ${REQUIRED_DLSTREAMER} is required for video pipelines`
            ),
            hint: DLSTREAMER_URL,
          };
    },
    // Downloading and running the installer is the same job the setup script
    // does, so drive its script rather than duplicating the logic here.
    actions: [
      {
        id: 'install',
        label: 'Install',
        // The installer reinstalls GStreamer, and its silent setup hangs on DLLs
        // a running pipeline has loaded.
        requiresBackendStopped: true,
        // The installer raises a UAC prompt, so runAutomatic() leaves it to the user.
        elevates: true,
        // The administrator helper runs check_dlstreamer.ps1 -Install, which
        // downloads the installer into a folder only administrators can write,
        // so nothing can swap it before it runs elevated. The elevated process
        // gets a fresh environment, so the proxy goes in the task.
        adminTask() {
          const { httpProxy, httpsProxy } = config.readProxyConfig();
          return { id: 'dlStreamer', requiredVersion: REQUIRED_DLSTREAMER, httpProxy, httpsProxy };
        },
        // check_dlstreamer.ps1's exit codes in install mode.
        adminError({ exitCode }) {
          if (exitCode === 1) {
            return `The upgrade to DL Streamer ${REQUIRED_DLSTREAMER} failed; install it from ${DLSTREAMER_URL}`;
          }
          if (exitCode === 2) return `DL Streamer was not installed; install it from ${DLSTREAMER_URL}`;
          return null;
        },
      },
    ],
  },
  {
    id: 'venv',
    label: 'Python environment',
    section: 'software',
    // Built with the interpreter the Python step finds.
    requires: ['python'],
    async check() {
      const dir = paths.venvDir();
      const exe = paths.venvPython();
      if (!fs.existsSync(exe)) {
        return {
          status: STATUS.MISSING,
          ...detail('venvNone', { dir }, `Not created; the backend cannot start until it exists (${dir})`),
        };
      }

      const version = await pythonVersion(exe);
      if (!version) {
        return { status: STATUS.FAILED, ...detail('venvBroken', { dir }, `Its interpreter does not run; select Recreate (${dir})`) };
      }

      // Import rather than metadata: a package can be recorded as installed and
      // still not load, which on Windows is the openvino DLL case above.
      const imports = await run(exe, ['-c', 'import fastapi, uvicorn, openvino; print("ok")'], 60000);
      if (!imports.ok) {
        const failure = importFailure(imports.stderr);
        return {
          status: STATUS.MISSING,
          ...detail(
            failure.key,
            { version, ...failure.params },
            `Python ${version}; ${failure.text} — select Create to install the requirements`
          ),
        };
      }

      // Before the packages, because no amount of pip fixes this one and the
      // detail should name the problem that has to be solved first.
      const [major, minor] = version.split('.').map(Number);
      if (major !== PYTHON_TARGET[0] || minor !== PYTHON_TARGET[1]) {
        return {
          status: STATUS.OUTDATED,
          // Recreate, not Upgrade: an environment's interpreter is fixed when it
          // is built, so the only way to change it is to build it again.
          repair: 'recreate',
          ...detail(
            'venvWrongPython',
            { version, verified: PYTHON_VERSION, dir },
            `Built with Python ${version}; ${PYTHON_VERSION}.x is the verified version — select Recreate to rebuild it (${dir})`
          ),
        };
      }

      // Those three loading proves the environment exists, not that it is the
      // one requirements.txt now describes. The file is edited far more often
      // than the venv is rebuilt, and nothing else notices when they part.
      const drift = await requirementsDrift(exe, paths.requirementsFile());
      if (!drift) {
        return { status: STATUS.OK, ...detail('venvOk', { version, dir }, `Python ${version} with the core packages (${dir})`) };
      }
      if (!drift.missing.length && !drift.mismatched.length) {
        return {
          status: STATUS.OK,
          ...detail(
            'venvMatching',
            { version, count: drift.checked, dir },
            `Python ${version}, ${drift.checked} packages matching requirements.txt (${dir})`
          ),
        };
      }
      // Outdated, not missing: the backend does start against a drifted
      // environment, so the red "cannot start" treatment would overstate it.
      return {
        status: STATUS.OUTDATED,
        repair: 'upgrade',
        // Package names and versions read the same in any language, so the
        // list goes across as English and only the sentence around it changes.
        ...detail(
          'venvDrift',
          { version, drift: describeDrift(drift) },
          `Python ${version}; ${describeDrift(drift)} — select Upgrade to match requirements.txt`
        ),
      };
    },
    actions: venvActions({
      dir: () => paths.venvDir(),
      requirements: () => paths.requirementsFile(),
      cwd: () => paths.home(),
      obsolete: OBSOLETE_BACKEND_PACKAGES,
      interpreter: async () => {
        const found = await findPython();
        if (!found) throw new Error(`No Python interpreter found; install Python ${PYTHON_VERSION} first.`);
        return found.exe;
      },
    }),
  },
  {
    id: 'gradingVenv',
    label: 'Grading conversion environment',
    section: 'software',
    // Created from the backend venv's interpreter.
    requires: ['venv'],
    optional: true,
    enabled: () => config.featureEnabled('grading'),
    async check() {
      const dir = paths.convertVenvDir();
      if (!fs.existsSync(paths.venvPython(dir))) {
        return {
          status: STATUS.MISSING,
          ...detail('gradingVenvNone', {}, 'Not created; needed once to convert the layout detection model'),
        };
      }
      // paddle2onnx is what the conversion actually shells out to.
      const tool = path.join(dir, paths.isWindows ? 'Scripts\\paddle2onnx.exe' : 'bin/paddle2onnx');
      return fs.existsSync(tool)
        ? { status: STATUS.OK, ...detail('gradingVenvOk', { dir: displayPath(dir) }, `paddle2onnx ready (${displayPath(dir)})`) }
        : {
            status: STATUS.MISSING,
            ...detail('gradingVenvNoTool', {}, 'Created, but paddle2onnx is missing; select Create to install it'),
          };
    },
    // paddle2onnx conflicts with the main environment, hence the separate venv.
    actions: venvActions({
      dir: () => paths.convertVenvDir(),
      requirements: () => paths.convertRequirementsFile(),
      cwd: () => paths.layoutServiceDir(),
      interpreter: async () => {
        const base = paths.venvPython();
        if (!fs.existsSync(base)) throw new Error('Create the Python environment first.');
        return base;
      },
    }),
  },
  {
    id: 'layoutModel',
    label: 'Layout detection model',
    section: 'software',
    // ensure_layout_model.py runs on the backend venv's interpreter.
    requires: ['venv'],
    optional: true,
    enabled: () => config.featureEnabled('grading'),
    async check() {
      return fs.existsSync(paths.layoutIrModel())
        ? {
            status: STATUS.OK,
            ...detail(
              'layoutModelOk',
              { dir: displayPath(path.dirname(paths.layoutIrModel())) },
              `OpenVINO IR ready (${displayPath(path.dirname(paths.layoutIrModel()))})`
            ),
          }
        : {
            status: STATUS.MISSING,
            ...detail('layoutModelNone', {}, 'Not prepared; grading needs it. Preparing downloads and converts the model.'),
          };
    },
    actions: [
      {
        id: 'prepare',
        label: 'Prepare',
        async run(emit) {
          const python = paths.venvPython();
          if (!fs.existsSync(python)) throw new Error('Create the Python environment first.');
          emit('Downloading and converting the layout model (several minutes)…');
          await stream(emit, python, ['ensure_layout_model.py'], { cwd: paths.layoutServiceDir() });
          if (!fs.existsSync(paths.layoutIrModel())) {
            throw new Error('Conversion finished but no IR model was produced.');
          }
        },
      },
    ],
  },
];

const BY_ID = new Map(STEPS.map((step) => [step.id, step]));

// ---------------------------------------------------------------------------
// Runner
// ---------------------------------------------------------------------------

class SetupRunner extends EventEmitter {
  /**
   * @param logs the log store
   * @param options.adminTasks elevation.runAdminTasks, or a stand-in for tests
   * @param options.backend the backend this app runs, as { running(), stop(),
   *   start() }; see ensureBackendStopped(). Null where the app runs none.
   */
  constructor(logs, { adminTasks = elevation.runAdminTasks, backend = null } = {}) {
    super();
    this.logs = logs;
    this.adminTasks = adminTasks;
    this.backend = backend;
    // Set while a backend this runner stopped waits to be started again.
    this.backendStopped = false;
    // The administrator helper's batch while one runs; see runAdmin().
    this.adminBatch = null;
    // stepId -> the latest model download progress of the step running.
    this.progress = new Map();
    this.state = new Map();
    this.busy = false;
    // Set by cancel(), so runAutomatic() stops instead of moving to the next step.
    this.autoCancelled = false;
    // True for the whole of runAutomatic(), including between its steps, when
    // `busy` is briefly false.
    this.autoRunning = false;
    for (const step of STEPS) {
      this.record(step, { status: STATUS.UNKNOWN, detail: '' });
    }
  }

  /**
   * One state entry. Every status change goes through here so the repair the
   * screen offers is always derived from the result that produced it, rather
   * than left over from the one before.
   */
  record(step, result) {
    this.state.set(step.id, {
      status: result.status,
      detail: result.detail ?? '',
      // Absent for raw error text, which the renderer then shows as it is.
      detailKey: result.detailKey ?? null,
      detailParams: result.detailParams ?? {},
      hint: result.hint ?? null,
      repair: repairFor(step, result),
    });
  }

  snapshot() {
    return STEPS.filter((step) => (step.enabled ? step.enabled() : true)).map((step) => {
      const state = this.state.get(step.id);
      return {
        id: step.id,
        label: step.label,
        section: step.section,
        optional: !!step.optional,
        // Steps this one cannot run without, so the screen can say so instead of
        // letting the user click into a guaranteed failure.
        requires: step.requires ?? [],
        actions: (step.actions ?? [])
          .filter((action) => (action.visible ?? visibleUnlessOk)(state.status))
          .map((action) => ({
            id: action.id,
            label: action.label,
            destructive: !!action.destructive,
            elevates: !!action.elevates,
          })),
        ...state,
        progress: this.progress.get(step.id) ?? null,
        // How the repair would run (see kindOf): the screens tell from this,
        // not from step ids, which steps need administrator approval.
        repairKind: state.repair ? kindOf((step.actions ?? []).find((action) => action.id === state.repair)) : null,
      };
    });
  }

  sections() {
    return SECTIONS;
  }

  emitChanged() {
    this.emit('changed', this.snapshot());
  }

  log(line) {
    this.logs.note(LOG_ID, line);
  }

  /**
   * Re-read PATH and the DL Streamer variables from the registry.
   *
   * Every check here shells out through the inherited environment, so without
   * this an install performed in this session stays undetected until the app is
   * restarted — the tool is on the registry PATH, but not on ours.
   */
  async refreshEnvironment() {
    try {
      const added = await winEnv.refreshPath();
      if (added.length) this.log(`PATH refreshed from the registry: ${added.join(', ')}`);
      await winEnv.applyDlStreamerEnv();
    } catch (error) {
      // Detection still runs with the environment we already have.
      this.log(`Could not refresh the environment: ${error.message}`);
    }
  }

  /** Re-run every detection. Never installs anything. */
  async checkAll() {
    // Picks up anything installed since this process started, including by an
    // installer run outside the app.
    await this.refreshEnvironment();

    for (const step of STEPS) {
      if (step.enabled && !step.enabled()) continue;
      await this.checkOne(step);
    }
    return this.snapshot();
  }

  /**
   * Re-run one detection. Never installs anything. For a caller that needs a
   * single answer without waiting for the whole list, driver queries included.
   */
  async checkStep(stepId) {
    const step = BY_ID.get(stepId);
    if (!step) throw new Error(`Unknown setup step: ${String(stepId).slice(0, 64)}`);
    await this.checkOne(step);
    return this.state.get(step.id);
  }

  async checkOne(step) {
    this.record(step, { ...this.state.get(step.id), status: STATUS.RUNNING, repair: null });
    this.emitChanged();
    try {
      this.record(step, await step.check());
    } catch (error) {
      this.record(step, { status: STATUS.FAILED, detail: error.message });
    }
    this.emitChanged();
  }

  /**
   * Check the steps a feature toggle has just brought in.
   *
   * checkAll() skips disabled steps, so a feature enabled after startup leaves
   * its rows at "Not checked" — and an unchecked row offers no action, so the
   * user is stuck until they think to press Re-check. A step that is switched
   * off goes back to unknown, so switching it on again re-checks it rather than
   * showing a result that may since have gone stale.
   */
  async checkNewlyEnabled() {
    let changed = false;
    const fresh = [];
    for (const step of STEPS) {
      const enabled = step.enabled ? step.enabled() : true;
      const { status } = this.state.get(step.id);
      if (!enabled && status !== STATUS.UNKNOWN && status !== STATUS.RUNNING) {
        this.record(step, { status: STATUS.UNKNOWN, detail: '' });
        changed = true;
      } else if (enabled && status === STATUS.UNKNOWN) {
        fresh.push(step);
      }
    }
    if (changed) this.emitChanged();

    for (const step of fresh) {
      // Re-read: a checkAll() running alongside may have got there first.
      if (this.state.get(step.id).status !== STATUS.UNKNOWN) continue;
      this.record(step, { status: STATUS.RUNNING, detail: '' });
      this.emitChanged();
      try {
        this.record(step, await step.check());
      } catch (error) {
        this.record(step, { status: STATUS.FAILED, detail: error.message });
      }
      this.emitChanged();
    }
    return this.snapshot();
  }

  find(stepId, actionId) {
    const step = BY_ID.get(stepId);
    if (!step) throw new Error(`Unknown setup step: ${String(stepId).slice(0, 64)}`);
    const action = (step.actions ?? []).find((entry) => entry.id === actionId);
    if (!action) throw new Error(`${step.label} has no action "${String(actionId).slice(0, 64)}".`);
    return { step, action };
  }

  /**
   * Windows locks the .pyd/.dll files of a running interpreter, so pip would
   * fail part-way through and leave the environment half-upgraded; the same
   * goes for the GStreamer DLLs its pipelines load.
   *
   * A backend this app started is stopped here and started again once setup
   * has finished (restoreBackend). Its process is asked about, not its port:
   * a backend loading its models holds those files for minutes before it
   * listens. A backend the app did not start is only seen by its port, and is
   * refused, as the app cannot start it again.
   */
  async ensureBackendStopped(action) {
    if (!action.requiresBackendStopped || this.backendStopped) return;
    if (this.backend?.running()) {
      this.log('Stopping the backend: this step replaces files it has in use. It starts again when setup finishes.');
      await this.backend.stop();
      this.backendStopped = true;
      return;
    }
    const port = registry.get('backend')?.port;
    if (port && !(await proc.isPortFree(port))) {
      // Coded, because stopping the backend is a different screen: the Setup
      // screen turns this into a button rather than an instruction to go
      // hunting for one.
      throw setupError('Stop the backend first: it has files this step replaces in use.', SETUP_ERROR.BACKEND_RUNNING);
    }
  }

  /**
   * Start the backend ensureBackendStopped() stopped, once setup is idle: the
   * start guard refuses while it works, and a batch of steps keeps it stopped
   * until the last one ends, whether they succeeded or not.
   */
  async restoreBackend() {
    if (!this.backendStopped || this.working) return;
    this.backendStopped = false;
    this.log('Starting the backend again.');
    try {
      await this.backend.start();
    } catch (error) {
      this.log(`The backend did not start again: ${error.message}`);
    }
  }

  async runStep(stepId, actionId) {
    const { step, action } = this.find(stepId, actionId);
    if (this.busy) throw new Error('Another setup step is already running.');

    if (action.adminTask) {
      const [outcome] = await this.runAdmin([{ step, action }]);
      if (!outcome.ok) throw outcome.error;
      return this.state.get(step.id);
    }

    // Busy first, so the backend cannot be started again between its stop
    // and the step.
    this.busy = true;
    try {
      await this.ensureBackendStopped(action);
    } catch (error) {
      this.busy = false;
      this.emitChanged();
      throw error;
    }

    this.logs.openSink(LOG_ID);
    this.record(step, { status: STATUS.RUNNING, ...detail('running', { action: action.id }, `${action.label}…`) });
    this.emitChanged();

    // A download's progress lines go on the step for the screens, not into the log.
    const emit = (line) => {
      if (!isProgressLine(line)) return this.log(line);
      const progress = parseProgressLine(line);
      if (progress) {
        this.progress.set(step.id, progress);
        this.emitChanged();
      }
    };
    try {
      this.log(`=== ${step.label}: ${action.label} ===`);
      await action.run(emit);
      // An install just changed the registry PATH; the verifying check below
      // shells out and would otherwise still be looking at the old one.
      await this.refreshEnvironment();
      const result = await step.check();
      this.record(step, result);
      this.log(`=== ${step.label}: ${result.status} ===`);
    } catch (error) {
      this.record(step, { status: STATUS.FAILED, detail: error.message });
      this.log(`=== ${step.label} failed: ${error.message} ===`);
      throw error;
    } finally {
      this.busy = false;
      this.progress.delete(step.id);
      this.emitChanged();
      await this.restoreBackend();
    }
    return this.state.get(step.id);
  }

  /**
   * Run actions that need administrator rights, all in one elevated helper, so
   * Windows asks for approval once (see elevation.cjs). Each step is recorded
   * as the helper reports on it, and checked again as soon as its own task
   * ends rather than when the whole batch does.
   *
   * Resolves with one outcome per entry, in order: { step, ok, skipped, error }.
   * A failed task, a declined prompt and a refusal such as "stop the backend
   * first" are outcomes, not rejections.
   */
  async runAdmin(entries) {
    if (this.busy) throw new Error('Another setup step is already running.');
    this.busy = true;
    this.logs.openSink(LOG_ID);

    const outcomes = new Map();
    const settle = (step, outcome) =>
      outcomes.set(step.id, { step, ok: false, skipped: false, error: null, ...outcome });

    try {
      // Refused, or the backend stopped, before Windows is asked anything.
      const batch = [];
      for (const entry of entries) {
        try {
          await this.ensureBackendStopped(entry.action);
          batch.push({ ...entry, task: entry.action.adminTask() });
        } catch (error) {
          settle(entry.step, { error });
        }
      }

      if (batch.length) {
        this.log(`=== Administrator tasks: ${batch.map(({ step }) => step.label).join(', ')} ===`);
        // The first one waits on the prompt, so it shows as under way.
        this.markRunning(batch[0]);
        this.log('Asking Windows for administrator approval. Its prompt names Windows PowerShell.');

        // Events and output in one queue, handled in the order the helper
        // wrote them: a task's heading before its output, and an "ok"
        // checked again before the next task's "running" is shown.
        const byTask = new Map(batch.map((entry) => [entry.task.id, entry]));
        let events = Promise.resolve();
        const queue = (work) => {
          events = events
            .then(work)
            .catch((error) => this.log(`Could not follow the administrator tasks: ${error.message}`));
        };

        let outcome;
        try {
          this.adminBatch = this.adminTasks({
            tasks: batch.map(({ task }) => task),
            helper: paths.adminTasksScript(),
            baseDir: path.join(paths.stateDir(), 'admin-tasks'),
            onEvent: (event) => queue(() => this.adminEvent(event, byTask, outcomes, settle)),
            onOutput: (line) => queue(() => this.log(line)),
          });
          outcome = await this.adminBatch.done;
        } catch (error) {
          outcome = { declined: false, tasks: {}, error: error.message };
        }
        await events;

        for (const entry of batch) {
          if (outcomes.has(entry.step.id)) continue;
          await this.settleAdmin(entry, outcome, settle);
        }
      }
    } finally {
      this.adminBatch = null;
      this.busy = false;
      this.emitChanged();
      await this.restoreBackend();
    }
    return entries.map(({ step }) => outcomes.get(step.id));
  }

  markRunning({ step, action }) {
    this.record(step, { status: STATUS.RUNNING, ...detail('running', { action: action.id }, `${action.label}…`) });
    this.emitChanged();
  }

  /** One of the helper's events, as it happens. */
  async adminEvent(event, byTask, outcomes, settle) {
    if (event.event !== 'task') return;
    const entry = byTask.get(event.task);
    if (!entry || outcomes.has(entry.step.id)) return;
    if (event.state === 'running') {
      this.log(`=== ${entry.step.label}: ${entry.action.label} ===`);
      this.markRunning(entry);
    } else if (event.state === 'ok') {
      await this.verifyAdmin(entry, settle);
    }
    // A failed or skipped task is settled from the result, which has its exit code.
  }

  /** A task the helper reports done: check the step, as runStep does after an action. */
  async verifyAdmin({ step }, settle) {
    // An install just changed the registry PATH and variables; the check
    // shells out and would otherwise still see the old ones.
    await this.refreshEnvironment();
    try {
      const result = await step.check();
      this.record(step, result);
      this.log(`=== ${step.label}: ${result.status} ===`);
      settle(step, { ok: true });
    } catch (error) {
      this.record(step, { status: STATUS.FAILED, detail: error.message });
      this.log(`=== ${step.label} failed: ${error.message} ===`);
      settle(step, { error });
    }
    this.emitChanged();
  }

  /** A task no event settled, from the batch's result. */
  async settleAdmin(entry, outcome, settle) {
    const { step, action, task } = entry;
    const result = outcome.tasks[task.id];
    if (result?.ok) {
      await this.verifyAdmin(entry, settle);
      return;
    }
    if (result?.skipped) {
      // Cancelled before it started, so nothing changed: show what is there.
      try {
        this.record(step, await step.check());
      } catch (error) {
        this.record(step, { status: STATUS.FAILED, detail: error.message });
      }
      this.log(`=== ${step.label}: skipped ===`);
      settle(step, { skipped: true, error: new Error('Cancelled before it started.') });
      this.emitChanged();
      return;
    }
    // A task missing from the result never ran: the prompt was declined, or
    // the helper did not start or stopped early.
    const message =
      (result && (action.adminError?.(result) ?? result.error)) ||
      outcome.error ||
      'The administrator helper did not run this task.';
    this.record(step, { status: STATUS.FAILED, detail: message });
    this.log(`=== ${step.label} failed: ${message} ===`);
    settle(step, { error: new Error(message) });
    this.emitChanged();
  }

  /**
   * Run every repair that needs no one at the keyboard, in step order. This is
   * what makes a fresh install work without a visit to the Setup screen.
   *
   * It is the Fix button's queue minus two kinds of action: destructive ones,
   * which must stay a confirmed click, and ones that raise a UAC prompt, which
   * would otherwise appear unannounced or hang a headless run. Those are left
   * for the Setup screen and reported as `manual` — the elevated ones unless
   * includeElevated says someone has approved them.
   *
   * Unlike the Fix button it does not stop at the first failure: FFmpeg failing
   * to install is no reason not to create the Python environment. A step whose
   * prerequisite did not come good is skipped instead of run into a certain
   * failure. Cancel stops the whole run, not just the step in progress.
   *
   * Reads the repairs from the current state, so call checkAll() first.
   */
  async runAutomatic({ includeElevated = false } = {}) {
    this.autoCancelled = false;
    this.autoRunning = true;
    this.emitChanged();
    try {
      return await this.runRepairs({ includeElevated });
    } finally {
      this.autoRunning = false;
      this.emitChanged();
      await this.restoreBackend();
    }
  }

  /**
   * The repairs runAutomatic() would make, in the order it would make them:
   * what the first-run wizard lists before and while it installs. Read from
   * the current state, so call checkAll() first.
   *
   * With includeElevated, the elevated ones come first, so their prompt, one
   * for all of them, appears while the person who approved them is still at
   * the screen, and the rest can run with nobody there.
   */
  plan({ includeElevated = false } = {}) {
    const entries = [];
    for (const step of STEPS) {
      if (step.enabled && !step.enabled()) continue;
      const actionId = this.state.get(step.id).repair;
      if (!actionId) continue;
      const kind = kindOf(step.actions.find((entry) => entry.id === actionId));
      entries.push({ stepId: step.id, actionId, kind });
    }
    if (!includeElevated) return entries;
    return [...entries.filter((entry) => entry.kind === 'elevated'), ...entries.filter((entry) => entry.kind !== 'elevated')];
  }

  /** Setup is installing or changing something, so the backend must not start. */
  get working() {
    return this.busy || this.autoRunning;
  }

  async runRepairs({ includeElevated }) {
    const result = { ran: [], failed: [], blocked: [], manual: [] };

    // Elevated first, in a pass of their own, when they are approved; see
    // plan(). That pass runs them together, behind one UAC prompt (runAdmin).
    // Each pass reads the state as it goes rather than from a list made up
    // front, so a step that a feature toggle enables mid-run is still picked up.
    const passes = includeElevated ? ['elevated', 'auto'] : ['auto'];
    const lastPass = passes[passes.length - 1];

    for (const pass of passes) {
      const admin = [];
      for (const step of STEPS) {
        if (this.autoCancelled) return result;
        if (step.enabled && !step.enabled()) continue;
        const actionId = this.state.get(step.id).repair;
        if (!actionId) continue;
        const kind = kindOf(step.actions.find((entry) => entry.id === actionId));
        if (kind !== pass) {
          // Reported once, and only for what no pass of this run will do.
          if (pass === lastPass && !passes.includes(kind)) result.manual.push(step.id);
          continue;
        }

        const unmet = (step.requires ?? []).filter((id) => !SATISFIED.includes(this.state.get(id)?.status));
        if (unmet.length) {
          const names = unmet.map((id) => BY_ID.get(id).label).join(', ');
          this.log(`Skipping ${step.label}: it needs ${names}.`);
          result.blocked.push(step.id);
          continue;
        }

        const entry = this.find(step.id, actionId);
        if (entry.action.adminTask) {
          admin.push(entry);
          continue;
        }
        try {
          await this.runStep(step.id, actionId);
          result.ran.push(step.id);
        } catch (error) {
          // runStep has already recorded and logged it.
          result.failed.push({ id: step.id, error: error.message });
        }
      }

      if (admin.length && !this.autoCancelled) {
        let outcomes;
        try {
          outcomes = await this.runAdmin(admin);
        } catch (error) {
          outcomes = admin.map(({ step }) => ({ step, ok: false, skipped: false, error }));
        }
        for (const { step, ok, skipped, error } of outcomes) {
          if (ok) result.ran.push(step.id);
          // Cancelled before it started, as a step a cancelled run never reaches.
          else if (!skipped) result.failed.push({ id: step.id, error: error?.message ?? 'Did not run.' });
        }
      }
    }
    return result;
  }

  cancel() {
    this.autoCancelled = true;
    if (this.adminBatch) {
      // An unelevated app cannot stop an elevated process, so the helper is
      // only told not to start another task.
      this.adminBatch.stop();
      this.log('Cancellation requested. Setup stops when the administrator task under way ends.');
      return true;
    }
    if (!activeChild) return false;
    activeChild.kill();
    this.log('Cancellation requested.');
    return true;
  }
}

module.exports = { SetupRunner, STATUS, SECTIONS, SETUP_ERROR, LOG_ID };
