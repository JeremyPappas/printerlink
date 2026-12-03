import AppKit
import Foundation
import ServiceManagement

struct Printer: Decodable, Identifiable {
    var id: String { name }
    let name: String
    let model: String?
    let host: String?
    let hasCode: Bool
    let online: Bool
    let state: String?
    let job: String?
    let progressPct: Int?
    let remainingMin: Int?
    let error: String?
    let issues: [String]?
}

struct RemoteClient: Decodable { let name: String }
struct RemoteState: Decodable { let clients: [RemoteClient]; let activeTokens: Int }

struct Overview: Decodable {
    let printers: [Printer]
    let serviceRunning: Bool
    let updated: String?
    let claudeDesktop: Bool
    let claudeDesktopCurrent: Bool
    let claudeDesktopInstalled: Bool
    let claudeCodeInstalled: Bool
    let cloudAccount: String?
    let studioAvailable: Bool
    let remoteUrl: String
    let remotePort: Int
    let remote: RemoteState
    let tailscale: Bool
}

@MainActor
final class Model: ObservableObject {
    static let label = "io.github.jeremypappas.printerlink"
    @Published var overview: Overview?
    @Published var busy: String?          // what we're doing right now, shown as a spinner line
    @Published var message: String?       // last result or error
    @Published var isError = false
    @Published var pairing: (code: String, until: Date)?
    @Published var serviceStatus: SMAppService.Status = .notRegistered
    private var timer: Timer?

    let agent = SMAppService.agent(plistName: "\(Model.label).plist")

    func start() {
        migrateLegacyAgent()
        if agent.status != .enabled { enableService() }
        serviceStatus = agent.status
        Task { await refresh() }
        timer = Timer.scheduledTimer(withTimeInterval: 5, repeats: true) { [weak self] _ in
            Task { @MainActor in await self?.refresh() }
        }
    }

    func refresh() async {
        let data = await Engine.call(["op": "overview"])
        let dec = JSONDecoder()
        dec.keyDecodingStrategy = .convertFromSnakeCase
        if let o = try? dec.decode(Overview.self, from: data) { overview = o }
        serviceStatus = agent.status
        if let p = pairing, p.until < Date() { pairing = nil }
    }

    /// Runs one engine operation, shows progress and the outcome, then refreshes.
    @discardableResult
    func run(_ what: String, _ req: [String: Any], done: ((([String: Any])) -> String?)? = nil) async -> [String: Any] {
        busy = what; message = nil; isError = false
        let res = await Engine.dict(req)
        busy = nil
        if res["ok"] as? Bool == true {
            message = done?(res)
        } else {
            message = res["error"] as? String ?? "Something went wrong."
            isError = true
        }
        await refresh()
        return res
    }

    // MARK: printers

    func findPrinters() async {
        await run("Looking for printers on your network…", ["op": "discover"]) { res in
            let found = (res["found"] as? [[String: Any]])?.count ?? 0
            if found == 0 {
                return "No printers answered. If macOS just asked about devices on your local network, click Allow, then press Find again."
            }
            return "Found \(found) printer\(found == 1 ? "" : "s")."
        }
        await restartService()
    }

    func importStudio() async {
        await run("Importing from Bambu Studio…", ["op": "import_studio"]) { res in
            "Imported \(res["imported"] as? Int ?? 0) access code(s) from Bambu Studio."
        }
        await findPrinters()
    }

    func restartService() async {
        _ = await Engine.dict(["op": "restart_service"])
    }

    // MARK: Claude

    func connectDesktop() async {
        await run("Connecting Claude Desktop…", ["op": "connect_claude_desktop"]) { _ in
            "Claude Desktop is connected. Quit and reopen Claude Desktop to load PrinterLink."
        }
    }

    func connectCode() async {
        await run("Connecting Claude Code…", ["op": "connect_claude_code"]) { _ in "Claude Code is connected." }
    }

    func setUpTailscale() async {
        await run("Setting up the public address with Tailscale…", ["op": "remote_tailscale", "start_funnel": true]) { res in
            if let approve = res["funnel_needs_approval"] as? String, !approve.isEmpty {
                NSWorkspace.shared.open(URL(string: approve)!)
                return "Tailscale needs you to turn on Funnel for this Mac once. A browser page opened: approve it, then press Set up again."
            }
            if res["funnel_started"] as? Bool == false {
                return "Tailscale couldn't publish the connector: \(res["funnel_output"] as? String ?? "")"
            }
            return "Ready. Add the address below to Claude."
        }
    }

    func setURL(_ url: String) async {
        await run("Saving…", ["op": "remote_set_url", "url": url]) { _ in "Saved. Add the address below to Claude." }
    }

    func remoteOff() async {
        await run("Turning off…", ["op": "remote_off"]) { res in (res["note"] as? String).flatMap { $0.isEmpty ? nil : $0 } }
    }

    func pair() async {
        let res = await run("Making a pairing code…", ["op": "pair"])
        if let code = res["code"] as? String {
            pairing = (code, Date().addingTimeInterval(Double(res["expires_in_s"] as? Int ?? 600)))
        }
    }

    func revoke() async {
        await run("Signing out…", ["op": "remote_revoke"]) { _ in "Every Claude and ChatGPT connection was signed out. Pair again to reconnect." }
    }

    // MARK: background service

    func enableService() {
        do {
            try agent.register()
        } catch {
            message = "Couldn't start the background service: \(error.localizedDescription)"
            isError = true
        }
        serviceStatus = agent.status
    }

    func setService(_ on: Bool) {
        if on { enableService() } else { try? agent.unregister() }
        serviceStatus = agent.status
    }

    /// Earlier versions installed a LaunchAgent plist from a script; the app now owns the service.
    private func migrateLegacyAgent() {
        let plist = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/LaunchAgents/\(Model.label).plist")
        guard FileManager.default.fileExists(atPath: plist.path) else { return }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/launchctl")
        p.arguments = ["bootout", "gui/\(getuid())/\(Model.label)"]
        try? p.run(); p.waitUntilExit()
        try? FileManager.default.removeItem(at: plist)
    }
}
