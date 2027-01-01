// Runs pr-review-sweep.js with the agents and the pr-review-check gate stubbed.
//
//   node --test claude/workflows/pr-review-sweep.test.mjs
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const source = readFileSync(new URL('./pr-review-sweep.js', import.meta.url), 'utf8').replace('export const meta =', 'const meta =')
const run = new Function('agent', 'parallel', 'pipeline', 'log', 'phase', 'args', 'budget', 'workflow', `return (async () => {\n${source}\n})()`)

// As the real pipeline(): each item runs through the stages in order, and a stage that throws
// or returns null drops the item to null without running the stages after it.
const pipeline = async (items, ...stages) => Promise.all(items.map(async (item, i) => {
  let v = item
  try {
    for (const [k, s] of stages.entries()) {
      v = await s(k === 0 ? item : v, item, i)
      if (v == null) return null
    }
    return v
  } catch {
    return null
  }
}))

const D = '/h/.claude/pr-review-sweep/runs/20261028-1300/ncu-ad-manager-3482'
const lane = (over = {}) => ({
  repo: 'ncu-ad-manager', n: 3482, url: 'https://github.com/newsuk/ncu-ad-manager/pull/3482', title: 'feat(SCB-1): x', author: 'chuan',
  draft: false, head: 'b'.repeat(40), base: 'main', key: 'SCB-1', ticket_type: 'Bug', mode: 'new', reason: 'review requested',
  size: { additions: 10, deletions: 2, files: 2 }, last_review: null, threads: [], dir: D, ...over,
})
const draft = (over = {}) => ({
  payload_path: `${D}/payload.json`, head_sha: 'b'.repeat(40), proposed_event: 'REQUEST_CHANGES', red: 1, yellow: 0, green: 0,
  tickets_read: ['SCB-1'], ac_results: [], edge_cases: [], replies: [], dropped_as_overlap: [], open_points_by_others: [], decisions_pending: [], summary: 's', ...over,
})
const coverage = { ran: true, reason: '', source_files: ['src/a.ts'], uncovered_lines: [], revert: { applies: true, failing_tests: [], caught: false }, mutations: [], gaps: [{ file: 'src/a.ts', line: 4, light: 'red', text: 't' }], worktree_removed: true }
const tight = { words_before: 80, words_after: 60, inventory_kept: 9, inventory_total: 9, imported: true, notes: '' }
const decision = (over = {}) => ({ action: 'post', final_event: 'REQUEST_CHANGES',
  blockers: [{trigger:'empty',path:'src/a.ts:4',effect:'throws',fix:'guard'}], edited: false, edits: [], keep_files: [`${D}/payload.json`], hold_reason: '', note: 'request changes, one 🔴', ...over })

async function runWith(lanes, answers, gates = [{ clean: true, findings: [] }]) {
  const calls = [], gateCalls = [], logs = []
  const agent = async (prompt, opts) => {
    const stage = opts.label.split(' ')[0]
    calls.push({ stage, prompt, opts })
    const defaults = {
      context: { tickets: ['SCB-1'], callers: ['app.ts:10'], decisions: [], missing: [] },
      independent: { checked: ['src/a.ts:4'], findings: [] },
      research: { status: 'decision', answer: 'the author disputes the guard comment', evidence: ['src/a.ts:4'],
        searches: ['repo: src/a.ts', 'consumers: caller', 'Jira: SCB-1', 'Confluence: spec', 'wiki: guide'] },
    }
    const a = Object.hasOwn(answers, stage) ? answers[stage] : defaults[stage]
    return typeof a === 'function' ? a(prompt, opts) : a
  }
  const workflow = async (ref, a) => {
    gateCalls.push(a)
    return gates[Math.min(gateCalls.length - 1, gates.length - 1)]
  }
  const result = await run(agent, tasks => Promise.all(tasks.map(fn => fn())), pipeline, m => logs.push(m), () => {}, { lanes }, null, workflow)
  return { result, calls, gateCalls, logs }
}

