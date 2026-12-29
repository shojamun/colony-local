# Security

Please report a security problem privately: **Security** tab, then **Report a vulnerability**.
Don't open a public issue for it.

## What to know before running Colony

- Colony runs code written by local models on your PC. That code is checked first, and the agents'
  own scripts run in a jail (`src/colony/jail.py`). The tests of that code run in a separate process
  with a timeout and no inherited credentials, but **not** in the jail or a container.
- The dashboard only listens on this PC unless you pass `--remote`. Then other devices need the
  token in `var/remote_token`. Never put it on the open internet (`tailscale funnel`).
- `var/` holds your requests, logs and that token. It is ignored by git: keep it that way, and look
  through a log before you attach it to an issue.
- `colony improve` and `colony up` can push branches, open pull requests and merge some of them, on
  the repository your copy came from, with your own GitHub login. Use a fork of your own.
- If you register a self-hosted GitHub runner, never let it run pull requests from strangers.
