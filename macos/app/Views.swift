import AppKit
import ServiceManagement
import SwiftUI

final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}

struct PrinterLinkApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate
    @StateObject private var model = Model()

    var body: some Scene {
        Window("PrinterLink", id: "main") {
            ContentView()
                .environmentObject(model)
                .frame(minWidth: 560, idealWidth: 600, minHeight: 640)
                .onAppear { model.start() }
        }
        .windowResizability(.contentMinSize)
    }
}

struct ContentView: View {
    @EnvironmentObject var model: Model
    @State private var showSignIn = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                header
                if let busy = model.busy {
                    HStack(spacing: 8) { ProgressView().controlSize(.small); Text(busy) }
                        .foregroundStyle(.secondary)
                }
                if let msg = model.message {
                    Label(msg, systemImage: model.isError ? "exclamationmark.triangle.fill" : "checkmark.circle.fill")
                        .foregroundStyle(model.isError ? .red : .green)
                        .textSelection(.enabled)
                }
                PrintersCard(showSignIn: $showSignIn)
                ClaudeCard()
                RemoteCard()
                ServiceCard()
            }
            .padding(24)
        }
        .sheet(isPresented: $showSignIn) { SignInSheet().environmentObject(model) }
    }

    var header: some View {
        HStack(spacing: 14) {
            Image(nsImage: NSApp.applicationIconImage).resizable().frame(width: 56, height: 56)
            VStack(alignment: .leading, spacing: 2) {
                Text("PrinterLink").font(.title.bold())
                Text("Your Bambu Lab printers, in Claude.").foregroundStyle(.secondary)
            }
        }
    }
}

struct Card<Content: View>: View {
    let step: Int
    let title: String
    let done: Bool
    @ViewBuilder let content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Image(systemName: done ? "checkmark.circle.fill" : "\(step).circle")
                    .foregroundStyle(done ? .green : .accentColor).font(.title2)
                Text(title).font(.headline)
            }
            content
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 12).fill(Color(nsColor: .controlBackgroundColor)))
        .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Color.primary.opacity(0.08)))
    }
}

// MARK: - Printers

struct PrintersCard: View {
    @EnvironmentObject var model: Model
    @Binding var showSignIn: Bool

    var printers: [Printer] { model.overview?.printers ?? [] }

    var body: some View {
        Card(step: 1, title: "Your printers", done: printers.contains { $0.online }) {
            if printers.isEmpty {
                Text("Sign in to your Bambu Lab account to add your printers, or find them on your network.")
                    .foregroundStyle(.secondary)
            }
            ForEach(printers) { p in PrinterRow(p: p) }
            HStack {
                Button(model.overview?.cloudAccount == nil ? "Sign in to Bambu Lab…" : "Sign in again…") { showSignIn = true }
                if model.overview?.studioAvailable == true {
                    Button("Import from Bambu Studio") { Task { await model.importStudio() } }
                }
                Button("Find on my network") { Task { await model.findPrinters() } }
            }
            .disabled(model.busy != nil)
            if let account = model.overview?.cloudAccount {
                Text("Signed in as \(account).").font(.caption).foregroundStyle(.secondary)
            }
            Text("When macOS asks whether PrinterLink may find devices on your local network, click **Allow**.")
                .font(.caption).foregroundStyle(.secondary)
        }
    }
}

struct PrinterRow: View {
    let p: Printer

    var detail: String {
        if !p.hasCode { return "No access code yet: sign in, or import from Bambu Studio" }
        if p.host == nil { return "Not found on the network yet: press Find on my network" }
        if !p.online { return p.error.map { "Not connected (\($0))" } ?? "Connecting…" }
        var parts = [(p.state ?? "idle").capitalized]
        if let job = p.job, p.state == "RUNNING" || p.state == "PAUSE" {
            parts = ["\(p.state == "PAUSE" ? "Paused" : "Printing") \(job)"]
            if let pct = p.progressPct { parts.append("\(pct)%") }
            if let m = p.remainingMin { parts.append(m >= 60 ? "\(m / 60) h \(m % 60) min left" : "\(m) min left") }
        }
        if let issues = p.issues, !issues.isEmpty { parts.append("⚠︎ \(issues.count) issue\(issues.count == 1 ? "" : "s")") }
        return parts.joined(separator: " · ")
    }

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Circle().fill(p.online ? Color.green : Color.secondary.opacity(0.5)).frame(width: 9, height: 9)
            VStack(alignment: .leading, spacing: 1) {
                Text(p.name).fontWeight(.medium) + Text(p.model.map { "  \($0)" } ?? "").foregroundColor(.secondary)
                Text(detail).font(.callout).foregroundStyle(.secondary)
            }
        }
    }
}

