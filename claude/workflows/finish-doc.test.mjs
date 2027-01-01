// Runs finish-doc.js with the two child workflows stubbed.
//
//   node --test claude/workflows/finish-doc.test.mjs
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const parallel = tasks => Promise.all(tasks.map(fn => fn()))
const source = readFileSync(new URL('./finish-doc.js', import.meta.url), 'utf8').replace('export const meta =', 'const meta =')
const run = new Function('agent', 'parallel', 'pipeline', 'log', 'phase', 'args', 'budget', 'workflow', `return (async () => {\n${source}\n})()`)

const baseline = { clean: true, reasons: [], original: '/h/.claude/edit-doc/finish-A/original.md',
  baseSha: 'a'.repeat(64), sha: 'b'.repeat(64), blog: false, lintCount: 0, blockers: [] }
const question = { ref: 'O3', location: 'Objective 9', question: 'What does NDAP stand for?', searched: ['rag: nothing'] }
const choice = { ...question, kind: 'scope', question: 'Include the pilot?', recommendation: 'Keep the agreed scope.' }
const author = { id: 'Q1', action: 'author', reason: 'Only the author can commit to the additional scope. It changes the work promised.' }
const critiqueOk = { ...baseline, prose:{before:1500,after:1200}, words: { before: 2045, after: 2001 }, objections: 4, dropped: [], applied: [{ ref: 'O1' }], reverted: [],
  questions: [], tests: ['What is the goal?','What are the limits?'], reader: 'maintainer', evidence: ['plan:7'] }
const proof = Object.fromEntries(['whole','sources','meaning','synthesis','reader','links','mechanical','technical','style','questions','build','render','structure','voice','language','parity'].map(g => [g,g+' evidence']))
const editOk = { ...baseline, replacements:[], words: { before: 2045, after: 2001 }, verified: true, proof, dispositions: [], exceptions: [], rulings: [], findings: [] }

async function runWith(answers, args = { target: '/tmp/plan.md' }) {
  const calls = [], logs = []
  const workflow = async (ref, a) => {
    const name = ref.scriptPath.split('/').pop().replace('.js', '')
    calls.push({ name, args: a })
    const r = answers[name]
    return typeof r === 'function' ? r(a) : r
  }
  const result = await run(() => { throw new Error('no agents here') }, null, null, m => logs.push(m), () => {}, args, null, workflow)
  return { result, calls, logs }
}

test('critique runs first, then edit-doc, and the report carries both', async () => {
  const { result, calls } = await runWith({ critique: critiqueOk, 'edit-doc': editOk })
  assert.deepEqual(calls.map(c => c.name), ['critique', 'edit-doc'])
  assert.equal(result.clean, true)
  assert.deepEqual(result.words, { before: 2045, afterCritique: 2001, after: 2001 })
  assert.deepEqual(result.originals, { critique: critiqueOk.original, editDoc: editOk.original })
  assert.equal(result.critique.questions.length, 0)
  assert.equal(result.status, 'READY TO LOCK')
})

test('each child gets its own args and model overrides, and the judge\'s questions reach review separately from decisions', async () => {
  const { calls } = await runWith({ critique: { ...critiqueOk, questions: [choice] }, 'edit-doc': { ...editOk, dispositions:[author] } },
    { target: '/tmp/plan.md', surface: 'other', reader: 'HR', sources: ['/s'], related: ['/r'], repo: '/repo', decisions: ['Objective 9 stays.'], notes: 'n', mode: 'senior', lenses: 1, models: { critique: { judge: 'sonnet' }, editDoc: { edit: 'sonnet' } } })
  const [c, e] = calls
  assert.deepEqual(c.args, { target: '/tmp/plan.md', surface: 'other', reader: 'HR', sources: ['/s'], related: ['/r'], repo: '/repo', decisions: ['Objective 9 stays.'], notes: 'n', mode: 'senior', finish: { round: 1, previous: undefined, repairs: [] }, lenses: 1, models: { judge: 'sonnet' }, efforts: undefined })
  assert.equal(e.args.target, '/tmp/plan.md')
  assert.equal(e.args.mode, 'senior')
  assert.equal(e.args.reader, undefined)
  assert.equal(e.args.synthesisReader, 'HR')
  assert.deepEqual(e.args.models, { edit: 'sonnet' })
  assert.deepEqual(e.args.decisions, ['Objective 9 stays.'])
  assert.deepEqual(e.args.finish.candidate.questions, [choice])
})

test('the editor synthesises for the same reader the critique inferred from the surface', async () => {
  const reader = 'a maintainer deciding whether to adopt the change'
  const { calls } = await runWith({ critique: { ...critiqueOk, reader }, 'edit-doc': editOk })
  assert.equal(calls[1].args.synthesisReader, reader)
  const fallback = await runWith({ critique: critiqueOk, 'edit-doc': editOk })
  assert.ok(fallback.calls[1].args.synthesisReader.length > 0)
})

test('a critique that is not clean stops the run before edit-doc', async () => {
  const { result, calls } = await runWith({ critique: { ...critiqueOk, clean: false, reasons: ['1 edits neither confirmed nor reverted (O1)'] }, 'edit-doc': editOk })
  assert.deepEqual(calls.map(c => c.name), ['critique'])
  assert.equal(result.clean, false)
  assert.equal(result.stage, 'critique')
  assert.match(result.reason, /copy edit did not run: 1 edits neither confirmed/)
})

test('an edit-doc that is not clean makes the whole run not clean, with its reasons', async () => {
  const { result } = await runWith({ critique: critiqueOk, 'edit-doc': { ...editOk, clean: false, reasons: ['2 unresolved'] } })
  assert.equal(result.clean, false)
  assert.deepEqual(result.reasons, ['2 unresolved'])
})

test('a child that returns nothing is reported, not thrown', async () => {
  const { result } = await runWith({ critique: null, 'edit-doc': editOk })
  assert.equal(result.clean, false)
  assert.match(result.reason, /critique workflow returned nothing/)
})

test('a missing target is refused', async () => {
  await assert.rejects(runWith({ critique: critiqueOk, 'edit-doc': editOk }, {}), /args\.target/)
})

