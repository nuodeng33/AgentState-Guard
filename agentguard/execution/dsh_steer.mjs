// DSH 0.2.2-rc.3. The verified ASG text profile mounts the official ACP
// implementation once. Steering never starts another prompt or wakes a driver.
import {createRequire} from 'node:module';
import {pathToFileURL} from 'node:url';
import {Readable,Writable} from 'node:stream';
import {dirname,join} from 'node:path';
const home=join(dirname(process.execPath),'resources','app.asar','dsh');
const installed=createRequire(join(home,'package.json'));
const load=specifier=>import(pathToFileURL(installed.resolve(specifier)).href);
const {runProfile}=await load('@deepseek-ai/dsh/profile-boot');
const acp=await load('@deepseek-ai/dsh-acp');
const {createUserMessage}=await load('@deepseek-ai/dsh-llm');
const {ndJsonStream}=await load('@agentclientprotocol/sdk');
const {loadLayeredEnv}=await load('@deepseek-ai/dsh-app-boot');

function attach(ctx) {
  const wire = ndJsonStream(Writable.toWeb(process.stdout), Readable.toWeb(process.stdin));
  const writer = wire.writable.getWriter();
  let agent, prompt, handshake;
  const send = frame => writer.write(frame);
  function notify(method, fields) {
    void send({jsonrpc: '2.0', method, params: {
      sessionId: prompt.sessionId, turnId: prompt.turnId, promptKey: prompt.key, ...fields,
    }}).catch(() => process.exit(1));
  }

  // A process owns one session. Never inherit parked input on reconnect.
  ctx.on('agent/created', ({agent: created}) => {
    if (agent || created.inbox.hasPending) throw new Error('Unresolved DSH inbox');
    agent = created;
  });
  ctx.on('agent/inbox/claimed', ({agent: source, message, turn}) => {
    if (!prompt || agent !== source || source.session.id !== prompt.sessionId ||
        !Number.isSafeInteger(turn) || turn < 1 || message.source.kind !== 'user') return;
    const turnId = 'dsh:' + turn;
    if (!prompt.turnId) {
      prompt.turnId = turnId;
      notify('_asg/turn', {});
    } else if (prompt.turnId === turnId && prompt.pending.has(message.id)) {
      const requestId = prompt.pending.get(message.id);
      prompt.pending.delete(message.id);
      notify('_asg/claimed', {requestId});
    }
  });
  ctx.on('session/event', (session, event) => {
    if (!prompt || agent?.session !== session || prompt.sessionId !== session.id ||
        prompt.turnId !== 'dsh:' + event.data?.turn) return;
    if (event.type === 'assistant/message') {
      prompt.lastAssistant = event.data.message.id;
      prompt.messages.set(prompt.lastAssistant, prompt.pending.size > 0);
    }
    if (event.type === 'turn/end') {
      prompt.closed = true;
      for (const id of prompt.pending.keys()) agent.inbox.remove(id);
    }
  });
  function matchesPrompt(params) {
    return prompt && !prompt.closed && agent?.status === 'running' &&
      agent.session.id === params?.sessionId && prompt.sessionId === params.sessionId &&
      !!prompt.turnId && prompt.turnId === params.expectedTurnId && prompt.key === params.promptKey;
  }
  function steer(params) {
    const {sessionId, expectedTurnId, text, requestId} = params;
    if (!matchesPrompt(params) || typeof requestId !== 'string' || prompt.seen.has(requestId) ||
        typeof text !== 'string' || !text.trim() || [...text].length > 4000) {
      return {outcome: 'rejected'};
    }
    const message = createUserMessage({content: [{type: 'text', text}], source: {kind: 'user'}});
    prompt.seen.add(requestId);
    prompt.pending.set(message.id, requestId);
    // ACP projects committed messages asynchronously. A prior step's message
    // might have committed before this injection but still be in transit.
    if (prompt.lastAssistant) prompt.messages.set(prompt.lastAssistant, true);
    // Same next-step inbox as steer(), with wakeup=false even on cancellation.
    agent.inject(message);
    if (!agent.inbox.nextStep.some(m => m.id === message.id)) throw new Error('Missing DSH receipt');
    return {outcome: 'injected', sessionId, turnId: expectedTurnId, requestId, promptKey: prompt.key};
  }
  const readable = wire.readable.pipeThrough(new TransformStream({
    transform(frame, controller) {
      const {id, method, params} = frame;
      if (method === '_asg/steer') {
        return send({jsonrpc: '2.0', id, result: steer(params)});
      }
      if (method === 'initialize') handshake = id;
      if (method === 'session/prompt') {
        const key = params._meta?.asgPrompt;
        if (!agent || agent.session.id !== params.sessionId || agent.status !== 'idle' ||
            agent.inbox.hasPending || prompt || !key) {
          return send({jsonrpc:'2.0', id, error:{code:-32602, message:'Unexpected DSH prompt'}});
        }
        prompt = {key, id, sessionId: params.sessionId, pending: new Map(), seen: new Set(), messages: new Map()};
      }
      if (method === 'session/cancel') {
        // The underlying ACP cancellation is session-wide. Only translate a
        // notification bound to the still-active prompt and native turn.
        if (id !== undefined || !matchesPrompt(params)) return;
        prompt.closed = true;
        controller.enqueue({jsonrpc: '2.0', method, params: {sessionId: prompt.sessionId}});
        return;
      }
      controller.enqueue(frame);
    }
  }));
  const writable = new WritableStream({
    write(frame) {
      if (handshake !== undefined && frame.id === handshake && frame.result) {
        frame.result._meta = {...frame.result._meta, asgSteering: 1};
        handshake = undefined;
      }
      if (frame.method === 'session/update') {
        if (!prompt || frame.params.sessionId !== prompt.sessionId) return;
        const {update} = frame.params;
        // Never forward private thought blocks, even to the Core event parser.
        if (update.sessionUpdate === 'agent_thought_chunk') return;
        // A delayed ACP projection from an earlier turn of this session must
        // never acquire the current prompt's identity.
        if (update.sessionUpdate === 'agent_message_chunk' && !prompt.messages.has(update.messageId)) return;
        frame.params.turnId = prompt.turnId;
        frame.params.promptKey = prompt.key;
        if (prompt.messages.get(update.messageId)) frame.params.asgDraft = true;
      }
      if (prompt && frame.id === prompt.id && !frame.method) {
        if (frame.result) frame.result._meta = {
          asgTurn: prompt.turnId, asgPrompt: prompt.key, unclaimed: prompt.pending.size,
        };
        prompt = undefined;
      }
      return send(frame);
    }
  });
  acp.apply(ctx, {provider: 'deepseek-account', model: 'deepseek-v4-flash', stream: {readable, writable}});
}

// The verified overlay disables the default stdio mount. Mount exactly the
// same ACP implementation once with a transport scoped to this child.
const {ctx} = await runProfile({
  environment: loadLayeredEnv('dsh'), profile:'acp', patchFiles: [process.argv[2]], args: [],
});
await ctx.plugin({name:'asg-acp', inject: [...acp.inject, 'acpAppStartup'], apply: attach});
