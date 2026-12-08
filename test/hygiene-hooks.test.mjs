// BV-702 (S-207) : les hooks installés viennent de origin/main, jamais de l'arbre
// de travail de la branche courante.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const { installGitHooks } = await import(path.join(here, '..', 'scripts', 'install-git-hooks.mjs'));

// Environnement isolé : pas de config git globale, pas de CI, pas de désactivation.
const cleanEnv = () => {
  const env = { ...process.env, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_NOSYSTEM: '1',
    GIT_AUTHOR_NAME: 't', GIT_AUTHOR_EMAIL: 't@example.invalid',
    GIT_COMMITTER_NAME: 't', GIT_COMMITTER_EMAIL: 't@example.invalid' };
  delete env.CI;
  delete env.BEEMM_SKIP_GIT_HOOKS;
  return env;
};
const git = (cwd, args, env) => {
  const r = spawnSync('git', args, { cwd, env, encoding: 'utf8' });
  assert.equal(r.status, 0, `git ${args.join(' ')} : ${r.stderr}`);
  return r.stdout;
};

const makeRepo = () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'bv702-hooks-'));
  const env = cleanEnv();
  git(dir, ['init', '-q', '-b', 'main'], env);
  fs.mkdirSync(path.join(dir, '.githooks'));
  fs.writeFileSync(path.join(dir, '.githooks', 'pre-commit'), '#!/bin/sh\n# beemm-hooks-version: 1\necho MAIN-pre-commit\n');
  fs.writeFileSync(path.join(dir, '.githooks', 'pre-push'), '#!/bin/sh\n# beemm-hooks-version: 1\necho MAIN-pre-push\n');
  git(dir, ['add', '.'], env);
  git(dir, ['commit', '-q', '-m', 'hooks'], env);
  // origin/main simulé : la référence distante pointe sur main.
  git(dir, ['update-ref', 'refs/remotes/origin/main', 'HEAD'], env);
  return { dir, env };
};

test('les hooks installés viennent de origin/main, pas de l arbre de la branche', () => {
  const { dir, env } = makeRepo();
  try {
    git(dir, ['checkout', '-q', '-b', 'feat/x'], env);
    // Modification non committée dans la branche : ne doit JAMAIS être installée.
    fs.writeFileSync(path.join(dir, '.githooks', 'pre-push'), '#!/bin/sh\n# beemm-hooks-version: 99\necho BRANCH-pre-push\n');
    const result = installGitHooks({ cwd: dir, env });
    assert.ok(result.installed?.includes('pre-push'), JSON.stringify(result));
    const installed = fs.readFileSync(path.join(dir, '.git', 'hooks', 'pre-push'), 'utf8');
    assert.match(installed, /MAIN-pre-push/);
    assert.doesNotMatch(installed, /BRANCH-pre-push/);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('sans origin/main : rien n est installé depuis la branche', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'bv702-hooks-'));
  const env = cleanEnv();
  try {
    git(dir, ['init', '-q', '-b', 'feat/y'], env);
    fs.mkdirSync(path.join(dir, '.githooks'));
    fs.writeFileSync(path.join(dir, '.githooks', 'pre-push'), '#!/bin/sh\n# beemm-hooks-version: 1\necho BRANCH\n');
    const result = installGitHooks({ cwd: dir, env });
    assert.equal(result.installed?.length ?? 0, 0, JSON.stringify(result));
    assert.equal(fs.existsSync(path.join(dir, '.git', 'hooks', 'pre-push')), false);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
