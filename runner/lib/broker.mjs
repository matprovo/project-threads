// ApprovalBroker: every `session/request_permission` from an engine goes through here.
//
// Two layers, as the spec asks: the engine's own rules (Claude Code `disallowedTools`, mode "default")
// AND this broker, which reads the command itself. Policies:
//   never  -> refused at once, never shown as a choice (a worker never merges: gh pr merge)
//   gate   -> always asks the person, "Allow once" or "Deny" only (no "always"): git push, SSH, SQL
//             mutations, deploys, service restarts, releases
//   allow  -> allowed at once: closed list of safe local commands (allow.mjs), read or local git, inside
//             the thread's folder ; never for a read-only thread
//   ask    -> asks the person: Allow once / Always for this thread / Deny ; allowed at once when the
//             thread runs at the "full" level (Complet)
// No answer within the timeout = deny. Every request and decision is logged (who, when, what).
import crypto from 'node:crypto';
import {allowRule} from './allow.mjs';
import {inputSummary, redact} from './normalize.mjs';

export const DEFAULT_TIMEOUT_MS = 15 * 60 * 1000;

const NEVER = [
  ['merge', /\bgh\s+pr\s+merge\b/i],
  ['merge', /\bgh\s+api\b[^\n]*\/merge\b/i],
];
const GATE = [
  ['git_push', /\bgit\b[^\n|;&]*\bpush\b/i],
  ['ssh', /(^|[\s;&|(])(ssh|scp|sftp)\s/i],
  ['ssh', /\brsync\b[^\n]*\s[\w.-]+@?[\w.-]+:/i],
  ['sql_mutation', /\b(psql|mysql|mariadb|sqlite3|sqlcmd|clickhouse-client|mongosh?)\b[^\n]*\b(insert|update|delete|drop|alter|truncate|create|grant|revoke)\b/i],
  ['sql_mutation', /\b(insert\s+into|update\s+\w+\s+set|delete\s+from|drop\s+(table|database|schema)|alter\s+table|truncate\s+table)\b/i],
  ['deploy', /\b(kubectl\s+(apply|delete|rollout|scale|patch)|helm\s+(install|upgrade|uninstall)|terraform\s+(apply|destroy)|pulumi\s+up|fly(ctl)?\s+deploy|vercel\b[^\n]*--prod|railway\s+up|netlify\s+deploy|serverless\s+deploy|cdk\s+deploy|docker\s+push|ansible-playbook)\b/i],
  ['deploy', /\bsystemctl\b[^\n]*\b(restart|stop|start|reload|enable|disable)\b/i],
  ['release', /\bgh\s+release\s+(create|upload|edit|delete)\b|\bgit\s+tag\b[^\n]*\b(-d|--delete)?\b[^\n]*&&\s*git\s+push/i],
  ['release', /\bnpm\s+publish\b|\btwine\s+upload\b|\bcargo\s+publish\b/i],
];

/** The command / input text a policy is matched against (title + raw input, never the output). */
export function requestText(toolCall) {
  const raw = toolCall?.rawInput;
  const parts = [toolCall?.title || ''];
  if (raw && typeof raw === 'object') {
    for (const k of ['command', 'cmd', 'script', 'query', 'sql']) if (typeof raw[k] === 'string') parts.push(raw[k]);
    if (Array.isArray(raw.command)) parts.push(raw.command.join(' '));
  } else if (typeof raw === 'string') parts.push(raw);
  return parts.join('\n');
}

export function classify(toolCall, cwd) {
  const text = requestText(toolCall);
  for (const [rule, re] of NEVER) if (re.test(text)) return {policy: 'never', rule};
  for (const [rule, re] of GATE) if (re.test(text)) return {policy: 'gate', rule};
  const rule = allowRule(toolCall, cwd);
  return rule ? {policy: 'allow', rule} : {policy: 'ask', rule: null};
}

const KIND_OF = {allow_once: 'allow_once', allow_always: 'allow_always', deny: 'reject_once'};

function pick(options, kind) {
  const o = (options || []).find(x => x?.kind === kind);
  if (o) return o.optionId;
  if (kind === 'reject_once') return (options || []).find(x => x?.kind === 'reject_always')?.optionId || null;
  return null;
}

export class ApprovalBroker {
  constructor({store, timeoutMs = DEFAULT_TIMEOUT_MS, log = () => {}}) {
    this.store = store;
    this.timeoutMs = timeoutMs;
    this.log = log;
    this.pending = new Map();      // request_id -> {resolve, timer, runId, options, policy, logId}
  }

  /**
   * Handle one session/request_permission. `ctx` = {runId, thread, cwd, permission, emit(kind, data), setState(state)}.
   * Resolves with the ACP RequestPermissionResponse.
   */
  request(params, ctx) {
    const toolCall = params?.toolCall || {};
    const options = Array.isArray(params?.options) ? params.options : [];
    const once = pick(options, 'allow_once');
    const {policy, rule} = classify(toolCall, once && ctx.permission !== 'read-only' ? ctx.cwd : null);
    const requestId = 'p-' + crypto.randomBytes(6).toString('hex');
    const tool = redact(toolCall.title || toolCall.kind || 'tool', 300);
    const input = inputSummary(toolCall.rawInput);
    const logId = this.store.logApproval({run_id: ctx.runId, thread: ctx.thread, request_id: requestId, tool,
      input_json: redact(toolCall.rawInput ?? null, 4000), policy_hit: rule ? `${policy}:${rule}` : policy});

    if (policy === 'never') {
      const optionId = pick(options, 'reject_once');
      this.store.decideApproval(logId, 'deny', 'policy');
      ctx.emit('permission.resolved', {request_id: requestId, tool, input, decision: 'deny', by: 'policy', rule});
      this.log(`approval ${requestId} refused by policy (${rule}): ${input || tool}`);
      return Promise.resolve({outcome: optionId ? {outcome: 'selected', optionId} : {outcome: 'cancelled'}});
    }

    // "Complet" (permission full, chosen in Settings ▸ Engines or for the project): nobody is asked for
    // an ordinary request ("ask"). Push, SSH, SQL mutations, deploys, restarts and releases ("gate") still
    // go to the person, merge stays refused. Answered here, at once, even when several tools ask together.
    if (policy === 'allow' || (policy === 'ask' && ctx.permission === 'full' && once)) {
      const why = policy === 'allow' ? `allow:${rule}` : 'full';
      this.store.decideApproval(logId, 'allow_once', 'policy');
      ctx.emit('permission.resolved', {request_id: requestId, tool, input, decision: 'allow_once', by: 'policy', rule: why});
      this.log(`approval ${requestId} allowed by policy (${why}): ${input || tool}`);
      return Promise.resolve({outcome: {outcome: 'selected', optionId: once}});
    }

    const shown = options
      .filter(o => policy !== 'gate' || o.kind !== 'allow_always')
      .map(o => ({id: o.optionId, kind: o.kind, name: redact(o.name || o.kind, 80)}));
    const choices = ['allow_once', ...(policy === 'ask' && pick(options, 'allow_always') ? ['allow_always'] : []), 'deny'];
    ctx.emit('permission.request', {request_id: requestId, tool, kind: toolCall.kind || null, input, options: shown, choices, policy, rule,
      timeout_s: Math.round(this.timeoutMs / 1000)});
    ctx.setState('waiting_approval');

    return new Promise(resolve => {
      const finish = (decision, by) => {
        const p = this.pending.get(requestId);
        if (!p) return false;
        if (decision === 'allow_always' && by === 'person' && ticket.scope) {
          if (!ticket.scope.current()) return false;
          this.store.allow(ctx.thread, ticket.scope.rule);
        }
        this.pending.delete(requestId);
        clearTimeout(p.timer);
        this.store.decideApproval(logId, decision, by);
        ctx.emit('permission.resolved', {request_id: requestId, tool, input, decision, by});
        if (![...this.pending.values()].some(x => x.runId === ctx.runId)) ctx.setState('running');
        if (decision === 'cancelled') return resolve({outcome: {outcome: 'cancelled'}}), true;
        const optionId = pick(options, decision === 'allow_always' && ticket.scope ? 'allow_once' : KIND_OF[decision] || 'reject_once');
        resolve({outcome: optionId ? {outcome: 'selected', optionId} : {outcome: 'cancelled'}});
        return true;
      };
      const timer = setTimeout(() => finish('timeout', 'timeout'), this.timeoutMs);
      timer.unref?.();
      const ticket = {finish, timer, runId: ctx.runId, policy, choices};
      this.pending.set(requestId, ticket);
      if (policy !== 'ask' || !ctx.consult || this.pendingFor(ctx.runId).length !== 1) return;
      let review;
      const pending = () => this.pending.get(requestId) === ticket && this.pendingFor(ctx.runId).length === 1;
      pending.rule = (rule, family, current) => {
        if (!choices.includes('allow_always') || !pending()) return false;
        ticket.scope = {rule, current};
        ctx.emit('permission.scope', {request_id: requestId, family});
        return this.store.isAllowed(ctx.thread, rule);
      };
      try { review = ctx.consult(requestId, pending); } catch { return; }
      if (!review) return;
      ctx.emit('permission.consulting', {request_id: requestId});
      Promise.resolve(review).catch(() => false).then(ok => {
        if (this.pending.get(requestId) !== ticket) return; // person, timeout or cancellation won
        const reviewer = ok === true ? 'coordinator' : ok;
        if (reviewer === 'mobile_deny') finish('deny', 'mobile');
        else if (['policy','coordinator','escalation','mobile'].includes(reviewer) && this.pendingFor(ctx.runId).length === 1)
          finish('allow_once', reviewer);
        else ctx.emit('permission.human', {request_id: requestId});
      });
    });
  }

  /** The person's answer from the thread chat. `decision` in allow_once | allow_always | deny. */
  decide(requestId, decision) {
    const p = this.pending.get(requestId);
    if (!p) return {ok: false, error: 'unknown_or_answered'};
    if (!p.choices.includes(decision)) return {ok: false, error: 'not_offered'};
    if (!p.finish(decision, 'person')) return {ok:false,error:'approval_scope_changed'};
    return {ok: true};
  }

  /** A turn ends (cancel, crash): its open questions are answered "cancelled". */
  dropRun(runId) {
    for (const p of [...this.pending.values()]) if (p.runId === runId) p.finish('cancelled', 'runner');
  }

  pendingFor(runId) {
    return [...this.pending.entries()].filter(([, p]) => p.runId === runId).map(([id]) => id);
  }
}
