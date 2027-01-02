#!/usr/bin/env node
// MCP server "project-threads" (stdio), injected by the runner into each thread's session/new
// `mcpServers`. It gives the worker three tools that talk back to its thread and to the coordinator:
//   report_progress(summary, percent?)  -> status visible in the thread chat and to the coordinator
//   ask_coordinator(question)           -> thread goes to "waiting for an answer"; the coordinator (and the
//                                          person) see the question; the answer arrives as a new message
//   submit_result(summary, files_changed?, tests_run?, risks?, open_questions?) -> structured deliverable
// It holds no state: each call is relayed to the runner over its Unix socket with the per-thread token
// (PT_MCP_TOKEN) the runner generated; the runner checks it and writes the event in the thread journal.
// A worker cannot reach another thread, nor delegate: there is no such tool.
import fs from 'node:fs';
import http from 'node:http';
import {fileURLToPath} from 'node:url';

const SOCK = process.env.PT_RUNNER_SOCK || '';
const TOKEN = process.env.PT_MCP_TOKEN || '';
const SERVER_INFO = {name: 'project-threads', version: '0.10.0'};

export const TOOLS = [
  {name: 'report_progress', description: 'Report what you are doing now (one sentence) and, if you know it, how far along you are. Shown to the person and to the project coordinator.',
    inputSchema: {type: 'object', properties: {summary: {type: 'string', maxLength: 500}, percent: {type: 'number', minimum: 0, maximum: 100}}, required: ['summary']}},
  {name: 'ask_coordinator', description: 'Ask the project coordinator a question you cannot answer yourself (a decision, missing information). Then end your turn: the answer arrives as your next message.',
    inputSchema: {type: 'object', properties: {question: {type: 'string', maxLength: 2000}}, required: ['question']}},
  {name: 'submit_result', description: 'Hand in your final deliverable for this thread. Call it once, at the end.',
    inputSchema: {type: 'object', properties: {
      summary: {type: 'string', maxLength: 4000},
      files_changed: {type: 'array', items: {type: 'string'}, maxItems: 200},
      tests_run: {type: 'array', items: {type: 'string'}, maxItems: 50},
      risks: {type: 'array', items: {type: 'string'}, maxItems: 30},
      open_questions: {type: 'array', items: {type: 'string'}, maxItems: 30}}, required: ['summary']}},
];

function relay(tool, args) {
  return new Promise((resolve, reject) => {
    const body = JSON.stringify({token: TOKEN, tool, args});
    const req = http.request({socketPath: SOCK, path: '/mcp', method: 'POST',
      headers: {'content-type': 'application/json', 'content-length': Buffer.byteLength(body)}}, res => {
      let data = '';
      res.on('data', c => { data += c; });
      res.on('end', () => {
        let j = {};
        try { j = JSON.parse(data); } catch {}
        res.statusCode === 200 ? resolve(j) : reject(new Error(j.error || `runner answered ${res.statusCode}`));
      });
    });
    req.on('error', reject);
    req.setTimeout(15000, () => req.destroy(new Error('runner timeout')));
    req.end(body);
  });
}

async function handle(m) {
  switch (m.method) {
    case 'initialize':
      return {protocolVersion: m.params?.protocolVersion || '2025-06-18', capabilities: {tools: {}}, serverInfo: SERVER_INFO};
    case 'ping':
      return {};
    case 'tools/list':
      return {tools: TOOLS};
    case 'tools/call': {
      const name = m.params?.name;
      if (!TOOLS.some(t => t.name === name)) throw Object.assign(new Error(`unknown tool ${name}`), {code: -32602});
      try {
        const r = await relay(name, m.params?.arguments || {});
        return {content: [{type: 'text', text: r.message || 'ok'}]};
      } catch (e) {
        return {content: [{type: 'text', text: `project-threads: ${e.message}`}], isError: true};
      }
    }
    default:
      throw Object.assign(new Error(`method not found: ${m.method}`), {code: -32601});
  }
}

function main() {
  let buf = '';
  const out = m => process.stdout.write(JSON.stringify(m) + '\n');
  process.stdin.on('data', chunk => {
    buf += chunk;
    let i;
    while ((i = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, i).trim(); buf = buf.slice(i + 1);
      if (!line) continue;
      let m;
      try { m = JSON.parse(line); } catch { out({jsonrpc: '2.0', id: null, error: {code: -32700, message: 'parse error'}}); continue; }
      if (m.id === undefined || m.id === null) continue;          // notifications (initialized, cancelled…)
      handle(m).then(result => out({jsonrpc: '2.0', id: m.id, result}),
        e => out({jsonrpc: '2.0', id: m.id, error: {code: e.code || -32603, message: e.message}}));
    }
  });
  process.stdin.on('end', () => process.exit(0));
}

const self = fileURLToPath(import.meta.url);
let entry = '';
try { entry = process.argv[1] ? fs.realpathSync(process.argv[1]) : ''; } catch {}
if (entry === self) main();
