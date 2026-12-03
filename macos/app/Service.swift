import Darwin
import Foundation

private var child: pid_t = 0

/// Runs `engine/printerlink service run` as a child, logs to ~/Library/Logs/PrinterLink/service.log, forwards
/// termination signals and exits with the child's status (launchd restarts it when KeepAlive is set).
func runService() -> Int32 {
    let engine = Engine.executable.path
    let logs = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/PrinterLink")
    try? FileManager.default.createDirectory(at: logs, withIntermediateDirectories: true)
    let log = logs.appendingPathComponent("service.log").path
    if let size = (try? FileManager.default.attributesOfItem(atPath: log))?[.size] as? Int, size > 5_000_000 {
        try? FileManager.default.removeItem(atPath: log + ".1")
        try? FileManager.default.moveItem(atPath: log, toPath: log + ".1")
    }
    let fd = open(log, O_WRONLY | O_CREAT | O_APPEND, 0o644)
    var actions: posix_spawn_file_actions_t? = nil
    posix_spawn_file_actions_init(&actions)
    if fd >= 0 {
        posix_spawn_file_actions_adddup2(&actions, fd, 1)
        posix_spawn_file_actions_adddup2(&actions, fd, 2)
    }
    for sig in [SIGTERM, SIGINT, SIGHUP] {
        signal(sig) { s in if child > 0 { kill(child, s) } }
    }
    let args = [engine, "service", "run"]
    var cargs: [UnsafeMutablePointer<CChar>?] = args.map { strdup($0) } + [nil]
    let rc = posix_spawn(&child, engine, &actions, nil, &cargs, environ)
    posix_spawn_file_actions_destroy(&actions)
    if rc != 0 {
        let msg = "PrinterLink: cannot start the engine at \(engine): \(String(cString: strerror(rc)))\n"
        if fd >= 0 { _ = msg.withCString { write(fd, $0, strlen($0)) } }
        return 1
    }
    var status: Int32 = 0
    while waitpid(child, &status, 0) < 0 && errno == EINTR {}
    let exited = (status & 0x7f) == 0
    return exited ? (status >> 8) & 0xff : 1
}
