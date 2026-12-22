// Which ACP mode a live Claude Code thread is kept in (Project settings ▸ Approvals).
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {wantedMode} from '../lib/acp.mjs';

const MODES = [{id: 'default'}, {id: 'acceptEdits'}, {id: 'plan'}, {id: 'bypassPermissions'}];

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
