export const meta = {
  name: 'finish-doc',
  description: 'Investigate and challenge the same snapshot in parallel before editing, then test comprehension and verify in fresh context. Batch repairs against one original.',
  whenToUse: 'One long document. Pass {target, surface?, blogRoot?, reader?, proseTarget?, sources?, related?, repo?, decisions?, notes?, mode?, lenses?, english?, verifyScript?, audit?, authorisedReview?, authorisedOriginal?, settled?, followUp?, models?, efforts?}. For translations supply locked English. Never publishes or locks.',
  phases: [
    { title: 'Critique', detail: 'Investigate and challenge the original in parallel' },
    { title: 'Edit', detail: 'Resolve factual and technical issues before drafting' },
    { title: 'Synthesise', detail: 'Compose from corrected claims, simplify and tighten' },
    { title: 'Verify', detail: 'Fresh reader, source comparison and independent verification' },
  ],
}

if (!args || !args.target) throw new Error('args.target must name the one file to finish')
if (args.proseTarget !== undefined && (!Number.isSafeInteger(args.proseTarget) || args.proseTarget < 1))
  throw new Error('proseTarget must be a positive whole number')
const scripts = '/Users/warrendeleon/Developer/dotfiles/claude/workflows'
const pick = keys => Object.fromEntries(keys.filter(k => args[k] !== undefined).map(k => [k, args[k]]))
const overrides = key => ({ models: args.models?.[key], efforts: args.efforts?.[key] })
const common = pick(['target','surface','blogRoot','sources','related','repo','notes','mode','english','settled'])
const nonempty = s => typeof s === 'string' && s.trim().length > 0
const hash = s => typeof s === 'string' && /^[a-f0-9]{64}$/.test(s)
const strings = a => Array.isArray(a) && a.every(nonempty)
const unresolved = r => ['flags','forAuthor','unresolved','reasons'].some(k => r[k]?.length)
const decision = q => q && ['scope','intent','preference','cost','approval'].includes(q.kind) &&
  [q.question,q.location,q.recommendation].every(nonempty) && strings(q.searched) && q.searched.length > 0
// A proposed escalation is never itself a decision. A reviewer can resolve it
// without another edit, request a repair, or confirm that only Warren can act.
function classify(candidate, review) {
  const pending = new Map([
    ...candidate.questions.map((q, i) => ['Q' + (i + 1), q]),
    ...candidate.blockers.map((b, i) => ['B' + (i + 1), b]),
    ...(review.challenges || []).map((r, i) => ['R' + (i + 1), r]),
  ])
  const choices = [], blocked = [], fixes = [], resolved = []
  if (!Array.isArray(review.dispositions)) return null
  for (const { id, action, reason } of review.dispositions) {
    if (!pending.has(id) || !nonempty(reason)) return null
    const item = pending.get(id)
    pending.delete(id)
    const detail = (typeof item === 'string' ? item : item.location + ' — ' + item.question) + ' / ' + reason
    if (action === 'author' && id.startsWith('Q')) choices.push({ item, reason })
    // Readers receive a short extract. Never put a rejected objection in the
    // position of the ruling, where it could survive without the decision.
    else if (action === 'resolved') resolved.push(id + ' resolved: ' + reason)
    else if (action === 'repair') fixes.push(detail)
    // A reviewer cannot promote a technical blocker to an author decision.
    else if (action === 'blocked' || (action === 'author' && id.startsWith('B'))) blocked.push(detail)
    else return null
  }
  return pending.size ? null : { choices, blocked, fixes, resolved }
}
// Reuse decisions only for line-preserving local repairs against this exact review.
function localReview(c, e, scoped, tracked) {
  if ((!scoped && !tracked) || !c.blog || args.english || args.settled || !c.preserve?.length ||
      !e.claimChecks || !e.blind || !e.clean || (!tracked && !e.replacements?.length) ||
      !/\.(md|mdx|markdown)$/i.test(args.target)) return
  if (tracked && (!Array.isArray(tracked) || !tracked.length || tracked.length > 200 ||
      tracked.some(n=>!Number.isSafeInteger(n) || n<1 || n>9999999))) return
  const lines = new Set(tracked || []), affected = new Set()
  for (const fix of e.replacements || []) {
    if (tracked) {
      for (const id of fix.claims) affected.add(id)
      continue
    }
    const range = fix.location.match(/^L([1-9]\d{0,6})(?:-L?([1-9]\d{0,6}))?(?:\s|$)/)
    if (!range || /\r/.test(fix.before + fix.after)) return
    const start = Number(range[1]), end = Number(range[2] || range[1])
    const span = end - start + 1
    if (span < 1 || span > 8 || fix.before.split('\n').length !== span ||
        fix.after.split('\n').length !== span) return
    for (let n=start;n<=end;n++) lines.add(n)
    for (const id of fix.claims) affected.add(id)
  }
  for (let i=1;i<=c.preserve.length;i++) {
    const id = 'C'+i, item = e.claimChecks[id]
    if (!item || ![item.draft,item.source,item.reason].every(nonempty)) return
    const ranges = [...item.draft.matchAll(/\bL(\d+)(?:\s*[-–]\s*L?(\d+))?/g)]
    if (item.status === 'repair' || !ranges.length ||
        ranges.some(([,a,b]) => [...lines].some(n => n >= Number(a) && n <= Number(b || a))))
      affected.add(id)
  }
  return {sha:c.sha,baseSha:c.baseSha,original:c.original,lines:[...lines],affected:[...affected],
    checks:e.claimChecks,blind:e.blind,readerSha:e.readerSha || c.sha}
}

