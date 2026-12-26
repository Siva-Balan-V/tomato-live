/* Parses collection files as data. Never runs requests or collection JavaScript. */
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { parseArgs } = require('node:util');
const acorn = require('acorn');
const { bruToJsonV2, bruToEnvJsonV2, collectionBruToJson } = require('@usebruno/lang');
const Ajv = require('ajv/dist/2020');
const addFormats = require('ajv-formats');

const root = path.resolve(__dirname, '..');
const { values: options } = parseArgs({ options: {
  'openapi': { type: 'string' },
  'write-coverage': { type: 'boolean' },
  'partial': { type: 'boolean' },
} });
const errors = [];
const fail = (file, message) => errors.push(`${file}: ${message}`);
const read = (file) => fs.readFileSync(path.join(root, file), 'utf8');
const exists = (file) => fs.existsSync(path.join(root, file));
const order = (a, b) => a < b ? -1 : a > b ? 1 : 0;
const optionalEnv = new Set(['adminEmail', 'adminPassword', 'paymentWebhookSecret', 'allowLiveGemini']);
const secretEnv = new Set(['adminEmail', 'adminPassword', 'paymentWebhookSecret']);
const builtins = new Set(['$guid']);
const template = /\{\{\s*([\w.$-]+)\s*\}\}/g;
const dynamicRoute = '12 - AI Support/20 - Live Gemini - Order Status Smoke.bru';
const expectedNegatives = new Map([
  ['03 - Evaluation Actors/03 - Reject Invalid Rider Capacity.bru', '/rider_capacity minimum'],
  ['12 - AI Support/19 - Reject - Invalid Order ID.bru', '/order_id format'],
  ['13 - Negative Testing/01 - Reject Invalid Restaurant Longitude.bru', '/longitude maximum'],
  ['13 - Negative Testing/02 - Reject Invalid Restaurant Latitude.bru', '/latitude maximum'],
  ['13 - Negative Testing/07 - Reject Order with Malformed Menu Item ID.bru', '/items/0/menu_item_id format'],
  ['13 - Negative Testing/08 - Reject Invalid Order Quantity.bru', '/items/0/quantity maximum'],
]);

function* files(dir = '') {
  for (const entry of fs.readdirSync(path.join(root, dir), { withFileTypes: true })) {
    if (['tools', 'node_modules', '.git'].includes(entry.name)) continue;
    const relative = dir ? `${dir}/${entry.name}` : entry.name;
    if (entry.isDirectory()) yield* files(relative);
    else if (entry.isFile()) yield relative;
  }
}

function visit(value, fn) {
  if (!value || typeof value !== 'object') return;
  fn(value);
  for (const child of Object.values(value)) visit(child, fn);
}

function templates(text, ref) {
  for (const [, name] of text.matchAll(template)) ref(name);
}

function collectFields(value, ref) {
  if (typeof value === 'string') templates(value, ref);
  else if (value && typeof value === 'object' && value.enabled !== false) {
    Object.values(value).forEach((child) => collectFields(child, ref));
  }
}

