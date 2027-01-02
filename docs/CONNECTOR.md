# Glasses connector (Claude sees through the glasses)

An MCP server inside the bridge (`server/glasses_mcp.py`) with two tools:

- `take_photo`: the phone takes a still from the glasses and the AI gets it.
- `latest_photos`: the newest photos the bridge has already received.

It is **off** until `server/connector.ps1` is run on EVO-X1. Claude calls custom connectors
from Anthropic's cloud, so it has to be reachable from the internet
([Claude help](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)).
Only port 8799 is published ([Funnel](https://tailscale.com/docs/reference/tailscale-cli/funnel))
— by default on HTTPS port `10000` so it never collides with Print Hub on `8443`;
every request needs the secret key. `connector.ps1 -Off` closes it and deletes the key.

Needs the Glasses Bridge app running and connected on the phone.

Not yet tried with real glasses or the Claude app: the whole path, whether voice mode shows
the model a tool's picture, and whether the glasses camera runs while Claude holds the mic.
