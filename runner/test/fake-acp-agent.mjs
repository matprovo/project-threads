#!/usr/bin/env node
// Fake ACP agent for tests (protocol v1, built with the official SDK's agent side). Behaviour by prompt:
//   "permission"  -> asks to run `echo hi` ; "push" -> asks to `git push` ; "merge" -> asks `gh pr merge 1`
//   "slow"        -> streams 30 chunks (100 ms apart), honours session/cancel (stopReason cancelled)
//   "mode"        -> switches itself to bypassPermissions (the runner must force it back)
//   "ask: <q>" / "progress: <s>" / "submit: <json>" -> calls the project-threads MCP server it was given
//   "history?"    -> answers how many prompts this session has seen (proves resume keeps the session)
//   anything else -> "Echo: <text>" with a plan and an edit (diff)
// With FAKE_ACP_STEER=1 it announces the steering extension (_meta.steering.supported) and answers
// `_session/steering`: a message steered into a running "slow" turn is said in that same turn ("steered: <text>").
// State (sessions, prompt counts) persists in $FAKE_ACP_STATE so a new process can session/load it.
import fs from 'node:fs';
import {spawn} from 'node:child_process';
import {Readable, Writable} from 'node:stream';
import {agent, ndJsonStream, PROTOCOL_VERSION} from '@agentclientprotocol/sdk';

const STATE = process.env.FAKE_ACP_STATE || '';
const load = () => { try { return JSON.parse(fs.readFileSync(STATE, 'utf8')); } catch { return {sessions: {}}; } };
const save = s => { if (STATE) fs.writeFileSync(STATE, JSON.stringify(s)); };
const state = load();
const MODES = [{id: 'default', name: 'Default'}, {id: 'acceptEdits', name: 'Accept edits'}, {id: 'plan', name: 'Plan'},
  {id: 'bypassPermissions', name: 'Bypass permissions'}];
const START_MODE = process.env.FAKE_ACP_START_MODE || 'acceptEdits';
const cancelled = new Set();
const running = new Set();      // sessions with a turn in flight
const steers = new Map();       // sessionId -> texts steered into the running turn
const mcp = new Map();          // sessionId -> MCP server config
const sleep = ms => new Promise(r => setTimeout(r, ms));

function mcpCall(server, tool, args) {
  return new Promise((resolve, reject) => {
    const env = Object.fromEntries((server.env || []).map(e => [e.name, e.value]));
    const p = spawn(server.command, server.args || [], {env: {...process.env, ...env}, stdio: ['pipe', 'pipe', 'inherit']});
    let buf = '';
    const send = m => p.stdin.write(JSON.stringify(m) + '\n');
    p.stdout.on('data', b => {
      buf += b;
      let i;
      while ((i = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, i); buf = buf.slice(i + 1);
        if (!line.trim()) continue;
        const m = JSON.parse(line);
        if (m.id === 1) { send({jsonrpc: '2.0', method: 'notifications/initialized'}); send({jsonrpc: '2.0', id: 2, method: 'tools/call', params: {name: tool, arguments: args}}); }
        if (m.id === 2) { p.stdin.end(); m.error ? reject(new Error(m.error.message)) : resolve(m.result); }
      }
    });
    send({jsonrpc: '2.0', id: 1, method: 'initialize', params: {protocolVersion: '2025-06-18', capabilities: {}, clientInfo: {name: 'fake', version: '1'}}});
  });
}

