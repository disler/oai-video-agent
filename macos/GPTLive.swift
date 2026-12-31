import Cocoa
import WebKit
import AVFoundation

struct RemoteConfig: Decodable {
    let url: String
    let token: String?
    let width: Double?
    let height: Double?
}

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate {
    private var window: NSWindow!
    private var webView: WKWebView!
    private var cfg: RemoteConfig!
    private var remoteURL: URL!
    private var dashboardURL: URL!
    private var retryTimer: Timer?
    private var showingErrorPage = false
    private let fallbackURL = "https://tba-server.tail8ac87b.ts.net/remote"

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.appearance = NSAppearance(named: .darkAqua)
        loadConfig()
        buildMenu()
        setupWindow()
        requestMicrophone()
        loadRemote()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
    func applicationWillTerminate(_ notification: Notification) { retryTimer?.invalidate() }

    private func loadConfig() {
        if let url = Bundle.main.url(forResource: "config", withExtension: "json"),
           let data = try? Data(contentsOf: url),
           let decoded = try? JSONDecoder().decode(RemoteConfig.self, from: data) {
            cfg = decoded
        } else {
            cfg = RemoteConfig(url: fallbackURL, token: nil, width: nil, height: nil)
        }
        var base = cfg.url.trimmingCharacters(in: .whitespacesAndNewlines)
        while base.hasSuffix("/") { base.removeLast() }
        if !base.hasSuffix("/remote") { base += "/remote" }
        var remote = base
        var dash = String(base.dropLast("/remote".count)) + "/"
        if let token = cfg.token?.trimmingCharacters(in: .whitespacesAndNewlines), !token.isEmpty {
            let encoded = token.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? token
            remote += (remote.contains("?") ? "&" : "?") + "token=" + encoded
            dash += (dash.contains("?") ? "&" : "?") + "token=" + encoded
        }
        remoteURL = URL(string: remote) ?? URL(string: fallbackURL)!
        dashboardURL = URL(string: dash) ?? URL(string: fallbackURL)!
    }

    private func setupWindow() {
        let config = WKWebViewConfiguration()
        config.mediaTypesRequiringUserActionForPlayback = []
        config.defaultWebpagePreferences.allowsContentJavaScript = true
        config.websiteDataStore = .default()
        webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.allowsBackForwardNavigationGestures = false
        let width = CGFloat(cfg.width ?? 520)
        let height = CGFloat(cfg.height ?? 900)
        window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: width, height: height),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = "GPT-Live"
        window.backgroundColor = NSColor(calibratedRed: 0.031, green: 0.035, blue: 0.047, alpha: 1)
        window.minSize = NSSize(width: 400, height: 560)
        window.contentView = webView
        window.center()
        window.setFrameAutosaveName("GPTLiveRemoteWindow")
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    private func requestMicrophone() {
        if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
            AVCaptureDevice.requestAccess(for: .audio) { _ in }
        }
    }

    private func writeDiagnostic(_ payload: String) {
        guard let path = ProcessInfo.processInfo.environment["GPTLIVE_DIAGNOSTIC"], !path.isEmpty else { return }
        try? payload.write(toFile: path, atomically: true, encoding: .utf8)
    }

    private func loadRemote() {
        retryTimer?.invalidate()
        retryTimer = nil
        showingErrorPage = false
        var request = URLRequest(
            url: remoteURL,
            cachePolicy: .reloadIgnoringLocalAndRemoteCacheData,
            timeoutInterval: 15
        )
        request.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
        webView.load(request)
    }

    private func scheduleRetry() {
        retryTimer?.invalidate()
        retryTimer = Timer.scheduledTimer(withTimeInterval: 5.0, repeats: false) { [weak self] _ in
            self?.loadRemote()
        }
    }

    private func escapeHTML(_ value: String) -> String {
        value
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "\"", with: "&quot;")
    }

    private func showErrorPage(message: String) {
        let host = cfg.url
            .replacingOccurrences(of: "https://", with: "")
            .replacingOccurrences(of: "http://", with: "")
            .split(separator: "/")
            .first
            .map(String.init) ?? cfg.url
        let html = """
        <!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>GPT-Live</title><style>
        :root{color-scheme:dark}
        *{box-sizing:border-box}
        body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:26px;background:radial-gradient(700px 420px at 20% 0%,rgba(255,107,61,.16),transparent 62%),#08090c;color:#f6f5f3;font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
        .card{max-width:430px;text-align:center}
        .orb{width:58px;height:58px;border-radius:50%;margin:0 auto 18px;background:radial-gradient(circle at 34% 30%,#ffd7b8,#ff9159 34%,#ff5d31 72%,#cf3d17);box-shadow:0 0 0 8px rgba(255,107,61,.1),0 0 42px rgba(255,107,61,.35)}
        h1{font-size:23px;margin:0 0 8px;letter-spacing:-.01em}
        p{color:#b9b7b2;font-size:15px;line-height:1.55;margin:8px 0}
        code{background:rgba(255,255,255,.07);padding:2px 7px;border-radius:6px;font-size:13px}
        .retry{font-size:13px;color:#6b6b68;margin-top:14px}
        .actions{margin-top:18px;display:flex;gap:9px;justify-content:center;flex-wrap:wrap}
        a.btn{display:inline-block;padding:10px 16px;border-radius:11px;text-decoration:none;font-weight:650;font-size:14px;color:#1c0c06;background:linear-gradient(180deg,#ff8d5c,#f56436)}
        a.ghost{background:rgba(255,255,255,.05);color:#e7e5e0;border:1px solid rgba(255,255,255,.13)}
        </style></head><body><div class="card"><div class="orb"></div><h1>Can't reach your PC</h1><p>GPT-Live couldn't connect to <code>\(escapeHTML(host))</code>.</p><p>Make sure your PC is awake and connected, the GPT-Live dashboard is running (it starts automatically at login), and Tailscale is connected on this Mac.</p><p class="retry">\(escapeHTML(message)) · retrying every 5 seconds…</p><div class="actions"><a class="btn" href="gptlive://retry">Retry now</a><a class="btn ghost" href="gptlive://tailscale">Open Tailscale</a></div></div></body></html>
        """
        showingErrorPage = true
        writeDiagnostic("{\"ok\":false,\"error\":\"\(escapeHTML(message))\",\"url\":\"\(remoteURL.absoluteString)\"}")
        webView.loadHTMLString(html, baseURL: nil)
        scheduleRetry()
    }

    // MARK: - WKNavigationDelegate

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        guard let url = navigationAction.request.url else {
            decisionHandler(.allow)
            return
        }
        if url.scheme == "gptlive" {
            if url.host == "tailscale" {
                NSWorkspace.shared.open(URL(fileURLWithPath: "/Applications/Tailscale.app"))
            } else if url.host == "retry" {
                loadRemote()
            }
            decisionHandler(.cancel)
            return
        }
        if navigationAction.navigationType == .linkActivated, let host = url.host {
            if host != remoteURL.host || url.path == "/" || url.path.isEmpty {
                NSWorkspace.shared.open(url)
                decisionHandler(.cancel)
                return
            }
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        if showingErrorPage { return }
        retryTimer?.invalidate()
        retryTimer = nil
        let script = """
        JSON.stringify({ok:true,title:document.title,url:location.href,state:(document.getElementById('state')||{}).textContent||'',talkDisabled:(document.getElementById('talkBtn')||{}).disabled,text:(document.body?document.body.innerText:'').slice(0,260)})
        """
        DispatchQueue.main.asyncAfter(deadline: .now() + 2.5) { [weak self, weak webView] in
            guard let self, let webView, !self.showingErrorPage else { return }
            webView.evaluateJavaScript(script) { result, error in
                if let text = result as? String {
                    self.writeDiagnostic(text)
                } else {
                    self.writeDiagnostic("{\"ok\":true,\"eval_error\":\"\(error?.localizedDescription ?? "nil")\"}")
                }
            }
        }
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        showErrorPage(message: error.localizedDescription)
    }

    func webView(
        _ webView: WKWebView,
        didFailProvisionalNavigation navigation: WKNavigation!,
        withError error: Error
    ) {
        let ns = error as NSError
        if ns.domain == NSURLErrorDomain && ns.code == NSURLErrorCancelled { return }
        showErrorPage(message: error.localizedDescription)
    }

    func webView(
        _ webView: WKWebView,
        requestMediaCapturePermissionFor origin: WKSecurityOrigin,
        initiatedByFrame frame: WKFrameInfo,
        type: WKMediaCaptureType,
        decisionHandler: @escaping (WKPermissionDecision) -> Void
    ) {
        decisionHandler(.grant)
    }

    // MARK: - Menu actions

    @objc private func reloadPage() { loadRemote() }
    @objc private func openDashboard() { NSWorkspace.shared.open(dashboardURL) }
    @objc private func openTailscaleApp() {
        NSWorkspace.shared.open(URL(fileURLWithPath: "/Applications/Tailscale.app"))
    }

    private func buildMenu() {
        let mainMenu = NSMenu()
        let appItem = NSMenuItem()
        mainMenu.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(
            withTitle: "About GPT-Live",
            action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)),
            keyEquivalent: ""
        )
        appMenu.addItem(.separator())
        appMenu.addItem(
            withTitle: "Hide GPT-Live",
            action: #selector(NSApplication.hide(_:)),
            keyEquivalent: "h"
        )
        let hideOthers = appMenu.addItem(
            withTitle: "Hide Others",
            action: #selector(NSApplication.hideOtherApplications(_:)),
            keyEquivalent: "h"
        )
        hideOthers.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(
            withTitle: "Show All",
            action: #selector(NSApplication.unhideAllApplications(_:)),
            keyEquivalent: ""
        )
        appMenu.addItem(.separator())
        appMenu.addItem(
            withTitle: "Quit GPT-Live",
            action: #selector(NSApplication.terminate(_:)),
            keyEquivalent: "q"
        )
        appItem.submenu = appMenu

        let editItem = NSMenuItem()
        mainMenu.addItem(editItem)
        let editMenu = NSMenu(title: "Edit")
        editMenu.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        let redo = editMenu.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "z")
        redo.keyEquivalentModifierMask = [.command, .shift]
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(
            withTitle: "Select All",
            action: #selector(NSText.selectAll(_:)),
            keyEquivalent: "a"
        )
        editItem.submenu = editMenu

        let viewItem = NSMenuItem()
        mainMenu.addItem(viewItem)
        let viewMenu = NSMenu(title: "View")
        let reload = viewMenu.addItem(
            withTitle: "Reload",
            action: #selector(reloadPage),
            keyEquivalent: "r"
        )
        reload.target = self
        let dashboard = viewMenu.addItem(
            withTitle: "Open Full Dashboard in Browser",
            action: #selector(openDashboard),
            keyEquivalent: "d"
        )
        dashboard.target = self
        let tailscale = viewMenu.addItem(
            withTitle: "Open Tailscale",
            action: #selector(openTailscaleApp),
            keyEquivalent: ""
        )
        tailscale.target = self
        viewItem.submenu = viewMenu

        let windowItem = NSMenuItem()
        mainMenu.addItem(windowItem)
        let windowMenu = NSMenu(title: "Window")
        windowMenu.addItem(
            withTitle: "Minimize",
            action: #selector(NSWindow.performMiniaturize(_:)),
            keyEquivalent: "m"
        )
        windowMenu.addItem(
            withTitle: "Zoom",
            action: #selector(NSWindow.performZoom(_:)),
            keyEquivalent: ""
        )
        windowItem.submenu = windowMenu

        NSApp.mainMenu = mainMenu
        NSApp.windowsMenu = windowMenu
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
