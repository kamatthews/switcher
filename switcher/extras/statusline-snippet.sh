# Paste into your Claude Code status-line script (the one `statusLine` in ~/.claude/settings.json points at), after the
# line that reads its stdin into $input. Needs jq. It lets the switcher show each agent's model, context % and your usage.
# One file per session, because every session shares the status line. The temp file plus mv means a reader never sees half a file.
sid=$(echo "$input" | jq -r '.session_id // empty')
if [ -n "$sid" ]; then
    status_dir="$HOME/.cache/blur-agents/status"
    mkdir -p "$status_dir"
    echo "$input" > "$status_dir/$sid.json.tmp.$$" && mv "$status_dir/$sid.json.tmp.$$" "$status_dir/$sid.json"
fi
