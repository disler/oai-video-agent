# GPT-Live macOS app

A small native macOS wrapper (`GPT-Live.app`) around the remote voice console
(`/remote`) so you can click one Desktop icon on the MacBook instead of keeping
a browser tab open. **Installed on this MacBook at `~/Desktop/GPT-Live.app`**
(`pauls-laptop`, user `pb`, macOS 14.6.1 arm64), configured with the PC's
Tailscale HTTPS URL and dashboard token, ad-hoc signed and verified to load
`https://tba-server.tail8ac87b.ts.net/remote`.

What it does:

- Opens a dark 520×900 window with `WKWebView` pointing at your Tailscale HTTPS
  URL (`https://tba-server.tail8ac87b.ts.net/remote` by default, or the `url` in
  `Contents/Resources/config.json`).
- Appends the dashboard `token` from `config.json` on first load; the PC sets an
  HttpOnly cookie and redirects to the clean `/remote` URL.
- Asks macOS for microphone access once (`NSMicrophoneUsageDescription` +
  `AVCaptureDevice` prompt) and grants the WKWebView microphone capture request,
  so tap-to-talk works exactly like Safari/Chrome over HTTPS.
- If the PC cannot be reached, shows a clear dark error page with **Retry now**
  and **Open Tailscale**, and retries every 5 seconds automatically.
- `View → Open Full Dashboard in Browser` (⌘D) opens the full dashboard (`/`) in
  your default browser; clicking the page's `Full dashboard ↗` link also opens
  it externally. `View → Reload` (⌘R) reloads.
- Dark appearance, standard Edit menu (copy/paste), native window controls.

## Build on macOS

Requires Xcode Command Line Tools (`swiftc`, `sips`, `iconutil`, `codesign`; this
MacBook has them at `/Library/Developer/CommandLineTools`).

```bash
# from the repository root or a copied macos/ folder
cp macos/config.example.json macos/config.json   # fill in the real token: just remote token (on the PC)
bash macos/build-app.sh ~/Desktop/GPT-Live.app macos/config.json macos/icon.png
```

Or from the Windows PC over SSH (what was used to set up this MacBook):

```bash
scp -i ~/.ssh/id_rsa macos/GPTLive.swift macos/Info.plist macos/build-app.sh macos/icon.png pb@100.118.243.33:/tmp/gptlive-build/
# config.json with the real token is generated on the PC from `just remote token` and copied too
ssh -i ~/.ssh/id_rsa pb@100.118.243.33 "bash /tmp/gptlive-build/build-app.sh ~/Desktop/GPT-Live.app /tmp/gptlive-build/config.json /tmp/gptlive-build/icon.png"
```

## Files

| File | Purpose |
|---|---|
| `GPTLive.swift` | AppKit + WKWebView app: config loading, window, navigation policy, microphone permission, error page/retry, menus |
| `Info.plist` | Bundle metadata, microphone usage description, minimum macOS 13 |
| `build-app.sh` | Compiles Swift, builds `AppIcon.icns` with `sips`/`iconutil`, copies config, ad-hoc codesigns with audio-input entitlement |
| `icon.png` | 1024 px app icon rendered from `apps/dashboard/icon.svg` |
| `config.example.json` | Template for the remote URL + dashboard token (real `config.json` is gitignored) |

## Notes

- The app is ad-hoc signed (`codesign --sign -`), not notarized. That is fine for
  a locally built app; macOS may show the microphone permission prompt the first
  time. If microphone access was denied, re-enable it in **System Settings →
  Privacy & Security → Microphone → GPT-Live**.
- `config.json` contains the dashboard token; it lives only inside the app
  bundle on the Mac (and the gitignored `macos/config.json` on the PC). After
  `just remote rotate` on the PC, rebuild/replace the app's `config.json` or
  enter the new token in the Unlock page.
- The PC side needs the dashboard server running on `127.0.0.1:8765` and
  Tailscale Serve forwarding `https://tba-server.tail8ac87b.ts.net` to it
  (`tailscale serve --bg 8765`). The Windows startup shortcut
  `GPT-Live Dashboard` starts the server hidden at login.
