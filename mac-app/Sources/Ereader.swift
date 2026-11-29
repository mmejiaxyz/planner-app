import Foundation
import Network

/// A catalog for e-readers on the same Wi-Fi (29 Nov 2026, the user's request: "set up a planner opds browser that opens when my
/// mac app its open"). While the app runs it serves an OPDS feed on port 8788 of every network address of this Mac: the readings
/// the page names (`ereaderBooks`: open reading tasks of the next 7 days with a PDF, and the books marked "On the e-reader" in
/// Library). E-readers that read only EPUB (CrossPoint on an Xteink) get an EPUB made from the reading version of each PDF
/// (`reading/epub.py`, standard library Python), kept in Application Support/Planner/ereader/<key>.epub and made again when the
/// reading version is newer. A PDF without a reading version is queued for one (`Reading.ahead`) and listed once it is there.
/// Read only: the feed and the books, nothing is written from the network. Only books in the current list are served.
@MainActor
final class Ereader {
    static let shared = Ereader()
    static let port: UInt16 = 8788
    struct Book: Equatable { var path: String; var title: String; var author: String }
    private(set) var books: [Book] = []
    private var listener: NWListener?
    private var making = Set<String>()
    private var failed: [String: Date] = [:]
    private var timer: Timer?
    let dir: URL = {
        let u = Paths.support.appendingPathComponent("ereader", isDirectory: true)
        try? FileManager.default.createDirectory(at: u, withIntermediateDirectories: true)
        return u
    }()

    static var script: String? {
        guard let r = Bundle.main.resourcePath, FileManager.default.fileExists(atPath: r + "/reading/epub.py") else { return nil }
        return r + "/reading/epub.py"
    }
    static var python: String? {
        FileManager.default.isExecutableFile(atPath: "/usr/bin/python3") ? "/usr/bin/python3" : Reading.python
    }

    func key(_ path: String) -> String { Reading.shared.key(path) }
    func epub(_ path: String) -> URL { dir.appendingPathComponent(key(path) + ".epub") }
    private func mtime(_ u: URL) -> Date? { (try? FileManager.default.attributesOfItem(atPath: u.path))?[.modificationDate] as? Date }
    private func current(_ b: Book) -> Bool {
        guard Reading.shared.ready(b.path), let e = mtime(epub(b.path)), let j = mtime(Reading.shared.json(b.path)) else { return false }
        // made again when the reading version or epub.py is newer (a new build of the app may make better EPUBs)
        return e >= j && e >= (Ereader.script.flatMap { mtime(URL(fileURLWithPath: $0)) } ?? .distantPast)
    }

    /// The page's list (op `ereaderBooks`). Starts the catalog the first time.
    func set(_ list: [[String: Any]]) -> [String: Any] {
        var seen = Set<String>()
        books = list.compactMap { o in
            guard let p0 = o["path"] as? String else { return nil }
            let p = (p0 as NSString).standardizingPath
            guard p.lowercased().hasSuffix(".pdf"), Help.inDocs(p) != nil, FileManager.default.fileExists(atPath: p), seen.insert(p).inserted else { return nil }
            return Book(path: p, title: (o["title"] as? String) ?? (p as NSString).lastPathComponent, author: (o["author"] as? String) ?? "")
        }
        start()
        refresh()
        return status()
    }

    func status() -> [String: Any] {
        ["port": Int(Ereader.port), "addresses": Ereader.addresses(), "books": books.count, "ready": books.filter(current).count,
         "on": listener != nil]
    }

    private func start() {
        if listener == nil, let l = try? NWListener(using: .tcp, on: NWEndpoint.Port(rawValue: Ereader.port)!) {
            l.newConnectionHandler = { c in
                c.start(queue: .main)
                Ereader.receive(c, Data())
            }
            l.stateUpdateHandler = { st in
                if case .failed = st { DispatchQueue.main.async { MainActor.assumeIsolated { Ereader.shared.listener?.cancel(); Ereader.shared.listener = nil } } }
            }
            l.start(queue: .main)
            listener = l
        }
        if timer == nil {   // reading versions finish in the background: look again every minute
            timer = Timer.scheduledTimer(withTimeInterval: 60, repeats: true) { _ in MainActor.assumeIsolated { Ereader.shared.start(); Ereader.shared.refresh() } }
        }
    }

    /// Makes the EPUBs that are missing or older than their reading version, one at a time.
    private func refresh() {
        let notReady = books.filter { !Reading.shared.ready($0.path) }.map(\.path)
        if !notReady.isEmpty { _ = Reading.shared.ahead(notReady) }
        guard making.isEmpty, let py = Ereader.python, let sc = Ereader.script else { return }
        guard let b = books.first(where: { Reading.shared.ready($0.path) && !current($0) && (failed[$0.path].map { Date().timeIntervalSince($0) > 3600 } ?? true) }) else { return }
        making.insert(b.path)
        let json = Reading.shared.json(b.path).path, out = epub(b.path).path
        DispatchQueue.global(qos: .utility).async {
            let p = Process()
            p.executableURL = URL(fileURLWithPath: py)
            p.arguments = ["-I", sc, json, out, b.title, b.author]
            p.standardOutput = FileHandle.nullDevice; p.standardError = FileHandle.nullDevice
            var ok = false
            if (try? p.run()) != nil { p.waitUntilExit(); ok = p.terminationStatus == 0 }
            DispatchQueue.main.async { MainActor.assumeIsolated {
                let s = Ereader.shared
                s.making.remove(b.path)
                if !ok { s.failed[b.path] = Date() }
                s.refresh()
            } }
        }
    }