struct SignInSheet: View {
    @EnvironmentObject var model: Model
    @Environment(\.dismiss) var dismiss
    @State private var email = ""
    @State private var password = ""
    @State private var code = ""
    @State private var step = "password"   // password | code | tfa
    @State private var tfaKey = ""
    @State private var error: String?
    @State private var working = false

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Sign in to Bambu Lab").font(.title2.bold())
            Text("PrinterLink uses your account once to list your printers and their access codes. "
                 + "Your password goes only to Bambu Lab and isn't saved; the access codes are kept in your keychain.")
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            if step == "password" {
                TextField("Email", text: $email).textContentType(.username)
                SecureField("Password", text: $password).textContentType(.password)
                Text("Signed up with Google or Apple? Leave the password empty and Bambu will email you a code.")
                    .font(.caption).foregroundStyle(.secondary)
            } else {
                Text(step == "code" ? "Bambu Lab emailed a code to \(email). Enter it here."
                                    : "Enter the code from your authenticator app.")
                TextField("Code", text: $code).textContentType(.oneTimeCode)
            }
            if let error { Text(error).foregroundStyle(.red).font(.callout) }
            Text("Bambu Lab has no official sign-in for other apps, so this uses the same private sign-in Bambu Studio "
                 + "uses. If it stops working, use Import from Bambu Studio or Find on my network instead.")
                .font(.caption2).foregroundStyle(.tertiary).fixedSize(horizontal: false, vertical: true)
            HStack {
                Spacer()
                Button("Cancel") { dismiss() }.keyboardShortcut(.cancelAction)
                Button(step == "password" ? "Sign In" : "Continue") { Task { await submit() } }
                    .keyboardShortcut(.defaultAction)
                    .disabled(working || email.isEmpty || (step != "password" && code.isEmpty))
            }
            if working { ProgressView().controlSize(.small) }
        }
        .textFieldStyle(.roundedBorder)
        .padding(24)
        .frame(width: 440)
    }

    func submit() async {
        working = true; error = nil
        var req: [String: Any]
        switch step {
        case "code": req = ["op": "login_code", "email": email, "code": code]
        case "tfa": req = ["op": "login_tfa", "email": email, "tfa_key": tfaKey, "code": code]
        default: req = ["op": "login", "email": email, "password": password]
        }
        let res = await Engine.dict(req)
        password = ""
        working = false
        guard res["ok"] as? Bool == true else { error = res["error"] as? String ?? "Sign-in failed."; return }
        switch res["next"] as? String {
        case "code": step = "code"; code = ""
        case "tfa": step = "tfa"; tfaKey = res["tfa_key"] as? String ?? ""; code = ""
        default:
            let names = (res["printers"] as? [String]) ?? []
            model.message = "Signed in. Found \(names.count) printer\(names.count == 1 ? "" : "s"): \(names.joined(separator: ", "))."
            model.isError = false
            dismiss()
            await model.findPrinters()
        }
    }
}

// MARK: - Claude on this Mac

struct ClaudeCard: View {
    @EnvironmentObject var model: Model

    var body: some View {
        let o = model.overview
        Card(step: 2, title: "Claude on this Mac", done: o?.claudeDesktopCurrent == true) {
            HStack {
                Text("Claude Desktop")
                Spacer()
                if o?.claudeDesktopInstalled != true {
                    Text("Not installed").foregroundStyle(.secondary)
                } else if o?.claudeDesktopCurrent == true {
                    Label("Connected", systemImage: "checkmark").foregroundStyle(.green)
                } else {
                    Button(o?.claudeDesktop == true ? "Update" : "Connect") { Task { await model.connectDesktop() } }
                }
            }
            if o?.claudeCodeInstalled == true {
                HStack {
                    Text("Claude Code")
                    Spacer()
                    Button("Connect") { Task { await model.connectCode() } }
                }
            }
            Text("Then ask Claude things like “how long is left on my print?”. Pause, stop, speed and light changes "
                 + "only happen after you click Confirm in a PrinterLink dialog on this Mac.")
                .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        }
        .disabled(model.busy != nil)
    }
}