function main() {
  const spec = JSON.parse(options.openapi ? fs.readFileSync(options.openapi, 'utf8') : execFileSync(
    process.env.PYTHON || 'python3', ['-I', path.join(__dirname, 'openapi.py')],
    { encoding: 'utf8', maxBuffer: 8 * 1024 * 1024, stdio: ['ignore', 'pipe', 'pipe'] },
  ));
  if (!/^3\.1\./.test(spec.openapi) || !spec.paths) throw new Error('Expected OpenAPI 3.1 JSON with paths');
  const ajv = new Ajv({ strict: false, allErrors: true });
  addFormats(ajv);
  const schemaId = 'urn:tomato:openapi';
  ajv.addSchema({ $id: schemaId, components: spec.components, paths: spec.paths }, schemaId);
  const operations = [];
  for (const [route, methods] of Object.entries(spec.paths)) {
    for (const [method, definition] of Object.entries(methods)) {
      if (!/^(get|post|put|patch|delete|head|options|trace)$/.test(method)) continue;
      const segments = route.split('/');
      operations.push({ route, segments, method, definition, requests: [] });
    }
  }
  operations.sort((a, b) => order(a.route, b.route) || order(a.method, b.method));

  if (!exists('bruno.json')) {
    (options.partial ? console.warn : fail)('bruno.json', 'collection metadata not present');
  } else {
    try {
      const metadata = JSON.parse(read('bruno.json'));
      if (metadata.type !== 'collection' || !metadata.name || !metadata.version) {
        fail('bruno.json', 'expected name, version and type: collection');
      }
    } catch { fail('bruno.json', 'invalid JSON'); }
  }

  const envs = new Map();
  const requests = new Map();
  const bodyWriters = new Set();
  const urlWriters = new Set();
  const produced = new Set();
  const references = [];
  let parsed = 0;
  let scripts = 0;
  for (const file of [...files()].sort(order)) {
    const ref = (name, envOnly = false) => references.push({ file, name, envOnly });
    const js = (code, block, standalone = false) => {
      if (typeof code !== 'string' || !code.trim()) return;
      try {
        // Bruno inline scripts can use top-level await and return in their async wrapper.
        const tree = acorn.parse(standalone ? code : `async function __bruno() {\n${code}\n}`, {
          ecmaVersion: 'latest', sourceType: path.extname(file) === '.mjs' ? 'module' : 'script',
        });
        scripts++;
        visit(tree, (node) => {
          if (node.type === 'Literal' && typeof node.value === 'string' && block !== 'standalone') {
            templates(node.value, ref);
          }
          if (node.type === 'TemplateElement') templates(node.value.raw, ref);
          if (node.type !== 'CallExpression' || node.callee.type !== 'MemberExpression') return;
          const { object, property, computed } = node.callee;
          const method = computed ? property.value : property.name;
          if (object.name === 'req' && block === 'pre-request') {
            if (method === 'setBody') bodyWriters.add(file);
            if (method === 'setUrl') urlWriters.add(file);
          }
          if (object.name !== 'bru' || !['setVar', 'getVar', 'getEnvVar'].includes(method)) return;
          const name = node.arguments[0]?.value;
          if (typeof name !== 'string') return;
          if (method === 'setVar') produced.add(name);
          else ref(name, method === 'getEnvVar');
        });
      } catch (e) {
        fail(file, `invalid JavaScript in ${block}${e.loc ? ` near line ${Math.max(1, e.loc.line - !standalone)}` : ''}`);
      }
    };
    if (/\.[cm]?js$/.test(file)) js(read(file), 'standalone', true);
    if (!file.endsWith('.bru')) continue;
    const isEnv = file.startsWith('environments/');
    let data;
    try {
      const parser = isEnv ? bruToEnvJsonV2 : file === 'collection.bru' ? collectionBruToJson : bruToJsonV2;
      data = parser(read(file));
      parsed++;
    } catch { fail(file, 'invalid Bruno syntax (official parser)'); continue; }

    if (isEnv) {
      const declared = new Map();
      for (const variable of data.variables || []) {
        if (!variable.enabled) continue;
        if (declared.has(variable.name)) fail(file, `duplicate enabled variable: ${variable.name}`);
        declared.set(variable.name, variable);
        if (secretEnv.has(variable.name) && !variable.secret) fail(file, `mark ${variable.name} as secret`);
        if (!variable.secret) templates(variable.value || '', (name) => {
          if (!builtins.has(name) && !(data.variables || []).some((item) => item.enabled && item.name === name)) {
            fail(file, `undeclared variable ${name} in environment value`);
          }
        });
      }
      envs.set(file, declared);
      continue;
    }

    const { script, tests, docs, ...fields } = data;
    collectFields(fields, ref);
    for (const variable of [...(data.vars?.req || []), ...(data.vars?.res || [])]) {
      if (variable.enabled !== false) produced.add(variable.name);
    }
    js(script?.req, 'pre-request');
    js(script?.res, 'post-response');
    js(tests, 'tests');
    if (file === 'collection.bru' || path.basename(file) === 'folder.bru') continue;
    if (!data.http?.method || !data.http?.url || !data.meta?.name) {
      fail(file, 'expected a named HTTP request with a method and URL');
      continue;
    }
    requests.set(file, data);
  }

  if (!envs.size) (options.partial ? console.warn : fail)('environments/', 'no .bru environments; declarations cannot be verified');
  const missing = new Map();
  const optionalMissing = new Map();
  for (const { file, name, envOnly } of references) {
    if (builtins.has(name) || (!envOnly && produced.has(name))) continue;
    const absent = [...envs].filter(([, vars]) => !vars.has(name)).map(([env]) => env);
    if (envs.size && !absent.length) continue;
    if (!envs.size && options.partial && (optionalEnv.has(name) || ['baseUrl', 'missingOrderId'].includes(name))) continue;
    const list = optionalEnv.has(name) ? optionalMissing : missing;
    const key = `${name} (${absent.join(', ') || 'no environments'})`;
    if (!list.has(key)) list.set(key, file);
  }
  for (const [key, file] of missing) fail(file, `undeclared variable ${key}`);
  for (const [key, file] of optionalMissing) console.warn(`${file}: optional environment input absent: ${key}`);

  const uuid = '123e4567-e89b-42d3-a456-426614174000';
  const fixtures = { authCustomerEmail: 'offline@example.test', authCustomerPassword: 'offline-test-password',
    deliveryLat: '12.97', deliveryLng: '77.59', pickupLat: '12.98', pickupLng: '77.60',
    $guid: uuid, restaurantId: uuid, menuItemId: uuid, orderId: uuid, missingOrderId: uuid, unavailableMenuItemId: uuid };
  const counts = { static: 0, negative: 0, dynamic: 0 };
  for (const [file, data] of requests) {
    const method = data.http.method.toLowerCase();
    const url = data.http.url;
    // Only this fail-closed smoke request has a deliberate non-HTTP placeholder URL.
    const scriptedUrl = file === dynamicRoute && url === 'about:blank' && urlWriters.has(file) &&
      data.script.req.includes('req.setUrl(`${baseUrl}/api/support/ask`)');
    if (!scriptedUrl && urlWriters.has(file)) {
      fail(file, 'unmapped script-generated URL');
      continue;
    }
    const route = scriptedUrl ? '/api/support/ask' : url.split('?')[0].replace(/^\{\{\s*baseUrl\s*\}\}|^https?:\/\/[^/]+/, '');
    const segments = route.split('/');
    const candidates = operations.filter((op) => op.method === method && op.segments.length === segments.length &&
      op.segments.every((segment, i) => /^\{[^{}]+\}$/.test(segment) ? !!segments[i] : segment === segments[i]));
    const specificity = (op) => op.segments.filter((segment) => !segment.startsWith('{')).length;
    candidates.sort((a, b) => specificity(b) - specificity(a));
    const [op, alternative] = candidates;
    if (!op || (alternative && specificity(op) === specificity(alternative))) {
      fail(file, `no unambiguous OpenAPI operation for ${method.toUpperCase()} URL`);
      continue;
    }
    op.requests.push({ file, scriptedUrl });

    const schema = op.definition.requestBody?.content?.['application/json']?.schema;
    const raw = data.body?.json;
    let sample;
    try {
      if (typeof raw === 'string') sample = JSON.parse(raw.replace(template, (_whole, key) => {
        if (!Object.hasOwn(fixtures, key)) throw new Error('fixture');
        return fixtures[key];
      }));
    } catch (e) {
      fail(file, e.message === 'fixture' ? 'missing synthetic fixture for JSON body template' : 'invalid JSON after synthetic interpolation');
      continue;
    }
    // These bodies are constructed at send time; syntax checks do not establish wire compatibility.
    if (bodyWriters.has(file) || (op.route === '/api/payments/webhook' && bodyWriters.has(`${path.dirname(file)}/folder.bru`))) {
      counts.dynamic++;
      continue;
    }
    if (!schema || sample === undefined) {
      if (op.definition.requestBody?.required && sample === undefined) fail(file, 'required OpenAPI request body missing');
      if (!schema && sample !== undefined) fail(file, 'JSON body not described in OpenAPI');
      continue;
    }
    const schemaPointer = `#/paths/${op.route.replaceAll('~', '~0').replaceAll('/', '~1')}/${method}/requestBody/content/application~1json/schema`;
    const validate = ajv.getSchema(`${schemaId}${schemaPointer}`);
    if (!validate) throw new Error(`Could not compile JSON schema for ${method} ${op.route}`);
    const expected = expectedNegatives.get(file);
    if (validate(sample)) {
      if (expected) fail(file, `negative case no longer violates ${expected}`);
      else counts.static++;
    } else {
      const issues = [...new Set(validate.errors.map(({ instancePath, keyword }) => `${instancePath || '/'} ${keyword}`))];
      if (issues.length === 1 && issues[0] === expected) counts.negative++;
      else fail(file, `JSON schema mismatch: ${issues.join(', ')}`);
    }
  }

  const uncovered = operations.filter((op) => !op.requests.length);
  for (const op of uncovered) {
    const pendingInfra = options.partial && op.method === 'get' && ['/health', '/ready'].includes(op.route);
    (pendingInfra ? console.warn : fail)('coverage', `no request for ${op.method.toUpperCase()} ${op.route}`);
  }
  const markdown = [
    '# Bruno OpenAPI coverage', '',
    'Generated by `npm --prefix bruno/tools run verify -- --write-coverage`. One row per OpenAPI operation; coverage means a matching request file, not a passing end-to-end test.', '',
    `**${operations.length - uncovered.length}/${operations.length} operations matched.**`, '',
    '| Method | OpenAPI path | Bruno requests |', '| --- | --- | --- |',
    ...operations.map(({ method, route, requests }) => `| ${method.toUpperCase()} | \`${route}\` | ${requests.map(({ file, scriptedUrl }) =>
      `[${path.basename(file, '.bru')}](${file.split('/').map(encodeURIComponent).join('/')})${scriptedUrl ? ' (opt-in; scripted URL)' : ''}`).join('<br>') || '**Uncovered**'} |`),
    '',
  ].join('\n');
  if (options['write-coverage']) fs.writeFileSync(path.join(root, 'COVERAGE.md'), markdown);
  else if (!exists('COVERAGE.md') || read('COVERAGE.md') !== markdown) fail('COVERAGE.md', 'missing or stale; rerun with --write-coverage');

  console.log(`${parsed} Bruno files parsed, ${scripts} JavaScript blocks/files checked, ${envs.size} environments, ${requests.size} HTTP requests, ${operations.length - uncovered.length}/${operations.length} OpenAPI operations.`);
  console.log(`JSON bodies: ${counts.static} schema-compatible, ${counts.negative} expected negatives, ${counts.dynamic} script-generated (wire payload not checked).`);
  errors.forEach((error) => console.error(error));
  if (errors.length) process.exitCode = 1;
}

try { main(); } catch (error) {
  // Child output or parser diagnostics may contain input values; do not dump them.
  console.error(error.cmd ? 'OpenAPI export failed; check PYTHON and installed app dependencies.' :
    /^Expected OpenAPI|^Could not compile/.test(error.message) ? error.message : 'Verification could not complete; check inputs and dependencies.');
  process.exitCode = 1;
}