test('investigator must trace supplied code and tests before writing or asking',async()=>{
  const script=readFileSync(new URL('./critique.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','parallel','return (async () => {\n'+script+'\n})()')
  const sources=['/tmp/post.md','/private/rule.ts','/private/rule.test.ts']
  for (const complete of [false,true]){
    const seen={}
    const agent=async(p,o)=>{
      seen[o.label]=p
      if(o.label==='snapshot')return {original:baseline.original,baseSha:baseline.baseSha,before:2045,proseBefore:1500,blog:true,personalTitle:true}
      if(o.label==='critic:hostile')return {capped:false,objections:[],tested:'threshold'}
      if(o.label==='investigate'){
        assert.match(p,/matchingRevisions/)
        assert.equal(o.agentType,'doc-reader')
        assert.deepEqual(o.schema.properties.sourceChecks.required,['S1','S2'])
        return {...critiqueOk,personal:false,preserve:[{claim:'Limited input',lines:[3]}],
          sourceChecks:{S1:{line:4,symbol:'apply',behaviour:'Only the increment has a limit.'},
                        S2:{line:complete?17:0,symbol:'edge',behaviour:'Tests the first excess value.'}}}
      }
      return {...critiqueOk,blog:true}
    }
    const call=finish=>child(agent,()=>{},()=>{},{target:'/tmp/event.md',surface:'blog',sources,finish},parallel)
    const result=await call({round:1,repairs:[]})
    assert.match(seen.investigate,/S1 "\/private\/rule.ts"/)
    if(!complete){
      assert.match(result.reason,/missing for .*rule.test.ts/)
      assert.equal(seen.editor,undefined)
      continue
    }
    assert.equal(result.forEdit.personal,true)
    const code=readFileSync(new URL('./edit-doc.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
    const edit=new Function('agent','log','phase','args','return (async () => {\n'+code+'\n})()')
    let reader
    await edit(async(p,o)=>{reader=o.agentType;return {changes:[],resolutions:{},unresolved:[]}},
      ()=>{},()=>{},{target:'/tmp/event.md',surface:'blog',sources,finish:{source:result.forEdit}})
    assert.equal(reader,'doc-reader')
    assert.match(readFileSync(new URL('../agents/doc-reader.md',import.meta.url),'utf8'),/^tools: Read$/m)
    await call({round:1,corrected:result.forEdit,repairs:[]})
    assert.match(seen.editor,/--source-lines 4,17/)
    const previous={...result.forEdit,sha:baseline.sha,track:{},rulings:[],proseCurrent:1200}
    await call({round:2,previous,repairs:['Is the input capped?']})
    assert.match(seen.repair,/SOURCE S1 .*Only the increment/)
    assert.doesNotMatch(seen.repair,/--source-lines/)
  }
})

test('source checks prevent unsupported escalation and keep file paths private',async()=>{
  const evidence=['SOURCE S1 /private/rule.ts:4 apply Limit applies to input.']
  for(const cited of [true,false]){
    const q={...choice,searched:cited?['S1 line 4']:['notes']}
    const {result}=await runWith({critique:{...critiqueOk,evidence,questions:[q]},
      'edit-doc':{...editOk,dispositions:[author,{id:'B1',action:'resolved',reason:'L7 checked S1'}]}})
    assert.equal(result.status,cited?'AUTHOR DECISION REQUIRED':'NOT READY')
  }
  const {result}=await runWith({critique:{...critiqueOk,blog:true,personal:true,evidence,preserve:['rule']},
    'edit-doc':a=>{
      if(!a.finish.independent)return {...editOk,dispositions:[{id:'B1',action:'resolved',reason:'L7 checked S1'}]}
      assert.deepEqual(a.finish.checkedLines,['7'])
      assert.ok(!JSON.stringify(a).includes('/private/'))
      return {sha:baseline.sha,record:'/receipt',verdict:'READY TO LOCK',findings:[]}
    }},{target:'/tmp/post.md',surface:'blog',authorisedReview:true,authorisedOriginal:true})
  assert.equal(result.status,'READY TO LOCK',result.reason)
})

test('a research question cannot become a protected decision, and a real choice needs investigation', async () => {
  for (const q of [question, { ...choice, searched: [] }, { ...choice, recommendation: '' }, { ...choice, kind: 'fact' }]) {
    const { result } = await runWith({ critique: { ...critiqueOk, questions: [q] }, 'edit-doc': editOk })
    assert.equal(result.status, 'NOT READY')
  }
  const { result } = await runWith({ critique: { ...critiqueOk, questions: [choice] }, 'edit-doc': { ...editOk, dispositions:[author] } })
  assert.equal(result.status, 'AUTHOR DECISION REQUIRED')
  assert.equal(result.clean, false)
})

test('incomplete evidence, digest drift, growth and a failed whole read all block locking', async () => {
  for (const change of [{ verified: false }, { flags: ['legacy issue'] }, { forAuthor: ['open question'] }, { proof: { ...proof, technical: '' } }, { blockers: ['missing source'] },
    { sha: 'c'.repeat(64) }, { baseSha: 'd'.repeat(64) }, { original: 'wrong' }, { findings: null }, { lintCount: 2 }]) {
    const { result } = await runWith({ critique: critiqueOk, 'edit-doc': { ...editOk, ...change } })
    assert.equal(result.status, 'NOT READY')
  }
  const words = { before: 100, after: 103 }
  assert.equal((await runWith({ critique: { ...critiqueOk, words }, 'edit-doc': { ...editOk, words } })).result.clean, false)
})

test('each lint hit needs its own contextual ruling', async () => {
  const h = { id: 'L1', reason: 'identifier' }
  for (const exceptions of [[], [h], [h,h], [h,{ id: 'L2', reason: '' }], [h,{ ...h, id: 'L3' }], [h,{ ...h, id: 'L2' }]]) {
    const { result } = await runWith({ critique: { ...critiqueOk, lintCount: 2 }, 'edit-doc': { ...editOk, lintCount: 2, exceptions } })
    assert.equal(result.clean, exceptions[1]?.id === 'L2' && !!exceptions[1]?.reason)
  }
})

test('blog requires matching independent review and build and render evidence', async () => {
  const signed = { sha: baseline.sha, verdict: 'READY TO LOCK', record: '/review', findings: [] }
  for (const external of [undefined, { ...signed, sha: baseline.baseSha }, { ...signed, verdict: 'minor' }, { ...signed, findings: ['unresolved issue'] }, signed]) {
    const { result } = await runWith({ critique: { ...critiqueOk, blog: true }, 'edit-doc': { ...editOk, external } })
    assert.equal(result.clean, external === signed)
  }
  for (const gate of ['synthesis','render','build','structure','voice','language','parity']) {
    const { result } = await runWith({ critique: { ...critiqueOk, blog: true }, 'edit-doc': { ...editOk, external: signed, proof: { ...proof, [gate]: '' } } }, { target: 'es.md', english: 'en.md' })
    assert.equal(result.clean, false)
  }
})

test('bounded batched repairs reuse the original, rerun independent checks and stop on no change', async () => {
  for (const rounds of [1,2,3,4]) {
    let count = 0
    const { result, calls } = await runWith({
      critique: a => ({ ...critiqueOk, sha: String(a.finish.round).repeat(64) }),
      'edit-doc': a => ({ ...editOk, sha: a.finish.candidate.sha, findings: ++count < rounds ? ['minor','minor','ambiguity'] : [] }),
    })
    assert.equal(result.clean, rounds <= 3)
    assert.equal(calls.length, 2 * Math.min(rounds,3))
    if (rounds > 1) {
      assert.deepEqual(calls[2].args.finish.repairs, ['minor','ambiguity'])
      assert.equal(calls[2].args.finish.previous.original, baseline.original)
    }
  }
  const { result, calls } = await runWith({ critique: critiqueOk, 'edit-doc': { ...editOk, findings: ['minor'] } })
  assert.equal(result.clean, false)
  assert.equal(calls.length, 3)
  assert.match(result.reason, /unchanged/)
})

test('real child scripts isolate the reader and run a snapshot and five agents on the normal path', async () => {
  const scripts = {}
  for (const name of ['edit-doc','critique']) {
    const src = readFileSync(new URL('./' + name + '.js', import.meta.url), 'utf8').replace('export const meta =', 'const meta =')
    scripts[name] = new Function('agent','log','phase','args','parallel','return (async () => {\n' + src + '\n})()')
  }
  const calls = []
  let obstacles = []
  const agent = async (prompt, options) => {
    calls.push({ prompt, ...options })
    if (options.label === 'snapshot') return {original:baseline.original,baseSha:baseline.baseSha,before:2045,proseBefore:1500,blog:false}
    if (options.label === 'investigate') return { ...critiqueOk, preserve:['distinct limits'], before:critiqueOk.words.before, tests:['What? (Checks secret answer)','Why?','How?','Who?','When?','Which?'] }
    if (options.label === 'critic:hostile') return {capped:false, objections:[], tested:'tested the stated deadline'}
    if (options.label === 'edit-doc') return {changes:[],resolutions:{},unresolved:[]}
    if (options.label === 'editor') return critiqueOk
    return { ...editOk, blind:{ opening: 'point', answers: Array.from({length:5}).map(() => ({ answer: 'yes', support: 'section 1' })), obstacles } }
  }
  const { result } = await runWith(Object.fromEntries(Object.entries(scripts).map(([k,f]) => [k,a => f(agent,()=>{},()=>{},a,parallel)])),
    { target: "/a/b'ob.md", notes: 'private explanation', decisions: ['secret answer'] })
  assert.equal(result.status, 'READY TO LOCK', result.reason)
  assert.match(calls[3].prompt,/commands\/edit-doc\.md/)
  assert.match(calls[3].prompt,/Edit the claims before anyone writes prose/)
  assert.deepEqual(calls.map(c => [c.label,c.model,c.effort]), [['snapshot','sonnet','low'],['investigate','sonnet','high'],['critic:hostile','sonnet','high'],['edit-doc','sonnet','high'],['editor','opus','medium'],['lock review','sonnet','medium']])
  assert.equal(calls[2].agentType, 'doc-reader')
  assert.match(calls[2].prompt, /original\.md/)
  assert.doesNotMatch(calls[2].prompt, /private explanation|secret answer|plan:7|What\?/)
  assert.equal(calls[5].agentType, 'edit-doc-stage')
  assert.doesNotMatch(calls[5].prompt, /private explanation|secret answer|plan:7/)
  assert.doesNotMatch(calls[5].prompt.split('Then inspect')[0], /original.md/)
  assert.match(calls[5].prompt, /First read ONLY/)
  assert.match(calls[5].prompt, /"What\?","Why\?","How\?","Who\?","When\?"/)
  assert.doesNotMatch(calls[5].prompt, /Which\?/)
  assert.match(calls[4].prompt, /Which\?/)
  assert.match(calls[0].prompt, /prepare .*--snapshot/)
  assert.match(calls[1].prompt, /original\.md/)
  assert.match(calls[4].prompt,/distinct limits/)
  assert.match(calls[5].prompt,/distinct limits/)
  assert.match(calls[4].prompt, /plan:7/)
  assert.match(calls[4].prompt, /--retain-local/)
  assert.ok(!('comparison' in calls[1].schema.properties))
  assert.match(calls[4].prompt, /READER QUESTIONS/)
  assert.match(calls[4].prompt, /commands\/plain-words\.md/)
  assert.match(calls[4].prompt, /commands\/tighten\.md/)
  assert.ok(calls[4].prompt.includes(critiqueOk.baseSha + '.summary.json'))
  assert.match(calls[4].prompt, /full lint list/)
  assert.match(calls[1].prompt, /Leave outline, cuts and voice to the editor/)
  assert.match(calls[4].prompt, /Read tool in full .*commands\/synthesise\.md/)
  assert.match(calls[4].prompt, /"synthesis":\{"question":.*"organisation":.*"consolidation":/)
  assert.ok(calls[4].prompt.indexOf('/synthesise first') < calls[4].prompt.indexOf('/tighten LAST'))
  assert.equal(calls[5].schema.properties.dispositions.maxItems, 0)
  assert.match(calls[4].prompt, /revise the disputed passage itself/)
  assert.match(calls[5].prompt, /table or summary alone still gets the wrong answer, mark repair/)
  assert.match(calls[5].prompt, /Assess synthesis independently/)
  assert.ok(calls[5].schema.properties.proof.required.includes('synthesis'))
  assert.match(calls[4].prompt, /\/tighten LAST/)
  assert.match(calls[4].prompt, /public_prose\.py/)
  assert.match(calls[4].prompt, /locked English for translations/)
  assert.match(calls[5].prompt, /--public/)
  assert.match(calls[5].prompt, /--expected/)
  obstacles = ['Unexplained term']
  const open = await runWith(Object.fromEntries(Object.entries(scripts).map(([k,f]) => [k,a => f(agent,()=>{},()=>{},a,parallel)])))
  assert.equal(open.result.status, 'NOT READY')
  assert.match(open.result.reason, /unreviewed reader/)
})

test('reader comprehension answers cannot become author choices', async () => {
  const script = readFileSync(new URL('./edit-doc.js', import.meta.url), 'utf8').replace('export const meta =', 'const meta =')
  const review = new Function('agent','log','phase','args','return (async () => {\n' + script + '\n})()')
  for (const questions of [[], [choice]]) {
    const candidate = {...critiqueOk, lintCount:11, questions, blockers:['check source']}
    const agent = (prompt, {schema}) => {
      assert.equal(schema.properties.exceptions.minItems, 11)
      assert.equal(schema.properties.exceptions.maxItems, 11)
      const field = schema.properties.dispositions
      assert.equal(field.maxItems, 1 + questions.length)
      assert.equal(field.minItems, field.maxItems)
      assert.deepEqual(field.items.properties.id.enum, questions.length ? ['Q1','B1'] : ['B1'])
      assert.match(prompt, /only in blind.answers/)
      return {...editOk, blind:{opening:'point', answers:candidate.tests.map(()=>({answer:'yes', support:'example'})), obstacles:[]},
        dispositions:[author,{...author,id:'B1',action:'resolved'}, {...author,id:'Q2'}], blockers:['review failed']}
    }
    const result = await review(agent,()=>{},()=>{},{target:'/tmp/test.md',finish:{candidate}})
    assert.equal(result.clean,false)
    assert.deepEqual(result.reasons,['unreviewed reader or author concern','review failed'])
  }
})

test('the reviewer must independently confirm each decision before asking the author', async () => {
  const critique = { ...critiqueOk, questions: [choice] }
  for (const dispositions of [[], [author, author], [{...author, reason: ' '}], [{...author, id: 'Q2'}], [{...author, action:'maybe'}]]) {
    const { result } = await runWith({ critique, 'edit-doc': { ...editOk, dispositions } })
    assert.equal(result.status, 'NOT READY')
    assert.equal(result.ask, undefined)
  }
  const { result } = await runWith({ critique, 'edit-doc': { ...editOk, dispositions: [{...author, action:'resolved', reason:'The brief excludes the pilot.'}] } })
  assert.equal(result.status, 'READY TO LOCK')
  assert.equal(result.ask, undefined)
  assert.deepEqual(result.critique.questions, [])
})

test('prioritise one genuine choice and keep cleared questions out of the report', async () => {
  const second = { ...choice, question: 'Which launch date can we commit to?' }
  const third = { ...choice, question: 'Which example can be attributed?' }
  const { result } = await runWith({ critique: { ...critiqueOk, questions: [choice,second,third] },
    'edit-doc': { ...editOk, dispositions: [{ ...author, id:'Q3' }, { ...author, id:'Q2' }, { ...author, action:'resolved', reason:'Existing brief covers it.' }] } })
  assert.equal(result.status, 'AUTHOR DECISION REQUIRED')
  assert.equal(result.ask.question, third.question)
  assert.equal(result.ask.why, author.reason)
  assert.deepEqual(result.critique.questions, [third,second])
  assert.deepEqual(result.reasons, [third.question])
})

test('a reviewer’s evidence can clear a blocker or send a concrete edit back automatically', async () => {
  const critique = { ...critiqueOk, blockers: ['Debug build unconfirmed'] }
  const disposition = { id:'B1', reason:'Debug build exited 0', action:'resolved' }
  const review = { ...editOk, dispositions:[disposition] }
  const cleared = await runWith({ critique, 'edit-doc': review })
  assert.equal(cleared.result.status, 'READY TO LOCK')
  assert.equal(cleared.calls.length, 2)
  for (const action of ['blocked','author']) {
    const { result } = await runWith({ critique, 'edit-doc': { ...review, dispositions:[{ ...disposition, action }] } })
    assert.equal(result.status, 'NOT READY')
    assert.equal(result.ask, undefined)
  }
  const updated = 'c'.repeat(64)
  const { result, calls } = await runWith({
    critique: a => a.finish.round === 1 ? { ...critiqueOk, questions:[choice] } : { ...critiqueOk, sha:updated },
    'edit-doc': a => a.finish.candidate.sha === updated ? { ...editOk, sha:updated } :
      { ...editOk, verified:false, dispositions:[{ id:'Q1', action:'repair', reason:'Brief line 6 excludes pilot. Clarify opening.' }] },
  })
  assert.equal(result.status,'READY TO LOCK')
  assert.equal(calls.length, 4)
  assert.deepEqual(calls[2].args.finish.previous.questions, [])
  assert.match(calls[2].args.finish.repairs[0], /Brief line 6/)
})

test('a verification gap stays a blocker even alongside a genuine choice', async () => {
  const { result } = await runWith({ critique: { ...critiqueOk, questions:[choice], blockers:['Missing evidence'] },
    'edit-doc': { ...editOk, dispositions:[author,{id:'B1', action:'blocked', reason:'No build logs after checking the repo.'}] } })
  assert.equal(result.status,'NOT READY')
  assert.equal(result.ask, undefined)
})

test('finish unrelated repairs before asking, even if a later editor omits the pending question', async () => {
  const sha = 'd'.repeat(64)
  const { result, calls } = await runWith({
    critique: a => a.finish.round === 1 ? { ...critiqueOk, questions:[choice] } : { ...critiqueOk, sha },
    'edit-doc': a => a.finish.candidate.sha === sha ? { ...editOk, sha, dispositions:[author] } :
      { ...editOk, verified:false, dispositions:[author], findings:['Repair a broken section reference'] },
  })
  assert.equal(calls.length, 4)
  assert.deepEqual(calls[3].args.finish.candidate.questions, [choice])
  assert.equal(result.status, 'AUTHOR DECISION REQUIRED')
  assert.equal(result.ask.question,choice.question)
})

test('repair unrelated defects while preserving a verification gap for the next check', async () => {
  const sha = 'e'.repeat(64)
  const { result, calls } = await runWith({
    critique: a => a.finish.round === 1 ? critiqueOk : { ...critiqueOk, sha },
    'edit-doc': a => a.finish.candidate.sha === sha ?
      { ...editOk, sha, dispositions:[{id:'B1', action:'blocked', reason:'Still unavailable'}] } :
      { ...editOk, verified:false, blockers:['Missing log'], findings:['Repair a broken section reference'] },
  })
  assert.equal(calls.length, 4)
  assert.deepEqual(calls[3].args.finish.candidate.blockers, ['Missing log'])
  assert.equal(result.status, 'NOT READY')
  assert.match(result.reason, /Still unavailable/)
  assert.equal(result.ask, undefined)
})

test('blog comparison informs planning and stays out of neutral reader questions and require both editorial judgements', async () => {
  const calls = []
  const claimChecks = {C1:{source:'L3',draft:'L2',status:'retained',reason:'limit retained'}}
  const agent = async (prompt, options) => {
    calls.push({ prompt, ...options })
    if (options.label === 'snapshot') return {original:baseline.original,baseSha:baseline.baseSha,before:2045,proseBefore:1500,blog:true}
    if (options.label === 'investigate') return { ...critiqueOk, preserve:[{claim:'distinct limits',lines:[3,42]}], before:critiqueOk.words.before }
    if (options.label === 'critic:hostile') return {capped:false, objections:[], tested:'tested the stated deadline'}
    if (options.label === 'edit-doc') return {changes:[],resolutions:{},unresolved:[]}
    if (options.label === 'editor') return { ...critiqueOk, blog: true }
    return { ...editOk, findings:[], claimChecks, blind:{ opening:'problem', answers:critiqueOk.tests.map(() => ({answer:'yes', support:'example'})), obstacles:[] }, external: {sha:baseline.sha, verdict:'READY TO LOCK',record:'/review', findings:[]} }
  }
  const workflows = {}
  for (const name of ['edit-doc','critique']) {
    const script = readFileSync(new URL('./' + name + '.js', import.meta.url), 'utf8').replace('export const meta =', 'const meta =')
    const child = new Function('agent','log','phase','args','parallel','return (async () => {\n' + script + '\n})()')
    workflows[name] = args => child(agent, () => {}, () => {}, args,parallel)
  }
  const {result} = await runWith(workflows,{target:'/tmp/draft.md', surface:'blog',verifyScript:'/tmp/verify.py',blogRoot:"/tmp/author's blog"})
  assert.equal(result.status, 'READY TO LOCK', result.reason)
  assert.match(calls[3].prompt,/commands\/edit-doc\.md/)
  assert.equal(calls[3].agentType,'edit-doc-stage')
  assert.match(calls[4].prompt,/finish-doc\.py wait /)
  assert.match(calls[4].prompt,/--compact --brief/)
  assert.match(calls[5].prompt,/foreground Bash with timeout 175000/)
  assert.match(calls[5].prompt,/finish-doc\.py wait .* review /)
  assert.deepEqual(calls.map(c=>c.label), ['snapshot','investigate','critic:hostile','edit-doc','editor','lock review'])
  assert.match(calls[0].prompt,/--blog-root '\/tmp\/author'\\''s blog'/)
  assert.match(calls[1].prompt,/blogStyle/)
  assert.match(calls[4].prompt,/blogStyle/)
  assert.doesNotMatch(calls[5].prompt.split('Then inspect')[0],/blogStyle|blogRoot|structure|voice|author's blog|editorial/)
  assert.match(calls[5].prompt,/blogStyle/)
  assert.match(calls[5].prompt,/trusted project command verbatim/)
  assert.match(calls[5].prompt,/Do not prepend cd/)
  assert.match(calls[5].prompt,/run_in_background/)
  assert.match(calls[1].prompt,/ONLY account of the original prose/)
  assert.match(calls[4].prompt,/materials\.json/)
  assert.deepEqual(calls[1].schema.properties.preserve.items.required,['claim','lines'])
  assert.match(calls[4].prompt,/--claims 1 /)
  assert.match(calls[4].prompt,/"1":"distinct limits"/)
  assert.doesNotMatch(calls[4].prompt,/L3,42/)
  assert.match(calls[5].prompt,/"C1":"L3,42: distinct limits"/)
  assert.match(calls[4].prompt,/"sections"/)
  assert.doesNotMatch(calls[4].prompt,/firstLine|\.summary\.json/)
  assert.deepEqual(calls[5].schema.properties.claimChecks.required,['C1'])
  const review = () => workflows['edit-doc']({target:'/tmp/draft.md',finish:{candidate:{...critiqueOk,blog:true,preserve:['distinct limits']}}})
  await workflows['edit-doc']({target:'/tmp/draft.md',finish:{
    candidate:{...critiqueOk,blog:true,preserve:['distinct limits']},proof,earlier:['verified exception'],repairs:['restore scope']}})
  const fullPrompt = calls.at(-1).prompt
  assert.match(fullPrompt,/First read ONLY/)
  assert.match(fullPrompt,/Never propose edits inside/)
  assert.deepEqual(JSON.parse(fullPrompt.split('\nDATA ').at(-1)).prior,{rulings:['verified exception'],repairs:['restore scope']})
  assert.match(calls[4].prompt,/Check comments and test descriptions/)
  const large = extra => workflows['edit-doc']({target:'/tmp/draft.md',finish:{
    candidate:{...critiqueOk,blog:true,preserve:['distinct limits']},proof,earlier:['x'.repeat(32000)],repairs:['restore scope',extra]}})
  assert.equal((await large('restore caveat')).verified,true)
  const data = JSON.parse(calls.at(-1).prompt.split('\nDATA ').at(-1))
  assert.deepEqual(data.prior,{repeatChecks:true,repairs:['restore scope','restore caveat']})
  assert.deepEqual(data.preserve,{C1:'distinct limits'})
  await assert.rejects(large('x'.repeat(32000)),/brief too large/)
  claimChecks.C1.status = 'repair'
  claimChecks.C1.reason = 'restore limit'
  const failed = await review()
  assert.equal(failed.verified,false)
  assert.match(failed.findings[0],/restore limit/)
  delete claimChecks.C1
  assert.deepEqual((await review()).reasons,['incomplete source comparison for C1'])
  assert.match(calls[4].prompt,/Aim for about 1200/)
  assert.match(calls[4].prompt,/Budget corrections inside that target/)
  assert.match(calls[5].prompt,/For check-scope hits/)
  assert.match(calls[5].prompt,/same parallel turn/)
  assert.match(calls[5].prompt,/Test counts across all layers/)
  assert.match(calls[5].prompt,/Never repeatedly inspect task files/)
  assert.match(calls[5].prompt,/--review .*single foreground Bash call/)
  assert.match(calls[5].prompt,/python3 -B \/tmp\/verify\.py/)
  assert.doesNotMatch(calls[5].prompt.split('Then inspect')[0],/verify\.py|distinct limits/)
  const bad = await runWith(workflows,{target:'/tmp/draft.md',surface:'blog',verifyScript:'/tmp/x;echo hack.py'})
  assert.equal(bad.result.status,'NOT READY')
  assert.match(bad.result.reason,/trusted absolute Python path/)
  for (const name of ['structure','voice']) assert.ok(calls[5].schema.properties.proof.required.includes(name))
})

test('repair actionable issues after incomplete checks, never approve missing checks or unexplained growth', async () => {
  const sha='9'.repeat(64)
  const {result,calls} = await runWith({
    critique: a => a.finish.round === 1 ? critiqueOk : {...critiqueOk,sha},
    'edit-doc': a => a.finish.candidate.sha === sha ?
      {...editOk,sha,dispositions:[{id:'B1',action:'resolved',reason:'retried build passed'}]} :
      {...editOk,clean:false,reasons:['build unavailable'],findings:['fix duplicate paragraph']},
  })
  assert.equal(calls.length,4)
  assert.deepEqual(calls[2].args.finish.repairs,['fix duplicate paragraph'])
  assert.equal(result.status,'READY TO LOCK')
  const growth = await runWith({critique:{...critiqueOk,prose:{before:100,after:101}},'edit-doc':editOk})
  assert.equal(growth.result.clean,false)
  assert.match(growth.result.reason,/growth/)
})

test('recover from a saved investigation only through a hash-bound edit on the same target', async () => {
  const script = readFileSync(new URL('./critique.js', import.meta.url), 'utf8').replace('export const meta =', 'const meta =')
  const child = new Function('agent','log','phase','args','return (async () => {\n' + script + '\n})()')
  const investigation = { ...critiqueOk, before:critiqueOk.words.before }
  delete investigation.sha
  const calls = []
  const agent = (prompt, options) => {
    calls.push(options.label)
    if (options.label === 'critic:hostile') return {capped:false, objections:[], tested:'checked the limits'}
    assert.ok(prompt.includes("--expected '" + baseline.baseSha + "'"))
    assert.ok(prompt.includes("--original '" + baseline.original + "'"))
    assert.ok(prompt.includes("revise '/tmp/draft.md'"))
    return critiqueOk
  }
  const go = investigation => runWith({critique:a=>child(agent,()=>{},()=>{},a), 'edit-doc':editOk},
    {target:'/tmp/draft.md', investigation})
  assert.equal((await go(investigation)).result.status,'READY TO LOCK')
  assert.equal((await go({...investigation,baseSha:'bad'})).result.status,'NOT READY')
  assert.deepEqual(calls,['critic:hostile','editor'])
})

test('repair uses Sonnet medium and escalates structural edits only', async () => {
  const script = readFileSync(new URL('./critique.js', import.meta.url), 'utf8').replace('export const meta =', 'const meta =')
  const child = new Function('agent','log','phase','args','return (async () => {\n' + script + '\n})()')
  for (const complex of [false,true]) {
    const calls = []
    const agent = (prompt, options) => {
      calls.push([options.label,options.model,options.effort])
      assert.ok(prompt.includes(baseline.sha + ".summary.json"))
      assert.ok(prompt.includes("--expected '" + baseline.sha + "'"))
      assert.ok(prompt.includes('--plan repair1'))
      return critiqueOk
    }
    await child(agent,()=>{},()=>{},{target:'/tmp/draft.md', finish:{round:2,repairs:['fix duplicate'],
      previous:{...critiqueOk,before:critiqueOk.words.before,complex}}})
    assert.deepEqual(calls,[['repair',complex?'opus':'sonnet',complex?'high':'medium']])
  }
})

test('hostile objections reach both editor and verifier and cannot disappear during editing', async () => {
  const script = readFileSync(new URL('./critique.js', import.meta.url), 'utf8').replace('export const meta =', 'const meta =')
  const child = new Function('agent','log','phase','args','return (async () => {\n' + script + '\n})()')
  const objection = {location:'table',quote:'never',objection:'retry contradiction',stops:'wrong call',answer:'specify scope',severity:'blocks'}
  const complete = {capped:false, tested:'tested a replay', objections:[objection]}
  let hostile = complete
  const labels = []
  const agent = (prompt, options) => {
    labels.push(options.label)
    if (options.label === 'critic:hostile') return hostile
    if (options.label === 'editor') assert.match(prompt, /retry contradiction/)
    return {...critiqueOk,sha:options.label==='repair'?'c'.repeat(64):baseline.sha}
  }
  const go = review => runWith({critique:a=>child(agent,()=>{},()=>{},a), 'edit-doc':review},
    {target:'/tmp/draft.md', investigation:{...critiqueOk,before:critiqueOk.words.before}})
  const answered = {id:'B1',action:'resolved',reason:'table now distinguishes replay'}
  const fixed = await go(a=>{
    assert.match(a.finish.candidate.blockers[0], /retry contradiction/)
    return {...editOk,dispositions:[answered]}
  })
  assert.equal(fixed.result.status,'READY TO LOCK')
  assert.equal((await go(editOk)).result.status,'NOT READY')
  labels.length=0
  const repair = await go(a=>a.finish.candidate.sha===baseline.sha ?
    {...editOk,dispositions:[{...answered,action:'repair',reason:'scope required'}]} : {...editOk,sha:a.finish.candidate.sha})
  assert.equal(repair.result.status,'READY TO LOCK')
  assert.match(repair.calls[2].args.finish.repairs[0],/scope required/)
  assert.deepEqual(labels,['critic:hostile','editor','repair'])
  for (hostile of [null,{...complete,capped:true},{...complete,tested:' '},{...complete,objections:[{}]}]) {
    labels.length=0
    const blocked = await go(editOk)
    assert.equal(blocked.result.status,'NOT READY')
    assert.match(blocked.result.reason,/incomplete adversarial review/)
    assert.deepEqual(labels,['critic:hostile'])
  }
})

test('an incomplete report still forwards independent defects on the same candidate to repair', async () => {
  const external = {sha:baseline.sha, verdict:'NOT READY', findings:['wrong retry scope']}
  const go = receipt => runWith({critique:{...critiqueOk,blog:true}, 'edit-doc':{...editOk,clean:false,external:receipt}})
  const {calls,result} = await go(external)
  assert.deepEqual(calls[2].args.finish.repairs,external.findings)
  assert.equal(result.status,'NOT READY')
  assert.equal((await go({...external,sha:baseline.baseSha})).calls.length,2)
})

test('both reviews start on one immutable snapshot before either result is needed', async () => {
  const script = readFileSync(new URL('./critique.js', import.meta.url), 'utf8').replace('export const meta =', 'const meta =')
  const child = new Function('agent','log','phase','args','parallel','return (async () => {\n' + script + '\n})()')
  let started = [], completed = []
  const agent = async (prompt, options) => {
    const name=options.label
    if (name==='snapshot') return {original:baseline.original,baseSha:baseline.baseSha,before:2045,proseBefore:1500,blog:false}
    if (name==='editor') {
      assert.deepEqual(completed.sort(),['critic:hostile','investigate'])
      return critiqueOk
    }
    started.push(name)
    assert.ok(prompt.includes(baseline.original))
    await Promise.resolve()
    assert.equal(started.length,2)
    completed.push(name)
    return name==='investigate' ? {...critiqueOk,preserve:['scope']} : {objections:[],capped:false,tested:'limit'}
  }
  const go = worker => child(worker,()=>{},()=>{},{target:'/tmp/plan.md',finish:{round:1}},parallel)
  assert.equal((await go(agent)).clean,true)
  const failed = await go(async (_,opt)=>{assert.equal(opt.label,'snapshot');return null})
  assert.equal(failed.clean,false)
  assert.match(failed.reason,/incomplete snapshot/)
})

test('growth explanations cannot bypass English rewrite reduction and settled edits retain their scope', async () => {
  const signed = {sha:baseline.sha,record:'/review',verdict:'READY TO LOCK',findings:[]}
  const go = (after,args) => runWith({critique:{...critiqueOk,blog:true,prose:{before:100,after},growth:'essential context'},'edit-doc':{...editOk,external:signed}}, {target:'/tmp/article.md',surface:'blog',...args})
  for (const n of [0,100,101]) {
    const x=await go(n)
    assert.equal(x.result.status,'NOT READY')
    assert.equal(x.calls.length,1)
  }
  assert.equal((await go(90)).result.status,'READY TO LOCK')
  assert.equal((await go(100,{settled:true})).result.status,'READY TO LOCK')
  assert.equal((await go(100,{english:'/tmp/en.md'})).result.status,'READY TO LOCK')
})

test('substantive corrections and additional limits reach synthesis and the fresh reader, unresolved ones stop both', async () => {
  const calls = []
  let correction
  const agent = async (prompt,{label})=>{
    calls.push({label,prompt})
    if (label==='snapshot') return {original:baseline.original,baseSha:baseline.baseSha,before:2045,proseBefore:1500,blog:true}
    if (label==='investigate') return {...critiqueOk,preserve:[{claim:'wrong old scope',lines:[12]}]}
    if (label==='critic:hostile') return {tested:'tested count',capped:false,objections:[{location:'intro',quote:'once',objection:'check middleware',answer:'trace',stops:'wrong count',severity:'blocks'}]}
    if (label==='edit-doc') return correction
    if (label==='editor') return {...critiqueOk,blog:true}
    const retained={source:'L12',draft:'L2',reason:'count supported',status:'corrected'}
    return {...editOk,claimChecks:{C1:retained,C2:retained},dispositions:[{id:'B1',action:'resolved',reason:'verified'}],
      blind:{opening:'problem',answers:critiqueOk.tests.map(()=>({answer:'yes',support:'example'})),obstacles:[]},
      external:{sha:baseline.sha,verdict:'READY TO LOCK',record:'/approval',findings:[]}}
  }
  const workflows={}
  for (const name of ['edit-doc','critique']) {
    const script=readFileSync(new URL('./'+name+'.js', import.meta.url),'utf8').replace('export const meta =','const meta =')
    const child=new Function('agent','log','phase','args','parallel','return (async () => {\n'+script+'\n})()')
    workflows[name]=args=>child(agent,()=>{},()=>{},args,parallel)
  }
  const go=()=>runWith(workflows,{target:'/tmp/draft.md',surface:'blog'})
  const changes=[{id:1,claim:'replay is possible',evidence:'interceptor:5'},{id:0,claim:'only on expiry',evidence:'guard:7'}]
  const valid={changes,resolutions:{B1:{action:'corrected',reason:'C1'}},unresolved:[]}
  for (correction of [null,{...valid,resolutions:{}},{...valid,changes:[]},{...valid,changes:[...changes,changes[0]]},
    {...valid,changes:[{...changes[0],id:2}]},{...valid,unresolved:['unsupported scope']}]) {
    calls.length=0
    assert.equal((await go()).result.status,'NOT READY')
    assert.deepEqual(calls.map(x=>x.label),['snapshot','investigate','critic:hostile','edit-doc'])
  }
  correction=valid
  calls.length=0
  const {result,calls:steps}=await go()
  assert.equal(result.status,'READY TO LOCK',result.reason)
  assert.deepEqual(steps.map(x=>x.name),['critique','edit-doc','critique','edit-doc'])
  assert.match(calls[3].prompt,/wrong old scope/)
  assert.match(calls[3].prompt,/check middleware/)
  assert.match(calls[4].prompt,/--claims 2 /)
  for(const {prompt} of calls.slice(4)){
    assert.match(prompt,/replay is possible/)
    assert.match(prompt,/only on expiry/)
    assert.doesNotMatch(prompt,/wrong old scope/)
  }
  assert.match(calls[5].prompt,/check middleware/)
})

test('an applied first draft can reach review with a pending cut but cannot be approved unchanged', async()=>{
  const reason='50 words remain'
  const first={...critiqueOk,blog:true,clean:false,needsReview:true,reason,blockers:[reason],pendingCut:50,
    prose:{before:2000,after:1650}}
  const runCase=changes=>runWith({critique:{...first,...changes},'edit-doc':{...editOk,blog:true,
    dispositions:[{id:'B1',action:'resolved',reason:'counted'}],external:{sha:first.sha,verdict:'READY TO LOCK',findings:[],record:'/proof'}}},
    {target:'/tmp/example.md',surface:'blog',proseTarget:1600})
  const ok=await runCase({})
  assert.equal(ok.calls.length,2)
  assert.equal(ok.result.status,'NOT READY')
  assert.match(ok.result.reason,/pending prose cut/)
  for(const change of [{sha:first.baseSha},{pendingCut:49},{pendingCut:undefined},{blockers:[]},
    {pendingCut:81,prose:{before:2000,after:1681}}]){
    const rejected=await runCase(change)
    assert.equal(rejected.calls.length,1)
    assert.equal(rejected.result.status,'NOT READY')
  }
})

test('a disputed repair only progresses with a changed hash and an explicit ruling on its reason', async () => {
  const reason='lint dispositions pending'
  const updated={...critiqueOk,clean:false,needsReview:true,reason,blockers:[reason],sha:'f'.repeat(64)}
  const runCase=(change,review)=>runWith({critique:a=>a.finish.previous?{...updated,...change}:critiqueOk,
    'edit-doc':a=>a.finish.repairs.length?{...editOk,sha:updated.sha,...review}:{...editOk,findings:['fix wording']}})
  const ruling={id:'B1',action:'resolved',reason:'all hits checked in context'}
  const ok=await runCase({}, {dispositions:[ruling]})
  assert.equal(ok.result.status,'READY TO LOCK',ok.result.reason)
  assert.deepEqual(ok.calls[3].args.finish.candidate.blockers,[reason])
  for (const change of [{sha:baseline.sha},{sha:baseline.baseSha},{needsReview:false},{blockers:[]}]){
    const stale=await runCase(change,{dispositions:[ruling]})
    assert.equal(stale.result.status,'NOT READY')
    assert.equal(stale.calls.length,3)
  }
  for(const review of [{},{dispositions:[ruling],verified:false},{dispositions:[ruling],sha:baseline.sha}]){
    assert.equal((await runCase({},review)).result.status,'NOT READY')
  }
})

test('the writer gets decisions, the reader gets full evidence, the benchmark never becomes an approval gate', async () => {
  const calls=[]
  const agent=async(prompt,{label,schema})=>{
    calls.push({label,prompt,schema})
    if(label==='snapshot') return {original:baseline.original,baseSha:baseline.baseSha,before:3610,proseBefore:2199,blog:true}
    if(label==='investigate') return {...critiqueOk,preserve:['retry','same path','timeout','manual retry'].map((claim,i)=>({claim,lines:[10+i]}))}
    if(label==='critic:hostile') return {tested:'different outcomes',objections:[],capped:false}
    if(label==='edit-doc') return {changes:[{id:3,claim:'last attempt determines message',evidence:'mapper'},
      {id:0,claim:'possible duplicate',evidence:'timestamp'}],resolutions:{},unresolved:[],
      groups:[{point:'A new call can duplicate a file',essential:[4,5],supporting:[1],reference:[2,2],redundant:[99]}]}
    if(label==='editor') return {...critiqueOk,blog:true,words:{before:3610,after:3000},prose:{before:2199,after:1611}}
    return {...editOk,words:{before:3610,after:3000},blind:{opening:'problem',answers:critiqueOk.tests.map(()=>({answer:'yes',support:'example'})),obstacles:[]},
      claimChecks:Object.fromEntries([1,2,3,4,5].map(i=>['C'+i,{status:'retained',source:'original',draft:'body',reason:'same meaning'}])),
      external:{sha:baseline.sha,verdict:'READY TO LOCK',record:'/approval',findings:[]}}
  }
  const workflows={}
  for(const name of ['edit-doc','critique']){
    const script=readFileSync(new URL('./'+name+'.js', import.meta.url),'utf8').replace('export const meta =','const meta =')
    const child=new Function('agent','log','phase','args','parallel','return (async () => {\n'+script+'\n})()')
    workflows[name]=args=>child(agent,()=>{},()=>{},args,parallel)
  }
  const {result}=await runWith(workflows,{target:'/tmp/example.md',surface:'blog',proseTarget:1600})
  assert.equal(result.status,'READY TO LOCK',result.reason)
  assert.equal(calls.length,6)
  assert.match(calls[0].prompt,/"proseTarget":1600/)
  assert.ok(calls[3].schema.required.includes('groups'))
  assert.match(calls[4].prompt,/Aim for about 1600/)
  assert.match(calls[4].prompt,/First draft about 1456 words/)
  assert.match(calls[4].prompt,/pendingCut is an applied draft/)
  assert.match(calls[5].prompt,/pendingCut, propose exact cuts/)
  assert.match(calls[5].prompt,/skip external review until resolved/)
  assert.match(calls[4].prompt,/Flexible shares .*: 949, 506/)
  assert.ok(calls[5].schema.required.includes('replacements'))
  assert.match(calls[4].prompt,/synthesis-examples\.md/)
  const data=JSON.parse(calls[4].prompt.split('\nFINDINGS ').at(-1))
  assert.equal(data.preserve,undefined)
  assert.deepEqual(data.groups[0],{point:'A new call can duplicate a file',essential:{4:'manual retry',5:'possible duplicate'},supporting:{1:'retry'},reference:{2:'same path'}})
  assert.deepEqual(data.groups[1].essential,{3:'last attempt determines message'})
  assert.doesNotMatch(calls[5].prompt,/A new call can duplicate a file|1600/)
  assert.match(calls[5].prompt,/For each paragraph/)
  assert.deepEqual(calls[5].schema.properties.claimChecks.required,['C1','C2','C3','C4','C5'])
})
test('invalid prose goals fail before starting agents',async()=>{
  for(const proseTarget of [true,'500',0,-1,1.5]) await assert.rejects(runWith({},{target:'test.md',proseTarget}),/proseTarget/)
})

test('grouped additions must follow the original IDs exactly and carry their own evidence',async()=>{
  const script=readFileSync(new URL('./edit-doc.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  const source={...critiqueOk,blog:true,preserve:Array.from({length:19},(_,i)=>'fact '+(i+1))}
  const add=id=>({id,claim:'new limit '+id,evidence:'example '+id})
  const check=(ids,changes)=>child(async()=>({changes,resolutions:{},unresolved:[],
    groups:[{point:'What automatic retries do',essential:ids,supporting:[],reference:[],redundant:[]}]}),
    ()=>{},()=>{},{target:'article.md',finish:{source}})
  const ids=[20,21,22,23,24]
  const result=await check(ids,ids.map(add))
  assert.equal(result.clean,true)
  assert.equal(result.preserve.length,24)
  assert.equal(result.preserve[23],'new limit 24')
  assert.equal(result.evidence.at(-1),'C24 example 24')
  for(const [keys,changes] of [[[20,20],[add(20)]],[[21],[add(21)]],[[],[add(20)]],
    [[20],[add(20),add(20)]],[[20],[{...add(20),evidence:''}]]]){
    assert.equal((await check(keys,changes)).clean,false)
  }
})

test('concise suggestions stay advisory, cover linked claims once and never imply approval',async()=>{
  const script=readFileSync(new URL('./edit-doc.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  const defect={location:'L4',before:'never retries',after:'may replay once',reason:'see interceptor',claims:['C1']}
  const candidate={...critiqueOk,blog:true,preserve:['retry scope','same path']}
  const missed={source:'L3',draft:'L4',status:'repair',reason:'missing condition'}
  const review=replacements=>child(async prompt=>{
    assert.match(prompt,/paste-ready after text/)
    return {...editOk,replacements,claimChecks:{C1:missed,C2:missed},blind:{opening:'problem',
      answers:candidate.tests.map(()=>({answer:'yes',support:'body'})),obstacles:[]}}
  },()=>{},()=>{},{target:'article.md',finish:{candidate}})
  for (const fix of [defect,{...defect,after:'',reason:'duplicate L2'}]) {
    const result=await review([fix])
    assert.equal(result.verified,false)
    assert.equal(result.findings.length,2)
    assert.deepEqual(JSON.parse(result.findings[0]),fix)
    assert.match(result.findings[1],/C2 .*missing condition/)
  }
  for(const bad of [undefined,null,[null],[{...defect,before:''}],[{...defect,after:defect.before}],[{...defect,claims:['C3']}]])
    assert.equal((await review(bad)).clean,false)
})

test('one reserve batch requires progress or independent rejection and fresh approval',async()=>{
  const fix={location:'L4',before:'gate',after:'shared request',reason:'undefined',claims:[]}
  const runCase=async(kind,approved=true)=>{
    let round=0
    return runWith({
      critique: a=>({...critiqueOk,blog:true,sha:String(a.finish.round).repeat(64)}),
      'edit-doc': a=>{
        const sha=a.finish.candidate.sha
        const review={...editOk,sha}
        if(++round<3) return {...review,verified:false,findings:['scope','timing']}
        const external={sha,verdict:'NOT READY',record:'/check',findings:['clarify timing']}
        if(round===4) return {...review,external:approved?{...external,verdict:'READY TO LOCK',findings:[]}:external}
        if(kind==='external') return {...review,external}
        const findings=[JSON.stringify(fix)]
        if(kind==='stalled') findings.push('timing')
        return {...review,verified:false,findings,replacements:[fix],complex:kind==='complex',blockers:kind==='gap'?['missing evidence']:[]}
      }
    },{target:'/tmp/example.md',surface:'blog'})
  }
  for(const kind of ['local','external']){
    const ok=await runCase(kind)
    assert.equal(ok.result.status,'READY TO LOCK',ok.result.reason)
    assert.equal(ok.calls.length,8)
    assert.equal(ok.calls[6].args.finish.previous.scoped,kind==='local')
    const bad=await runCase(kind,false)
    assert.equal(bad.result.status,'NOT READY')
    assert.equal(bad.calls.length,8)
  }
  for(const kind of ['complex','gap','stalled']){
    const bad=await runCase(kind)
    assert.equal(bad.result.status,'NOT READY')
    assert.equal(bad.calls.length,6)
  }
})

test('the reserve uses overall progress when a later reader finds two new local issues',async()=>{
  const counts=[4,1,2,0]
  const {result,calls}=await runWith({
    critique:a=>({...critiqueOk,blog:true,sha:String(a.finish.round).repeat(64)}),
    'edit-doc':a=>{
      const sha=a.finish.candidate.sha
      const replacements=Array.from({length:counts.shift()},(_,i)=>({location:'L'+(i+1),before:'ambiguous',after:'precise',claims:[],reason:'scope'}))
      return {...editOk,sha,replacements,verified:!replacements.length,findings:replacements.map(f=>JSON.stringify(f)),
        external:replacements.length?undefined:{sha,verdict:'READY TO LOCK',findings:[],record:'/check'}}
    }
  },{target:'/tmp/example.md',surface:'blog'})
  assert.equal(calls.length,8)
  assert.equal(result.status,'READY TO LOCK',result.reason)
  assert.deepEqual(result.rounds.map(r=>r.issues),[4,1,2,0])
})

test('single-line proposals limit the plan without passing quotes to the shell or prompting fresh work',async()=>{
  const script=readFileSync(new URL('./critique.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  for(const [location,flag] of [['L42 heading',' --only-lines 42'],['L42-L46',''],['L42$(echo)','']]){
    const agent=async prompt=>{
      const cmd=prompt.split('\n').find(line=>line.includes('finish-doc.py revise '))
      assert.equal(cmd.includes('--only-lines'),Boolean(flag))
      if(flag)assert.ok(cmd.includes(flag))
      assert.doesNotMatch(cmd,/echo|author/)
      assert.match(prompt,/Only edit the quoted passages/)
      assert.match(prompt,/READER QUESTIONS \[\]/)
      return critiqueOk
    }
    const repairs=[JSON.stringify({location,before:"author's text",after:'shorter'})]
    const res=await child(agent,()=>{},()=>{},{target:'/tmp/draft.md',finish:{round:2,repairs,
      previous:{...critiqueOk,before:critiqueOk.words.before,scoped:true}}})
    assert.deepEqual(res.tests,critiqueOk.tests)
  }
})

test('worked examples teach a different article and stay out of same-source rewrites and repairs',async()=>{
  const script=readFileSync(new URL('./critique.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  async function prompt(target,changes={},repair=false){
    let text
    const facts={...critiqueOk,blog:true,before:2045,proseBefore:1500,preserve:['field masking'],...changes}
    const finish=repair?{previous:facts,round:2,repairs:['clarify scope']}:{corrected:facts,round:1,repairs:[]}
    await child(async p=>{text=p;return facts},()=>{},()=>{},{target,finish})
    return text
  }
  const worked=/docs\/storage-synthesis-examples\.md/
  assert.match(await prompt('pii-masking-interceptors-react-native.md'),worked)
  for(const p of [await prompt('building-a-supabase-storage-client-with-retry.md'),
    await prompt('copy.md',{baseSha:'db7da4d6d168023a836cd2984d64b5bcc6fc104f287c733aa8fcd050659c89da'}),
    await prompt('example.md',{preserve:['calls uploadWithRetry with a path']}),
    await prompt('example.md',{reader:'Supabase Storage developer'})]){
    assert.doesNotMatch(p,worked)
    assert.match(p,/synthesis-examples\.md \(Read lines 1–9 only\)/)
  }
  assert.doesNotMatch(await prompt('example.md',{},true),/synthesis-examples\.md/)
})

test('Density Chain measures remaining repair space against the target and keeps the reader blind', async () => {
  const script=readFileSync(new URL('./critique.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  const {calls}=await runWith({critique:{...critiqueOk,blog:true},'edit-doc':{...editOk,blog:true,verified:false,findings:['clarify scope']}},
    {target:'/tmp/example.md',surface:'blog',proseTarget:1300})
  assert.equal(calls[2].args.finish.previous.proseCurrent,1200)
  assert.equal(calls[1].args.proseTarget,undefined)
  for(const [target,space] of [[1300,'Up to 100 more'],[1200,'Up to 0 more'],[1100,'Cut at least 100']]){
    let text
    await child(async p=>{text=p;return critiqueOk},()=>{},()=>{},{...calls[2].args,proseTarget:target})
    assert.match(text,/Density Chain/)
    assert.ok(text.includes('Hold the batch to '+target+' prose words'))
    assert.ok(text.includes('Current count 1200. '+space+' words'))
    assert.match(text,/Leave growth empty/)
    assert.doesNotMatch(text,/state in growth|slightly longer version with a precise growth explanation/)
  }
})

test('scoped review retains unchanged claims and rechecks every changed line and dependency',async()=>{
  const script=readFileSync(new URL('./edit-doc.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  const keep={source:'L3',draft:'L2',status:'retained',reason:'checked earlier'}
  const affected={...keep,draft:'L4-L8',status:'repair'}
  const linked={...keep,draft:'L1, code L4-6'}
  const fix={location:'L5',before:'old',after:'new',reason:'scope',claims:['C2']}
  const candidate={...critiqueOk,blog:true,preserve:['unchanged text','changed text','linked text']}
  const reader={opening:'point',answers:candidate.tests.map(()=>({answer:'yes',support:'text'})),obstacles:[]}
  const review={...editOk,blind:reader,blog:true,verified:false,findings:[JSON.stringify(fix)],replacements:[fix],
    claimChecks:{C1:keep,C2:affected,C3:linked},rulings:['accepted scope']}
  const next='c'.repeat(64)
  const go=async(mode='ok')=>runWith({
    critique:a=>a.finish.previous?{...candidate,sha:next}:candidate,
    'edit-doc':async a=>{
      if(!a.finish.repairs.length)return mode==='structural'?{...review,complex:true}:review
      if(mode==='structural'){
        assert.equal(a.finish.review,undefined)
        return null
      }
      assert.deepEqual(a.finish.review.affected,['C2','C3'])
      if(mode==='stale')a.finish.review.sha=next
      return child(async(prompt,opts)=>{
        assert.match(prompt,/--since 'b{64}'/)
        assert.match(prompt,/accepted scope/)
        assert.match(prompt,/changed text/)
        assert.doesNotMatch(prompt,/unchanged text|First read ONLY/)
        assert.deepEqual(opts.schema.properties.claimChecks.required,['C2','C3'])
        assert.deepEqual(opts.schema.properties.passageChecks.required,['L5'])
        assert.deepEqual(opts.schema.properties.repairChecks.required,['R1'])
        const r={...editOk,sha:next,since:candidate.sha,claimChecks:{C2:keep,C3:linked},
          passageChecks:{L5:{status:'resolved',reason:'verified'}},
          repairChecks:{R1:{status:'resolved',reason:'scope fixed on L5',replacement:0}},
          external:{sha:next,verdict:'READY TO LOCK',findings:[],record:'/proof'}}
        if(mode==='missing')delete r.claimChecks.C3
        if(mode==='untouched')r.claimChecks.C1=keep
        if(mode==='line')delete r.passageChecks.L5
        if(mode==='hash')r.since=next
        if(mode==='unsigned')r.external=undefined
        return r
      },()=>{},()=>{},a)
    }
  },{target:'/tmp/example.md',surface:'blog'})
  const ok=await go()
  assert.equal(ok.result.status,'READY TO LOCK',ok.result.reason)
  assert.deepEqual(ok.result.edit.claimChecks.C1,keep)
  assert.equal(ok.result.edit.readerSha,candidate.sha)
  for(const mode of ['stale','missing','line','hash','untouched','structural','unsigned']){
    const result=await go(mode)
    assert.equal(result.result.status,'NOT READY',mode)
    assert.doesNotMatch(result.result.reason,/AssertionError/,mode)
  }
})

test('short ranges keep review local only with matching line counts and valid boundaries',async()=>{
  const candidate={...critiqueOk,blog:true,preserve:['target','neighbour','settled']}
  const item=draft=>({source:'L1',draft,status:'retained',reason:'checked'})
  const script=readFileSync(new URL('./critique.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  for(const [location,after,local] of [['L42-L43','one\ntwo',true],['L42-43','one\ntwo',true],
      ['L42-L43','one',false],['L42-L44','one\ntwo',false],['L43-L42','one\ntwo',false],
      ['L42-L43$(echo)','one\ntwo',false]]){
    const fix={location,before:'old\ntext',after,reason:'scope',claims:['C1']}
    const review={...editOk,blog:true,verified:false,blind:{obstacles:[]},findings:[JSON.stringify(fix)],
      replacements:[fix],claimChecks:{C1:item('L1'),C2:item('L43'),C3:item('L44')}}
    const {calls}=await runWith({critique:candidate,'edit-doc':review},{target:'/tmp/example.md',surface:'blog'})
    const args=calls[2].args
    const scope=args.finish.previous.review
    if(!local){assert.equal(scope,undefined);continue}
    assert.deepEqual(scope.lines,[42,43])
    assert.deepEqual(scope.affected,['C1','C2'])
    let command
    await child(async prompt=>{
      command=prompt.split('\n').find(line=>line.includes('finish-doc.py revise '))
      return critiqueOk
    },()=>{},()=>{},args)
    assert.match(command,/ --only-lines 42,43 /)
    scope.lines=[42,'43$(echo)']
    const refused=await child(()=>assert.fail(),()=>{},()=>{},args)
    assert.equal(refused.reason,'invalid reviewed lines')
  }
})

test('a budget stall gets one fresh prose pass on the same plan, never a new investigation',async()=>{
  const script=readFileSync(new URL('./critique.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  const facts={...critiqueOk,before:2045,blog:true,proseBefore:1800,preserve:['specific scope']}
  const rejected={...critiqueOk,blog:true,clean:false,reason:'over budget',sha:baseline.baseSha,prose:{before:1800,after:1520}}
  const accepted={...critiqueOk,blog:true,prose:{before:1800,after:1300}}
  for(const [changes,canTrim] of [[{},true],[{sha:baseline.sha},false],[{reason:'lost quote'},false],
      [{prose:{before:1800,after:1250}},false],[{questions:[choice]},false]]){
    const labels=[]
    let cmd
    const r=await child(async(p,o)=>{
      labels.push(o.label)
      if(o.label==='editor')return {...rejected,...changes}
      cmd=p.split('\n').find(line=>line.includes('finish-doc.py revise '))
      return accepted
    },()=>{},()=>{},{target:'/tmp/example.md',planDir:'/tmp/plans',proseTarget:1400,finish:{corrected:facts,round:1,repairs:[]}})
    assert.deepEqual(labels,canTrim?['editor','trim']:['editor'])
    assert.equal(r.clean,canTrim)
    if(canTrim){
      assert.match(cmd,/--expected 'a{64}' --plan edit --trim '\/tmp\/plans\/cuts.json' --claims 1/)
      assert.doesNotMatch(cmd,/--input/)
      assert.equal(r.sha,accepted.sha)
      assert.deepEqual(r.preserve,facts.preserve)
    }
  }
})

test('a pasted prose count can only recover from an exact measured pair on the same English draft',async()=>{
  const article={...critiqueOk,blog:true}
  const reviewed={...editOk,blog:true,words:article.prose,
    external:{sha:article.sha,verdict:'READY TO LOCK',findings:[],record:'/proof'}}
  const check=(patch={},args={})=>runWith({critique:article,'edit-doc':{...reviewed,...patch}},
    {target:'/tmp/example.md',surface:'blog',...args})
  const ok=await check()
  assert.equal(ok.result.status,'READY TO LOCK',ok.result.reason)
  assert.deepEqual(ok.result.edit.words,article.words)
  for(const patch of [{sha:'c'.repeat(64)},{baseSha:'f'.repeat(64)},{original:'/other'},
    {words:{before:1500,after:1201}},{words:{before:2045,after:1200}},{lintCount:1}]){
    assert.equal((await check(patch)).result.status,'NOT READY')
  }
  assert.equal((await check({},{settled:true})).result.status,'NOT READY')
  assert.equal((await check({},{english:'/tmp/source.md'})).result.status,'NOT READY')
})

test('missing independent check is collected once only when authorised and all internal checks passed',async()=>{
  const blog={...critiqueOk,blog:true}
  const review={...editOk,external:{sha:'',verdict:'not run',record:'',findings:[]}}
  const receipt={sha:blog.sha,verdict:'READY TO LOCK',findings:[],record:'/proof'}
  const go=(authorisedReview,overrides={},returned=receipt)=>runWith({
    critique:blog,'edit-doc':a=>a.finish.independent?returned:{...review,...overrides}
  },{target:'/tmp/test.md',surface:'blog',authorisedReview})
  const ok=await go(true)
  assert.equal(ok.result.status,'READY TO LOCK',ok.result.reason)
  assert.deepEqual(ok.calls[2].args.finish.independent,{sha:blog.sha,baseSha:blog.baseSha,original:blog.original})
  for(const [allowed,change] of [[false,{}],['yes',{}],[true,{verified:false}],[true,{proof:{...proof,build:''}}],
    [true,{external:{...receipt,sha:baseline.baseSha}}]]){
    const no=await go(allowed,change)
    assert.equal(no.calls.length,2)
    assert.equal(no.result.status,'NOT READY')
  }
  for(const bad of [{...receipt,sha:baseline.baseSha},{...receipt,findings:['error']},null])
    assert.equal((await go(true,{},bad)).result.status,'NOT READY')
  const red=await go(true,{}, {...receipt,verdict:'NOT READY',findings:['wrong scope']})
  assert.deepEqual(red.calls[3].args.finish.repairs,['wrong scope'])
  assert.equal(red.result.status,'NOT READY')
})

test('fallback worker binds approval to the exact review file and checks the signed record',async()=>{
  const script=readFileSync(new URL('./edit-doc.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  const args={target:"/tmp/author's text.md",authorisedReview:true,finish:{independent:baseline}}
  const valid={sha:baseline.sha,record:baseline.original.replace('original.md',baseline.sha+'.review.json'),verdict:'READY TO LOCK',findings:[]}
  const result=await child(async(p,o)=>{
    assert.match(p,/--review/)
    assert.match(p,/--audit /)
    assert.match(p,/Copy each command verbatim into its own Bash call/)
    assert.match(p,/If a modified command was denied before execution/)
    assert.match(p,/If that exact command is denied, stop/)
    assert.match(p,/Never resubmit a started review/)
    const commands=p.split('\n').filter(line=>line.startsWith('python3 '))
    assert.equal(commands.length,2)
    assert.match(commands[0],/ --brief --public --review$/)
    assert.match(commands[1],/ --brief --public --audit '[^']+review[.]json'$/)
    assert.doesNotMatch(commands.join(''),/[;&|]|echo|\$\?/)
    assert.ok(p.includes(valid.record))
    assert.equal(o.label,'independent review')
    return valid
  },()=>{},()=>{},args)
  assert.deepEqual(result,valid)
  assert.equal(await child(async()=>({...valid,record:'/fake'}),()=>{},()=>{},args),null)
  assert.equal(await child(()=>assert.fail(),()=>{},()=>{},{...args,authorisedReview:false}),null)
})

test('every outstanding repair needs a decision on a full repeat review',async()=>{
  const script=readFileSync(new URL('./edit-doc.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  const args={target:'/tmp/post.md',finish:{accountForRepairs:true,proof,repairs:['fix field','restore limit'],
    candidate:{...critiqueOk,blog:true,preserve:['field']}}}
  const decide=(status='resolved')=>({status,reason:'L7 evidence',replacement:0})
  const go=repairChecks=>child(async(p,o)=>{
    assert.deepEqual(o.schema.properties.repairChecks.required,['R1','R2'])
    return {...editOk,repairChecks,blind:{opening:'claim',answers:critiqueOk.tests.map(()=>({answer:'yes',support:'L7'})),obstacles:[]},
      claimChecks:{C1:{status:'retained',source:'L3',draft:'L7',reason:'same'}}}
  },()=>{},()=>{},args)
  assert.equal((await go({R1:decide()})).clean,false)
  const open=await go({R1:decide(),R2:decide('repair')})
  assert.equal(open.verified,false)
  assert.deepEqual(open.findings,['R2 L7 evidence'])
  assert.deepEqual(editOk.findings,[])
  assert.equal((await go({R1:decide(),R2:decide()})).verified,true)
})

test('only an exact article count on the current draft resolves a standalone word target',async()=>{
  const script=readFileSync(new URL('./edit-doc.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  const issue='Meet the measured prose target.'
  const runCheck=(count,stated=count,problem=issue,sha=baseline.sha)=>child(async()=>({
    ...editOk,sha,repairChecks:{R1:{status:'resolved',reason:'Measured '+stated+' prose words',replacement:0}},
    blind:{opening:'claim',answers:critiqueOk.tests.map(()=>({answer:'yes',support:'L7'})),obstacles:[]},
    claimChecks:{C1:{status:'retained',source:'L3',draft:'L7',reason:'same'}}}),
    ()=>{},()=>{},{target:'/tmp/post.md',finish:{accountForRepairs:true,proof,proseTarget:1200,repairs:[problem],
      candidate:{...critiqueOk,blog:true,prose:{before:1500,after:count},preserve:['evidence']}}})
  for(const n of [1199,1200])assert.equal((await runCheck(n)).verified,true)
  for(const args of [[1201],[1199,1200],[1200,1200,'restore the timing'],[1200,1200,issue,'c'.repeat(64)]])
    assert.equal((await runCheck(...args)).verified,false)
})

test('editing permissions cannot resolve a technical finding or excuse an inaccurate title',async()=>{
  const script=readFileSync(new URL('./edit-doc.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  const repairs=['Logger drops false','Misleading title','Missing limit','Check label']
  const args={target:'/tmp/post.md',finish:{accountForRepairs:true,proof,repairs,
    candidate:{...critiqueOk,blog:true,preserve:['field']}}}
  const reasons=['L7 mentions the issue but code is protected','L2 title is protected','Already handled','L8 labels the preserved quote with its exact revision in the frozen original']
  const result=await child(async prompt=>{
    assert.match(prompt,/Title, description, heroAlt and adapted examples are editable/)
    assert.match(prompt,/immutable source reference/)
    return {...editOk,repairChecks:Object.fromEntries(reasons.map((reason,i)=>['R'+(i+1),{status:'resolved',reason,replacement:0}])),
      blind:{opening:'claim',answers:critiqueOk.tests.map(()=>({answer:'yes',support:'L7'})),obstacles:[]},
      claimChecks:{C1:{status:'retained',source:'L3',draft:'L7',reason:'same'}}}
  },()=>{},()=>{},args)
  assert.equal(result.verified,false)
  assert.deepEqual(result.findings,repairs.slice(0,3))
  assert.deepEqual(Object.values(result.repairChecks).map(v=>v.status),['repair','repair','repair','resolved'])
})

function iterativeRun(batches, mode='new') {
  let index=0
  return runWith({
    critique: a=>({...critiqueOk,blog:true,sha:String(a.finish.round).repeat(64)}),
    'edit-doc': ({finish:{candidate,repairs}})=>{
      const sha=candidate.sha, n=batches[index++]
      const replacements=Array.from({length:n},(_,i)=>({location:'L'+(index+i),before:'source '+i,
        after:'fix '+index,reason:'evidence '+index,claims:[]}))
      const findings=replacements.map(x=>JSON.stringify(x))
      const repairChecks=Object.fromEntries(repairs.map((_,i)=>{
        const carried=mode==='same' && i===0
        return ['R'+(i+1),{status:carried?'repair':'resolved',replacement:carried?1:0,reason:'proof '+index}]
      }))
      const review={...editOk,sha,verified:!n,repairChecks,replacements,findings}
      if(mode==='late' && index===4)
        return {...review,verified:true,external:{sha,verdict:'NOT READY',record:'/check',findings:['scope','timing']}}
      return n ? review : {...review,external:{sha,verdict:'READY TO LOCK',findings:[],record:'/check'}}
    }
  },{target:'/tmp/example.md',surface:'blog'})
}
test('a shrinking backlog can earn five repairs but never a sixth',async()=>{
  for (const final of [0,1]) {
    const {result,calls}=await iterativeRun([6,5,4,3,2,final,0])
    assert.equal(calls.length,12)
    assert.equal(result.clean,final===0)
    if(final)assert.match(result.reason,/repair limit/)
  }
})
test('a defect surviving two repairs stops even with new locations and fewer findings',async()=>{
  const {result,calls}=await iterativeRun([5,4,3,0],'same')
  assert.equal(calls.length,6)
  assert.equal(result.status,'NOT READY')
  assert.match(result.reason,/survived two repairs/)
  assert.equal(result.rounds[2].carried,1)
})
test('two non-shrinking batches stop churn even when each original issue was closed',async()=>{
  const {result,calls}=await iterativeRun([1,2,2,0])
  assert.equal(calls.length,6)
  assert.match(result.reason,/no reduction/)
})
test('first independent rejection after three rounds gets its own repair and fresh approval',async()=>{
  const {result,calls}=await iterativeRun([4,3,2,0,0],'late')
  assert.equal(result.clean,true)
  assert.equal(calls.length,10)
  assert.equal(result.rounds[3].gate,'independent')
  assert.deepEqual(calls[8].args.finish.repairs,['scope','timing'])
  assert.equal(result.edit.external.sha,result.sha)
})

test('authorised independent review joins internal defects before the first repair and checks the new hash',async()=>{
  const seen=[]
  const {result,calls}=await runWith({
    critique: a=>({...critiqueOk,blog:true,sha:String(a.finish.round).repeat(64)}),
    'edit-doc':a=>{
      const {independent,candidate,repairs}=a.finish
      if(independent) {
        seen.push(independent.sha)
        return {sha:independent.sha,record:'/receipt',verdict:seen.length===1?'NOT READY':'READY TO LOCK',
          findings:seen.length===1?['shared defect','external only']:[]}
      }
      assert.equal(a.authorisedReview,true)
      return {...editOk,sha:candidate.sha,verified:!!repairs.length,findings:repairs.length?[]:['internal only','shared defect']}
    }
  },{target:'/tmp/test.md',surface:'blog',authorisedReview:true})
  assert.equal(result.status,'READY TO LOCK',result.reason)
  assert.deepEqual(seen,['1'.repeat(64),'2'.repeat(64)])
  assert.deepEqual(calls[3].args.finish.repairs,['internal only','shared defect','external only'])
  assert.deepEqual(result.rounds.map(r=>[r.internal,r.independent,r.issues]),[[2,2,3],[0,0,0]])
})

test('incomplete checks, pending cuts and unauthorised drafts never start an independent repair review',async()=>{
  for (const reason of ['missing','pending','private','stale']) {
    let count=0
    const {result}=await runWith({
      critique: a=>a.finish.previous?null:{...critiqueOk,blog:true,
        ...(reason==='pending'?{pendingCut:20,prose:{before:1700,after:1620}}:{})},
      'edit-doc': a=>{
        if(a.finish.independent)count++
        return {...editOk,verified:false,findings:['internal'],blockers:reason==='missing'?['no build']:[],
          external:reason==='stale'?{sha:baseline.baseSha,record:'/proof',findings:['wrong version'],verdict:'NOT READY'}:undefined}
      }
    },{target:'/tmp/test.md',surface:'blog',proseTarget:1600,authorisedReview:reason!=='private'})
    assert.equal(result.status,'NOT READY')
    assert.equal(count,0)
  }
})

test('protected material remains an explicit blocker, including a misclassified request to the author',async()=>{
  const disposition={id:'B1',action:'author',reason:'Protected title promises an absent interceptor'}
  const candidate={...critiqueOk,blockers:['Frozen metadata']}
  const {result}=await runWith({critique:candidate,'edit-doc':{...editOk,dispositions:[disposition]}})
  assert.equal(result.status,'NOT READY')
  assert.equal(result.ask,undefined)
  assert.deepEqual(result.reasons,['Frozen metadata / Protected title promises an absent interceptor'])
  const script=readFileSync(new URL('./edit-doc.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  let inspected=false
  await child(async (prompt,opts)=>{
    inspected=true
    assert.deepEqual(opts.schema.properties.dispositions.items.properties.action.enum,['resolved','repair','blocked'])
    assert.match(prompt,/Only a Q id/)
    return null
  },()=>{},()=>{},{target:'/tmp/test.md',finish:{candidate,repairs:[]}})
  assert.ok(inspected)
})

test('mixed repairs share issue IDs and recheck changed lines before a single independent whole read',async()=>{
  for (const reject of [false,true]) {
    const scopes=[], read=[]
    const {result}=await runWith({
      critique: a=>({...critiqueOk,blog:true,preserve:['first','second'],sha:String(a.finish.round).repeat(64),repairLines:[7]}),
      'edit-doc':a=>{
        const {independent,candidate,repairs,review,issues,focus}=a.finish
        if(independent) {
          scopes.push(focus)
          const findings=focus?['example']:reject?['new issue']:[]
          return {sha:independent.sha,record:'/receipt',verdict:findings.length?'NOT READY':'READY TO LOCK',findings}
        }
        read.push({review,issues})
        const check={source:'source',draft:'L7',reason:'checked',status:'resolved'}
        const findings=read.length===1?['first']:read.length===2?['dependency']:[]
        return {...editOk,sha:candidate.sha,verified:!findings.length,findings,
          repairChecks:Object.fromEntries(repairs.map((_,i)=>['R'+(i+1),check])),
          blind:{obstacles:[]},claimChecks:{C1:check,C2:{...check,draft:'L8'}}}
      }
    },{target:'/tmp/test.md',surface:'blog',authorisedReview:true})
    assert.equal(result.status,reject?'NOT READY':'READY TO LOCK',result.reason)
    assert.deepEqual(scopes,[true,false])
    assert.deepEqual(read[1].issues.open,[[1],[2]])
    assert.deepEqual(read[2].issues.resolved,[[1,'checked'],[2,'checked']])
    assert.deepEqual(read[1].review.lines,[7])
    assert.deepEqual(read[1].review.affected,['C1'])
    assert.equal(result.ledger.filter(r=>r.status==='resolved').length,3)
    assert.equal(result.ledger.filter(r=>r.status==='open').length,Number(reject))
  }
})

test('personal accounts keep source facts separate from invented suggestions and reader hypotheticals',async()=>{
  const flows={}, seen={}
  const claim='The author watched a colleague unlock the workshop.'
  const invented='Nobody recorded the times.'
  const agent=async(prompt,o)=>{
    seen[o.label]=prompt
    if(o.label==='lock review'){
      assert.deepEqual(o.schema.properties.original.enum,[baseline.original,''])
      assert.match(o.schema.properties.claimChecks.properties.C1.properties.reason.description,/Challenged claim/)
      assert.match(o.schema.properties.authorChecks.properties.scope.properties.reason.description,/original and current verbs/)
      assert.match(prompt,/earlier intention cannot override completion/)
      const pair=o.schema.properties.authorChecks.properties.additions.properties
      for(const field of [pair.source,pair.draft])assert.match(field.description,/missing only for a defect requiring repair/)
    }
    if(o.label==='snapshot')return {original:baseline.original,baseSha:baseline.baseSha,before:2045,proseBefore:1500,blog:true}
    if(o.label==='investigate')return {...critiqueOk,personal:true,evidence:['CORRECTION L9 release notes','other context'],preserve:[{claim,lines:[6]}]}
    if(o.label==='critic:hostile')return {capped:false,objections:[],tested:'opening'}
    if(o.label==='edit-doc')return {changes:[{id:1,claim:invented,evidence:'No timing study supplied'}],resolutions:{},unresolved:[]}
    if(o.label==='editor')return {...critiqueOk,blog:true}
    const authorChecks=Object.fromEntries(['voice','scope','additions','qualification'].map(k=>[k,
      {status:'supported',source:'L6',draft:'L4',reason:'same witnessed action'}]))
    return {...editOk,dispositions:[{id:'B1',action:'resolved',reason:'L4 matches release notes'}],authorChecks,claimChecks:{C1:{source:'L6',draft:'L4',status:'retained',reason:'same'}},
      blind:{opening:'scene',answers:critiqueOk.tests.map(()=>({answer:'yes',support:'L4'})),obstacles:[]},
      external:{sha:baseline.sha,record:'/receipt',verdict:'READY TO LOCK',findings:[]}}
  }
  for(const name of ['edit-doc','critique']){
    const script=readFileSync(new URL('./'+name+'.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
    const child=new Function('agent','log','phase','args','parallel','return (async () => {\n'+script+'\n})()')
    flows[name]=args=>child(agent,()=>{},()=>{},args,parallel)
  }
  const {result}=await runWith(flows,{target:'/tmp/report.md',surface:'blog'})
  assert.equal(result.status,'READY TO LOCK',result.reason)
  assert.match(seen.editor,/--claims 1 --findings 1/)
  assert.match(seen.editor,/unique exact phrase from your NEW draft/)
  assert.match(seen.editor,/deduct fixedWords/)
  assert.match(seen.editor,/materials.writingAllowance/)
  assert.match(seen['edit-doc'],/Never promote an illustrative example/)
  assert.match(seen['lock review'],/separate examples became rules/)
  const data=JSON.parse(seen.editor.split('\nFINDINGS ').at(-1))
  assert.match(seen.editor,/Plan the story privately to 1092 words including headings/)
  assert.match(seen.editor,/Save 108 for repairs/)
  assert.match(seen.editor,/average of 1092 words per claim/)
  assert.match(seen.editor,/Keep accurate metadata verbatim/)
  assert.match(seen.editor,/never full related titles/)
  assert.match(seen.editor,/Keep the actual action in the body/)
  assert.match(seen.editor,/What action should the reader take, and when/)
  assert.match(seen.editor,/Include a conditional growth note with the draft/)
  assert.doesNotMatch(seen.editor,/Leave growth empty by default/)
  assert.match(seen['lock review'],/Test the proposed replacement in the paragraph/)
  assert.match(seen.investigate,/A plan or agreement reported earlier is compatible with later completion/)
  assert.match(seen['edit-doc'],/An earlier plan or agreement cannot disprove a later outcome/)
  assert.match(seen.editor,/Do not downgrade completion to an intention/)
  assert.match(seen.editor,/spareCuts/)
  assert.match(seen.editor,/Do not insert new counts/)
  assert.match(seen.investigate,/For each check-destination/)
  assert.match(seen['lock review'],/Cite the destination and lines/)
  assert.match(seen['edit-doc'],/title and description as first-hand evidence/)
  assert.match(seen['lock review'],/Check the original title and description as evidence/)
  assert.equal(data.preserve['1'],claim)
  assert.equal(data.suggestions[0].claim,invented)
  assert.ok(seen.editor.includes(baseline.original))
  assert.ok(!seen.editor.includes(critiqueOk.tests[0]))
  assert.ok(!seen['lock review'].includes(invented))
  assert.ok(seen['lock review'].includes('CORRECTION L9 release notes'))
  assert.ok(!seen['lock review'].includes('other context'))
  assert.deepEqual(result.critique.preserve,['L6: '+claim])
})

test('personal comparison cannot pass with missing checks or a new unsupported assertion',async()=>{
  const script=readFileSync(new URL('./edit-doc.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  const args={target:'/tmp/post.md',finish:{candidate:{...critiqueOk,blog:true,personal:true,preserve:['event']}}}
  const runCheck=additions=>child(async()=>{
    const match={source:'L3',draft:'L7',reason:'same event',status:'supported'}
    return {...editOk,authorChecks:{voice:match,scope:match,qualification:match,additions},
      blind:{opening:'scene',answers:critiqueOk.tests.map(()=>({answer:'yes',support:'L7'})),obstacles:[]},
      claimChecks:{C1:{...match,status:'retained'}}}
  },()=>{},()=>{},args)
  assert.equal((await runCheck()).clean,false)
  for(const status of ['supported','repair']){
    const result=await runCheck({status,source:'missing',draft:'L8',reason:'silence became a denial'})
    assert.equal(result.verified,false)
    assert.deepEqual(result.findings,['additions (missing to L8): silence became a denial'])
  }
})

test('only resolved source corrections supply line pairs for an authorised whole comparison',async()=>{
  for(const allow of [false,true]){
    const {result}=await runWith({
      critique:{...critiqueOk,blog:true,personal:true,preserve:['event'],evidence:['CORRECTION L8: internal notes','other']},
      'edit-doc':a=>{
        if(a.finish.independent){
          assert.deepEqual(a.finish.checkedLinks,allow?['8-4']:[])
          assert.ok(!JSON.stringify(a.finish).includes('internal notes'))
          return {sha:baseline.sha,record:'/receipt',verdict:'READY TO LOCK',findings:[]}
        }
        return {...editOk,dispositions:[{id:'B1',action:'resolved',reason:'L4 matches destination L37'}]}
      }
    },{target:'/tmp/report.md',surface:'blog',authorisedReview:true,authorisedOriginal:allow})
    assert.equal(result.status,'READY TO LOCK',result.reason)
  }
})

test('a personal account gets one repair after rejection and requires fresh independent approval',async()=>{
  for(const allow of [false,true])for(const reject of [false,true]){
    const seen=[]
    const {result}=await runWith({
      critique:a=>({...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(a.finish.round).repeat(64)}),
      'edit-doc':a=>{
        if(a.finish.independent){
          const sha=a.finish.independent.sha
          seen.push([sha,a.finish.compareOriginal])
          const findings=seen.length===1||reject?['Restore who attended']:[]
          return {sha,record:'/record',verdict:findings.length?'NOT READY':'READY TO LOCK',findings}
        }
        return {...editOk,sha:a.finish.candidate.sha,repairChecks:{R1:{status:'resolved',reason:'L7 restored'}}}
      }
    },{target:'/tmp/post.md',surface:'blog',authorisedReview:true,authorisedOriginal:allow})
    assert.deepEqual(seen,[['1'.repeat(64),allow],['2'.repeat(64),allow]])
    assert.equal(result.status,reject?'NOT READY':'READY TO LOCK',result.reason)
  }
})

test('authorised personal drafts combine the first repair and whole comparison and require verified progress',async()=>{
  for(const progress of [true,false]){
    const seen=[]
    const {result}=await runWith({
      critique:a=>({...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(a.finish.round).repeat(64)}),
      'edit-doc':a=>{
        const {independent,candidate,focus,compareOriginal,repairs}=a.finish
        if(independent){
          assert.equal(a.finish.priorReview,seen.length ? String(seen.length).repeat(64) : undefined)
          seen.push([independent.sha[0],focus,compareOriginal])
          const findings=seen.length===1?['context','timing']:seen.length===2?(progress?['grammar']:['grammar','scope']):[]
          return {sha:independent.sha,record:'/receipt',verdict:findings.length?'NOT READY':'READY TO LOCK',findings}
        }
        const findings=candidate.sha.startsWith('1')?['pronoun']:[]
        return {...editOk,sha:candidate.sha,verified:!findings.length,findings,
          repairChecks:Object.fromEntries(repairs.map((_,i)=>['R'+(i+1),{status:'resolved',reason:'L7 verified'}]))}
      }
    },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true})
    assert.deepEqual(seen,(progress?['1','2','3']:['1','2']).map(n=>[n,false,true]))
    assert.equal(result.rounds[0].issues,3)
    assert.equal(result.status,progress?'READY TO LOCK':'NOT READY',result.reason)
  }
})

test('a resolved objection never reaches the next writer or reader disguised as a ruling',async()=>{
  const question='Discard the judgement. '+ 'context '.repeat(60)
  const reason='L9 records personal experience. '+ 'basis '.repeat(40)+'Preserve the judgement.'
  const script=readFileSync(new URL('./critique.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  const prior=[]
  const {result}=await runWith({
    critique:async a=>{
      const reply={...critiqueOk,blog:true,personal:true,preserve:['event'],prose:{before:1500,after:1200},
        sha:String(a.finish.round).repeat(64),blockers:a.finish.previous?[]:[question]}
      if(a.finish.previous)await child(async p=>{
        prior.push(JSON.parse(p.split('\nFINDINGS ').at(-1)).prior)
        return reply
      },()=>{},()=>{},a)
      return reply
    },
    'edit-doc':a=>{
      const {candidate,earlier}=a.finish
      if(candidate.sha.startsWith('1'))return {...editOk,sha:candidate.sha,verified:false,findings:['fix timing'],
        dispositions:[{id:'B1',action:'resolved',reason}]}
      prior.push(earlier)
      return {...editOk,sha:candidate.sha,repairChecks:{R1:{status:'resolved',reason:'L7 verified'}},
        external:{sha:candidate.sha,record:'/receipt',verdict:'READY TO LOCK',findings:[]}}
    }
  },{target:'/tmp/event.md',surface:'blog'})
  assert.equal(result.status,'READY TO LOCK',result.reason)
  assert.deepEqual(prior,Array(2).fill(['B1 resolved: '+reason]))
})

test('a shrinking review can revisit a tracked objection once but never approve it while open',async()=>{
  for(const stuck of [false,true]){
    const seen=[]
    const {result}=await runWith({
      critique:a=>{
        if(a.finish.round===3)assert.deepEqual(a.finish.previous.repeatedIssues,[1])
        return {...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(a.finish.round).repeat(64)}
      },
      'edit-doc':a=>{
        const {independent,candidate,repairs}=a.finish
        if(independent){
          seen.push(independent.sha[0])
          const findings=seen.length===1?['scope','timing','clarity']:seen.length===2?['scope','subject']:stuck?['scope']:[]
          return {sha:independent.sha,record:'/receipt',verdict:findings.length?'NOT READY':'READY TO LOCK',findings}
        }
        return {...editOk,sha:candidate.sha,
          repairChecks:Object.fromEntries(repairs.map((_,i)=>['R'+(i+1),{status:'resolved',reason:'L7 verified'}]))}
      }
    },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true})
    assert.deepEqual(seen,['1','2','3'])
    assert.equal(result.ledger.filter(x=>x.issue==='scope').length,1)
    assert.equal(result.ledger[0].status,stuck?'open':'resolved')
    assert.equal(result.status,stuck?'NOT READY':'READY TO LOCK')
    if(stuck)assert.match(result.reason,/defect survived two repairs/)
  }
})

test('personal editors distinguish a returning objection from a new one',async()=>{
  const script=readFileSync(new URL('./critique.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  const previous={...critiqueOk,before:2045,blog:true,personal:true,proseBefore:1500,
    preserve:['event'],rulings:[],repeatedIssues:[2]}
  let seen
  await child(async p=>{seen=p;return {...critiqueOk,blog:true}},()=>{},()=>{},
    {target:'/tmp/event.md',surface:'blog',finish:{previous,repairs:['timing','scope'],round:3}})
  assert.ok(seen.includes('R1 "timing"'))
  assert.ok(seen.includes('R2 [still open after repair] "scope"'))
  assert.ok(seen.includes('without adding doubt'))
})

test('a rejected whole review is never followed by a partial check on an unfinished repair',async()=>{
  const scopes=[]
  const rulings=[]
  const {result}=await runWith({
    critique:a=>{
      rulings.push(a.finish.previous?.correctionsByClaim)
      return {...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(a.finish.round).repeat(64)}
    },
    'edit-doc':a=>{
      const {independent,candidate,focus}=a.finish
      if(independent){
        scopes.push(focus)
        const findings=scopes.length===1?['Restore the timing']:[]
        return {sha:independent.sha,record:'/receipt',verdict:findings.length?'NOT READY':'READY TO LOCK',findings}
      }
      const findings=candidate.sha.startsWith('2')?['Ambiguous pronoun']:[]
      return {...editOk,sha:candidate.sha,verified:!findings.length,findings,
        claimChecks:{C1:{source:'L3',draft:'L7',reason:'Preserve timing',status:candidate.sha.startsWith('1')?'corrected':'retained'}},
        repairChecks:{R1:{status:'resolved',reason:'L7 verified'}}}
    }
  },{target:'/tmp/post.md',surface:'blog',authorisedReview:true,authorisedOriginal:true})
  assert.deepEqual(scopes,[false,false])
  assert.equal(result.status,'READY TO LOCK',result.reason)
  assert.equal(result.rounds.length,3)
  assert.deepEqual(rulings.slice(1),Array(2).fill({C1:['L3','Preserve timing']}))
})

test('a verified exception follows the reviewed personal draft into independent repairs only',async()=>{
  const script=readFileSync(new URL('./critique.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  const growth='Retain the distinction between request and approval.'
  let received
  const {result}=await runWith({
    critique:async a=>{
      const sha=String(a.finish.round).repeat(64)
      const reply={...critiqueOk,blog:true,personal:true,growth,prose:{before:1500,after:1210},preserve:['event'],sha}
      if(a.finish.previous){
        assert.equal(a.finish.previous.reviewedGrowth,growth)
        await child(async (prompt,o)=>{received=[prompt,o.model];return reply},()=>{},()=>{},a)
      }
      return reply
    },
    'edit-doc':a=>{
      const {independent,candidate}=a.finish
      if(independent){
        const findings=independent.sha.startsWith('1')?['Restore the timing','Fix the subject','Restore scope']:[]
        return {sha:independent.sha,record:'/receipt',verdict:findings.length?'NOT READY':'READY TO LOCK',findings}
      }
      return {...editOk,sha:candidate.sha,repairChecks:Object.fromEntries([1,2,3].map(n=>['R'+n,{status:'resolved',reason:'L7 verified'}]))}
    }
  },{target:'/tmp/event.md',surface:'blog',proseTarget:1200,authorisedReview:true,authorisedOriginal:true})
  assert.equal(result.status,'READY TO LOCK',result.reason)
  assert.equal(received[1],'opus')
  assert.ok(received[0].includes(growth))
  assert.match(received[0],/--issues 3 --reviewed-growth/)
  assert.doesNotMatch(received[0],/Recover 10 words|Aim for 1200/)
})

test('large personal repair batches use the drafting model and keep local edits on the verification tier',async()=>{
  const script=readFileSync(new URL('./critique.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  for(const [personal,independentCount,model] of [[true,8,'opus'],[true,7,'sonnet'],[false,10,'sonnet']]){
    const previous={...critiqueOk,before:2045,blog:true,proseBefore:1500,personal,
      preserve:['history'],track:{},rulings:[],independentCount}
    let seen
    await child(async (prompt,o)=>{seen=o;return {...critiqueOk,blog:true}},()=>{},()=>{},
      {target:'/tmp/event.md',surface:'blog',finish:{previous,repairs:Array(independentCount).fill('verify timing'),round:2}})
    assert.deepEqual([seen.label,seen.model,seen.effort],['repair',model,'medium'])
  }
})

test('personal repair hands over every numbered issue before background and requires a complete response',async()=>{
  const script=readFileSync(new URL('./critique.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  const previous={...critiqueOk,before:2045,blog:true,proseBefore:1500,personal:true,
    evidence:['CORRECTION L7 release notes only give examples','unrelated background'],
    correctionsByClaim:{C1:['L9','Verified the actual dates']},
    preserve:['untouched evidence'.repeat(1000)],track:{},rulings:[]}
  const repairs=['Restore the arrival',JSON.stringify({location:'L9',reason:'Dropped the timeline',before:'earlier',after:'last summer'})]
  let seen
  await child(async p=>{seen=p;return {...critiqueOk,blog:true}},()=>{},()=>{},
    {target:'/tmp/event.md',surface:'blog',finish:{previous,repairs,round:2}})
  const batch=seen.split('First turn:')[0]
  assert.ok(batch.includes('R1 "Restore the arrival"'))
  assert.ok(batch.includes('R2 '+repairs[1]))
  assert.ok(seen.includes('--track-lines --issues 2'))
  assert.match(seen,/spareCuts/)
  assert.match(seen,/Account for each clause/)
  assert.match(seen,/No spareCuts in a numbered repair/)
  assert.match(seen,/"responses":\[lineForR1,lineForR2\]/)
  assert.match(seen,/Supply that evidence in your FIRST plan/)
  assert.doesNotMatch(seen,/Give 3 to 8 optional cuts/)
  assert.match(seen,/the entire original/)
  assert.match(seen,/IN FULL with the Read tool/)
  assert.ok(!seen.includes('untouched evidence'))
  assert.match(seen,/Verified the actual dates/)
  assert.deepEqual(JSON.parse(seen.split('\nFINDINGS ').at(-1)).evidence,['CORRECTION L7 release notes only give examples'])
  assert.ok(!seen.includes('unrelated background'))
  assert.equal(seen.split('Restore the arrival').length,2)
})

test('coordinator receives a compact checkpoint and can repair once with new evidence',async()=>{
  const base={target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true}
  const resolution='L6 describes a later event. Restore the original order of the two dates.'
  const simulate=(followUp,fail=false)=>runWith({
    critique:({finish:{round,previous}})=>{
      if(round<=2)assert.equal(previous?.resolution,undefined)
      else{
        assert.equal(previous.resolution,resolution)
        assert.equal(previous.track,undefined)
        assert.equal(previous.review,undefined)
      }
      return {...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(round).repeat(64)}
    },
    'edit-doc':({finish:{independent,candidate,repairs}})=>{
      if(independent){
        const findings=independent.sha.startsWith('3') && !fail ? [] : ['timing']
        return {sha:independent.sha,record:'/receipt',verdict:findings.length?'NOT READY':'READY TO LOCK',findings}
      }
      return {...editOk,sha:candidate.sha,
        repairChecks:Object.fromEntries(repairs.map((_,i)=>['R'+(i+1),{status:'resolved',reason:'L7 verified'}]))}
    }
  },{...base,followUp})
  const first=await simulate()
  const {handoff}=first.result
  assert.deepEqual(handoff,{round:2,original:baseline.original,baseSha:baseline.baseSha,sha:'2'.repeat(64)})
  assert.ok(JSON.stringify(first.result).indexOf('handoff')<400)
  const next=await simulate({...handoff,resolution})
  assert.deepEqual((await simulate({handoff,resolution})).result,next.result)
  await assert.rejects(simulate({handoff,resolution,sha:baseline.sha}),/conflicting continuation/)
  assert.equal((await simulate({handoff:{...handoff,sha:baseline.sha},resolution})).result.status,'NOT READY')
  assert.deepEqual(next.calls.slice(0,first.calls.length),first.calls)
  assert.equal(next.result.status,'READY TO LOCK',next.result.reason)
  assert.equal(next.result.sha,'3'.repeat(64))
  assert.equal(next.result.ledger.every(x=>x.status==='resolved'),true)
  const failed=await simulate({...handoff,resolution},true)
  assert.equal(failed.result.status,'NOT READY')
  assert.equal(failed.result.handoff,undefined)
  assert.equal(failed.result.rounds.length,3)
  for(const changed of [{sha:baseline.sha},{original:'/other'},{baseSha:'f'.repeat(64)},{round:1}]){
    const stale=await simulate({...handoff,resolution,...changed})
    assert.equal(stale.result.status,'NOT READY')
    assert.ok(stale.calls.length<=first.calls.length)
  }
  for(const bad of ['Try again','',resolution.repeat(40)])await assert.rejects(simulate({...handoff,resolution:bad}),/resolution text/)
})

test('the reader can cite a unique implementation filename and line instead of the short ID',async()=>{
  for(const [sources,reason,expected] of [
    [['/private/rule.ts'],'L7 matches rule.ts L4',['7']],
    [['/private/rule.ts'],'L7 matches rule.ts:4',['7']],
    [['/private/rule.ts'],'L7 matches rule.ts',[]],
    [['/private/rule.ts'],'L7 matches other-rule.ts L4',[]],
    [['/private/rule.ts','/other/rule.ts'],'L7 matches rule.ts L4',[]],
  ]){
    const evidence=['SOURCE S1 /private/rule.ts:4 apply Limit applies to input.']
    const {result}=await runWith({critique:{...critiqueOk,blog:true,personal:true,evidence,preserve:['rule']},
      'edit-doc':a=>{
        if(!a.finish.independent)return {...editOk,dispositions:[{id:'B1',action:'resolved',reason}]}
        assert.deepEqual(a.finish.checkedLines,expected)
        assert.ok(!JSON.stringify(a).includes('rule.ts'))
        return {sha:baseline.sha,record:'/receipt',verdict:'READY TO LOCK',findings:[]}
      }},{target:'/tmp/post.md',surface:'blog',authorisedReview:true,authorisedOriginal:true,sources})
    assert.equal(result.status,'READY TO LOCK',result.reason)
  }
})

test('a checked source can reach the early comparison while an unrelated edit is pending',async()=>{
  const seen=[]
  const {result}=await runWith({
    critique:({finish:{round}})=>({...critiqueOk,blog:true,personal:true,preserve:['event'],
      evidence:['SOURCE S1 /private/rule.ts:4 apply A cap applies.'],sha:String(round).repeat(64)}),
    'edit-doc':a=>{
      const {independent,candidate,preliminary,checkedLines}=a.finish
      if(independent){
        seen.push([preliminary,checkedLines])
        return {sha:independent.sha,record:'/receipt',verdict:'READY TO LOCK',findings:[]}
      }
      const early=candidate.sha.startsWith('1')
      return {...editOk,sha:candidate.sha,verified:!early,findings:early?['pronoun']:[],
        dispositions:[{id:'B1',action:'resolved',reason:'L7 checked rule.ts L4'}],
        repairChecks:early?{}:{R1:{status:'resolved',reason:'L9 verified'}}}
    }
  },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true,sources:['/private/rule.ts']})
  assert.deepEqual(seen,[[true,['7']],[false,['7']]])
  assert.equal(result.status,'READY TO LOCK',result.reason)
  assert.equal(result.sha,'2'.repeat(64))
})

test('a continuation cannot use a new snapshot or restart the editing pass',async()=>{
  const followUp={round:2,sha:baseline.sha,baseSha:baseline.baseSha,original:baseline.original,
    resolution:'L5 contains the original evidence.'}
  const {result,calls}=await runWith({critique:{forEdit:{...critiqueOk,original:'/tmp/new.md'}}},
    {target:'/tmp/event.md',surface:'blog',followUp})
  assert.equal(result.status,'NOT READY')
  assert.match(result.reason,/cached original/)
  assert.equal(calls.length,1)
})

test('the last repair slot requires a matching coordinator handoff and a new whole review',async()=>{
  const simulate=followUp=>runWith({
    critique:({finish:{round,previous}})=>{
      if(round===7)assert.equal(previous.resolution,followUp.resolution)
      return {...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(round).repeat(64)}
    },
    'edit-doc':({finish:{candidate,independent,repairs}})=>{
      if(independent){
        const findings=Array.from({length:7-Number(independent.sha[0])},(_,i)=>'scope '+independent.sha[0]+' '+i)
        return {sha:independent.sha,record:'/receipt',verdict:findings.length?'NOT READY':'READY TO LOCK',findings}
      }
      return {...editOk,sha:candidate.sha,repairChecks:Object.fromEntries(repairs.map((_,i)=>['R'+(i+1),{status:'resolved',reason:'L7 verified'}]))}
    }
  },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true,followUp})
  const first=await simulate()
  assert.equal(first.result.handoff.round,6)
  assert.equal(first.result.status,'NOT READY')
  const last=await simulate({...first.result.handoff,resolution:'L6 settles the scope. Keep the date.'})
  assert.deepEqual(last.calls.slice(0,first.calls.length),first.calls)
  assert.equal(last.calls.at(-1).args.finish.independent.sha,'7'.repeat(64))
  assert.equal(last.result.status,'READY TO LOCK',last.result.reason)
})

test('after a handoff, finish a shrinking set of exact reader corrections before approval',async()=>{
  for(const stuck of [false,true]){
    const independentRounds=[]
    const simulate=followUp=>runWith({
      critique:({finish:{round}})=>({...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(round).repeat(64)}),
      'edit-doc':({finish:{independent,candidate,repairs}})=>{
        if(independent){
          const n=Number(independent.sha[0])
          independentRounds.push(n)
          const findings=n<3?['timing','omission','review']:[]
          return {sha:independent.sha,record:'/receipt',verdict:findings.length?'NOT READY':'READY TO LOCK',findings}
        }
        const replacements=candidate.sha.startsWith('3')?Array.from({length:stuck?3:2},(_,i)=>
          ({location:'L'+(5+i),before:'score '+i,after:'read '+i,reason:'L4 preserves the rule',claims:['C1']})):[]
        return {...editOk,sha:candidate.sha,verified:!replacements.length,replacements,
          findings:replacements.map(v=>JSON.stringify(v)),repairChecks:Object.fromEntries(repairs.map((_,i)=>['R'+(i+1),{status:'resolved',reason:'L7 verified'}]))}
      }
    },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true,followUp})
    const first=await simulate()
    independentRounds.length=0
    const next=await simulate({...first.result.handoff,resolution:'L6 says reading the code, not just scoring it.'})
    assert.equal(next.result.status,stuck?'NOT READY':'READY TO LOCK',next.result.reason)
    assert.deepEqual(independentRounds,stuck?[1,2]:[1,2,4])
  }
})

test('a disputed media or history check carries line numbers and no private source text',async()=>{
  const marked=[
    ['IMAGE L10 hero.webp shows three squares','I10'],
    ['REFERENCE L104 private.md:82 describes the subdivision','R104'],
    ['REFERENCE L104 private.md no line',null],
    ['L10 matches hero.webp',null]
  ]
  for (const [reason,marker] of marked){
    const {result}=await runWith({
      critique:a=>({...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(a.finish.round).repeat(64)}),
      'edit-doc':a=>{
        const {independent,candidate,checkedContext}=a.finish
        if(independent){
          const first=independent.sha.startsWith('1')
          assert.deepEqual(checkedContext,!first && marker?[marker]:[])
          assert.ok(!JSON.stringify(a).includes('private.md'))
          return {sha:independent.sha,record:'/receipt',verdict:first?'NOT READY':'READY TO LOCK',findings:first?['verify this']:[]}
        }
        return {...editOk,sha:candidate.sha,repairChecks:candidate.sha.startsWith('1')?{}:{R1:{status:'resolved',reason}}}
      }
    },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true})
    assert.equal(result.status,'READY TO LOCK',result.reason)
  }
})

test('a late source conflict must fit one exact line and cannot hide other objections',async()=>{
  for (const other of [false,true]) {
    const simulate=followUp=>runWith({
      critique:({finish:{round,previous}})=>{
        if(round===7){
          assert.equal(previous.sourceOnly,true)
          assert.deepEqual(previous.review.lines,[5])
          assert.deepEqual(previous.checkedContext,['I10'])
        }
        return {...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(round).repeat(64),
          evidence:['SOURCE S1 /private/score.ts:8 formula']}
      },
      'edit-doc':({finish:{independent,candidate,repairs,checkedContext}})=>{
        if(independent){
          const n=Number(independent.sha[0])
          const findings=Array.from({length:n===7?0:n<3?8:10-n},(_,i)=>'check '+n+' '+i)
          if(n===7)assert.deepEqual(checkedContext,['I10'])
          return {sha:independent.sha,record:'/receipt',verdict:findings.length?'NOT READY':'READY TO LOCK',findings}
        }
        const conflict=candidate.sha.startsWith('6')
        const replacements=conflict?[{location:'L5',before:'Always',after:'Sometimes',reason:'scope',claims:['C1']}]:[]
        const findings=replacements.map(x=>JSON.stringify(x))
        if(conflict&&other)findings.push('L8 unrelated error')
        return {...editOk,sha:candidate.sha,since:candidate.sha.startsWith('7')?'6'.repeat(64):'',verified:!conflict,replacements,findings,
          dispositions:[{id:'B1',action:conflict?'repair':'resolved',reason:'L5 checked S1'}],
          blind:{opening:'event'},claimChecks:{C1:{status:'retained',source:'L3',draft:'L5',reason:'same'}},
          repairChecks:Object.fromEntries(repairs.map((_,i)=>['R'+(i+1),{status:'resolved',reason:conflict?'IMAGE L10 hero.webp shows a chair':'L7 verified'}]))}
      }
    },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true,followUp,sources:['/private/score.ts']})
    const first=await simulate()
    const next=await simulate({...first.result.handoff,resolution:'L6 records the original decision.'})
    assert.equal(next.result.status,other?'NOT READY':'READY TO LOCK',next.result.reason)
    assert.equal(next.result.rounds.length,other?6:7)
  }
})

test('only a resolved source can corroborate an additional checked passage',async()=>{
  for (const [file,expected] of [['score.ts:L29',['5','7']],['score.ts:29',['5','7']],['else.ts:L29',['5']],['score.ts',['5']]]){
    const {result}=await runWith({
      critique:a=>({...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(a.finish.round).repeat(64),
        evidence:['SOURCE S1 /private/score.ts:8 formula']}),
      'edit-doc':a=>{
        const {independent,candidate,checkedLines}=a.finish
        if(independent){
          const first=independent.sha.startsWith('1')
          assert.deepEqual(checkedLines,first?['5']:expected)
          assert.ok(!JSON.stringify(a).includes('score.ts'))
          return {sha:independent.sha,record:'/receipt',verdict:first?'NOT READY':'READY TO LOCK',findings:first?['verify this']:[]}
        }
        return {...editOk,sha:candidate.sha,dispositions:[{id:'B1',action:'resolved',reason:'L5 matches S1'}],
          repairChecks:candidate.sha.startsWith('1')?{}:{R1:{status:'resolved',reason:'REFERENCE L7 '+file+' observed the limit'}}}
      }
    },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true,sources:['/private/score.ts']})
    assert.equal(result.status,'READY TO LOCK',result.reason)
  }
})

test('image and linked evidence survives only verified edits on other lines',async()=>{
  for (const [changes,since,expected] of [[[7],true,['I10','R12']],[[10],true,['R12']],[[12],true,['I10']],[[7],false,[]]]){
    const {result}=await runWith({
      critique:a=>({...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(a.finish.round).repeat(64),repairLines:changes}),
      'edit-doc':a=>{
        const {independent,candidate,checkedContext,repairs,review}=a.finish
        if(independent){
          const n=Number(independent.sha[0])
          const findings=n===1?['image','history']:n===2?['grammar']:[]
          if(n===3)assert.deepEqual(checkedContext,expected)
          return {sha:independent.sha,record:'/receipt',verdict:findings.length?'NOT READY':'READY TO LOCK',findings}
        }
        const checks=repairs.map((_,i)=>['R'+(i+1),{status:'resolved',reason:candidate.sha.startsWith('2')?
          (i?'REFERENCE L12 other.md:82 timing':'IMAGE L10 hero.webp shows a chair'):'L7 verified'}])
        return {...editOk,sha:candidate.sha,since:since?review?.sha:'',repairChecks:Object.fromEntries(checks),
          blind:{opening:'event'},claimChecks:{C1:{status:'retained',source:'L3',draft:'L7',reason:'same'}}}
      }
    },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true})
    assert.equal(result.status,'READY TO LOCK',result.reason)
  }
})

test('the coordinator can group overlapping findings only on directly identified lines',async()=>{
  for (const other of [false,true]) {
    const simulate=followUp=>runWith({
      critique:({finish:{round,previous}})=>{
        if(round===4){
          assert.equal(previous.grouped,true)
          assert.deepEqual(previous.review.lines.sort((a,b)=>a-b),[5,7,9])
        }
        return {...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(round).repeat(64)}
      },
      'edit-doc':({finish:{independent,candidate,repairs}})=>{
        if(independent){
          const n=Number(independent.sha[0])
          const findings=n===4?[]:Array.from({length:8},(_,i)=>'check '+n+' '+i)
          return {sha:independent.sha,record:'/receipt',verdict:findings.length?'NOT READY':'READY TO LOCK',findings}
        }
        const conflict=candidate.sha.startsWith('3')
        const replacements=conflict?[5,9].map(n=>({location:'L'+n,before:'Always',after:'Sometimes',reason:'scope',claims:['C1']})):[]
        const findings=conflict?['L7 define the term','L9 qualify the estimate','scope (L2 to L5, L9) narrow',...replacements.map(x=>JSON.stringify(x))]:[]
        if(conflict&&other)findings.push('L8 unrelated error')
        return {...editOk,sha:candidate.sha,verified:!conflict,replacements,findings,
          blind:{opening:'event'},claimChecks:{C1:{status:'retained',source:'L3',draft:'L5',reason:'same'}},
          repairChecks:Object.fromEntries(repairs.map((_,i)=>['R'+(i+1),{status:'resolved',reason:'L7 verified'}]))}
      }
    },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true,followUp})
    const first=await simulate()
    const next=await simulate({...first.result.handoff,resolution:'L6 records the original decision.'})
    assert.equal(next.result.status,other?'NOT READY':'READY TO LOCK',next.result.reason)
    assert.equal(next.result.rounds.length,other?3:4)
  }
})

test('invalid source lists cannot start an investigation or edit',async()=>{
  const text=readFileSync(new URL('./critique.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+text+'\n})()')
  for(const sources of ['rule.ts',null,[null],[' ']]){
    const result=await child(()=>assert.fail(),()=>{},()=>{},{target:'/tmp/event.md',sources,finish:{round:1,repairs:[]}})
    assert.deepEqual(result,{clean:false,reason:'sources must be an array of file paths'})
  }
})

test('a paraphrased or merged independent objection cannot be counted as resolved',async()=>{
  for(const merge of [false,true]){
    const {result}=await runWith({
      critique:a=>({...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(a.finish.round).repeat(64)}),
      'edit-doc':({finish:{independent,candidate,repairs}})=>{
        if(independent){
          const findings=independent.sha.startsWith('1')?['[D1] wrong count','[D2] inconsistent total']:
            [merge?'[D1,D2] the totals disagree':'[D1] quantity still wrong']
          return {sha:independent.sha,record:'/receipt',verdict:'NOT READY',findings}
        }
        return {...editOk,sha:candidate.sha,repairChecks:Object.fromEntries(
          repairs.map((_,i)=>['R'+(i+1),{status:'resolved',reason:'L7 verified'}]))}
      }
    },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true})
    assert.equal(result.status,'NOT READY')
    assert.deepEqual(result.ledger.map(x=>x.status),['open',merge?'open':'resolved'])
    assert.equal(result.rounds[1].resolved,merge?0:1)
    assert.equal(result.rounds[1].carried,1)
  }
})

test('verified checks cover multiple lines without leaking notes or surviving a change to that line',async()=>{
  for(const invalid of [false,true]){
    const seen=[]
    const {result}=await runWith({
      critique:a=>({...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(a.finish.round).repeat(64),
        evidence:['SOURCE S1 /private/score.ts:8 rank'],repairLines:[7]}),
      'edit-doc':({finish:{independent,candidate,checkedLines,checkedContext,repairs,review}})=>{
        if(independent){
          seen.push([checkedLines,checkedContext])
          const findings=seen.length===1?['[D1] timing']:[]
          return {sha:independent.sha,record:'/receipt',verdict:findings.length?'NOT READY':'READY TO LOCK',findings}
        }
        return {...editOk,sha:candidate.sha,since:review?.sha,dispositions:[{id:'B1',action:'resolved',reason:'L4 matches S1'}],
          evidenceChecks:repairs.length?[]:[
            ...[5,7].map(line=>({kind:'implementation',line,source:invalid?'S2':'S1',detail:'private'})),
            {kind:'image',line:9,source:'photo.webp',detail:'private'},
            {kind:'reference',line:10,source:'other.md:2',detail:'private'}],
          repairChecks:{R1:{status:'resolved',reason:'L7 corrected'}},blind:{opening:'event'},
          claimChecks:{C1:{status:'retained',source:'L3',draft:'L7',reason:'same'}}}
      }
    },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true,sources:['/private/score.ts']})
    assert.equal(result.status,invalid?'NOT READY':'READY TO LOCK',result.reason)
    assert.deepEqual(seen,invalid?[]:[[['5','7'],['I9','R10']],[['5'],['I9','R10']]])
  }
})

test('sentence evidence covers multiple claims without leaking notes or surviving a change to that line',async()=>{
  for(const invalid of [false,true]){
    const seen=[]
    const {result}=await runWith({
      critique:a=>({...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(a.finish.round).repeat(64),
        evidence:['SOURCE S1 /private/score.ts:8 rank'],repairLines:[7]}),
      'edit-doc':({finish:{independent,candidate,checkedLines,checkedContext,repairs,review,recheck}})=>{
        if(independent){
          assert.equal(recheck,undefined)
          seen.push([checkedLines,checkedContext])
          const findings=seen.length===1?['[D1] timing']:[]
          return {sha:independent.sha,record:'/receipt',verdict:findings.length?'NOT READY':'READY TO LOCK',findings}
        }
        if(repairs.length){
          assert.deepEqual(review.lines,[7])
          assert.deepEqual(recheck,['S1 L7'])
        }
        return {...editOk,sha:candidate.sha,since:review?.sha,dispositions:[{id:'B1',action:'resolved',reason:'L4 matches S1'}],
          evidenceChecks:repairs.length?[]:[
            ...[[5,1],[5,3],[7,2]].map(([line,sentence])=>({sentence,kind:'implementation',line,source:invalid?'S2':'S1',detail:'private'})),
            {kind:'image',line:9,source:'photo.webp',detail:'private'},
            {kind:'reference',line:7,sentence:2,source:'other.md:2',detail:'private'}],
          repairChecks:{R1:{status:'resolved',reason:'L7 corrected'}},blind:{opening:'event'},
          claimChecks:{C1:{status:'retained',source:'L3',draft:'L7',reason:'same'}}}
      }
    },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true,sources:['/private/score.ts']})
    assert.equal(result.status,invalid?'NOT READY':'READY TO LOCK',result.reason)
    assert.deepEqual(seen,invalid?[]:[[['5.1','5.3','7.2'],['I9','R7.2']],[['5.1','5.3'],['I9']]])
  }
})

test('a reader-only round does not erase the identity of an independent finding',async()=>{
  const {result}=await runWith({
    critique:a=>{
      if(a.finish.round===3)assert.deepEqual(a.finish.previous.issues.resolved,[])
      if(a.finish.round===4)assert.deepEqual(a.finish.previous.issues.open,[[1]])
      return {...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(a.finish.round).repeat(64)}
    },
    'edit-doc':({finish:{independent,candidate,repairs}})=>{
      if(independent){
        const findings=independent.sha.startsWith('1')?['[D1] wrong count','[D2] inconsistent date']:
          independent.sha.startsWith('3')?['[D1] quantity still wrong']:[]
        return {sha:independent.sha,record:'/receipt',verdict:findings.length?'NOT READY':'READY TO LOCK',findings}
      }
      const findings=candidate.sha.startsWith('2')?['new ambiguity']:[]
      return {...editOk,sha:candidate.sha,findings,verified:!findings.length,repairChecks:Object.fromEntries(
        repairs.map((_,i)=>['R'+(i+1),{status:'resolved',reason:'L7 verified'}]))}
    }
  },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true})
  assert.equal(result.status,'READY TO LOCK',result.reason)
  assert.deepEqual(result.rounds.map(x=>x.independent),[2,undefined,1,0])
  assert.deepEqual(result.ledger.map(x=>x.issue),['[D1] wrong count','[D2] inconsistent date','new ambiguity'])
  assert.equal(result.ledger[0].checked,'4'.repeat(64))
})

test('a protected caption is a blocker until corrected or refuted on its merits',async()=>{
  const script=readFileSync(new URL('./edit-doc.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
  const child=new Function('agent','log','phase','args','return (async () => {\n'+script+'\n})()')
  const repairs=['[D1] wrong unit in the caption']
  for(const [status,reason] of [['blocked','L7 caption reads kg instead of km'],['resolved','L7 caption is immutable'],
    ['resolved','L8 explains the range. L7 is protected chart text and settled in issue 13.']]){
    const result=await child(async (prompt,opts)=>{
      assert.ok(opts.schema.properties.repairChecks.properties.R1.properties.status.enum.includes('blocked'))
      return {...editOk,repairChecks:{R1:{status,reason,replacement:0}},
        blind:{opening:'claim',answers:critiqueOk.tests.map(()=>({answer:'yes',support:'L7'})),obstacles:[]},
        claimChecks:{C1:{status:'retained',source:'L3',draft:'L7',reason:'same'}}}
    },()=>{},()=>{},{target:'/tmp/test.md',finish:{accountForRepairs:true,proof,repairs,
      candidate:{...critiqueOk,blog:true,preserve:['field']}}})
    assert.equal(result.verified,false)
    assert.equal(result.repairChecks.R1.status,'blocked')
    assert.deepEqual(result.blockers,[repairs[0]+' / '+reason])
    assert.deepEqual(result.findings,[])
  }
})

test('a blocked exhibit cannot circulate as a repair when other issues remain',async()=>{
  const {result}=await runWith({
    critique:a=>({...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(a.finish.round).repeat(64)}),
    'edit-doc':({finish:{independent,candidate}})=>{
      if(independent)return {sha:independent.sha,record:'/receipt',verdict:'NOT READY',findings:['[D1] wrong unit']}
      if(candidate.sha.startsWith('1'))return {...editOk,sha:candidate.sha}
      return {...editOk,sha:candidate.sha,verified:false,blockers:['[D1] wrong unit in chart L7'],
        findings:['L9 grammar'],repairChecks:{R1:{status:'blocked',reason:'L7 wrong unit',replacement:0}}}
    }
  },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true})
  assert.equal(result.status,'NOT READY')
  assert.equal(result.rounds.length,2)
  assert.deepEqual(result.reasons,['[D1] wrong unit in chart L7','L9 grammar'])
  assert.equal(result.handoff,undefined)
  assert.equal(result.ledger[0].status,'open')
})

test('independent issues keep their IDs through a temporary local replacement',async()=>{
  const fix={location:'L5',before:'five',after:'four',reason:'count',claims:['C1']}
  const {result}=await runWith({
    critique:a=>({...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(a.finish.round).repeat(64)}),
    'edit-doc':({finish:{independent,candidate,repairs}})=>{
      if(independent){
        const findings=independent.sha.startsWith('1')?['[D1] wrong count','[D2] inconsistent date']:
          independent.sha.startsWith('3')?['[D1] quantity still wrong']:[]
        return {sha:independent.sha,record:'/receipt',verdict:findings.length?'NOT READY':'READY TO LOCK',findings}
      }
      const second=candidate.sha.startsWith('2')
      return {...editOk,sha:candidate.sha,findings:second?[JSON.stringify(fix)]:[],replacements:second?[fix]:[],verified:!second,
        repairChecks:Object.fromEntries(repairs.map((_,i)=>['R'+(i+1),second && !i?
          {status:'repair',replacement:1,reason:'L5 still wrong'}:{status:'resolved',reason:'L7 verified'}]))}
    }
  },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true})
  assert.deepEqual(result.ledger.map(x=>x.issue),['[D1] wrong count','[D2] inconsistent date'])
  assert.equal(result.ledger[0].status,'open')
  assert.equal(result.status,'NOT READY')
  assert.equal(result.rounds[2].carried,1)
  assert.equal(result.rounds[2].resolved,0)
})

test('a pinned word limit reaches the writer and blocks a repair before another paid review', async()=>{
  const flows={}
  const seen=[]
  const agent=async(prompt,o)=>{
    seen.push([o.label,prompt])
    if(o.label==='snapshot'){
      assert.match(prompt,/"enforceTarget":true/)
      assert.match(prompt,/"prepareCaptions":true/)
      return {original:baseline.original,baseSha:baseline.baseSha,before:2045,proseBefore:1500,blog:true,enforceTarget:true}
    }
    if(o.label==='investigate')return {...critiqueOk,personal:true,preserve:[{claim:'event',lines:[4]}]}
    if(o.label==='critic:hostile')return {capped:false,objections:[],tested:'scope'}
    if(o.label==='edit-doc')return {changes:[],resolutions:{},unresolved:[]}
    if(['editor','repair'].includes(o.label)){
      assert.match(prompt,/Hard ceiling 1200 including visible labels/)
      assert.match(prompt,/dropped prepositions/)
      assert.match(prompt,/Name the quantity when two values compete/)
      assert.match(prompt,/Match examples to their lead-in and check capitals/)
      const second=o.label==='repair'
      return {...critiqueOk,blog:true,sha:(second?'d':'b').repeat(64),prose:{before:1500,after:second?1201:1170},growth:'necessary'}
    }
    throw new Error('unexpected '+o.label)
  }
  for(const name of ['edit-doc','critique']){
    const script=readFileSync(new URL('./'+name+'.js',import.meta.url),'utf8').replace('export const meta =','const meta =')
    const child=new Function('agent','log','phase','args','parallel','return (async () => {\n'+script+'\n})()')
    flows[name]=a=>name==='edit-doc' && a.finish.candidate ?
      {...editOk,sha:a.finish.candidate.sha,verified:false,findings:['clarify scope']} :
      child(agent,()=>{},()=>{},a,parallel)
  }
  const {result}=await runWith(flows,{target:'/tmp/report.md',surface:'blog',proseTarget:1200})
  assert.equal(result.status,'NOT READY')
  assert.deepEqual(result.reasons,['explicit prose target exceeded'])
  assert.match(seen.at(-1)[1],/Up to 30 words available across the entire batch/)
})

test('a whole review gets local source leads without granting stale evidence to the next reader',async()=>{
  let rechecked=false
  const {result}=await runWith({
    critique:({finish:{round}})=>({...critiqueOk,blog:true,personal:true,preserve:['event'],
      sha:String(round).repeat(64),evidence:['SOURCE S1 /private/score.ts:8 formula']}),
    'edit-doc':({finish:{candidate,independent,repairs,recheck,checkedLines}})=>{
      if(independent){
        const first=independent.sha.startsWith('1')
        assert.deepEqual(checkedLines,first?['7.2']:[])
        assert.equal(recheck,undefined)
        return {sha:independent.sha,record:'/receipt',verdict:first?'NOT READY':'READY TO LOCK',findings:first?['time']:[]}
      }
      if(repairs.length){
        assert.deepEqual(recheck,['S1 L7'])
        rechecked=true
      }
      return {...editOk,sha:candidate.sha,dispositions:[{id:'B1',action:'resolved',reason:'L7 checked S1'}],
        evidenceChecks:repairs.length?[]:[{line:7,sentence:2,kind:'implementation',source:'S1',detail:'private'}],
        repairChecks:{R1:{status:'resolved',reason:'L7 changed'}}}
    }
  },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true,sources:['/private/score.ts']})
  assert.equal(result.status,'READY TO LOCK',result.reason)
  assert.equal(rechecked,true)
})

test('a late exact reader fix must shrink, use the same snapshot and clear a new independent review',async()=>{
  for(const stuck of [true,false]){
    let rechecked=false
    const simulate=followUp=>runWith({
      critique:({finish:{round,previous}})=>{
        if(round===7){
          assert.deepEqual(previous.review.lines,[5])
          assert.equal(previous.original,baseline.original)
          assert.deepEqual(previous.review.affected,['C1'])
          rechecked=true
        }
        return {...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(round).repeat(64)}
      },
      'edit-doc':({finish:{independent,candidate,repairs}})=>{
        if(independent){
          const n=Number(independent.sha[0])
          const findings=Array.from({length:n===7?0:n<3?8:7-n},(_,i)=>'check '+n+' '+i)
          return {sha:independent.sha,record:'/receipt',verdict:findings.length?'NOT READY':'READY TO LOCK',findings}
        }
        const conflict=candidate.sha.startsWith('6')
        const replacements=conflict?Array.from({length:stuck?2:1},(_,i)=>({
          location:'L'+(5+i),before:'Their example',after:'The first example',reason:'ambiguous pronoun',claims:['C1']})):[]
        return {...editOk,sha:candidate.sha,since:candidate.sha.startsWith('7')?'6'.repeat(64):'',verified:!conflict,replacements,
          findings:replacements.map(x=>JSON.stringify(x)),blind:{opening:'event'},
          claimChecks:{C1:{status:'retained',source:'L3',draft:'L5',reason:'same'}},
          repairChecks:Object.fromEntries(repairs.map((_,i)=>['R'+(i+1),{status:'resolved',reason:'L7 verified'}]))}
      }
    },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true,followUp})
    const first=await simulate()
    const next=await simulate({...first.result.handoff,resolution:'L6 records the original decision.'})
    assert.equal(next.result.status,stuck?'NOT READY':'READY TO LOCK',next.result.reason)
    assert.equal(rechecked,!stuck)
    if(!stuck) assert.equal(next.calls.at(-1).args.finish.independent.sha,'7'.repeat(64))
  }
})

test('one correction and its exact replacement count as one repair without concealing another location',async()=>{
  for (const other of [false,true]) {
    const simulate=followUp=>runWith({
      critique:({finish:{round,previous}})=>{
        if(round===7){
          assert.equal(previous.sourceOnly,true)
          assert.deepEqual(previous.review.lines,[5])
          assert.deepEqual(previous.checkedContext,['I10'])
        }
        return {...critiqueOk,blog:true,personal:true,preserve:['event'],sha:String(round).repeat(64),
          evidence:['CORRECTION L3 unsupported assumption']}
      },
      'edit-doc':({finish:{independent,candidate,repairs,checkedContext}})=>{
        if(independent){
          const n=Number(independent.sha[0])
          const findings=Array.from({length:n===7?0:n<3?8:7-n},(_,i)=>'check '+n+' '+i)
          if(n===7)assert.deepEqual(checkedContext,['I10'])
          return {sha:independent.sha,record:'/receipt',verdict:findings.length?'NOT READY':'READY TO LOCK',findings}
        }
        const conflict=candidate.sha.startsWith('6')
        const replacements=conflict?[{location:'L5',before:'Always',after:'Sometimes',reason:'scope',claims:['C1']}]:[]
        const findings=replacements.map(x=>JSON.stringify(x))

        return {...editOk,sha:candidate.sha,since:candidate.sha.startsWith('7')?'6'.repeat(64):'',verified:!conflict,replacements,findings,
          dispositions:[{id:'B1',action:conflict?'repair':'resolved',reason:other?'L8 replacement 1':'L5 replacement 1'}],
          blind:{opening:'event'},claimChecks:{C1:{status:'retained',source:'L3',draft:'L5',reason:'same'}},
          repairChecks:Object.fromEntries(repairs.map((_,i)=>['R'+(i+1),{status:'resolved',reason:conflict?'IMAGE L10 hero.webp shows a chair':'L7 verified'}]))}
      }
    },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true,followUp,sources:['/private/score.ts']})
    const first=await simulate()
    const next=await simulate({...first.result.handoff,resolution:'L6 records the original decision.'})
    assert.equal(next.result.status,other?'NOT READY':'READY TO LOCK',next.result.reason)
    assert.equal(next.result.rounds.length,other?6:7)
  }
})

test('shrinking independent findings never exceed ten repairs in a single workflow',async()=>{
  const simulate=followUp=>runWith({
    critique:({finish:{round}})=>({...critiqueOk,blog:true,personal:true,preserve:['event'],sha:round.toString(16).repeat(64)}),
    'edit-doc':({finish:{independent,candidate,repairs}})=>{
      if(independent){
        const n=parseInt(independent.sha[0],16)
        const findings=Array.from({length:12-n},(_,i)=>'scope '+n+' '+i)
        return {sha:independent.sha,record:'/receipt',verdict:'NOT READY',findings}
      }
      return {...editOk,sha:candidate.sha,repairChecks:Object.fromEntries(repairs.map((_,i)=>['R'+(i+1),{status:'resolved',reason:'L7 verified'}]))}
    }
  },{target:'/tmp/event.md',surface:'blog',authorisedReview:true,authorisedOriginal:true,followUp})
  const first=await simulate()
  assert.equal(first.result.handoff.round,6)
  const next=await simulate({...first.result.handoff,resolution:'L6 records the original decision.'})
  assert.equal(next.result.rounds.length,11)
  assert.equal(next.result.status,'NOT READY')
  assert.match(next.result.reason,/scope 11 0/)
})
