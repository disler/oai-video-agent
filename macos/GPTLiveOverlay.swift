import Cocoa
import WebKit
import AVFoundation

struct RemoteConfig: Decodable {
    let url: String
    let token: String?
}

final class OverlayPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler, NSWindowDelegate {
    private var panel: OverlayPanel!
    private var webView: WKWebView!
    private var cfg: RemoteConfig!
    private var remoteURL: URL!
    private var dashboardURL: URL!
    private var statusItem: NSStatusItem!
    private var retryTimer: Timer?
    private var showingErrorPage = false
    private let fallbackURL = "https://tba-server.tail8ac87b.ts.net/overlay"
    private let defaultSide: CGFloat = 100      // orb (64) + wrap padding (18 each side)
    private let originKey = "GPTLiveOverlayAnchor" // [centerX, topY] in screen points

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        NSApp.appearance = NSAppearance(named: .darkAqua)
        loadConfig()
        setupStatusItem()
        setupPanel()
        requestMicrophone()
        loadRemote()
    }

    func applicationWillTerminate(_ notification: Notification) {
        retryTimer?.invalidate()
        saveOrigin()
    }

    private func loadConfig() {
        if let url = Bundle.main.url(forResource: "config", withExtension: "json"),
           let data = try? Data(contentsOf: url),
           let decoded = try? JSONDecoder().decode(RemoteConfig.self, from: data) {
            cfg = decoded
        } else {
            cfg = RemoteConfig(url: fallbackURL, token: nil)
        }
        var base = cfg.url.trimmingCharacters(in: .whitespacesAndNewlines)
        while base.hasSuffix("/") { base.removeLast() }
        for suffix in ["/remote", "/overlay"] {
            if base.hasSuffix(suffix) { base = String(base.dropLast(suffix.count)); break }
        }
        var overlay = base + "/overlay"
        var dash = base + "/"
        if let token = cfg.token?.trimmingCharacters(in: .whitespacesAndNewlines), !token.isEmpty {
            let encoded = token.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? token
            overlay += "?token=" + encoded
            dash += "?token=" + encoded
        }
        remoteURL = URL(string: overlay) ?? URL(string: fallbackURL)!
        dashboardURL = URL(string: dash) ?? URL(string: fallbackURL)!
    }

    private func setupStatusItem() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        if let button = statusItem.button {
            let config = NSImage.SymbolConfiguration(pointSize: 14, weight: .semibold)
            if let icon = NSImage(systemSymbolName: "waveform.circle.fill", accessibilityDescription: "GPT-Live Overlay")?
                .withSymbolConfiguration(config) {
                icon.isTemplate = true
                button.image = icon
            } else {
                button.title = "GL"
            }
            button.toolTip = "GPT-Live Overlay"
        }
        let menu = NSMenu()
        let toggle = menu.addItem(withTitle: "Show / Hide Overlay", action: #selector(toggleOverlay), keyEquivalent: "")
        toggle.target = self
        let fullApp = menu.addItem(withTitle: "Open GPT-Live", action: #selector(openFullApp), keyEquivalent: "")
        fullApp.target = self
        let dashboard = menu.addItem(withTitle: "Open Full Dashboard", action: #selector(openDashboard), keyEquivalent: "")
        dashboard.target = self
        let tailscale = menu.addItem(withTitle: "Open Tailscale", action: #selector(openTailscaleApp), keyEquivalent: "")
        tailscale.target = self
        let micSettings = menu.addItem(withTitle: "Microphone Settings…", action: #selector(openMicSettings), keyEquivalent: "")
        micSettings.target = self
        menu.addItem(.separator())
        let reload = menu.addItem(withTitle: "Reload Overlay", action: #selector(reloadPage), keyEquivalent: "r")
        reload.target = self
        menu.addItem(.separator())
        let quit = menu.addItem(withTitle: "Quit GPT-Live Overlay", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        quit.target = NSApp
        statusItem.menu = menu
    }

    private func setupPanel() {
        let config = WKWebViewConfiguration()
        config.mediaTypesRequiringUserActionForPlayback = []
        config.defaultWebpagePreferences.allowsContentJavaScript = true
        config.websiteDataStore = .default()
        let controller = WKUserContentController()
        controller.add(self, name: "overlay")
        config.userContentController = controller

        webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.setValue(false, forKey: "drawsBackground")
        if #available(macOS 14.0, *) {
            webView.underPageBackgroundColor = .clear
        }
        webView.allowsBackForwardNavigationGestures = false

        let frame = initialFrame()
        panel = OverlayPanel(
            contentRect: frame,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        panel.delegate = self
        panel.isFloatingPanel = true
        panel.level = .statusBar
        panel.backgroundColor = .clear
        panel.isOpaque = false
        panel.hasShadow = false
        panel.hidesOnDeactivate = false
        panel.becomesKeyOnlyIfNeeded = false
        panel.isMovableByWindowBackground = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.isReleasedWhenClosed = false

        let container = NSView(frame: NSRect(x: 0, y: 0, width: frame.width, height: frame.height))
        container.wantsLayer = true
        container.layer?.backgroundColor = NSColor.clear.cgColor
        container.autoresizingMask = [.width, .height]
        webView.frame = container.bounds
        webView.autoresizingMask = [.width, .height]
        container.addSubview(webView)

        panel.contentView = container
        panel.orderFrontRegardless()
    }

    private func initialFrame() -> NSRect {
        let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let side = defaultSide
        if let saved = UserDefaults.standard.array(forKey: originKey) as? [Double], saved.count == 2 {
            let centerX = CGFloat(saved[0])
            let top = CGFloat(saved[1])
            let candidate = NSRect(x: centerX - side / 2, y: top - side, width: side, height: side)
            if candidate.maxX > screen.minX + 20, candidate.minX < screen.maxX - 20,
               candidate.maxY > screen.minY + 20, candidate.minY < screen.maxY - 10 {
                return candidate
            }
        }
        return NSRect(
            x: round(screen.midX - side / 2),
            y: screen.maxY - side - 10,
            width: side,
            height: side
        )
    }

    private func saveOrigin() {
        guard panel != nil else { return }
        let frame = panel.frame
        UserDefaults.standard.set([Double(frame.midX), Double(frame.maxY)], forKey: originKey)
    }

    private func requestMicrophone() {
        if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
            AVCaptureDevice.requestAccess(for: .audio) { [weak self] _ in
                DispatchQueue.main.async {
                    self?.webView?.evaluateJavaScript(
                        "window.gptLiveOverlay && window.gptLiveOverlay.retryMic()",
                        completionHandler: nil
                    )
                }
            }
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

    /// Resize around the orb anchor: keep the horizontal center and the top edge
    /// fixed so the orb itself never jumps when the text bubble or panel opens.
    private func resizePanel(width: CGFloat? = nil, height: CGFloat? = nil) {
        guard panel != nil else { return }
        var frame = panel.frame
        let newWidth = max(64, min(520, ceil(width ?? frame.width)))
        let newHeight = max(64, min(760, ceil(height ?? frame.height)))
        if abs(frame.width - newWidth) < 0.5 && abs(frame.height - newHeight) < 0.5 { return }
        let centerX = frame.midX
        let top = frame.maxY
        frame.size = NSSize(width: newWidth, height: newHeight)
        frame.origin.x = round(centerX - newWidth / 2)
        frame.origin.y = top - newHeight
        let visible = (panel.screen ?? NSScreen.main)?.visibleFrame ?? frame
        if frame.minY < visible.minY { frame.origin.y = visible.minY }
        if frame.maxY > visible.maxY { frame.origin.y = visible.maxY - frame.height }
        if frame.minX < visible.minX { frame.origin.x = visible.minX }
        if frame.maxX > visible.maxX { frame.origin.x = visible.maxX - frame.width }
        panel.setFrame(frame, display: true, animate: false)
        saveOrigin()
    }

    private func dragPanel(dx: CGFloat, dy: CGFloat) {
        guard panel != nil else { return }
        var frame = panel.frame
        frame.origin.x += dx
        frame.origin.y -= dy
        panel.setFrameOrigin(frame.origin)
    }

    private func hidePanel() {
        panel.orderOut(nil)
        webView.evaluateJavaScript("window.gptLiveOverlay && window.gptLiveOverlay.setVisible(false)", completionHandler: nil)
    }

    private func showPanel() {
        panel.orderFrontRegardless()
        webView.evaluateJavaScript("window.gptLiveOverlay && window.gptLiveOverlay.setVisible(true)", completionHandler: nil)
    }

    private func escapeHTML(_ value: String) -> String {
        value
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "\"", with: "&quot;")
    }

    private func showErrorPage(message: String) {
        showingErrorPage = true
        writeDiagnostic("{\"ok\":false,\"error\":\"\(escapeHTML(message))\"}")
        let host = cfg.url
            .replacingOccurrences(of: "https://", with: "")
            .replacingOccurrences(of: "http://", with: "")
            .split(separator: "/")
            .first
            .map(String.init) ?? cfg.url
        let html = """
        <!doctype html><html lang="en"><head><meta charset="utf-8"><style>
        :root{color-scheme:dark}
        *{box-sizing:border-box}
        html,body{margin:0;background:transparent;overflow:hidden}
        body{padding:8px;font:13px/1.4 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:#f6f5f3;-webkit-font-smoothing:antialiased}
        .card{width:356px;padding:13px 14px;border-radius:22px;background:linear-gradient(158deg,rgba(30,33,42,.98),rgba(13,15,19,.985));border:1px solid rgba(255,255,255,.12);box-shadow:0 18px 46px rgba(0,0,0,.5),inset 0 1px 0 rgba(255,255,255,.07)}
        .row{display:flex;align-items:center;gap:11px}
        .orb{width:40px;height:40px;border-radius:50%;flex:none;background:radial-gradient(circle at 32% 28%,#fff3df 0%,#ffc493 9%,#ff8e54 24%,#ff5f30 46%,#a72b0f 74%,#390b05 100%);box-shadow:0 0 0 4px rgba(255,107,61,.1),0 0 26px rgba(255,107,61,.4),inset 0 2px 5px rgba(255,235,215,.4)}
        h1{font-size:14px;margin:0 0 2px;font-weight:650}
        p{margin:0;color:#a9a7a2;font-size:11.5px;line-height:1.4;overflow-wrap:anywhere}
        .actions{display:flex;gap:6px;margin-top:10px;padding-left:51px;flex-wrap:wrap}
        a.btn{display:inline-block;padding:5px 10px;border-radius:8px;text-decoration:none;font-weight:650;font-size:11px;color:#1c0c06;background:linear-gradient(180deg,#ff8d5c,#f56436)}
        a.ghost{background:rgba(255,255,255,.06);color:#e7e5e0;border:1px solid rgba(255,255,255,.12)}
        </style></head><body><div class="card"><div class="row"><div class="orb"></div><div><h1>Can't reach your PC</h1><p>\(escapeHTML(host)) · \(escapeHTML(message))</p></div></div><div class="actions"><a class="btn" href="gptlive://retry">Retry now</a><a class="btn ghost" href="gptlive://tailscale">Open Tailscale</a><a class="btn ghost" href="gptlive://app">Open GPT-Live</a></div></div></body></html>
        """
        webView.loadHTMLString(html, baseURL: nil)
        resizePanel(width: 380, height: 178)
        scheduleRetry()
    }

    // MARK: - WKScriptMessageHandler

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "overlay", let body = message.body as? [String: Any], let type = body["type"] as? String else { return }
        switch type {
        case "resize":
            let width = (body["width"] as? Double).map { CGFloat($0) }
            let height = (body["height"] as? Double).map { CGFloat($0) }
            resizePanel(width: width, height: height)
        case "drag":
            if let dx = body["dx"] as? Double, let dy = body["dy"] as? Double {
                dragPanel(dx: CGFloat(dx), dy: CGFloat(dy))
            }
        case "dragEnd":
            saveOrigin()
        case "hide":
            hidePanel()
        case "openMicSettings":
            openMicSettings()
        default:
            break
        }
    }

    // MARK: - WKNavigationDelegate

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        guard let url = navigationAction.request.url else { decisionHandler(.allow); return }
        if url.scheme == "gptlive" {
            switch url.host {
            case "retry": loadRemote()
            case "tailscale": openTailscaleApp()
            case "dashboard": openDashboard()
            case "app": openFullApp()
            default: break
            }
            decisionHandler(.cancel)
            return
        }
        if navigationAction.navigationType == .linkActivated, let host = url.host {
            if host != remoteURL.host || url.path == "/" || url.path.isEmpty {
                if host == remoteURL.host && (url.path == "/" || url.path.isEmpty) {
                    NSWorkspace.shared.open(dashboardURL)
                } else {
                    NSWorkspace.shared.open(url)
                }
                decisionHandler(.cancel)
                return
            }
        }
        decisionHandler(.allow)
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationResponse: WKNavigationResponse,
        decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void
    ) {
        if navigationResponse.isForMainFrame,
           let http = navigationResponse.response as? HTTPURLResponse,
           http.statusCode == 401 {
            decisionHandler(.cancel)
            DispatchQueue.main.async { [weak self] in
                self?.showErrorPage(message: "Token not accepted. Update the overlay's config.json or unlock in GPT-Live.")
            }
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        if showingErrorPage { return }
        retryTimer?.invalidate()
        retryTimer = nil
        let script = """
        (function(){
          var info = {
            ok: true,
            title: document.title,
            url: location.href,
            status: (document.getElementById('statusLine')||{}).textContent||'',
            summary: (document.getElementById('summaryText')||{}).textContent||'',
            state: (document.getElementById('wrap')||{}).dataset?.state||'',
            bubbleHidden: (document.getElementById('textBubble')||{}).hidden,
            panelHidden: (document.getElementById('panel')||{}).hidden
          };
          try { if (window.__overlayDiag) info.diag = window.__overlayDiag(); } catch (e) { info.diagError = String(e); }
          return JSON.stringify(info);
        })()
        """
        DispatchQueue.main.asyncAfter(deadline: .now() + 3.2) { [weak self, weak webView] in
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
        if showingErrorPage { return }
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

    // MARK: - NSWindowDelegate

    func windowDidMove(_ notification: Notification) {
        saveOrigin()
    }

    // MARK: - Menu actions

    @objc private func toggleOverlay() {
        if panel.isVisible {
            hidePanel()
        } else {
            showPanel()
        }
    }
    @objc private func reloadPage() { loadRemote() }
    @objc private func openDashboard() { NSWorkspace.shared.open(dashboardURL) }
    @objc private func openTailscaleApp() {
        NSWorkspace.shared.open(URL(fileURLWithPath: "/Applications/Tailscale.app"))
    }
    @objc private func openMicSettings() {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone") {
            NSWorkspace.shared.open(url)
        }
    }
    @objc private func openFullApp() {
        let app = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Desktop/GPT-Live.app")
        if FileManager.default.fileExists(atPath: app.path) {
            NSWorkspace.shared.openApplication(at: app, configuration: NSWorkspace.OpenConfiguration()) { _, _ in }
        } else {
            openDashboard()
        }
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
