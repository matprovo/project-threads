// ACP `session/update` notifications -> Project Threads normalized events.
//
// The thread chat is ALWAYS drawn from these events (runs/<rid>.events.jsonl), never from an engine's
// own transcript format. Field names follow @agentclientprotocol/sdk 2.15.0, protocol v1 (types.gen.d.ts).
//
// Event kinds written by the runner (a superset of scripts/pt_harness.py EVENT_KINDS):
//   user.message      {text, from, steer?}         a message the person or the coordinator sent (steer: joined the running turn)
//   message.delta     {text}                       agent text (coalesced by the store)
//   thought.delta     {text}                       agent reasoning text (coalesced, shown folded)
//   tool              {id, title, kind, status, input?, diffs?, output?}
//   plan              {entries: [{content, status, priority}]}
//   mode              {mode, forced?}
//   usage             {used, size, cost?}
//   permission.request  {request_id, tool, title, kind, input, options, policy, rule}
//   permission.resolved {request_id, decision, by}
//   progress          {summary, percent?}          MCP report_progress
//   question          {question}                   MCP ask_coordinator
//   result.submitted  {result}                     MCP submit_result
//   status            {state, detail?}
//   turn.completed    {stop_reason, result}
//   error             {message, category, retryable}

export const TEXT_MAX = 4000;
export const DIFF_MAX = 6000;

const SECRET_PATTERNS = [
  /sk-ant-[A-Za-z0-9_-]{8,}/g, /sk-[A-Za-z0-9_-]{20,}/g, /gh[pousr]_[A-Za-z0-9]{20,}/g, /github_pat_[A-Za-z0-9_]{20,}/g,
  /AIza[0-9A-Za-z_-]{20,}/g, /xox[abposr]-[A-Za-z0-9-]{10,}/g, /bearer\s+[A-Za-z0-9._~+/=-]{16,}/gi,
  /eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}/g,
];

/** Same masking as scripts/pt_harness.py redact(): known token shapes, then a length cap. */
export function redact(text, limit = TEXT_MAX) {
  let s = typeof text === 'string' ? text : (text == null ? '' : JSON.stringify(text));
  for (const re of SECRET_PATTERNS) s = s.replace(re, '[redacted]');
  return s.length > limit ? s.slice(0, limit) + '…' : s;
}

function blockText(block) {
  if (!block || typeof block !== 'object') return '';
  if (block.type === 'text') return block.text || '';
  if (block.type === 'resource_link') return `[${block.name || block.uri || 'resource'}]`;
  if (block.type === 'resource') return block.resource?.text ? block.resource.text : `[${block.resource?.uri || 'resource'}]`;
  if (block.type === 'image') return '[image]';
  return '';
}

/** Short, human-readable summary of a tool input (command line, path, query). */
export function inputSummary(raw) {
  if (raw == null) return '';
  if (typeof raw === 'string') return redact(raw, 600);
  if (typeof raw !== 'object') return redact(String(raw), 600);
  for (const k of ['command', 'cmd', 'file_path', 'path', 'url', 'query', 'pattern']) {
    const v = raw[k];
    if (typeof v === 'string' && v) return redact(v, 600);
    if (Array.isArray(v) && v.every(x => typeof x === 'string')) return redact(v.join(' '), 600);
  }
  return redact(raw, 600);
}

function toolContent(content) {
  const diffs = [], texts = [];
  for (const c of Array.isArray(content) ? content : []) {
    if (c?.type === 'diff') {
      const oldText = typeof c.oldText === 'string' ? c.oldText : '';
      const newText = typeof c.newText === 'string' ? c.newText : '';
      diffs.push({path: String(c.path || ''), old: redact(oldText, DIFF_MAX), new: redact(newText, DIFF_MAX),
        added: newText ? newText.split('\n').length : 0, removed: oldText ? oldText.split('\n').length : 0});
    } else if (c?.type === 'content') {
      const t = blockText(c.content);
      if (t) texts.push(t);
    } else if (c?.type === 'terminal') {
      texts.push(`[terminal ${c.terminalId || ''}]`);
    }
  }
  return {diffs, output: texts.length ? redact(texts.join('\n'), 2000) : undefined};
}

function tool(u) {
  const {diffs, output} = toolContent(u.content);
  const ev = {id: String(u.toolCallId || '')};
  if (u.title) ev.title = redact(u.title, 300);
  if (u.kind) ev.kind = u.kind;
  if (u.status) ev.status = u.status;
  if (u.rawInput !== undefined) ev.input = inputSummary(u.rawInput);
  if (diffs.length) ev.diffs = diffs.slice(0, 10);
  if (output) ev.output = output;
  if (Array.isArray(u.locations) && u.locations.length) ev.paths = u.locations.slice(0, 10).map(l => String(l.path || '')).filter(Boolean);
  return ev;
}

/** One session/update -> zero or more [kind, data] events. `replay` updates (session/load) are dropped. */
export function normalizeUpdate(update) {
  if (!update || typeof update !== 'object') return [];
  switch (update.sessionUpdate) {
    case 'agent_message_chunk': {
      const t = blockText(update.content);
      return t ? [['message.delta', {text: t}]] : [];
    }
    case 'agent_thought_chunk': {
      const t = blockText(update.content);
      return t ? [['thought.delta', {text: t}]] : [];
    }
    case 'tool_call':
    case 'tool_call_update':
      return [['tool', tool(update)]];
    case 'plan':
      return [['plan', {entries: (update.entries || []).slice(0, 30).map(e => ({content: redact(e.content, 300), status: e.status, priority: e.priority}))}]];
    case 'current_mode_update':
      return [['mode', {mode: String(update.currentModeId || '')}]];
    case 'usage_update': {
      const d = {used: update.used, size: update.size};
      if (update.cost && typeof update.cost.amount === 'number') d.cost = {amount: update.cost.amount, currency: update.cost.currency};
      return [['usage', d]];
    }
    case 'notice':
      return [['status', {state: 'notice', detail: redact(update.message || update.text || '', 600)}]];
    default:
      return [];          // user_message_chunk (we log our own), commands, config, titles, subagents…
  }
}