test('a new review runs every stage and returns the exact post command', async () => {
  const { result, calls, gateCalls } = await runWith([lane()], { coverage, draft: draft(), tighten: tight, decide: decision() })
  assert.deepEqual(calls.map(c => c.stage), ['coverage', 'independent', 'context', 'draft', 'tighten', 'decide'])
  assert.equal(gateCalls.length, 1)
  assert.deepEqual(gateCalls[0].files, [`${D}/payload.json`])
  assert.equal(result[0].action, 'post')
  assert.deepEqual(result[0].posts, [{ file: `${D}/payload.json`, command: `gh api repos/newsuk/ncu-ad-manager/pulls/3482/reviews --input ${D}/payload.json --jq '.html_url'` }])
  assert.match(calls[3].prompt, /"gaps":\[\{"file":"src\/a.ts"/)
})

test('replies that need no answer cost one agent and post nothing, and every judged comment is marked seen', async () => {
  const threads = [{ kind: 'review', reply_to: 10, comment_ids: [11, 12] }, { kind: 'issue', reply_to: 20, comment_ids: [20] }]
  const replies = [{ reply_to: 10, verdict: 'none', reason: 'done, and the head has it', file: '' }, { reply_to: 20, verdict: 'none', reason: 'thanks', file: '' }]
  const { result, calls, gateCalls } = await runWith([lane({ mode: 'replies', threads })], { draft: draft({ payload_path: '', proposed_event: 'NONE', replies }) })
  assert.deepEqual(calls.map(c => c.stage), ['draft'])
  assert.equal(gateCalls.length, 0)
  assert.equal(result[0].action, 'nothing')
  assert.deepEqual(result[0].seen, [11, 12, 20])
  assert.match(calls[0].prompt, /REPLIES ONLY/)
})

test('answers go to the thread they belong to: review threads to /replies, conversation comments to the issue', async () => {
  const threads = [{ kind: 'review', reply_to: 10, comment_ids: [11] }, { kind: 'issue', reply_to: 20, comment_ids: [20] }]
  const replies = [{ reply_to: 10, verdict: 'answer', reason: 'fix not at head', file: `${D}/reply-10.json` }, { reply_to: 20, verdict: 'answer', reason: 'question', file: `${D}/reply-20.json` }]
  const { result } = await runWith([lane({ mode: 'replies', threads })], {
    draft: draft({ payload_path: '', proposed_event: 'NONE', replies }), tighten: tight,
    decide: decision({ keep_files: [`${D}/reply-10.json`, `${D}/reply-20.json`] }),
  })
  assert.deepEqual(result[0].posts.map(p => p.command), [
    `gh api repos/newsuk/ncu-ad-manager/pulls/3482/comments/10/replies --input ${D}/reply-10.json --jq '.html_url'`,
    `gh api repos/newsuk/ncu-ad-manager/issues/3482/comments --input ${D}/reply-20.json --jq '.html_url'`,
  ])
})

test('a dispute is decided even with nothing drafted, so it can be held', async () => {
  const replies = [{ reply_to: 10, verdict: 'dispute-holds', reason: 'author says the guard is not needed', file: '' }]
  const { result, calls } = await runWith([lane({ mode: 'replies', threads: [{ kind: 'review', reply_to: 10, comment_ids: [11] }] })], {
    draft: draft({ payload_path: '', proposed_event: 'NONE', replies }),
    decide: decision({ action: 'hold', keep_files: [], hold_reason: 'the author disputes the guard comment' }),
  })
  assert.deepEqual(calls.map(c => c.stage), ['draft', 'research', 'decide'])
  assert.equal(result[0].action, 'hold')
  assert.deepEqual(result[0].posts, [])
  assert.deepEqual(result[0].seen, [11])
})

test('an edit by the decider is gated again, and an unclean receipt holds the PR', async () => {
  const { result, gateCalls } = await runWith([lane()], { coverage, draft: draft(), tighten: tight, decide: decision({ edited: true, edits: ['cut a 🔴'] }) },
    [{ clean: true, findings: [] }, { clean: false, findings: [{ kind: 'reference' }] }])
  assert.equal(gateCalls.length, 2)
  assert.equal(result[0].action, 'hold')
  assert.deepEqual(result[0].posts, [])
  assert.match(result[0].hold_reason, /receipt is not clean/)
})

test('a reply the gate deleted is dropped and what is kept is gated again before posting', async () => {
  const replies = [{ reply_to: 10, verdict: 'answer', reason: 'fix not at head', file: `${D}/reply-10.json` }]
  const { result, gateCalls } = await runWith([lane({ threads: [{ kind: 'review', reply_to: 10, comment_ids: [11] }] })],
    { coverage, draft: draft({ replies }), tighten: tight, decide: decision({ keep_files: [`${D}/payload.json`] }) },
    [{ clean: false, findings: [{ kind: 'not-reproduced' }] }, { clean: true, findings: [] }])
  assert.deepEqual(gateCalls.map(g => g.files), [[`${D}/payload.json`, `${D}/reply-10.json`], [`${D}/payload.json`]])
  assert.equal(result[0].action, 'post')
  assert.deepEqual(result[0].posts.map(p => p.file), [`${D}/payload.json`])
})

test('a post with no files left becomes nothing', async () => {
  const { result } = await runWith([lane()], { coverage, draft: draft(), tighten: tight, decide: decision({ keep_files: [] }) })
  assert.equal(result[0].action, 'nothing')
  assert.deepEqual(result[0].posts, [])
})

test('a failed stage holds the lane instead of dropping it', async () => {
  const { result } = await runWith([lane()], { coverage, draft: null })
  assert.equal(result[0].action, 'hold')
  assert.match(result[0].hold_reason, /a stage failed/)
})

test('a re-review measures only what moved since the last review', async () => {
  const last = { state: 'CHANGES_REQUESTED', commit_id: 'a'.repeat(40), submitted_at: '2026-10-20T10:00:00Z', url: 'u' }
  const { calls } = await runWith([lane({ mode: 'rereview', last_review: last })], { coverage, draft: draft(), tighten: tight, decide: decision() })
  assert.match(calls[0].prompt, new RegExp(`RE-REVIEW: first list the non-test source files whose own changes moved between ${'a'.repeat(40)}`))
  assert.match(calls[3].prompt, new RegExp(`compare/${'a'.repeat(40)}\\.\\.\\.${'b'.repeat(40)}`))
})

test('a re-review treats points he approved with as settled, so they never hold a re-approval', async () => {
  const last = { state: 'DISMISSED', dismissed_from: 'approved', commit_id: 'a'.repeat(40), submitted_at: '2026-10-29T10:11:18Z', url: 'u' }
  const { calls } = await runWith([lane({ mode: 'rereview', last_review: last })], { coverage, draft: draft({ proposed_event: 'APPROVE', red: 0 }), tighten: tight, decide: decision() })
  assert.match(calls[3].prompt, /A point Warren left open in a review where he approved .* is settled: he approved with it open\. Never put it in decisions_pending/)
  assert.match(calls[5].prompt, /A point Warren approved with open, or an earlier 🟡 of his that is still not done, is already settled: it is never a reason to hold/)
})

test('scope beyond the ticket is reviewed as code, never held for Warren', async () => {
  const { calls } = await runWith([lane()], { coverage, draft: draft({ proposed_event: 'APPROVE', red: 0 }), tighten: tight, decide: decision() })
  assert.match(calls[3].prompt, /Work beyond the ticket's scope is reviewed like the rest of the code\. It is never a decision for Warren: never put it in decisions_pending/)
  assert.doesNotMatch(calls[3].prompt, /a scope or product question/)
  assert.match(calls[5].prompt, /A PR that goes beyond its ticket's scope is never a reason to hold/)
  assert.doesNotMatch(calls[5].prompt, /product, scope or priority call/)
})

test('a PR for several tickets is reviewed against every one, and their must-finish-together links', async () => {
  const { calls } = await runWith([lane({ keys: ['SCB-1', 'SCB-2'] })], { coverage, draft: draft({tickets_read:['SCB-1','SCB-2']}), tighten: tight, decide: decision() })
  assert.match(calls[3].prompt, /TICKETS: SCB-1, SCB-2/)
  assert.match(calls[3].prompt, /rest\/api\/3\/issue\/SCB-1"/)
  assert.match(calls[3].prompt, /rest\/api\/3\/issue\/SCB-2"/)
  assert.match(calls[3].prompt, /"has to be finished together with"/)
})

test('no lanes, no agents', async () => {
  const { result, calls } = await runWith([], {})
  assert.deepEqual(result, [])
  assert.equal(calls.length, 0)
})

const research = { status: 'resolved', answer: 'The caller accepts both forms.', evidence: ['src/api.ts:9'],
  searches: ['repo: src/api.ts', 'consumers: caller', 'Jira: SCB-1', 'Confluence: contract', 'wiki: guide'] }
const common = { coverage, draft: draft(), tighten: tight, decide: decision() }

test('a blind pass precedes synthesis and supplies evidence without seeing drafts', async () => {
  const independent = { checked: ['src/a.ts:4'], findings: [{ trigger: 'expired', path: 'src/a.ts:4', effect: 'lost item', fix: 'retry' }] }
  const { calls } = await runWith([lane()], { ...common, independent })
  assert.doesNotMatch(calls[1].prompt, /lost item|payload\.json|gaps":/)
  assert.match(calls[3].prompt, /lost item/)
  assert.match(calls[3].prompt, /\/synthesise inline before drafting/)
  assert.match(calls[4].prompt, /\/tighten/)
  assert.match(calls[0].prompt, /pr-sweep-run\.py/)
  assert.doesNotMatch(calls[0].prompt, /ln -s|npx jest|npm ci/)
})

test('incomplete independent review, bad inventory, stale draft and unrelated files fail closed', async () => {
  for (const change of [{ independent: null }, { tighten: { ...tight, inventory_kept: 8 } },
    { draft: draft({ head_sha: 'a'.repeat(40) }) }, { decide: decision({ keep_files: ['/tmp/x'] }) }]) {
    const { result: [r] } = await runWith([lane()], { ...common, ...change })
    assert.deepEqual([r.action, r.retry, r.posts], ['hold', true, []])
  }
})

test('recheck a factual doubt against primary sources and revise without intervention', async () => {
  let round = 0
  const { result, calls } = await runWith([lane()], { ...common, research,
    draft: () => draft({ decisions_pending: round++ ? [] : ['what does the caller support?'] }) })
  assert.equal(result[0].action, 'post')
  assert.deepEqual(calls.map(x => x.stage), ['coverage','independent','context','draft','research','draft','tighten','decide'])
  assert.match(calls[5].prompt, /caller accepts both/)
  assert.match(calls[4].prompt, /Confluence/)
  assert.match(calls[4].prompt, /ncu-commercial-wiki/)
})

test('a decision needs evidence from all relevant sources, an outage gets a retry', async () => {
  for (const enquiry of [null, { ...research, searches: [] }, { ...research, status: 'unavailable' }]) {
    const { result: [r] } = await runWith([lane()], { ...common, research: enquiry, draft: draft({ decisions_pending: ['intent?'] }) })
    assert.deepEqual([r.retry, r.seen, r.posts], [true, [], []])
  }
  const { result: [r] } = await runWith([lane()], { ...common, research: { ...research, status: 'decision', answer: 'Choose A or B?' },
    draft: draft({ decisions_pending: ['intent?'] }) })
  assert.deepEqual([r.action, r.hold_reason, r.posts], ['hold', 'Choose A or B?', []])
})

test('a doubt first raised at the decision stage is researched too', async () => {
  let first = true
  const { result: [r] } = await runWith([lane()], { ...common, research,
    decide: () => { const d = first ? decision({action:'hold',hold_reason:'caller?'}) : decision(); first = false; return d } })
  assert.equal(r.action, 'post')
  assert.equal(r.research.status, 'resolved')
})

test('a skipped correction or failed recheck cannot produce a receipt', async () => {
  const js = readFileSync(new URL('./pr-review-check.js', import.meta.url), 'utf8').replace('export const meta =', 'const meta =')
  const gate = new Function('agent','args','phase','log', 'return (async()=>{'+js+'})()')
  const issue = { findings: [{ file: 'payload.json', kind: 'reference', quote: 'bad' }] }
  for (const [fix, recheck, clean] of [[null,null,false],[{applied:[],skipped:[{}]},null,false],
    [{applied:[{}],skipped:[]},issue,false],[{applied:[{}],skipped:[]},{findings:[]},true]]) {
    const answers = [issue, fix, recheck, { exit_code: 0, receipt_path: '/mock/receipts/check.json' }]
    const stages = []
    const r = await gate(async (_, opts) => { stages.push(opts.label); return answers.shift() },
      { repo: 'o/r', pr: 1, files: ['payload.json'], sweep: true }, () => {}, () => {})
    assert.equal(r.clean, clean)
    assert.equal(stages.includes('pr-check + receipt'), clean)
  }
})

test('a missing second ticket gets source research and cannot silently pass', async () => {
  const {result: [r], calls} = await runWith([lane({keys:['SCB-1','SCB-2']})],common)
  assert.equal(r.retry,true)
  assert.deepEqual(r.posts,[])
  assert.match(calls.find(x=>x.stage==='research').prompt,/Read missing Jira SCB-2/)
})

test('an approval cannot ignore an unresolved blocker, a change request needs evidence', async () => {
  for (const change of [
    {decide:decision({blockers:[]})},
    {decide:decision({final_event:'APPROVE'})},
    {draft:draft({open_points_by_others:['thread']}),decide:decision({final_event:'APPROVE',blockers:[]})},
    {draft:draft({ac_results:[{ac:'one',result:'not-met',where:'a:1'}]}),decide:decision({final_event:'APPROVE',blockers:[]})},
  ]) {
    const {result:[r]} = await runWith([lane()],{...common,...change})
    assert.equal(r.retry,true)
    assert.deepEqual(r.posts,[])
  }
})

test('an RFC uses build and facts instead of code agents and fails closed on a missing result', async () => {
  const wiki = lane({repo:'ncu-commercial-wiki',dir:D.replace('ncu-ad-manager','ncu-commercial-wiki')})
  const payload = wiki.dir + '/payload.json'
  const { calls, result:[r] } = await runWith([wiki],{...common, draft:draft({payload_path:payload}),
    decide:decision({keep_files:[payload]}), build:{ran:true},facts:{claims_checked:2}})
  assert.equal(r.action,'post')
  assert.deepEqual(calls.map(c=>c.stage),['build','facts','draft','tighten','decide'])
  assert.match(calls[2].prompt,/At most five inline/)
  const incomplete = await runWith([wiki],{...common,build:{ran:true},facts:null})
  assert.equal(incomplete.result[0].retry,true)
})

test('unsafe lane paths stop before any agents or shell commands', async () => {
  for (const change of [{ dir:D+'/../other' }, { base:'main; echo unsafe' }, { key:'SCB-1; echo' }]) {
    await assert.rejects(runWith([lane(change)], common), /invalid review lane/)
  }
})

test('three independent jobs overlap, drafting waits for all three and other PRs finish first', async () => {
  const started = []
  let release
  const pause = new Promise(resolve => { release = resolve })
  const slow = runWith([lane()], {
    ...common,
    coverage: async () => { started.push('coverage'); await pause; return coverage },
    independent: () => { started.push('independent'); return {checked:['x:1'],findings:[]} },
    context: () => { started.push('context'); return {tickets:['SCB-1'],callers:['checkout.ts:22'],decisions:[],missing:[]} },
    draft: prompt => { started.push('draft'); assert.match(prompt,/checkout.ts:22/); return draft() },
  })
  const dir = D.replace('3482','3483')
  const fast = await runWith([lane({n:3483,dir})], {
    ...common,draft:draft({payload_path:dir+'/payload.json'}),decide:decision({keep_files:[dir+'/payload.json']}),
  })
  assert.equal(fast.result[0].action,'post')
  assert.deepEqual(started,['coverage','independent','context'])
  release()
  const done = await slow
  assert.equal(done.result[0].action,'post')
  assert.deepEqual(started,['coverage','independent','context','draft'])
})

test('model and effort are explicit for every sweep role', async () => {
  const expected = {
    coverage:['sonnet','medium'], independent:['opus','high'], context:['sonnet','medium'],
    draft:['opus','high'], tighten:['opus','high'], decide:['opus','high'], research:['opus','high'],
    build:['sonnet','low'], facts:['opus','high'],
  }
  const code = await runWith([lane({ticket_type:'Story'})],{...common, draft:draft({decisions_pending:['intent?']})})
  const wiki = lane({repo:'ncu-commercial-wiki',dir:D.replace('ncu-ad-manager','ncu-commercial-wiki')})
  const docs = await runWith([wiki],{...common,build:{ran:true},facts:{claims_checked:1},draft:draft({payload_path:wiki.dir+'/payload.json'})})
  const seen = new Set()
  for (const {stage,opts} of [...code.calls,...docs.calls]) {
    assert.deepEqual([opts.model,opts.effort],expected[stage],stage)
    seen.add(stage)
  }
  assert.deepEqual(seen,new Set(Object.keys(expected)))
  const bug = await runWith([lane()],common)
  const {opts} = bug.calls.find(c=>c.stage==='coverage')
  assert.deepEqual([opts.model,opts.effort],['opus','high'])
})

test('sweep verification uses independent high effort checks around a bounded correction', async () => {
  const js = readFileSync(new URL('./pr-review-check.js', import.meta.url), 'utf8').replace('export const meta =', 'const meta =')
  const gate = new Function('agent','args','phase','log', 'return (async()=>{'+js+'})()')
  const stages = []
  const answers = [{ findings:[{file:'payload.json',kind:'reference'}] }, {applied:[{}],skipped:[]},
    {findings:[]}, {exit_code:0,receipt_path:'/mock/receipts/check.json'}]
  const result = await gate(async (_,opts)=>{ stages.push([opts.model,opts.effort]);return answers.shift() },
    {repo:'o/r',pr:1,files:['payload.json'],sweep:true},()=>{},()=>{})
  assert.equal(result.clean,true)
  assert.deepEqual(stages,[['opus','high'],['sonnet','medium'],['opus','high'],['sonnet','low']])
})

test('unavailable context worker falls back to primary research in draft', async () => {
  const {calls,result} = await runWith([lane()],{...common,context:null})
  assert.match(calls.find(c=>c.stage==='draft').prompt,/Confluence/)
  assert.equal(result[0].action,'post')
})

test('outstanding device QA does not hide a proven blocker or imply it passed', async () => {
  const ac_results = [{ ac: 'check on device', result: 'qa-pending', where: 'QA must check the old article on a phone' }]
  const { calls, result: [r] } = await runWith([lane()], { ...common, draft: draft({ ac_results }) })
  assert.equal(r.action, 'post')
  assert.equal(r.decision.final_event, 'REQUEST_CHANGES')
  assert.deepEqual(r.draft.ac_results, ac_results)
  assert.equal(calls.some(c => c.stage === 'research'), false)
  assert.match(calls.find(c => c.stage === 'draft').prompt, /never mark them passed/i)
  assert.match(calls.find(c => c.stage === 'decide').prompt, /Never wait for CI/)
})

test('routine QA neither blocks an evidenced approval nor excuses an unread delivered ticket', async () => {
  const ac_results = [{ ac: 'QA', result: 'qa-pending', where: 'visual check' }]
  const answers = { ...common, draft: draft({ proposed_event: 'APPROVE', red: 0, ac_results }),
    decide: decision({ final_event: 'APPROVE', blockers: [], test_exceptions: [
      {gap:0, reason:'tested', evidence:'src/a.test.ts:48 asserts the new slot is available at each breakpoint'}
    ] }) }
  const clean = await runWith([lane()], answers)
  assert.equal(clean.result[0].action, 'post')
  const missing = await runWith([lane({keys:['SCB-1','SCB-2']})], answers)
  assert.deepEqual(missing.result[0].posts, [])
  assert.match(missing.result[0].hold_reason, /SCB-2/)
})

test('an essential unknown, or a QA label without detail, requires research and a specific retry', async () => {
  for (const [result,where] of [['not-checkable','src/Consumer.ts'], ['qa-pending','']]) {
    const {calls, result:[r]} = await runWith([lane()], { ...common,
      draft: draft({ac_results:[{ac:'caller contract',result,where}]}),
      research:{...research,status:'unavailable',answer:'Missing repo at abc123\nneed contract'} })
    assert.deepEqual([r.action,r.retry,r.posts,r.seen], ['hold',true,[],[]])
    assert.match(r.hold_reason, /Missing repo at abc123 need contract/)
    assert.match(r.hold_reason, /caller contract/)
    assert.ok(calls.find(c => c.stage === 'research').prompt.includes(where))
  }
})

test('a late source failure keeps the specific reason and no commands', async () => {
  const { result:[r] } = await runWith([lane()], { ...common,
    decide: decision({action:'hold',hold_reason:'unknown consumer'}),
    research: {...research,status:'unavailable',answer:'Read client v3 contract'} })
  assert.match(r.hold_reason,/Read client v3 contract/)
  assert.deepEqual([r.retry,r.posts,r.seen],[true,[],[]])
})

test('reviewers check rollout evidence and remove speculative or redundant suggestions', async () => {
  const { calls, gateCalls } = await runWith([lane({retry_reason:'consumer <tag> ' + 'x'.repeat(1000)})], common)
  for (const stage of ['independent','draft','decide']) {
    const prompt = calls.find(c => c.stage === stage).prompt
    assert.match(prompt, /actual consumer and applicable release or targeting evidence/)
    assert.match(prompt, /Exclude requests to pin unrelated unchanged values/)
    assert.doesNotMatch(prompt, /<tag>|x{601}/)
  }
  assert.match(calls.find(c => c.stage === 'context').prompt, /consumer \\u003ctag\\u003e/)
  assert.match(gateCalls[0].notes, /unsupported concerns/)
  assert.match(calls.find(c => c.stage === 'draft').prompt, /silent approval/)
})

test('missing unit tests remain explicit from coverage through both verification passes', async () => {
  const { calls, gateCalls } = await runWith([lane()], {...common, decide:decision({edited:true})})
  for (const stage of ['coverage','draft','decide']) {
    const prompt = calls.find(c => c.stage === stage).prompt
    assert.match(prompt, /Add a unit test/)
    assert.match(prompt, /merely restating configuration/)
    assert.match(prompt, /expected assertion/)
  }
  assert.match(calls.find(c => c.stage === 'tighten').prompt, /Keep each unit test request explicit/)
  assert.equal(gateCalls.length, 2)
  for (const {notes} of gateCalls) {
    assert.match(notes, /confirmed missing unit test/)
    assert.match(notes, /"file":"src\/a.ts","line":4/)
  }
})

test('approval must account for each blocking unit test gap, including after a reviewer edit', async () => {
  const gaps = [...coverage.gaps, { file:'cfg/b.ts',line:15,light:'red',text:'new behaviour untested' }]
  const accepted = {gap:0,reason:'tested',evidence:'src/a.test.ts:28 asserts fallback'}
  const runApproval = async test_exceptions => (await runWith([lane()], {...common, coverage:{...coverage,gaps},
    decide:decision({edited:true,final_event:'APPROVE',blockers:[],test_exceptions})})).result[0]
  for (const exceptions of [[],[accepted],[accepted,accepted],
      [accepted,{gap:1,reason:'tested',evidence:'CI is green'}],
      [accepted,{gap:1,reason:'unchanged',evidence:'just configuration'}],
      [accepted,{gap:1,reason:'duplicate',evidence:'already asked'}]]) {
    const r=await runApproval(exceptions)
    assert.deepEqual([r.action,r.posts,r.retry],['hold',[],true])
    assert.match(r.hold_reason,/unit test gap/)
  }
  const r=await runApproval([accepted,{gap:1,reason:'unchanged',evidence:'cfg/b.ts:15 matches the base, only a comment changed'}])
  assert.equal(r.action,'post')
})

test('no test suggestion is required for a clean approval with no gaps', async () => {
  const {result:[r]}=await runWith([lane()],{...common,coverage:{...coverage,gaps:[]},
    draft:draft({red:0,proposed_event:'APPROVE'}), decide:decision({final_event:'APPROVE',blockers:[],test_exceptions:[]})})
  assert.equal(r.action,'post')
})

test('the review checks sibling failures against newly promised recovery', async () => {
  const { calls, gateCalls } = await runWith([lane({ticket_type:'Bug'})],common)
  assert.match(gateCalls[0].notes,/existing failure can defeat newly promised recovery/)
  for (const stage of ['independent','draft','decide']) {
    const prompt = calls.find(c=>c.stage===stage).prompt
    assert.match(prompt,/owner, concurrent handlers and error boundaries/)
    assert.match(prompt,/existing failure can defeat newly promised recovery/)
    assert.match(prompt,/specified fallback and recovery boundaries/)
  }
  assert.match(calls.find(c=>c.stage==='draft').prompt,/including its rejected candidates/)
  assert.match(calls.find(c=>c.stage==='draft').prompt,/both the obligation and the failure are unchanged/)
  assert.match(calls.find(c=>c.stage==='context').prompt,/arguments and timing at the call site/)
  assert.match(calls.find(c=>c.stage==='decide').prompt,/specific evidence disproves each blocker/)
  assert.match(gateCalls[0].notes,/Trace arguments and defaults/)
  assert.match(calls.find(c=>c.stage==='decide').prompt,/concurrent failure cannot cancel/)
})

test('verified missing unit tests survive synthesis and remain visible to the checker', async () => {
  const mutations=[{file:'src/a.ts',line:4,change:'allow an invalid key',caught:false,test:''},
    {file:'src/a.ts',line:5,change:'reject valid values',caught:true,test:'src/a.test.ts'}]
  const {gateCalls,calls} = await runWith([lane()],{...common,coverage:{...coverage,mutations}})
  for (const stage of ['coverage','draft','decide']) {
    assert.match(calls.find(c=>c.stage===stage).prompt,/including yellow cases/)
    assert.match(calls.find(c=>c.stage===stage).prompt,/each distinct input and expected result/)
  }
  assert.match(gateCalls[0].notes,/allow an invalid key/)
  assert.doesNotMatch(gateCalls[0].notes,/reject valid values/)
})

test('sweep check and recheck distinguish a new obligation from an unchanged line', async () => {
  const js = readFileSync(new URL('./pr-review-check.js', import.meta.url), 'utf8').replace('export const meta =', 'const meta =')
  const gate = new Function('agent','args','phase','log', 'return (async()=>{'+js+'})()')
  for (const sweep of [true,false]) {
    const prompts = []
    const answers = [{ findings:[{file:'payload.json',kind:'reference'}] }, {applied:[{}],skipped:[]},
      {findings:[]}, {exit_code:0,receipt_path:'/mock/receipts/check.json'}]
    await gate(async prompt=>{ prompts.push(prompt); return answers.shift() },
      {repo:'o/r',pr:1,files:['payload.json'],sweep},()=>{},()=>{})
    assert.equal(prompts.length,4)
    for (const prompt of [prompts[0],prompts[2]]) {
      if (sweep) {
        assert.match(prompt,/same obligation and failure already existed/)
        assert.match(prompt,/without moving or downgrading/)
        assert.doesNotMatch(prompt,/A line the pull request did not add or change/)
      } else {
        assert.match(prompt,/A line the pull request did not add or change/)
      }
    }
  }
})
