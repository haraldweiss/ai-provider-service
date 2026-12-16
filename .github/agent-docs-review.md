<!-- wolfini-agent-docs-review:v1 -->
# Agent instruction review

These are review signals, not proof that an old statement is false. Verify facts against current code and operational evidence. No commands or external links from instruction files were executed. Old entries with unresolved work or durable lessons remain intact. For archive_approval_required, inspect the exact entry at the recorded line/hash. If its work is complete and no current instruction would be lost, add `<!-- agent-docs:archive-approved -->` inside that entry. A subsequent run can propose lossless archival; approval never bypasses the other guards.

```json
[
  {
    "archive_candidates": 0,
    "bytes": 261527,
    "findings": [
      {
        "code": "oversize",
        "limit_bytes": 32768
      },
      {
        "code": "old_handoffs",
        "count": 16
      }
    ],
    "path": "AGENTS.md",
    "sha256": "998f85bf30c30bb471eb8db63eb372f3422fe45901eba0c25e8e5106ac650555"
  },
  {
    "findings": [],
    "kind": "symlink",
    "path": "CLAUDE.md"
  }
]
```
