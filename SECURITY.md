# Storage and security

Keep the planner on `127.0.0.1`. The server assumes a trusted local user.
Public scans need no credentials. Exports, logs and screenshots can disclose your route and cargo.

## Back up a trip

Stop the server before copying `workspace.json`. Keep the matching application and map version.
Use `eve-courier web --workspace PATH` to choose another folder.

| Platform | Default workspace |
| --- | --- |
| Linux | `$XDG_DATA_HOME/eve-courier-route-optimizer` or `~/.local/share/eve-courier-route-optimizer` |
| macOS | `~/Library/Application Support/EveCourierRouteOptimizer` |
| Windows | `%LOCALAPPDATA%/EveCourierRouteOptimizer` |

If another tab changes the trip, reload and review it. If the file is corrupt, restore a valid
backup and reconcile your outstanding deliveries with EVE.

## Report a vulnerability

Security fixes target `main`. Use GitHub **Security → Report a vulnerability** if available.
Otherwise open a minimal issue requesting a private channel. Keep credentials, private data
and exploit details out of public reports.
