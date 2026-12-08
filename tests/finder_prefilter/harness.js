#!/usr/bin/env node
'use strict';

/*
 * Runs the JavaScript Code nodes of the n8n job finder workflow over synthetic postings.
 *
 * It loads the workflow JSON, takes the `jsCode` of the nodes "Normalize + Filter", "Score Jobs" and
 * "Map Sheets Row", and runs each in a Node `vm` context that stubs what n8n provides to a Code node
 * set to "Run Once for All Items": `items`, `$env`, `$getWorkflowStaticData` and a fixed clock.
 * Nothing here touches the network, n8n, Google Sheets or Adzuna.
 *
 *   node harness.js --workflow FILE --cases FILE --mode check   compare with `expect`, exit 1 on a difference
 *   node harness.js --workflow FILE --cases FILE --mode dump    print what the workflow does now
 *
 * The cases file holds only synthetic data. A case is a "pipeline" case (one Adzuna result goes through
 * Normalize + Filter, and Score Jobs if it is kept) or a "score" case (one normalized job goes straight
 * to Score Jobs). `env` is "set" (the blocked-companies variable holds the list in the cases file),
 * "missing" (no such variable) or "blocked" (reading $env throws, as when n8n blocks env access).
 */

const fs = require('fs');
const util = require('util');
const vm = require('vm');

function parseArgs(argv) {
  const args = { mode: 'check' };
  for (let i = 0; i < argv.length; i += 2) {
    const key = argv[i];
    if (!key.startsWith('--') || i + 1 >= argv.length) throw new Error(`bad argument near ${key}`);
    args[key.slice(2)] = argv[i + 1];
  }
  for (const required of ['workflow', 'cases']) {
    if (!args[required]) throw new Error(`--${required} is required`);
  }
  if (!['check', 'dump'].includes(args.mode)) throw new Error('--mode must be check or dump');
  return args;
}

function nodeCode(workflow, name) {
  const node = workflow.nodes.find((n) => n.name === name);
  if (!node || typeof node.parameters.jsCode !== 'string') throw new Error(`no Code node named ${name}`);
  return node.parameters.jsCode;
}

// The code is a function body (it ends with `return`), exactly as n8n runs it.
function compile(code, filename) {
  const source = '(function (items, $env, $getWorkflowStaticData, Date) {\n' + code + '\n})';
  return new vm.Script(source, { filename }).runInNewContext({}, { timeout: 5000 });
}

function makeEnv(mode, blockedList) {
  if (mode === 'set') return { JOB_FINDER_BLOCKED_COMPANIES: blockedList };
  if (mode === 'missing') return {};
  if (mode === 'blocked') {
    const deny = () => {
      throw new Error('access to env vars denied');
    };
    return new Proxy({}, { get: deny, has: deny, ownKeys: deny });
  }
  throw new Error(`unknown env mode ${mode}`);
}

function makeDate(nowMs) {
  return class FixedDate extends Date {
    constructor(...args) {
      if (args.length === 0) super(nowMs);
      else super(...args);
    }
    static now() {
      return nowMs;
    }
  };
}

const plain = (value) => JSON.parse(JSON.stringify(value));

function adzunaResult(defaults, overrides) {
  const merged = { ...defaults, ...overrides };
  return {
    id: merged.id,
    title: merged.title,
    company: { display_name: merged.company },
    location: { display_name: merged.location },
    description: merged.description,
    created: merged.created,
    redirect_url: merged.redirect_url,
    category: { label: merged.category },
    contract_type: merged.contract_type,
    contract_time: merged.contract_time,
  };
}

const SCORE_FIELDS = [
  'is_remote_hint', 'title_score', 'skill_score', 'location_score', 'company_score',
  'freshness_score', 'penalty_score', 'fit_score', 'decision', 'decision_reason',
];

function summarize(job) {
  const out = { kept: true };
  for (const field of SCORE_FIELDS) out[field] = job[field];
  return out;
}

function main() {
  const args = parseArgs(process.argv.slice(2));
  const workflow = JSON.parse(fs.readFileSync(args.workflow, 'utf8'));
  const spec = JSON.parse(fs.readFileSync(args.cases, 'utf8'));
  const nowMs = Date.parse(spec.now);
  const FixedDate = makeDate(nowMs);
  const noStatic = () => ({});

  const normalize = compile(nodeCode(workflow, 'Normalize + Filter'), 'Normalize + Filter');
  const score = compile(nodeCode(workflow, 'Score Jobs'), 'Score Jobs');
  const mapRow = compile(nodeCode(workflow, 'Map Sheets Row'), 'Map Sheets Row');

  const results = {};
  for (const c of spec.cases) {
    const env = makeEnv(c.env || 'set', spec.blocked_companies_env);
    let result;
    if (c.kind === 'score') {
      const item = { ...spec.defaults.score_item, ...c.item };
      const out = score([{ json: plain(item) }], env, noStatic, FixedDate);
      result = summarize(plain(out)[0].json);
    } else {
      const search = { ...spec.defaults.search, ...(c.search || {}) };
      const fields = {};
      for (const key of ['title', 'description', 'company', 'location', 'created']) {
        if (c[key] !== undefined) fields[key] = c[key];
      }
      const merged = {
        ...search,
        run_ts: spec.now,
        source: 'adzuna',
        results: [adzunaResult(spec.defaults.result, fields)],
      };
      const kept = plain(normalize([{ json: merged }], env, noStatic, FixedDate));
      if (kept.length === 0) {
        result = { kept: false };
      } else {
        const scored = plain(score(kept, env, noStatic, FixedDate));
        result = summarize(scored[0].json);
      }
    }
    results[c.id] = result;
  }

  // Schema checks: the keys Normalize + Filter hands on, and the exact columns written to the sheet.
  const sample = spec.defaults.result;
  const normalized = plain(
    normalize(
      [{ json: { ...spec.defaults.search, run_ts: spec.now, source: 'adzuna', results: [adzunaResult(sample, {})] } }],
      makeEnv('missing'), noStatic, FixedDate,
    ),
  );
  const normalizeKeys = normalized.length ? Object.keys(normalized[0].json) : null;
  const sheetColumns = Object.keys(plain(mapRow([{ json: {} }], makeEnv('missing'), noStatic, FixedDate))[0].json);

  if (args.mode === 'dump') {
    process.stdout.write(JSON.stringify({ results, normalize_output_keys: normalizeKeys, sheet_columns: sheetColumns }, null, 2) + '\n');
    return 0;
  }

  const failures = [];
  for (const c of spec.cases) {
    if (!util.isDeepStrictEqual(results[c.id], c.expect)) {
      failures.push({ id: c.id, expected: c.expect, actual: results[c.id] });
    }
  }
  if (!util.isDeepStrictEqual(normalizeKeys, spec.normalize_output_keys)) {
    failures.push({ id: 'normalize_output_keys', expected: spec.normalize_output_keys, actual: normalizeKeys });
  }
  if (!util.isDeepStrictEqual(sheetColumns, spec.sheet_columns)) {
    failures.push({ id: 'sheet_columns', expected: spec.sheet_columns, actual: sheetColumns });
  }
  process.stdout.write(JSON.stringify({ ok: failures.length === 0, cases: spec.cases.length, failures, results }, null, 2) + '\n');
  return failures.length === 0 ? 0 : 1;
}

try {
  process.exitCode = main();
} catch (error) {
  process.stderr.write(`harness error: ${error.message}\n`);
  process.exitCode = 2;
}
