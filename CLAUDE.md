# graphify knowledge graph

A knowledge graph of NUMENOR, PHONEWATCH_DS and RESEARCH_ITPU lives at
`C:\Users\User\Desktop\graphify-out\graph.json` (report: `GRAPH_REPORT.md` next to it).

- For architecture / "how does X work" / "what calls Y" questions, query the graph first:
  `graphify query "<question>" --graph C:\Users\User\Desktop\graphify-out\graph.json`
  (also `graphify path "A" "B" --graph ...` and `graphify explain "X" --graph ...`).
- Then verify against the actual source files before editing — the graph is a snapshot.
- NUMENOR/app and PHONEWATCH_DS/app are near-copies; cross-project edges between them are
  usually name collisions, not real dependencies.
- Graph may be stale after code changes; rebuild with `/graphify --update` from the Desktop folder.
