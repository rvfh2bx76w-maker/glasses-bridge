# glasses-chat-list

Feeds the "recent chats" list in Glasses Bridge. Sends a chat's title (its first message, cut
to 80 characters), folder name and time to the bridge over Tailscale. Needs `python` on PATH.

- Antigravity: `agy plugin install ./plugins/glasses-chat-list`
- Claude Code: `claude --plugin-dir ./plugins/glasses-chat-list` to try it for one session.

Not tried in either app yet. Only chats used after installing show up.
