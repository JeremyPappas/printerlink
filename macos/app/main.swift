// PrinterLink.app entry point.
//   PrinterLink            the setup window (sign in, find printers, connect Claude)
//   PrinterLink --service  the background service, started by launchd (SMAppService): runs the bundled
//                          engine as a child process so macOS attributes its local-network access to this app.
import Foundation

if CommandLine.arguments.contains("--service") {
    exit(runService())
}
PrinterLinkApp.main()
