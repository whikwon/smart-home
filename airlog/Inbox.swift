import AppKit
import Foundation

let root = FileManager.default.homeDirectoryForCurrentUser
let bookmark = root.appendingPathComponent("Library/Application Support/AirLab/inbox.bookmark")
let name = "AirLab-events.txt"

func save(_ url: URL) throws {
    let data = try url.bookmarkData(options: [.withSecurityScope, .securityScopeAllowOnlyReadAccess],
                                    includingResourceValuesForKeys: nil, relativeTo: nil)
    try data.write(to: bookmark, options: .atomic)
}

if CommandLine.arguments.contains("--choose") {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    app.activate(ignoringOtherApps: true)
    let panel = NSOpenPanel()
    panel.directoryURL = root.appendingPathComponent("Library/Mobile Documents/iCloud~is~workflow~my~workflows/Documents")
    panel.message = "공기 일지에 단축어 기록을 가져오려면 AirLab-events.txt를 선택하세요."
    panel.prompt = "기록 연결"
    guard panel.runModal() == .OK, let url = panel.url, url.lastPathComponent == name else { exit(1) }
    try save(url)
} else {
    var stale = false
    let url = try URL(resolvingBookmarkData: Data(contentsOf: bookmark),
                      options: [.withSecurityScope, .withoutUI], relativeTo: nil, bookmarkDataIsStale: &stale)
    guard url.lastPathComponent == name else { exit(1) }
    let active = url.startAccessingSecurityScopedResource()
    defer { if active { url.stopAccessingSecurityScopedResource() } }
    if stale { try save(url) }
    FileHandle.standardOutput.write(try Data(contentsOf: url))
}