    // MARK: HTTP (GET and HEAD only; any path but a book is the feed)

    nonisolated static func receive(_ c: NWConnection, _ got: Data) {
        c.receive(minimumIncompleteLength: 1, maximumLength: 16384) { data, _, done, err in
            var buf = got; if let data { buf.append(data) }
            if let end = buf.range(of: Data("\r\n\r\n".utf8)) {
                let head = String(decoding: buf[..<end.lowerBound], as: UTF8.self)
                let parts = (head.components(separatedBy: "\r\n").first ?? "").split(separator: " ")
                let method = parts.first.map(String.init) ?? "", path = parts.count > 1 ? String(parts[1]) : "/"
                DispatchQueue.main.async { MainActor.assumeIsolated { Ereader.shared.answer(c, method, path) } }
            } else if done || err != nil || buf.count > 65536 {
                c.cancel()
            } else {
                receive(c, buf)
            }
        }
    }

    private func answer(_ c: NWConnection, _ method: String, _ rawPath: String) {
        guard method == "GET" || method == "HEAD" else { return send(c, 405, "text/plain", Data("Not allowed".utf8), head: false) }
        let path = (rawPath.components(separatedBy: "?").first ?? "/").removingPercentEncoding ?? "/"
        if path.hasPrefix("/books/"), path.hasSuffix(".epub") {
            let k = String(path.dropFirst(7).dropLast(5))
            guard let b = books.first(where: { key($0.path) == k }), current(b), let d = try? Data(contentsOf: epub(b.path)) else {
                return send(c, 404, "text/plain", Data("No such book".utf8), head: method == "HEAD")
            }
            let name = Ereader.fileName(b.title)
            return send(c, 200, "application/epub+zip", d, head: method == "HEAD", extra: ["Content-Disposition": "attachment; filename=\"\(name)\""])
        }
        send(c, 200, "application/atom+xml;profile=opds-catalog;kind=acquisition", Data(feed().utf8), head: method == "HEAD")
    }

    private func send(_ c: NWConnection, _ code: Int, _ type: String, _ body: Data, head: Bool, extra: [String: String] = [:]) {
        let reason = [200: "OK", 404: "Not Found", 405: "Method Not Allowed"][code] ?? "OK"
        var h = "HTTP/1.1 \(code) \(reason)\r\nContent-Type: \(type)\r\nContent-Length: \(body.count)\r\nConnection: close\r\n"
        for (k, v) in extra { h += "\(k): \(v)\r\n" }
        var out = Data((h + "\r\n").utf8)
        if !head { out.append(body) }
        c.send(content: out, completion: .contentProcessed { _ in c.cancel() })
    }

    private func feed() -> String {
        func esc(_ s: String) -> String {
            s.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;")
                .replacingOccurrences(of: ">", with: "&gt;").replacingOccurrences(of: "\"", with: "&quot;")
        }
        let iso = ISO8601DateFormatter()
        let entries = books.filter(current).map { b in """
              <entry>
                <title>\(esc(b.title))</title>
                <id>urn:planner:\(key(b.path))</id>
                <updated>\(iso.string(from: mtime(epub(b.path)) ?? Date()))</updated>
                <author><name>\(esc(b.author))</name></author>
                <dc:language>en</dc:language>
                <link rel="http://opds-spec.org/acquisition" href="/books/\(key(b.path)).epub" type="application/epub+zip"/>
              </entry>
            """ }.joined(separator: "\n")
        return """
        <?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom" xmlns:dc="http://purl.org/dc/terms/" xmlns:opds="http://opds-spec.org/2010/catalog">
          <id>urn:planner:readings</id>
          <title>Planner</title>
          <updated>\(iso.string(from: Date()))</updated>
          <link rel="self" href="/" type="application/atom+xml;profile=opds-catalog;kind=acquisition"/>
          <link rel="start" href="/" type="application/atom+xml;profile=opds-catalog;kind=acquisition"/>
        \(entries)
        </feed>
        """
    }

    nonisolated static func fileName(_ title: String) -> String {
        let s = title.unicodeScalars.map { CharacterSet.alphanumerics.contains($0) || $0 == " " || $0 == "-" ? Character($0) : " " }
        let t = String(s).split(separator: " ").joined(separator: " ")
        return String((t.isEmpty ? "Reading" : t).prefix(80)) + ".epub"
    }

    /// This Mac's IPv4 addresses on the local network (Wi-Fi and Ethernet), for the catalog address the e-reader is given.
    nonisolated static func addresses() -> [String] {
        var out: [String] = []
        var ifs: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&ifs) == 0, let first = ifs else { return [] }
        defer { freeifaddrs(ifs) }
        for p in sequence(first: first, next: { $0.pointee.ifa_next }) {
            let i = p.pointee
            guard let a = i.ifa_addr, a.pointee.sa_family == UInt8(AF_INET), (i.ifa_flags & UInt32(IFF_LOOPBACK)) == 0,
                  (i.ifa_flags & UInt32(IFF_UP)) != 0, String(cString: i.ifa_name).hasPrefix("en") else { continue }
            var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
            if getnameinfo(a, socklen_t(a.pointee.sa_len), &host, socklen_t(host.count), nil, 0, NI_NUMERICHOST) == 0 { out.append(String(cString: host)) }
        }
        return out
    }
}
