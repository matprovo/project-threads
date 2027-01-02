// Which ACP mode a live Claude Code thread is kept in (Project settings ▸ Approvals).
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {wantedMode, UNSAFE_MODES} from '../lib/acp.mjs';

const MODES = [{id: 'default'}, {id: 'acceptEdits'}, {id: 'plan'}, {id: 'bypassPermissions'}];
const AGY_MODES = [{id: 'default'}, {id: 'accept-edits'}, {id: 'auto'}, {id: 'plan'}];
const CODEX_MODES = [{id: 'read-only'}, {id: 'workspace-write'}, {id: 'agent'}, {id: 'agent-full-access'}];

test('asking mode by default, whatever approvals says unless it is the explicit engine policy', () => {
  for (const approvals of [undefined, 'human', 'coordinator', 'inherit', 'acceptEdits'])
    assert.equal(wantedMode('workspace-write', MODES, approvals), 'default');
  assert.equal(wantedMode('read-only', MODES, 'policy'), 'plan');
});

test('engine policy + workspace-write: Claude Code edits by itself (acceptEdits), never bypass', () => {
  assert.equal(wantedMode('workspace-write', MODES, 'policy'), 'acceptEdits');
  assert.equal(wantedMode('full', MODES, 'policy'), 'default', 'full never widens to auto/bypass here');
  assert.equal(wantedMode('workspace-write', [{id: 'default'}], 'policy'), 'default', 'falls back when the engine has no acceptEdits');
});

test('Antigravity and Codex ACP modes respect policy and unsafe-mode guardrails', () => {
  assert.equal(wantedMode('read-only', AGY_MODES), 'plan');
  assert.equal(wantedMode('workspace-write', AGY_MODES), 'default');
  assert.equal(wantedMode('workspace-write', AGY_MODES, 'policy'), 'accept-edits');
  assert.equal(wantedMode('full', AGY_MODES, 'policy'), 'default');
  assert.equal(wantedMode('read-only', CODEX_MODES), 'read-only');
  assert.equal(wantedMode('workspace-write', CODEX_MODES), 'workspace-write');
  assert.equal(wantedMode('full', CODEX_MODES, 'policy'), 'workspace-write');
  assert.ok(UNSAFE_MODES.has('accept-edits'));
  assert.ok(UNSAFE_MODES.has('agent-full-access'));
});
