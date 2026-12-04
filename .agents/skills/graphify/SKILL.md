---
name: graphify
description: Navigate this project's existing Graphify snapshot without writing files or installing tools.
---

# Read the project graph

Open `graphify-out/graph.json` relative to the repository root. Read its
`built_at_commit`, select nodes by symbol or source path, then follow their
incoming and outgoing links. Check current code before relying on a relationship.

For example, the following Python runs on a fresh checkout with the standard library:

```python
import json
from pathlib import Path

graph = json.loads(Path("graphify-out/graph.json").read_bytes())
matches = {n["id"] for n in graph["nodes"] if n.get("source_file") == "dj_digger/scanner.py"}
print(graph.get("built_at_commit"), len(matches))
for link in graph["links"]:
    if link["source"] in matches or link["target"] in matches:
        print(link["source"], link.get("relation"), link["target"])
```

Replace the example path with the file or symbol relevant to the task. Startup
only reads the existing graph. Refresh it only on an explicit request. See
[`docs/graph-notes.md`](../../../docs/graph-notes.md) for snapshot provenance.