// MARK: - Claude on phone and web

struct RemoteCard: View {
    @EnvironmentObject var model: Model
    @State private var ownURL = ""

    var body: some View {
        let o = model.overview
        let url = o?.remoteUrl ?? ""
        Card(step: 3, title: "Claude or ChatGPT on your phone and the web", done: !(o?.remote.clients.isEmpty ?? true)) {
            if url.isEmpty {
                Text("Optional. Lets the Claude app, claude.ai and ChatGPT reach PrinterLink through an HTTPS address "
                     + "for this Mac. They must sign in with a pairing code that only this Mac shows.")
                    .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                if o?.tailscale == true {
                    Button("Set up with Tailscale") { Task { await model.setUpTailscale() } }
                } else {
                    Text("Install the free [Tailscale](https://tailscale.com/download/mac) app and sign in, then come back here. "
                         + "Or, if you run your own HTTPS tunnel to port \(o?.remotePort ?? 8765), enter its address:")
                        .font(.callout).fixedSize(horizontal: false, vertical: true)
                    HStack {
                        TextField("https://…", text: $ownURL).textFieldStyle(.roundedBorder)
                        Button("Save") { Task { await model.setURL(ownURL) } }.disabled(!ownURL.hasPrefix("https://"))
                    }
                }
            } else {
                let connector = url + "/mcp"
                Text("1. Claude: **Settings → Connectors → Add custom connector**. ChatGPT: **Settings → Apps & Connectors → Advanced → Developer mode**, then **Create**. Paste:")
                HStack {
                    Text(connector).font(.system(.callout, design: .monospaced)).textSelection(.enabled)
                    Button { copy(connector) } label: { Image(systemName: "doc.on.doc") }.help("Copy")
                }
                Text("2. When the PrinterLink sign-in page opens, get a code here and type it there.")
                HStack {
                    Button("Get pairing code") { Task { await model.pair() } }
                    if let p = model.pairing {
                        Text(p.code).font(.system(.title2, design: .monospaced).bold()).textSelection(.enabled)
                        Text("works once, until \(p.until.formatted(date: .omitted, time: .shortened))")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                }
                Text("Connectors you add on the web also appear in the phone apps. This Mac has to be on and awake.")
                    .font(.caption).foregroundStyle(.secondary)
                let clients = o?.remote.clients ?? []
                HStack {
                    Text(clients.isEmpty ? "Nothing connected yet." : "Connected: \(clients.map(\.name).joined(separator: ", "))")
                        .font(.caption)
                    Spacer()
                    if !clients.isEmpty { Button("Sign out all") { Task { await model.revoke() } } }
                    Button("Turn off") { Task { await model.remoteOff() } }
                }
            }
        }
        .disabled(model.busy != nil)
    }

    func copy(_ s: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(s, forType: .string)
    }
}

// MARK: - Background service

struct ServiceCard: View {
    @EnvironmentObject var model: Model

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Toggle("Keep PrinterLink running in the background (starts at login)", isOn: Binding(
                get: { model.serviceStatus == .enabled || model.serviceStatus == .requiresApproval },
                set: { model.setService($0) }))
            if model.serviceStatus == .requiresApproval {
                HStack {
                    Text("macOS needs your OK in Login Items.").foregroundStyle(.orange)
                    Button("Open Login Items") { SMAppService.openSystemSettingsLoginItems() }
                }
            }
            HStack(spacing: 12) {
                Text(model.overview?.serviceRunning == true
                     ? "Service running\(model.overview?.updated.map { " · updated \($0)" } ?? "")"
                     : "Service not running").font(.caption).foregroundStyle(.secondary)
                Button("Show log") {
                    NSWorkspace.shared.open(FileManager.default.homeDirectoryForCurrentUser
                        .appendingPathComponent("Library/Logs/PrinterLink/service.log"))
                }.buttonStyle(.link).font(.caption)
            }
        }
        .padding(.horizontal, 4)
    }
}
