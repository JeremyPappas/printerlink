import Foundation

/// Talks to the bundled Python engine: `printerlink api` takes one JSON request on stdin, answers on stdout.
enum Engine {
    static var executable: URL {
        if let dev = ProcessInfo.processInfo.environment["PRINTERLINK_ENGINE"] { return URL(fileURLWithPath: dev) }
        return Bundle.main.resourceURL!.appendingPathComponent("engine/printerlink")
    }

    static func call(_ request: [String: Any]) async -> Data {
        await withCheckedContinuation { cont in
            DispatchQueue.global(qos: .userInitiated).async {
                let p = Process()
                p.executableURL = executable
                p.arguments = ["api"]
                let input = Pipe(), output = Pipe()
                p.standardInput = input
                p.standardOutput = output
                p.standardError = FileHandle.nullDevice
                do { try p.run() } catch {
                    cont.resume(returning: fail("PrinterLink's engine is missing (\(error.localizedDescription)). Reinstall PrinterLink."))
                    return
                }
                let body = (try? JSONSerialization.data(withJSONObject: request)) ?? Data("{}".utf8)
                input.fileHandleForWriting.write(body)
                try? input.fileHandleForWriting.close()
                let data = output.fileHandleForReading.readDataToEndOfFile()
                p.waitUntilExit()
                cont.resume(returning: data.isEmpty ? fail("No answer from PrinterLink's engine.") : data)
            }
        }
    }

    static func dict(_ request: [String: Any]) async -> [String: Any] {
        let data = await call(request)
        return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? ["ok": false, "error": "Unreadable answer."]
    }

    private static func fail(_ message: String) -> Data {
        (try? JSONSerialization.data(withJSONObject: ["ok": false, "error": message])) ?? Data()
    }
}
