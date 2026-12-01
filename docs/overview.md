# AUDRE in three diagrams

## The building blocks

![A profile selects plans; each plan declares sites, targets, ordered steps, and entities.](diagrams/concepts.svg)

[PNG](diagrams/concepts.png) · [Mermaid source](diagrams/concepts.mmd) ·
[Configure these concepts](configuration.md)

## Collection and read access

![Website content passes through collection into the database, then reaches terminal users, web browsers, and MCP clients through independent read interfaces.](diagrams/data-flow.svg)

Solid arrows follow content and query results; the dashed arrow configures
execution. Readers initiate requests in the opposite direction. The web and MCP
servers run independently of collection; MCP cannot start a run. The diagram
shows the primary record path; [optional indexed search](search.md) and
[diagnostics](diagnostics.md) have their own guides.

[PNG](diagrams/data-flow.png) · [Mermaid source](diagrams/data-flow.mmd) ·
[Browse results](web.md) · [Connect MCP clients](mcp.md)

## What happens to one target

![A target's pipeline either publishes complete results, retries an eligible transient failure, or discards temporary results without publication. Committed results are retained.](diagrams/target-lifecycle.svg)

Publication requires every required collection pass and pipeline step to succeed,
with validated results. The loop shows a whole-target retry; local read retries
happen inside collection. Cancellation or a shared browser/database failure can
stop further targets. Already committed results remain available.

[PNG](diagrams/target-lifecycle.png) · [Mermaid source](diagrams/target-lifecycle.mmd) ·
[Run outcomes and recovery](runs.md)

## Edit and render

With Mermaid CLI (`mmdc`) and its browser installed, run from the repository root:

```sh
mmdc -i docs/diagrams/concepts.mmd -o docs/diagrams/concepts.svg -c docs/diagrams/mermaid-config.json --size 1400
mmdc -i docs/diagrams/concepts.mmd -o docs/diagrams/concepts.png -c docs/diagrams/mermaid-config.json --size 1400 -s 2
```

Replace `concepts` with `data-flow` or `target-lifecycle` for the other diagrams.
Inspect the rendered images after changing the sources or shared style settings.
