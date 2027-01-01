Developmental edit of one document: does it work on its reader? Readers object, a judge checks every objection against the record and applies what the record answers, a verifier opens every source. Nothing invented passes. Wording and house style are `/edit-doc`'s job; `/finish-doc` runs both.

If the user specifies a file, edit that one. Otherwise use the unambiguous draft in context. Ask only if the target remains unclear.

## How to run it

Run the critique workflow on the file: the Workflow tool with `scriptPath: ~/Developer/dotfiles/claude/workflows/critique.js` and `args: {target, surface?, reader?, sources?, related?, repo?, decisions?, notes?, lenses?}`.

- `reader`: who reads it and what they do with it, in a sentence. Derived from `surface` when absent (a Jira ticket's developer, tester and business analyst; a post's senior engineer deciding whether to adopt; an email's recipient).
- `sources`: the evidence behind the document (attachments, drafts, the archive it was built from, code at a commit). The judge checks objections against these first.
- `related`: the record the document came from (a drafts folder, an archive, a database), searched after the sources and the RAG index.
- `repo`: the repository the document is about, searched last.
- `decisions`: author framings the critics never object to and the judge never changes.
- `lenses`: 2 by default (the intended reader and a hostile reviewer); 1 for a short text.

Before launching, say the reader seat and the agent count in one line: three agents, four when the judge applies anything.

For a blog, test whether the opening, order and ending serve this particular reader. Challenge an interchangeable argument, unsupported claims about typical developers or tension that the evidence cannot sustain. The judge checks the series locally. Keep a familiar structure when it helps the reader act.

The judge preserves the original and checks each objection. Apply supported changes with precise sources. Drop refuted objections and editorial preferences with reasons. Investigate facts, technical behaviour and existing decisions before asking. Check primary sources and reproduce claims safely. The verifier restores an unsupported change.

Report changes, sources, refutations and unresolved verification separately. Apply established defaults yourself. Ask one question only when the requested outcome depends on Warren and no safe default works. Give the evidence and recommendation. A completed critique alone never establishes readiness to lock.
