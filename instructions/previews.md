# Previews on my Mac and phone

Use this workflow only when the user has configured a private preview service. Replace the example command, hostnames and ports with the local equivalents. Use the actual URL from that service. To let me open a local web
server running on the desktop from my Mac or phone, keep it on `127.0.0.1`
and run `sudo -n preview-cli add <short-name> <port> [--hours N]` (name: a
lowercase letter, then up to 39 lowercase letters, digits or hyphens; default
4 hours, at most 24; add `--host <name>.localhost` if the app needs that host
name). Give me the `https://preview.example.org:<port>/` link it prints;
it has a trusted certificate, so sign-ins work.
`https://preview.example.org:8443/` lists active previews;
`sudo -n preview-cli list` shows every slot.

- Don't bind to `0.0.0.0`, open ports, change firewall rules or set up an SSH
  tunnel when a preview works.
- Prefer the configured preview service for links opened from a remote device.
- Desktop timings hide slowness. Before telling me a link is
  fast, time it from the Mac: `ssh dev-laptop /usr/bin/curl -s -o /dev/null
  -w '%{time_total}\n' <url>`.
- For a standing demo I've asked to keep, add `--permanent` instead of
  `--hours`: the link stays until removed. Don't make other previews permanent.
- A name keeps its assigned slot until removed,
  even after it expires. Reuse the project's existing name, and run
  `sudo -n preview-cli remove <short-name>` when the preview is no longer
  needed. If no slot is free, tell me rather than removing another project's
  preview.
- Apps whose sign-in redirects require an exact `localhost:<port>` address
  need an SSH tunnel from the Mac instead. Use the configured HTTPS callback for services that support one.
- Slots are reused, and an earlier app's service worker can keep showing that
  app in my browsers while your clean test browser looks fine. Serve a `/sw.js`
  in the preview that calls `skipWaiting()` on install and, on activate, sends
  open windows to your page with `navigate()`, without awaiting it (the page
  hangs). If your app has its own worker, append its code to that file. Check
  with `curl` that it returns JavaScript, not a page or a sign-in redirect.
- Before giving me any link, open it yourself and walk the flow I'll use
  through that exact link, including a real sign-in where there is one.
