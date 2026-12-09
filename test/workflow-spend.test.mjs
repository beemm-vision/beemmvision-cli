// BV-702 (S-105) : `workflow run` ne doit rien dépenser hors terminal sans --yes,
// et un prix qu'il ne sait pas coter ne doit jamais s'afficher comme 0.
import { test, beforeEach, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const { runCli } = await import(join(here, '..', 'index.js'));

const originalIsTTY = Object.getOwnPropertyDescriptor(process.stdin, 'isTTY');

beforeEach(() => {
  // Hors terminal : c'est le cas qui dépense sans demander.
  Object.defineProperty(process.stdin, 'isTTY', { value: undefined, configurable: true });
});

afterEach(() => {
  if (originalIsTTY) Object.defineProperty(process.stdin, 'isTTY', originalIsTTY);
  else delete process.stdin.isTTY;
});

const nodeOf = (type, label, inputs = {}) => ({ id: `${type}-${label}`, type, label, position: { x: 0, y: 0 }, inputs });

/** Transport factice : compte les lancements réels, ne touche à rien. */
const fakeTransport = ({ nodes, exportError = null }) => {
  const calls = { runWorkflow: 0 };
  return {
    calls,
    transport: {
      kind: 'mock',
      getCredits: async () => 1000,
      exportWorkflow: async () => {
        if (exportError) throw exportError;
        return { workflow: { id: 'wf1', name: 'wf1' }, nodes, edges: [] };
      },
      runWorkflow: async () => {
        calls.runWorkflow += 1;
        return { run: { runId: 'r1', workflowName: 'wf1', artifactCount: 0, executedNodeCount: 0, warnings: [], artifacts: [] }, progressEvents: [], summary: { executedNodeCount: 0, artifactCount: 0, warningCount: 0 } };
      },
    },
  };
};

const runRun = async ({ nodes, exportError, extraArgs = [] }) => {
  const { transport, calls } = fakeTransport({ nodes, exportError });
  const out = [];
  const argv = ['node', 'beemmvision', '--transport', 'mock', 'workflow', 'run',
    '--project-id', 'p1', '--workflow-id', 'wf1', ...extraArgs];
  const result = await runCli(argv, {
    transportOverride: transport,
    stdoutSink: (chunk) => out.push(String(chunk)),
    stderrSink: (chunk) => out.push(String(chunk)),
  });
  return { exitCode: result.exitCode, text: out.join(''), runWorkflowCalls: calls.runWorkflow };
};

test('hors terminal, un workflow payant est refusé sans --yes', async () => {
  const r = await runRun({ nodes: [nodeOf('imageModel', 'NB2', { modelId: 'nano-banana-2', prompt: 'x' })] });
  assert.equal(r.runWorkflowCalls, 0, 'rien ne doit partir sans --yes');
  assert.notEqual(r.exitCode, 0);
  assert.match(r.text, /--yes/);
});

test('hors terminal, --json : refus sans --yes (le devis n est plus sauté)', async () => {
  const r = await runRun({ nodes: [nodeOf('imageModel', 'NB2', { modelId: 'nano-banana-2', prompt: 'x' })], extraArgs: ['--json'] });
  assert.equal(r.runWorkflowCalls, 0);
  assert.notEqual(r.exitCode, 0);
});

test('hors terminal, --yes lance le workflow', async () => {
  const r = await runRun({ nodes: [nodeOf('imageModel', 'NB2', { modelId: 'nano-banana-2', prompt: 'x' })], extraArgs: ['--yes'] });
  assert.equal(r.runWorkflowCalls, 1);
  assert.equal(r.exitCode, 0);
});

test('un nœud vidéo est coté (pas 0) dans le devis affiché', async () => {
  const r = await runRun({ nodes: [nodeOf('imageModel', 'Seedance', { modelId: 'bytedance-seedance-2-5', prompt: 'x', duration: 5, resolution: '1080p', aspectRatio: '16:9', imageInputCount: 0 })], extraArgs: ['--yes'] });
  assert.match(r.text, /Estimated cost: 237\.00 credits/);
});

test('un modèle sans tarif connu n affiche pas un chiffre : refus sans --yes', async () => {
  const r = await runRun({ nodes: [nodeOf('imageModel', 'Inconnu', { modelId: 'modele-inexistant-xyz', prompt: 'x' })] });
  assert.equal(r.runWorkflowCalls, 0);
  assert.notEqual(r.exitCode, 0);
  assert.doesNotMatch(r.text, /Estimated cost: 1\.00 credits/, 'le placeholder 1 crédit ne doit pas être affiché comme prix');
});

test('un nœud layerize (non coté localement) : refus sans --yes', async () => {
  const r = await runRun({ nodes: [nodeOf('layerize', 'Layers', { image_size: 'auto_1K', engine: 'seedream-pro' })] });
  assert.equal(r.runWorkflowCalls, 0);
  assert.notEqual(r.exitCode, 0);
});

test('devis impossible à lire (export en échec) : refus sans --yes', async () => {
  const r = await runRun({ nodes: [], exportError: new Error('boom') });
  assert.equal(r.runWorkflowCalls, 0);
  assert.notEqual(r.exitCode, 0);
});

test('workflow sans aucun nœud payant : lancé sans --yes', async () => {
  const r = await runRun({ nodes: [nodeOf('text', 'Texte', { value: 'bonjour' })] });
  assert.equal(r.runWorkflowCalls, 1);
  assert.equal(r.exitCode, 0);
});

test('generate-import-run hors terminal sans --yes : ni génération, ni import, ni run', async () => {
  const calls = { generateWorkflow: 0, importWorkflow: 0, runWorkflow: 0 };
  const transport = {
    kind: 'mock',
    getCredits: async () => 1000,
    generateWorkflow: async () => { calls.generateWorkflow += 1; throw new Error('should not generate'); },
    importWorkflow: async () => { calls.importWorkflow += 1; throw new Error('should not import'); },
    runWorkflow: async () => { calls.runWorkflow += 1; throw new Error('should not run'); },
  };
  const out = [];
  const result = await runCli(['node', 'beemmvision', '--transport', 'mock', 'workflow', 'generate-import-run',
    '--project-id', 'p1', '--workflow-id', 'wf1', '--prompt', 'un test'], {
    transportOverride: transport,
    stdoutSink: (chunk) => out.push(String(chunk)),
    stderrSink: (chunk) => out.push(String(chunk)),
  });
  assert.notEqual(result.exitCode, 0);
  assert.deepEqual(calls, { generateWorkflow: 0, importWorkflow: 0, runWorkflow: 0 });
  assert.match(out.join(''), /--yes/);
});