// Match by the reader's decision, not by the spelling of a proposed edit.
// Multiple prior defects can share one replacement. Keep the oldest attempt count.
function matchingFinding(old, current) {
  if (current.includes(old)) return old
  const labels = text=>text.match(/^\[(D[1-9]\d*(?:,D[1-9]\d*)*)\] /)?.[1].split(',')
  const prior = labels(old)
  return prior && current.find(text=>labels(text)?.some(id=>prior.includes(id)))
}
function linkedFinding(old,current,ids) {
  for (const id of ids || []) {
    const original = ledger[id-1].issue
    if (!original.startsWith('[D')) continue
    const match = matchingFinding(original,current)
    if (match) return match
  }
  return matchingFinding(old,current)
}
function followRepairs(prior, attempts, current, review) {
  const next = new Map()
  let resolved = 0
  for (const [i,old] of prior.entries()) {
    const id = 'R' + (i+1)
    const check = review.repairChecks?.[id]
    if (!check) continue
    const match = linkedFinding(old,current,active[i])
    if (check.status === 'resolved' && !match) {
      resolved++
      continue
    }
    const replacement = review.replacements?.[check?.replacement - 1]
    const linked = replacement ? JSON.stringify(replacement) : id + ' ' + check?.reason
    const key = match || linked
    if (current.includes(key))
      next.set(key,Math.max(next.get(key) || 0, (attempts.get(old) || 0) + 1))
  }
  return {next,resolved}
}
// Keep issue identity when a failed correction is reworded, moved or merged.
const ledger = []
let active = []
function recordIssues(round, sha, prior, current, review) {
  const links = new Map()
  const whole = review.external?.sha === sha && ['READY TO LOCK','NOT READY'].includes(review.external.verdict)
  if (whole) for (const row of ledger) {
    if (row.status !== 'pending') continue
    const issue = matchingFinding(row.issue,current)
    row.checked = sha
    row.status = issue ? 'open' : 'resolved'
    if (issue) {
      row.reason = issue
      links.set(issue,[...(links.get(issue)||[]),row.id])
    }
  }
  for (const [i,old] of prior.entries()) {
    const ids = active[i] || []
    const decision = review.repairChecks?.['R'+(i+1)]
    const proposal = review.replacements?.[decision?.replacement-1]
    for (const n of ids) {
      const row = ledger[n-1]
      const match = linkedFinding(old,current,[n])
      const key = match || (proposal ? JSON.stringify(proposal) : 'R'+(i+1)+' '+decision?.reason)
      const resolved = decision?.status === 'resolved' && !match
      row.status = !resolved ? 'open' : !whole && row.issue.startsWith('[D') ? 'pending' : 'resolved'
      row.checked = sha
      row.reason = match ? match : decision?.reason || ''
      if (!resolved && current.includes(key)) links.set(key,[...(links.get(key)||[]),n])
    }
  }
  active = current.map(issue=>{
    if (links.has(issue)) return links.get(issue)
    const id = ledger.length+1
    ledger.push({id,round,sha,issue,status:'open'})
    return [id]
  })
}
const history = []
const request = args.followUp
if (request?.handoff && Object.keys(request).some(k=>!['handoff','resolution'].includes(k)))
  throw new Error('conflicting continuation fields')
const followUp = request?.handoff ? {...request.handoff,resolution:request.resolution} : request
if (followUp && (!nonempty(followUp.resolution) || followUp.resolution.length > 1500 ||
    !/\b(?:(?:L|lines? +)[1-9]\d*|S[1-9]\d*|[^\s]+:[1-9]\d*)\b/i.test(followUp.resolution) ||
    ![followUp.baseSha,followUp.sha].every(s=>typeof s==='string' && /^[a-f0-9]{64}$/.test(s)) ||
    !nonempty(followUp.original) || !Number.isInteger(followUp.round) || followUp.round < 1 || followUp.round > 6))
  throw new Error('continuation needs the exact handoff plus resolution text citing L12 or S1:5 (max 1500 characters)')
