// BV-702 (S-233, S-210, S-208, S-209) : garde-fous des scripts et des workflows CI.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const read = (rel) => fs.readFileSync(path.join(root, rel), 'utf8');

// --- S-233 : new-worktree.sh refuse les arguments invalides AVANT toute opération git.
// Exécuté dans un dépôt jetable : si la validation laisse passer, le script échoue
// ailleurs (pas de remote), donc le message d'erreur attendu manque.
const runWorktree = (args) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'bv702-wt-'));
  try {
    spawnSync('git', ['init', '-q', '-b', 'main'], { cwd: dir });
    fs.mkdirSync(path.join(dir, 'scripts'));
    fs.copyFileSync(path.join(root, 'scripts', 'new-worktree.sh'), path.join(dir, 'scripts', 'new-worktree.sh'));
    return spawnSync('sh', ['scripts/new-worktree.sh', ...args], { cwd: dir, encoding: 'utf8' });
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
};

for (const args of [
  ['BV-1/../x', 'sujet'],
  ['BV-12abc', 'sujet'],
  ['BV-1', '../../evil'],
  ['BV-1', 'Sujet Espace'],
  ['BV-1', 'sujet', 'evil'],
]) {
  test(`new-worktree refuse ${JSON.stringify(args)}`, () => {
    const r = runWorktree(args);
    assert.notEqual(r.status, 0);
    assert.match(r.stderr, /invalide|attendu/i, r.stderr);
  });
}

// --- S-210 : setup.sh n'écrase pas un binaire existant et n'exécute pas les scripts de cycle de vie.
test('setup.sh : npm ci --ignore-scripts, sans npm link --force', () => {
  const s = read('setup.sh');
  assert.match(s, /npm ci --ignore-scripts/);
  assert.doesNotMatch(s, /--force/);
});

// --- S-209 / S-208 / verify : actions épinglées par SHA, npm test bloque la PR.
const usesLines = (yml) => yml.split('\n').filter((l) => /^\s*(-\s*)?uses:/.test(l));

test('verify.yml : chaque action est épinglée par SHA complet', () => {
  const lines = usesLines(read('.github/workflows/verify.yml'));
  assert.ok(lines.length >= 2);
  for (const l of lines) assert.match(l, /@[0-9a-f]{40}\b/, l);
});

test('plane-sync.yml : chaque action est épinglée par SHA complet', () => {
  for (const l of usesLines(read('.github/workflows/plane-sync.yml'))) assert.match(l, /@[0-9a-f]{40}\b/, l);
});

test('verify.yml : npm test est lancé', () => {
  assert.match(read('.github/workflows/verify.yml'), /run:\s*npm test/);
});

test('les checkouts ne gardent pas le jeton git (persist-credentials: false)', () => {
  for (const f of ['.github/workflows/verify.yml', '.github/workflows/plane-sync.yml']) {
    const yml = read(f);
    const checkouts = yml.split('\n').filter((l) => /uses:\s*actions\/checkout@/.test(l)).length;
    const persisted = yml.split('persist-credentials: false').length - 1;
    assert.equal(persisted, checkouts, `${f} : ${checkouts} checkout(s), ${persisted} persist-credentials: false`);
  }
});
