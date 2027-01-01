# Choosing skills and agents

Use the smallest fresh team that can complete the work. Keep one owner for related files. A separate reviewer gets the artefact, the brief and the evidence, without the writer's conclusion.

## Model and effort

Name both on each Agent or Task call, including calls to a named agent. Pick by the work the agent will actually do.

| Model | Effort | Work |
|---|---|---|
| Haiku or Sonnet | low | Fetch, search, rename, reformat, run a command and report its output. Checks such as `/scan-secrets`, `/sanitise-config`, `/check-dep`, `/recall` and `pick-ui-library`. |
| Sonnet | medium | Implement a clear brief, including its tests. Research across sources, summarise or draft from checked facts. Use for `build-dashboard`, `data-visualization`, `mobile-native` and `/plain-words`. |
| Opus | high | Diagnose difficult bugs, make architectural judgements or review security, design and prose. Use for `/debug`, `/audit`, `design-taste-frontend`, `unslop`, `better-*` and `/tighten`. |
| Fable or effort above high | exceptional | Only when Opus at high effort cannot do the job. One such launch per session. Further launches require Warren to request that model or effort explicitly. |

Keep a workflow's own model and effort choices. Every internal agent call names both. A workflow gets no automatic exception for Fable or effort above high. A fork inherits the parent's context and model. Use a fresh agent for delegated work.

Give each worker the outcome, exact scope, constraints, relevant paths, skill and acceptance checks. Include only the context they need. Ask for changed files, a short result, exact verification output and unresolved issues. Keep large logs with the worker. If a check fails, return the evidence to the owner.

## Document work

Apply `/synthesise` inline before drafting. Follow the writing profile for the medium. Use `/plain-words` for word and sentence edits. Finish with `/tighten`, then verify.

- For short or routine text, run the passes inline and use `writing-lint.py`. This includes comments, pull request descriptions, READMEs, emails, Slack messages, evidence notes and anything under about 1,000 words.
- For a long document many readers will study, use `/finish-doc` before delivery. This includes posts, reports, wiki pages, decision records, deck notes and new ticket bodies. Sonnet high investigates first. Opus high edits once and tightens last. One fresh Sonnet medium reviewer answers reader questions before checking evidence. Group repairs into at most two batches and repeat the whole read with affected checks. Keep required independent sign-off. Give the reader and agent count in one line before launch.
- Use `/edit-doc` alone for settled substance, including re-edits after critique and translations, or when Warren names it. It uses the same workflow with settled substance. Run `/critique` alone only when asked. A hook reminder never triggers a full workflow by itself.

## Design

Before starting, read the wiki page for the brand and medium. For example, use `~/.wiki/personal/website/design.md` for the personal site and `~/.wiki/personal/writing/slide-decks.md` for decks. Keep preferences specific to that brand and medium.

| Work | Load before starting |
|---|---|
| Chart, graph, table of figures or indicator in any medium | `data-visualization` |
| Build or redesign a dashboard | `build-dashboard` |
| Layout, A4 document or slides | `better-layout`, `better-typography` |
| Colour system or palette | `better-colors` |
| Any web page | `mobile-native`, design and check at phone width first |
| Company or marketing site | `design-taste-frontend` |
| Existing interface that looks generated | `unslop` |
| Choose a chart, component or interface library | `pick-ui-library` |
| Warren corrects a design, edits it by hand or picks a variant | `learn-taste`, record the preference in the wiki for that brand and medium, never in the project folder |
