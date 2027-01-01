#!/bin/bash
# UserPromptSubmit hook: inject a compact, standing reminder so the assistant
# consults the knowledge stores autonomously instead of waiting to be told.
#
# Whatever this script prints to stdout is added to the model's context for the
# turn. Keep it SHORT: it fires on every prompt, so a RAG dump here would be
# noise. This injects a routing reminder and a pointer, not data.

input=$(cat)

cat <<'EOF'
If Fable leads, coordinate unless Warren explicitly opts out. Delegate implementation and tests to a fresh Sonnet agent at medium effort. Use Opus high for hard diagnosis or review. Give each worker a focused brief and verify its result. Workers do their assigned work directly.
Choose skills and agents from ~/.claude/docs/skills-and-agents.md. Keep long work in the background.
For substantive work check wiki, RAG and source, then update the relevant page and log the result. Session summaries are automatic.
EOF
