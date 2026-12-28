# Model Compatibility Strategy

## Goal

Keep the system fully usable with any OpenCode-supported text model without rewriting Python tools, instruction files, or safety rules. **No specific provider or model name is hardcoded** in committed repository configuration, agents, commands, or Python scripts.

## Architectural Guarantees

1. OpenCode manages provider/model configuration; users set their preferred model in local/global OpenCode config (`~/.config/opencode/opencode.jsonc`).
2. Python tools contain zero LLM SDK imports and run identically regardless of the chosen model.
3. Prompts stay short, imperative, and explicit to fit smaller context windows.
4. Full PDF text, Excel sheets, and DXF entity lists stay on disk; agents exchange compact JSON envelopes and artifact paths.
5. Structured outputs from models are validated by Python (Phase 4+); malformed output gets at most 2 bounded retries before failing safely.
6. **CLI fallback:** When a model lacks reliable subagent delegation or tool calling, the workflow remains sequentially executable directly through Python CLI commands.

## Capability Expectations

| Capability | Requirement | Behavior When Unavailable |
| --- | --- | --- |
| Basic text understanding | Required | Report incompatibility; cannot orchestrate |
| Instruction following | Required | Safety gates & Python validators block deviations |
| Structured JSON generation | Preferred | Validate + max 2 retries -> `FAILED` |
| Tool / `shell` invocation | Required for autonomous runs | Print exact CLI commands for manual user execution |
| Subagent delegation | Preferred | Run the same sequence via single-session Python CLI calls |
| Large context window | Not mandatory | Disk-backed artifacts + concise summaries keep context small |
| Multimodal / advanced reasoning | Optional | Never required for deterministic CAD/document processing |

## Compatibility Test Plan (for Phase 6)

1. **Instruction following:** Confirm the model refuses to invent missing `cover_mm` and asks for it.
2. **JSON envelope:** Confirm valid handoff JSON and confirm Python rejects malformed output safely.
3. **Tool invocation:** Confirm accurate invocation of a read-only CLI (e.g., `layer_config.py` or `resolve_request.py`) with quoted paths.
4. **Multi-step handoff:** Confirm artifact paths pass from inspection to generation without re-typing numeric values.
5. **Conflict handling:** Confirm the model halts with `CONFLICT` on contradictory PDF vs. Excel values.
6. **Context efficiency:** Confirm raw PDF/DXF contents are never dumped into the conversation window.
