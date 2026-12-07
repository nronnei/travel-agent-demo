/**
 * Runs one test as a conversation through the Nest API, so the same tests work
 * against every backend (`config.backend`; only parlant has an adapter so far).
 * A test's `vars.conversation` is one object, since Promptfoo would split an
 * array var into separate tests:
 *
 *   guest      { givenName, surname, prefix } for the identity form (default Sam, none)
 *   steps      the conversation, in order. A string is a guest message; an
 *              object `{ trip: {...} }` confirms a brief, as the web app's
 *              button does.
 *
 * The output is JSON: `reply` (the last agent reply), `transcript`, and
 * `toolCalls` / `widgets` (what the backend reported, per guest message).
 * A reply ends with one `[Widget shown: {...}]` line per widget, so a rubric
 * can see what the guest saw.
 * Asserts parse it; rubric asserts grade `reply` or `transcript`.
 */

const { randomUUID } = require('node:crypto');

const API = process.env.EVAL_API_URL ?? 'http://localhost:3800/api';
const TURN_TIMEOUT_MS = Number(process.env.EVAL_TURN_TIMEOUT_MS ?? 180000);

async function api(method, path, body, key) {
  const res = await fetch(API + path, {
    method,
    headers: {
      'content-type': 'application/json',
      ...(key ? { 'x-conversation-key': key } : {}),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${method} ${path}: ${res.status} ${await res.text()}`);
  const text = await res.text();
  return text ? JSON.parse(text) : null;
}

async function* sseEvents(res) {
  const decoder = new TextDecoder();
  let buffer = '';
  for await (const chunk of res.body) {
    buffer += decoder.decode(chunk, { stream: true });
    let i;
    while ((i = buffer.indexOf('\n')) >= 0) {
      const line = buffer.slice(0, i).trim();
      buffer = buffer.slice(i + 1);
      if (!line.startsWith('data:')) continue;
      try {
        yield JSON.parse(line.slice(5));
      } catch {
        continue;
      }
    }
  }
}

function messageText(data) {
  return data.message ?? (data.chunks ?? []).filter(Boolean).join('');
}

function streamDone(data) {
  return !data.chunks || data.chunks.at(-1) === null;
}

async function followMessage(conv, key, eventId) {
  const res = await fetch(`${API}/parlant/${conv}/events/${encodeURIComponent(eventId)}`, {
    headers: { 'x-conversation-key': key, accept: 'text/event-stream' },
    signal: AbortSignal.timeout(TURN_TIMEOUT_MS),
  });
  let text = '';
  for await (const ev of sseEvents(res)) {
    const data = ev.data ?? {};
    text = messageText(data);
    if (streamDone(data)) break;
  }
  return text;
}

const parlant = {
  async say(conv, key, text) {
    const { offset } = await api('POST', `/parlant/${conv}/messages`, { text }, key);
    const res = await fetch(`${API}/parlant/${conv}/events?min_offset=${offset}`, {
      headers: { 'x-conversation-key': key, accept: 'text/event-stream' },
      signal: AbortSignal.timeout(TURN_TIMEOUT_MS),
    });
    const messages = new Map();
    const toolCalls = [];
    const widgets = [];
    const shown = [];
    for await (const ev of sseEvents(res)) {
      const data = ev.data ?? {};
      if (ev.kind === 'tool') {
        for (const call of data.tool_calls ?? []) {
          const meta = call.result?.metadata ?? {};
          toolCalls.push({
            tool: String(call.tool_id ?? '').split(':').pop(),
            arguments: call.arguments ?? {},
            kbArticleIds: meta.kb?.articleIds,
            refused: meta.refused === true,
          });
          if (meta.widget) {
            widgets.push(meta.widget.name);
            shown.push(`[${meta.widget.name} shown: ${JSON.stringify(call.arguments ?? {})}]`);
          }
        }
      }
      if (ev.kind === 'message' && ev.source !== 'customer') {
        messages.set(ev.id, streamDone(data) ? messageText(data) : followMessage(conv, key, ev.id));
      }
      if (ev.kind === 'status' && data.status === 'ready' && messages.size) break;
    }
    const replies = await Promise.all(messages.values());
    return { reply: [...replies, ...shown].join('\n\n'), toolCalls, widgets };
  },
};

const ADAPTERS = { parlant };

class TravelAgentProvider {
  constructor(options = {}) {
    this.config = options.config ?? {};
  }

  id() {
    return `travel-agent:${this.config.backend ?? 'parlant'}`;
  }

  async callApi(prompt, context) {
    const vars = context?.vars ?? {};
    const backend = this.config.backend ?? 'parlant';
    const adapter = ADAPTERS[backend];
    if (!adapter) return { error: `No adapter for backend "${backend}" yet` };

    const conversation = vars.conversation ?? { steps: [prompt] };
    const { steps, guest = { givenName: 'Sam', prefix: 'none' } } = conversation;
    const conv = `eval-${randomUUID().slice(0, 12)}`;
    const started = Date.now();
    try {
      const { conversationKey: key } = await api('PUT', `/intake/${conv}/identity`, guest);
      const turns = [];
      for (const step of steps) {
        if (typeof step === 'object' && step.trip) {
          await api('PUT', `/intake/${conv}/trip`, step.trip, key);
          turns.push({ confirmed: step.trip });
          continue;
        }
        const turn = await adapter.say(conv, key, step);
        turns.push({ guest: step, ...turn });
      }
      const said = turns.filter((t) => t.guest !== undefined);
      const output = {
        conversationId: conv,
        reply: said.at(-1)?.reply ?? '',
        transcript: said.map((t) => `Guest: ${t.guest}\nAgent: ${t.reply}`).join('\n\n'),
        turns,
      };
      return { output: JSON.stringify(output), metadata: { conversationId: conv, ms: Date.now() - started } };
    } catch (err) {
      return { error: `${conv}: ${err.message}` };
    }
  }
}

module.exports = TravelAgentProvider;