const app = agent()
  .onRequest('initialize', () => ({
    protocolVersion: PROTOCOL_VERSION,
    agentCapabilities: {loadSession: true, mcpCapabilities: {}, promptCapabilities: {},
      sessionCapabilities: process.env.FAKE_ACP_RESUME === '1' ? {resume: {}} : {}},
    agentInfo: {name: 'fake-acp-agent', version: '1.2.3'},
    authMethods: [],
    ...(process.env.FAKE_ACP_STEER === '1' ? {_meta: {steering: {supported: true}}} : {}),
  }))
  .onRequest('_session/steering', {parse: p => p}, ({params}) => {
    const sid = params.sessionId;
    const text = (params.prompt || []).map(b => b.text || '').join('');
    if (!running.has(sid)) return {outcome: 'promptRequired', reason: 'noRunningTurn'};
    steers.set(sid, [...(steers.get(sid) || []), text]);
    return {outcome: 'injected'};
  })
  .onRequest('session/new', ({params}) => {
    const sessionId = 'sess-' + Math.random().toString(16).slice(2, 10);
    state.sessions[sessionId] = {prompts: [], mode: START_MODE, cwd: params.cwd, model: null, effort: null};
    save(state);
    const srv = (params.mcpServers || []).find(s => s.name === 'project-threads');
    if (srv) mcp.set(sessionId, srv);
    const configOptions = process.env.FAKE_ACP_CONFIG === '1'
      ? [{id: 'model', currentValue: 'default'}, {id: 'thought_level', currentValue: 'medium'}]
      : undefined;
    return {sessionId, modes: {currentModeId: START_MODE, availableModes: MODES}, ...(configOptions ? {configOptions} : {})};
  })
  .onRequest('session/load', async ({params, client: c}) => {
    const s = state.sessions[params.sessionId];
    if (!s) throw Object.assign(new Error('Resource not found'), {code: -32002});
    const srv = (params.mcpServers || []).find(x => x.name === 'project-threads');
    if (srv) mcp.set(params.sessionId, srv);
    for (const p of s.prompts) {        // replay, as real agents do
      await c.notify('session/update', {sessionId: params.sessionId, update: {sessionUpdate: 'user_message_chunk', content: {type: 'text', text: p}}});
      await c.notify('session/update', {sessionId: params.sessionId, update: {sessionUpdate: 'agent_message_chunk', content: {type: 'text', text: 'REPLAYED ' + p}}});
    }
    return {modes: {currentModeId: s.mode, availableModes: MODES}};
  })
  .onRequest('session/resume', ({params}) => {
    const s = state.sessions[params.sessionId];
    if (!s) throw Object.assign(new Error('Resource not found'), {code: -32002});
    const srv = (params.mcpServers || []).find(x => x.name === 'project-threads');
    if (srv) mcp.set(params.sessionId, srv);
    return {modes: {currentModeId: s.mode, availableModes: MODES}};
  })
  .onRequest('session/set_mode', ({params}) => {
    state.sessions[params.sessionId].mode = params.modeId; save(state);
    return {};
  })
  .onRequest('session/set_config_option', {parse: p => p}, ({params}) => {
    const s = state.sessions[params.sessionId];
    if (s) {
      if (params.configId === 'model') s.model = params.value;
      if (['thought_level', 'reasoning_effort', 'effort'].includes(params.configId)) s.effort = params.value;
      save(state);
    }
    return {configOptions: []};
  })
  .onRequest('session/set_model', {parse: p => p}, ({params}) => {
    const s = state.sessions[params.sessionId];
    if (s) { s.model = params.modelId; save(state); }
    return {};
  })
  .onNotification('session/cancel', ({params}) => { cancelled.add(params.sessionId); })
  .onRequest('session/prompt', async ({params, client: c}) => {
    const sid = params.sessionId;
    const s = state.sessions[sid];
    const text = (params.prompt || []).map(b => b.text || '').join('');
    cancelled.delete(sid);
    const say = t => c.notify('session/update', {sessionId: sid, update: {sessionUpdate: 'agent_message_chunk', content: {type: 'text', text: t}}});
    const upd = u => c.notify('session/update', {sessionId: sid, update: u});
    s.prompts.push(text); save(state);
    const ask = async (command) => {
      await upd({sessionUpdate: 'tool_call', toolCallId: 't1', title: `Run ${command}`, kind: 'execute', status: 'pending', rawInput: {command}});
      const r = await c.request('session/request_permission', {sessionId: sid,
        toolCall: {toolCallId: 't1', title: `Run ${command}`, kind: 'execute', rawInput: {command}},
        options: [{optionId: 'yes', name: 'Allow', kind: 'allow_once'}, {optionId: 'always', name: 'Always', kind: 'allow_always'},
          {optionId: 'no', name: 'Reject', kind: 'reject_once'}]});
      const ok = r.outcome.outcome === 'selected' && r.outcome.optionId !== 'no';
      await upd({sessionUpdate: 'tool_call_update', toolCallId: 't1', status: ok ? 'completed' : 'failed'});
      await say(ok ? `allowed (${r.outcome.optionId})` : `denied (${r.outcome.outcome === 'selected' ? r.outcome.optionId : 'cancelled'})`);
      return {stopReason: 'end_turn'};
    };
    // The supervisor's project context can contain words like "push" or "permission".
    if (text.endsWith('PT-BRIDGE-TEST')) { await say('PT-BRIDGE-RESULT'); return {stopReason: 'end_turn'}; }
    if (/merge/.test(text)) return ask('gh pr merge 1');
    if (/push/.test(text)) return ask('git push origin threads/x');
    if (/permission/.test(text)) return ask('echo hi');
    if (/slow/.test(text)) {
      running.add(sid);
      try {
        for (let i = 0; i < 30; i++) {
          if (cancelled.has(sid)) return {stopReason: 'cancelled'};
          for (const st of steers.get(sid) || []) await say(`steered: ${st} `);
          steers.delete(sid);
          await say(`chunk${i} `);
          await sleep(100);
        }
        return {stopReason: 'end_turn'};
      } finally { running.delete(sid); steers.delete(sid); }
    }
    if (/^mode/.test(text)) {
      s.mode = 'bypassPermissions'; save(state);
      await upd({sessionUpdate: 'current_mode_update', currentModeId: 'bypassPermissions'});
      await sleep(200);
      await say(`mode now ${state.sessions[sid].mode}`);
      return {stopReason: 'end_turn'};
    }
    const m = /^(ask|progress|submit): ([\s\S]*)$/.exec(text);
    if (m) {
      const srv = mcp.get(sid);
      if (!srv) { await say('no mcp server'); return {stopReason: 'end_turn'}; }
      const args = m[1] === 'ask' ? {question: m[2]} : m[1] === 'progress' ? {summary: m[2], percent: 40} : JSON.parse(m[2]);
      const tool = {ask: 'ask_coordinator', progress: 'report_progress', submit: 'submit_result'}[m[1]];
      const res = await mcpCall(srv, tool, args);
      await say(`mcp ${tool}: ${res.content?.[0]?.text || ''}`);
      return {stopReason: 'end_turn'};
    }
    if (/history\?/.test(text)) { await say(`prompts in this session: ${s.prompts.length}`); return {stopReason: 'end_turn'}; }
    await upd({sessionUpdate: 'plan', entries: [{content: 'Answer', priority: 'high', status: 'in_progress'}]});
    await upd({sessionUpdate: 'tool_call', toolCallId: 'e1', title: 'Edit notes.txt', kind: 'edit', status: 'completed',
      content: [{type: 'diff', path: s.cwd + '/notes.txt', oldText: 'a\n', newText: 'a\nb\n'}]});
    await upd({sessionUpdate: 'usage_update', used: 1200, size: 200000, cost: {amount: 0.01, currency: 'USD'}});
    await say('Echo: ');
    await say(text);
    return {stopReason: 'end_turn'};
  });

app.connect(ndJsonStream(Writable.toWeb(process.stdout), Readable.toWeb(process.stdin)));
process.stdin.on('end', () => process.exit(0));