let resumed = false, handoff
const maxRepairs = 5
const maxRounds = 2 * maxRepairs + 1
let attempts = new Map(), flat = 0, lastGate, independentSeen = false
let critique, edit, previous, stage, repairs = []
function report(reasons, status = 'NOT READY', ask) {
  if (followUp && !resumed && status === 'READY TO LOCK') {
    status = 'NOT READY'
    reasons = ['continuation did not match a rejected draft']
  }
  return { target: args.target, status, handoff, sha: critique?.sha, ask, clean: status === 'READY TO LOCK', stage, reasons,
    reason: reasons.join('; '), rounds: history, ledger,
    originals: { critique: critique?.original || previous?.original, editDoc: edit?.original },
    words: { before: critique?.words?.before, afterCritique: critique?.words?.after, after: edit?.words?.after },
    critique, edit }
}

try {
  for (let round = 1; round <= (resumed ? maxRounds : maxRepairs + 1); round++) {
    stage = 'critique'
    phase(previous ? 'Synthesise' : 'Critique')
    edit = null
    critique = await workflow({ scriptPath: `${scripts}/critique.js` }, {
      ...common, ...pick(['reader','proseTarget','decisions','lenses','planDir','investigation']), ...overrides('critique'),
      finish: { round, previous, repairs },
    })
    let challenged = previous?.challenged
    if (critique?.forEdit && round === 1) {
      const frozen = critique.forEdit
      if (followUp && (frozen.original !== followUp.original || frozen.baseSha !== followUp.baseSha))
        return report(['continuation needs the cached original investigation'])
      stage = 'edit-doc'
      phase('Edit')
      const correction = await workflow({scriptPath: `${scripts}/edit-doc.js`}, {
        ...common, ...pick(['decisions']), ...overrides('editDoc'), finish:{source:frozen}
      })
      if (!correction?.clean || correction.baseSha !== frozen.baseSha || correction.original !== frozen.original ||
          !strings(correction.preserve) || correction.preserve.length < frozen.preserve.length ||
          !strings(correction.evidence) || !correction.evidence.length)
        return report([correction?.reason || 'incomplete substantive edit or changed baseline'])
      log(`edit-doc: ${correction.preserve.length} claims, ${correction.changed} corrections before synthesis`)
      // Send IDs only. Editorial proposals cannot serve as evidence.
      challenged = correction.suggestions?.map(item => 'C' + (item.id ?? item))
      stage = 'synthesise'
      phase('Synthesise')
      critique = await workflow({scriptPath: `${scripts}/critique.js`}, {
        ...common, ...pick(['reader','proseTarget','decisions','planDir']), ...overrides('critique'),
        finish:{round,repairs,corrected:{...frozen,groups:correction.groups,preserve:correction.preserve,evidence:correction.evidence,suggestions:correction.suggestions}}
      })
    }
    if (followUp && !resumed && (critique?.original !== followUp.original || critique.baseSha !== followUp.baseSha ||
        round === followUp.round && critique.sha !== followUp.sha))
      return report(['continuation does not match the reviewed draft'])
    if (!critique) return report(['the critique workflow returned nothing'])
    const goal = args.proseTarget ?? Math.floor(critique.prose?.before * 0.8)
    const pending = round === 1 && critique.blog && !args.english && !args.settled &&
      Number.isInteger(critique.pendingCut) && critique.pendingCut > 0 &&
      critique.pendingCut === critique.prose?.after - goal && critique.pendingCut * 20 <= goal
    const disputed = (previous || pending) && critique.needsReview === true && critique.clean === false &&
      hash(critique.sha) && critique.sha !== previous?.sha && critique.sha !== critique.baseSha &&
      nonempty(critique.reason) && critique.blockers?.includes(critique.reason)
    if (critique.clean !== true && !disputed) return report([`the critique is not clean, so the copy edit did not run: ${critique.reasons?.join('; ') || critique.reason || 'incomplete'}`])
    const c = critique
    if (c.enforceTarget && (!Number.isInteger(c.prose?.after) || c.prose.after > goal))
      return report(['explicit prose target exceeded'])
    if (unresolved(c)) return report(['editor left unresolved findings'])
    if (!hash(c.baseSha) || !hash(c.sha) || !nonempty(c.original) || !Number.isInteger(c.words?.before) ||
        !Number.isInteger(c.words.after) || c.words.before <= 0 || c.words.after <= 0 ||
        !strings(c.evidence) || !c.evidence.length || !strings(c.tests) || c.tests.length < 2 || c.tests.length > 5 ||
        !Array.isArray(c.questions) || !c.questions.every(decision) || !strings(c.blockers) ||
        typeof c.blog !== 'boolean' || ((args.surface === 'blog' || args.english) && !c.blog) ||
        !Number.isInteger(c.lintCount) || c.lintCount < 0 ||
        previous && (previous.original !== c.original || previous.baseSha !== c.baseSha ||
          previous.before !== c.words.before || previous.blog !== c.blog))
      return report(['missing evidence, invalid question or changed baseline'])
    if (c.blog && !args.english && !args.settled &&
        (!Number.isInteger(c.prose?.after) || !Number.isInteger(c.prose?.before) ||
          c.prose.after <= 0 || c.prose.after >= c.prose.before))
      return report(['English article needs a shorter, complete draft before verification'])
    const synthesisReader = previous?.reader || args.reader || c.reader
    // An editor omitting a concern on a later pass is not proof of resolution.
    const questions = new Map([...c.questions, ...(previous?.questions || [])]
      .map(q => [JSON.stringify([q.location, q.question]), q]))
    // Keep independently checked source conflicts visible even on local repairs.
    const corrections = c.personal ? c.evidence.filter(v=>/^CORRECTION\b/.test(v)) : []
    const sources = c.evidence.filter(v=>/^SOURCE S[1-9]\d* /.test(v))
    const candidate = { ...c, challenged, tests: previous?.tests || c.tests, questions: [...questions.values()],
      blockers: [...new Set([...c.blockers, ...corrections, ...sources, ...(previous?.blockers || [])])] }
    if (previous && c.sha === previous.sha && candidate.questions.length + candidate.blockers.length >= previous.openCount)
      return report(['repair left the candidate unchanged', ...repairs])
    if (!nonempty(synthesisReader)) return report(['reader missing'])
    const reconstruction = c.blog && !args.english && !args.settled && c.preserve?.length &&
      /\.(md|mdx|markdown)$/i.test(args.target)
    const finalCheck = resumed && round === followUp.round + 4
    const carried = finalCheck ? undefined : previous?.track ? localReview(previous,previous.track,false,c.repairLines) : previous?.review
    stage = 'edit-doc'
    phase('Verify')
    edit = await workflow({ scriptPath: `${scripts}/edit-doc.js` }, {
      ...common, ...pick(['audit','verifyScript','authorisedReview']), synthesisReader, decisions: args.decisions || [], ...overrides('editDoc'),
      finish: { candidate, compareOriginal:!!reconstruction && args.authorisedOriginal === true && args.authorisedReview === true && !args.audit, proseTarget:goal, repairs, accountForRepairs:!!previous, earlier: previous?.rulings || [], proof: previous?.proof,
        // A changed line can still contain a source-backed example. Give the
        // reader its location to verify again, never the former verdict.
        recheck:previous?.checkedSources?.length ? [...new Set(previous.checkedSources
          .filter(x=>sources.includes(x.source) && (!carried || carried.lines.includes(x.line)))
          .map(x=>x.source.split(' ')[1]+' L'+x.line))] : undefined,
        review:carried, verifyContext:!!previous, issues:previous?.issues },
    })
    if (!edit) return report(['the edit-doc workflow returned nothing'])
    if (edit.clean !== true) {
      const reasons = edit.reasons?.length ? edit.reasons : [edit.reason || 'review incomplete']
      const externalIssues = c.blog && edit.external?.sha === c.sha && edit.external.verdict === 'NOT READY' &&
        strings(edit.external.findings) && edit.external.findings.length > 0
      if (edit.sha !== c.sha || edit.baseSha !== c.baseSha || edit.original !== c.original ||
          !strings(edit.findings) || (!edit.findings.length && !externalIssues)) return report(reasons)
      edit = { ...edit, verified:false, reasons:[], blockers:[...(edit.blockers || []), ...reasons] }
    }
    // A reviewer sometimes echoes the helper's prose pair in the whole-file field.
    // Only the identical snapshot, draft and complete measured pair are interchangeable here.
    if (c.blog && !args.english && !args.settled && c.prose && edit.sha === c.sha &&
        edit.baseSha === c.baseSha && edit.original === c.original &&
        edit.words?.before === c.prose.before && edit.words.after === c.prose.after &&
        (edit.words.before !== c.words.before || edit.words.after !== c.words.after)) {
      log('review returned prose counts for the same draft, retaining the measured whole-file counts')
      edit = {...edit,words:c.words}
    }
    const e = edit
    if (unresolved(e)) return report(['review left unresolved findings'])
    if (e.sha !== c.sha || e.baseSha !== c.baseSha || e.original !== c.original ||
        e.words?.after !== c.words.after || e.words.before !== c.words.before ||
        e.lintCount !== c.lintCount || !strings(e.blockers) || !strings(e.findings) ||
        !strings(e.rulings) || !Array.isArray(e.exceptions) || !e.proof)
      return report(['incomplete review or different candidate'])
    const assessed = classify(candidate, e)
    if (!assessed) return report(['unreviewed or invalid concern'])
    const { choices, blocked, fixes, resolved } = assessed
    if (sources.length && choices.some(({item})=>!item.searched.some(search=>
        sources.some(source=>search.split(/[^A-Za-z0-9]+/).includes(source.split(' ')[1])))))
      return report(['unverified author question: check the implementation and cite the source ID'])
    const remaining = choices.map(choice => choice.item)
    const gaps = [...new Set([...blocked, ...e.blockers])]
    critique = { ...c, questions: remaining, blockers: gaps }
    const gates = ['whole','sources','meaning','synthesis','reader','links','mechanical','technical','style','questions']
    if (c.blog) gates.push('build','render','structure','voice')
    if (args.english) gates.push('parity','language')
    const incomplete = gates.filter(g => !nonempty(e.proof[g]))
    gaps.push(...incomplete.map(g => `missing ${g} check`))
    const ids = new Set(e.exceptions.map(h => h.id))
    if (e.external?.findings?.length && !strings(e.external.findings))
      return report(['invalid independent review'])
    let independent = c.blog ? e.external?.findings || [] : []
    const prior = repairs
    repairs = [...new Set([...e.findings, ...fixes, ...independent].map(f => f.trim()))]
    if (c.prose && (!Number.isInteger(c.prose.before) || !Number.isInteger(c.prose.after) ||
        c.prose.before < 0 || c.prose.after < 0 || previous && previous.proseBefore !== c.prose.before))
      return report(['invalid prose measurement'])
    if (c.prose?.after > c.prose?.before && !nonempty(c.growth))
      repairs.push('Remove unexplained prose growth or substantiate an essential addition')
    history.push({ prose:c.prose, sha: c.sha, issues: repairs.length, words: c.words.after })
    log(`round ${round}: ${c.words.after} words, ${repairs.length} repairs, ${remaining.length} decisions`)
    if (gaps.length && Object.values(e.repairChecks || {}).some(item=>item?.status==='blocked')) {
      recordIssues(round,c.sha,prior,repairs,e)
      history[history.length-1].issues += gaps.length
      return report([...gaps,...repairs])
    }
    if (!repairs.length) {
      if (pending) return report(['pending prose cut requires a verified repair'])
      if (gaps.length) return report(gaps)
      if (e.exceptions.length !== c.lintCount || ids.size !== c.lintCount ||
          e.exceptions.some(h => !nonempty(h.reason) || !/^L[1-9]\d*$/.test(h.id) || +h.id.slice(1) > c.lintCount))
        return report(['lint findings lack individual dispositions'])
      if (c.words.after * 100 > c.words.before * 102 || e.verified !== true)
        return report(['candidate failed verification'])
      if (choices.length) {
        const { item, reason } = choices[0]
        return report([item.question], 'AUTHOR DECISION REQUIRED', { ...item, why: reason })
      }
    }
    const row = history[history.length-1]
    row.internal = repairs.length
    const waitingForCut = pending || (round === 1 && !args.english && !args.settled &&
      c.prose?.after > goal && !nonempty(c.growth))
    row.scope = carried ? 'passages' : 'whole'
    row.rechecked = carried ? carried.affected.length : c.preserve?.length
    // When both texts are cleared, catch narrative losses in the first repair batch.
    // No early review can override an internal finding or approve a later hash.
    const early = !!reconstruction && repairs.length > 0
    const focus = early && !(c.personal && args.authorisedOriginal === true)
    const eligible = c.blog && args.authorisedReview === true && !args.audit &&
      (!early || !history.some(item=>item.independentScope)) &&
      !waitingForCut && !gaps.length && !remaining.length && e.clean === true &&
      (e.verified === true || repairs.length > 0)
    // A verified passage check proves all lines outside its set were unchanged.
    const reuseContext = carried && e.since === carried.sha && carried.sha === previous?.sha
    const checkedContext = reuseContext ?
      (previous.checkedContext || []).filter(v=>!carried.lines.includes(+v.slice(1).split('.')[0])) : []
    const checkedSources = reuseContext ? (previous.checkedSources || [])
      .filter(x=>!carried.lines.includes(x.line) && sources.includes(x.source)) : []
    const typed = e.evidenceChecks !== undefined
    if (typed && reconstruction && args.authorisedOriginal === true) {
      if (!Array.isArray(e.evidenceChecks)) return report(['invalid local evidence'])
      for (const item of e.evidenceChecks) {
        if (!item || !Number.isInteger(item.line) || item.line < 1 || item.line > 9999999 ||
            !nonempty(item.detail) || !nonempty(item.source)) return report(['invalid local observation'])
        const {line,kind,source,sentence} = item
        if (sentence !== undefined && (!Number.isInteger(sentence) || sentence < 1 || sentence > 999 ||
            kind === 'image' && sentence !== 1)) return report(['invalid evidence sentence'])
        if (kind === 'implementation') {
          const pin = sources.find(x=>x.split(' ')[1]===source)
          if (!pin) return report(['unknown implementation reference'])
          const id = 'B'+(candidate.blockers.indexOf(pin)+1)
          if (e.dispositions.some(x=>x.id===id && x.action==='resolved')) checkedSources.push({line,source:pin,sentence})
          continue
        }
        const image = kind === 'image'
        if (!(image ? /\.(?:webp|png|jpe?g|avif|svg)$/i.test(source) :
            kind === 'reference' && /\.mdx?:L?[1-9]\d*$/i.test(source)))
          return report(['invalid local reference'])
        const marker = (image ? 'I' : 'R')+line+(image || !sentence ? '' : '.'+sentence)
        if (!checkedContext.includes(marker)) checkedContext.push(marker)
      }
    }
    if (!typed && reconstruction && args.authorisedOriginal === true) for (const result of Object.values(e.repairChecks || {})) {
      if (result?.status !== 'resolved') continue
      const citation = result.reason?.match(/^(IMAGE|REFERENCE) L([1-9]\d{0,6})\b/)
      if (!citation) continue
      const image = citation[1] === 'IMAGE'
      if (!(image ? /\.(?:webp|png|jpe?g|avif|svg)\b/i : /\.mdx?:L?[1-9]\d*\b/i).test(result.reason)) continue
      const marker = (image ? 'I' : 'R')+citation[2]
      if (!checkedContext.includes(marker) && checkedContext.length < 40) checkedContext.push(marker)
    }
    if (eligible && !e.external?.record) {
      if (e.external?.sha && e.external.sha !== c.sha || independent.length)
        return report(['independent review does not match this candidate', ...repairs])
      const compareOriginal = !!reconstruction && !focus && args.authorisedOriginal === true
      const priorReview = compareOriginal && c.personal ?
        history.slice(0,-1).filter(item=>item.independentScope === 'whole' && item.independent && item.sha !== c.sha).pop()?.sha : undefined
      // Send only line markers. Never pass evidence, file paths or editorial notes.
      const checkedLinks = []
      const checkedLines = []
      const references = Object.values(e.repairChecks || {}).filter(item=>item?.status==='resolved' &&
        /^REFERENCE L[1-9]\d{0,6}\b/.test(item.reason))
      if (compareOriginal) for (const source of sources) {
        const id = 'B'+(candidate.blockers.indexOf(source)+1)
        const resolution = e.dispositions.find(x=>x.id===id && x.action==='resolved')
        if (!resolution) continue
        if (typed) {
          for (const check of checkedSources) if (check.source === source) {
            const marker = String(check.line)+(check.sentence ? '.'+check.sentence : '')
            if (!checkedLines.includes(marker)) checkedLines.push(marker)
          }
          continue
        }
        const sid = source.split(' ')[1]
        const file = args.sources?.find(p=>source.startsWith('SOURCE '+sid+' '+p+':'))?.split('/').pop()
        const unique = file && args.sources.filter(p=>p.endsWith('/'+file)).length === 1
        for (const {reason} of [resolution,...references]) {
          const line = reason.match(/^(?:REFERENCE )?L([1-9]\d{0,6})\b/)
          if (!line || checkedLines.includes(line[1]) || checkedLines.length >= 80) continue
          const cited = reason.split(/[^A-Za-z0-9]+/).includes(sid)
          const byName = unique && [...reason.matchAll(/([A-Za-z0-9._-]+)(?::L?| L)[1-9]\d*\b/g)]
            .some(match=>match[1]===file)
          if (cited || byName) checkedLines.push(line[1])
        }
      }
      if (compareOriginal && c.personal) for (const item of corrections) {
        const id = 'B'+(candidate.blockers.indexOf(item)+1)
        const resolution = e.dispositions.find(x=>x.id===id && x.action==='resolved')
        const from = item.match(/^CORRECTION[: ]+(?:original )?L([1-9]\d{0,6})\b/i)
        const to = resolution?.reason.match(/\bL([1-9]\d{0,6})\b/)
        if (from && to && checkedLinks.length < 40) checkedLinks.push(from[1]+'-'+to[1])
      }
      const receipt = await workflow({scriptPath:scripts+'/edit-doc.js'}, {
        target:args.target,authorisedReview:true,finish:{focus,compareOriginal,priorReview,checkedLinks,checkedLines,checkedContext,preliminary:early && !focus,independent:{sha:c.sha,baseSha:c.baseSha,original:c.original}}
      })
      if (!receipt || receipt.sha !== c.sha || !nonempty(receipt.record) || !strings(receipt.findings) ||
          receipt.verdict !== (receipt.findings.length ? 'NOT READY' : focus ? 'CHECKED' : 'READY TO LOCK'))
        return report(['independent final review missing or stale', ...repairs])
      e.external = receipt
      independent = receipt.findings
      repairs = [...new Set([...repairs,...independent.map(f=>f.trim())])]
      row.issues = repairs.length
    }
    if (eligible) {
      if (e.external?.sha !== c.sha || !strings(e.external.findings) ||
          e.external.verdict !== (e.external.findings.length ? 'NOT READY' : focus ? 'CHECKED' : 'READY TO LOCK'))
        return report(['invalid independent review', ...repairs])
      row.independentScope = focus ? 'examples' : 'whole'
      row.independent = independent.length
      log(`round ${round}: ${row.internal} internal, ${row.independent} independent, ${row.issues} combined`)
    }
    const {next,resolved:closed} = followRepairs(prior,attempts,repairs,e)
    if (reconstruction) recordIssues(round,c.sha,prior,repairs,e)
    // Spend another bounded round only on verified progress against the previous whole review.
    let rejected = false
    if (reconstruction && eligible && !focus && independent.length) {
      const last = history.slice(0,-1).filter(item=>item.independentScope === 'whole').pop()
      // A repeated objection can use its second attempt only if the batch shrank,
      // other issues closed and every outstanding issue still has an owner.
      const linked = new Set(active.flat())
      const earlier = ledger.filter(x=>x.round < round)
      const progress = last && independent.length < last.independent &&
        earlier.some(x=>x.status === 'resolved' && x.checked === c.sha) &&
        earlier.every(x=>x.status === 'resolved' || (x.checked === c.sha && linked.has(x.id)))
      rejected = !c.personal || last && !progress
    }
    if (!repairs.length) {
      if (ledger.some(item=>item.status!=='resolved')) return report(['unresolved earlier finding'])
      if (c.blog && (e.external?.sha !== c.sha || e.external.verdict !== 'READY TO LOCK' || !nonempty(e.external.record) || !Array.isArray(e.external.findings) || e.external.findings.length))
        return report(['independent final review missing or stale'])
      if (disputed) critique = {...critique, clean:true, needsReview:false}
      return report([], 'READY TO LOCK')
    }
    const scoped = !e.complex && !gaps.length && !remaining.length &&
      repairs.every(item => e.replacements?.some(fix => JSON.stringify(fix) === item))
    const late = c.blog && e.external?.sha === c.sha && e.external.verdict === 'NOT READY' &&
      independent.length > 0 && repairs.every(item => independent.includes(item))
    const gate = eligible ? 'combined' : late ? 'independent' : 'internal'
    const firstIndependent = (late || eligible && independent.length > 0) && !independentSeen
    if (firstIndependent) independentSeen = true
    attempts = next
    flat = lastGate === gate && repairs.length >= prior.length ? flat + 1 : 0
    lastGate = gate
    const twice = [...attempts].find(([,n])=>n >= 2)
    Object.assign(history[history.length-1], {gate,resolved:closed,flat,carried:attempts.size})
    const repeated = history.slice(0,-1).some(r => r.sha === c.sha)
    // A verified, smaller local batch can also progress on passage-only evidence.
    const local = c.blog && scoped && repairs.length <= 3 && repairs.length < history[0].issues
    const progress = closed > 0 || (round === 3 && (firstIndependent || local))
    const extend = !gaps.length && !remaining.length && !e.complex && progress
    const stop = rejected ? 'independent final review found defects' : repeated ? 'repeated candidate' : twice ? 'defect survived two repairs' :
      flat >= 2 ? 'no reduction in two repair batches' :
      round > maxRepairs || (round >= 3 && !extend) ? 'repair limit' : ''
    const entering = !resumed && !!stop
    let sourceFix, groupedReview
    if (resumed) {
      // The coordinator owns one recovery. Finish only verified, shrinking work.
      const lastWhole = history.slice(0,-1).filter(x=>x.independentScope === 'whole').pop()
      // One passage can produce a reader concern, a fidelity finding and a replacement.
      const locations = new Set((e.replacements || []).map(x=>x.location.match(/^L([1-9]\d{0,6})$/)?.[1]))
      for (const note of e.findings) {
        const at = note.match(/^L([1-9]\d{0,6})\b/)
        if (at) locations.add(at[1])
      }
      if (!scoped && !independent.length && !e.complex && locations.size && !locations.has(undefined) &&
          locations.size <= 3 && repairs.length < prior.length && repairs.every(text=>
            [...text.matchAll(/\bL([1-9]\d{0,6})\b/g)].some(m=>locations.has(m[1]))))
        groupedReview = localReview(c,e,true,[...locations].map(Number))
      const focused = groupedReview || scoped && repairs.length <= 3 && repairs.length < prior.length
      const smaller = eligible && !focus && !row.internal && independent.length < lastWhole?.independent
      // A full check can expose one source conflict in several forms. Restrict its fix to that line.
      if (finalCheck && !independent.length && e.replacements?.length === 1 &&
          repairs.length < prior.length && repairs.some(s=>sources.some(src=>s.startsWith(src+' / ')))) {
        const [fix] = e.replacements
        const review = localReview(c,e,true)
        if (review?.lines.length === 1 && repairs.every(s=>s===JSON.stringify(fix) ||
            s.includes('replacement 1') || s.split(/[^A-Za-z0-9]+/).includes(fix.location))) sourceFix = review
      }
      // After the full recheck, spend the remaining slots only on a smaller
      // independent batch or exact replacements the passage check can verify.
      const lateBatch = round >= followUp.round + 4
      // An evidence objection and the replacement it names are one edit.
      // Keep both in the ledger and require the reader to resolve both.
      if (lateBatch && !independent.length && !sourceFix && prior.length > 1 &&
          e.replacements?.length === 1 && repairs.length > 1) {
        const [fix] = e.replacements
        const review = localReview(c,e,true)
        const same = text => corrections.some(src=>text.startsWith(src+' / ') &&
          text.slice(src.length+3).split(/[^A-Za-z0-9]+/).includes(fix.location) &&
          /\breplacement 1\b/i.test(text.slice(src.length+3)))
        if (review?.lines.length === 1 && repairs.includes(JSON.stringify(fix)) &&
            repairs.every(text=>text===JSON.stringify(fix) || same(text))) sourceFix = review
      }
      const exact = scoped && focused && localReview(c,e,true)
      const progressing = lateBatch ? sourceFix || exact || smaller : focused || smaller
      if (!extend || repeated || rejected || twice || !progressing || round >= maxRounds)
        return report(['continuation still has open findings', ...gaps, ...repairs])
    } else if (stop) {
      const eligible = reconstruction && !repeated && !gaps.length && !remaining.length && e.clean &&
        !e.complex && !args.audit && !waitingForCut
      if (!followUp && eligible) handoff = {round, original:c.original, baseSha:c.baseSha, sha:c.sha}
      if (!eligible || followUp?.round !== round || repairs.includes(followUp.resolution.trim()))
        return report([stop, ...gaps, ...repairs])
      resumed = true
    } else if (followUp?.round === round) return report(['no matching stopping point'])
    const review = sourceFix || groupedReview || localReview(c,e,scoped)
    const track = reconstruction && !review && !e.complex && e.blind && e.claimChecks && e.clean ?
      {clean:true,blind:e.blind,readerSha:e.readerSha,claimChecks:e.claimChecks,replacements:e.replacements} : undefined
    const issues = reconstruction && {open:active, resolved:ledger.filter(x=>x.status==='resolved').map(x=>[x.id,x.reason.slice(0,170)])}
    const reviewedGrowth = c.personal && eligible && independent.length && e.verified === true &&
      !e.complex && row.internal === 0 && c.prose?.after > goal && nonempty(c.growth) ? c.growth : undefined
    const repeatedIssues = c.personal ? active.flatMap((ids,i) =>
      ids.some(id=>ledger[id-1].round < round) ? [i+1] : []) : []
    // A later repair can otherwise inherit the original error without the reader's ruling.
    const correctionsByClaim = {...previous?.correctionsByClaim}
    if (c.personal) for (const [id, check] of Object.entries(e.claimChecks || {})) {
      if (check.status === 'repair') delete correctionsByClaim[id]
      if (check.status === 'corrected') correctionsByClaim[id] = [check.source, check.reason]
    }
    previous = { enforceTarget:c.enforceTarget, checkedContext, checkedSources, ...(sourceFix ? {sourceOnly:true} : {}),
      ...(groupedReview ? {grouped:true} : {}), review:entering ? undefined : review, track:entering ? undefined : track,
      ...(entering ? {resolution:followUp.resolution} : sourceFix ? {resolution:
        'One source dispute, one edit. Use wording true under both readings. Preserve the author’s practice. A behaviour label does not establish that one verification method is required. Omit unsupported exclusivity, optional examples and judgements about how much effort or discretion a check takes.'} : {}), issues, challenged, correctionsByClaim, reviewedGrowth, repeatedIssues, independentCount:independent.length, original: c.original, before: c.words.before, baseSha: c.baseSha, sha: c.sha,
      blog: c.blog, personal:c.personal, complex:e.complex === true, scoped, proseBefore:c.prose?.before, proseCurrent:c.prose?.after, reader: synthesisReader, tests: candidate.tests, evidence: c.evidence, preserve:c.preserve, proof: e.proof,
      rulings: [...new Set([...(previous?.rulings || []), ...e.rulings, ...resolved])], questions: remaining,
      blockers: gaps, openCount: candidate.questions.length + candidate.blockers.length }
  }
} catch (error) {
  return report([String(error)])
}
