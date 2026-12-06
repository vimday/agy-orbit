# DOM Diagnostics (`--inspect-dom`) and Selector Overrides

If `gemini.google.com` updates its frontend markup, diagnose live selector matches in 5 seconds without exposing any conversation content or thread IDs:

```bash
python3 scripts/orbit.py --inspect-dom
```

The JSON report prints `totalMatches` and `visibleMatches` for every candidate selector across `composer`, `send_button`, `stop_button`, `response_containers`, `fileInputCount`, and a redacted sample of visible buttons.

## Hot-Patching Selectors (`~/.config/agy-orbit/selectors.json`)

Create `~/.config/agy-orbit/selectors.json` to override any selector list without editing code:

```json
{
  "composer": [
    "rich-textarea div.ql-editor[contenteditable=\"true\"]",
    "div[role=\"textbox\"][contenteditable=\"true\"]"
  ],
  "send_button": [
    "button.send-button",
    "button[data-testid=\"send-button\"]",
    "button[aria-label*=\"Send\" i]",
    "button[aria-label*=\"发送\"]",
    "button[aria-label*=\"送信\"]"
  ]
}
```

Verify your override immediately with `python3 scripts/orbit.py --doctor`.
