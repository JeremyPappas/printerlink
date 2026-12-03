# Claude or ChatGPT on your phone and the web

Claude Desktop and Claude Code start PrinterLink on your Mac directly. The Claude app on your phone, claude.ai
and ChatGPT can't: **their servers** call the connector, so it needs an HTTPS address on the internet.

```
Claude / ChatGPT servers ──HTTPS──▶ Tailscale Funnel ──▶ 127.0.0.1:8765 on your Mac (PrinterLink service) ──▶ printers
```

* PrinterLink's connector listens on 127.0.0.1 only. A tunnel publishes that one port; nothing else on your Mac
  or network is exposed, and no router ports are opened.
* **Tailscale Funnel** is the built-in option: free, a stable `https://<mac>.<tailnet>.ts.net` name with a real
  certificate. A tailnet alone isn't enough (the AI companies' servers aren't on it); Funnel is the part that makes
  the one port public. Any other HTTPS tunnel to port 8765 works too (Cloudflare Tunnel, ngrok): enter its address.
* Sign-in is OAuth. The sign-in page asks for a **pairing code** that only your Mac makes (PrinterLink app →
  Get pairing code, or `printerlink remote pair`); it works once, for 10 minutes, and is cancelled after repeated
  wrong tries. Only Claude's and ChatGPT's own sign-in callbacks are accepted. Tokens are stored as hashes and expire;
  `printerlink remote revoke` signs everything out, `printerlink remote off` turns it off.
* Printer commands still need you to click Confirm on the Mac, whoever asks. The Mac must be on and awake.

## Set up

In the app: **Phone & web → Set up with Tailscale**. From a terminal:

```bash
printerlink remote setup        # uses this Mac's Tailscale name
tailscale funnel --bg 8765      # the first time, Tailscale may ask you to allow Funnel for your tailnet
```

Then add `https://<your-mac>.<tailnet>.ts.net/mcp`:

* **Claude** (web, then it's on your phone too): Settings → Connectors → Add custom connector.
* **ChatGPT**: Settings → Apps & Connectors → Advanced settings → turn on Developer mode → Create; choose OAuth.

When the PrinterLink page opens, get a pairing code on the Mac and type it.
