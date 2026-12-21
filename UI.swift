import AppKit
import SwiftUI

private enum Confirmation: String {
    case migrate
    case replace
}

private enum Stage: Equatable {
    case ready
    case previewing
    case preview
    case planning
    case review(Confirmation)
    case migrating
    case cancelling
    case cancelled
    case complete(warnings: Bool)
    case failed
}

@MainActor
private final class Migration: ObservableObject {
    @Published private(set) var stage = Stage.ready
    @Published private(set) var output = ""
    @Published private(set) var activity = ""
    @Published private(set) var error = ""
    @Published private(set) var backup: URL?
    @Published var syncOff = false

    private let folder: URL
    private let path: String?
    private var process: Process?
    private var input: FileHandle?
    private var confirmed = false
    private var cancelled = false

    var canClose: Bool { process == nil }

    init(folder: URL, path: String?) {
        self.folder = folder
        self.path = path
    }

    func start(preview: Bool) {
        guard process == nil, preview || syncOff else { return }
        output = ""
        error = ""
        backup = nil
        confirmed = false
        cancelled = false
        activity = preview ? "Checking Arc and Dia…" : "Preparing the migration plan…"
        stage = preview ? .previewing : .planning

        let task = Process()
        let stdin = Pipe()
        let transcript = Pipe()
        task.executableURL = folder.appendingPathComponent("run.sh")
        task.currentDirectoryURL = folder
        task.arguments = [preview ? "--dry-run" : "--gui"]
        task.standardInput = stdin
        task.standardOutput = transcript
        task.standardError = transcript
        if let path {
            task.environment = ProcessInfo.processInfo.environment.merging(["PATH": path]) { _, shellPath in shellPath }
        }

        do {
            try task.run()
        } catch {
            self.error = "Could not start the migration script. \(error.localizedDescription)"
            stage = .failed
            return
        }

        process = task
        input = stdin.fileHandleForWriting
        try? stdin.fileHandleForReading.close()
        try? transcript.fileHandleForWriting.close()
        let reader = transcript.fileHandleForReading
        DispatchQueue.global(qos: .utility).async { [weak self] in
            var pending = Data()
            while true {
                let chunk = reader.availableData
                if chunk.isEmpty { break }
                pending.append(chunk)
                var lines: [String] = []
                while let newline = pending.firstIndex(of: 10) {
                    lines.append(String(decoding: pending[..<newline], as: UTF8.self))
                    pending.removeFirst(newline - pending.startIndex + 1)
                }
                let completeLines = lines
                DispatchQueue.main.async { [weak self] in
                    self?.receive(completeLines)
                }
            }
            let lastLine = String(decoding: pending, as: UTF8.self)
            task.waitUntilExit()
            let status = task.terminationStatus
            DispatchQueue.main.async { [weak self] in
                if !lastLine.isEmpty { self?.receive([lastLine]) }
                self?.finish(status: status, preview: preview)
            }
        }
    }

    func confirm() {
        guard case let .review(confirmation) = stage, syncOff else { return }
        confirmed = true
        activity = "Waiting for Keychain access…"
        stage = .migrating
        respond(confirmation.rawValue)
    }

    func cancel() {
        guard case .review = stage else { return }
        cancelled = true
        activity = "Cancelling…"
        stage = .cancelling
        respond("")
    }

    func reset() {
        guard process == nil else { return }
        syncOff = false
        stage = .ready
    }

    private func respond(_ word: String) {
        // Closing stdin also ends the handshake if the process has already stopped reading.
        if let input {
            try? input.write(contentsOf: Data("\(word)\n".utf8))
            try? input.close()
        }
        input = nil
    }

    private func receive(_ lines: [String]) {
        var transcript = ""
        for line in lines {
            let marker = "ARC2DIA_CONFIRM "
            if line.hasPrefix(marker),
               let confirmation = Confirmation(rawValue: String(line.dropFirst(marker.count))),
               stage == .planning {
                stage = .review(confirmation)
                continue
            }

            transcript += line + "\n"
            let message = line.trimmingCharacters(in: .whitespaces)
            let backupPrefix = "Dia's previous profiles are in: "
            if confirmed, message.hasPrefix(backupPrefix) {
                let path = String(message.dropFirst(backupPrefix.count))
                if path.hasPrefix("/") { backup = URL(fileURLWithPath: path, isDirectory: true) }
            } else if message.hasPrefix("ERROR: ") {
                error = String(message.dropFirst("ERROR: ".count))
            } else if message.hasPrefix("Preparing ") || message.hasPrefix("Quitting ") {
                activity = message
            } else if message.hasPrefix("Setting up") {
                activity = "Setting up Python for the first run…"
            } else if message.hasPrefix("Reading keychain") {
                activity = "Waiting for Keychain access…"
            }
        }
        output += transcript
    }

    private func finish(status: Int32, preview: Bool) {
        try? input?.close()
        process = nil
        input = nil
        if cancelled {
            stage = .cancelled
        } else if preview, status == 0 {
            stage = .preview
        } else if confirmed, backup != nil, status == 0 || status == 2 {
            stage = .complete(warnings: status == 2 || output.contains("  WARNING:"))
        } else {
            if error.isEmpty { error = "The migration script exited with status \(status)." }
            stage = .failed
        }
    }
}

private struct AssistantView: View {
    @ObservedObject var migration: Migration

    private let accent = Color(red: 0.31, green: 0.24, blue: 0.73)

    var body: some View {
        VStack(spacing: 0) {
            header
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    content
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(.horizontal, 30)
                .padding(.vertical, 24)
            }
            Divider()
            footer
                .padding(.horizontal, 30)
                .padding(.vertical, 16)
        }
        .frame(minWidth: 640, minHeight: 510)
        .background(Color(nsColor: .windowBackgroundColor))
        .tint(accent)
    }

    private var header: some View {
        HStack(spacing: 24) {
            VStack(alignment: .leading, spacing: 7) {
                Text("Profile migration")
                    .font(.system(size: 30, weight: .semibold))
                Text("Bring your profiles, bookmarks, logins, and extensions.")
                    .font(.callout)
                    .foregroundStyle(.white.opacity(0.85))
            }
            Spacer(minLength: 0)
            HStack(spacing: 11) {
                browserIcon("company.thebrowser.Browser")
                Image(systemName: "arrow.right")
                    .font(.system(size: 13, weight: .medium))
                    .accessibilityHidden(true)
                browserIcon("company.thebrowser.dia")
            }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("From Arc to Dia")
        }
        .foregroundStyle(.white)
        .padding(.horizontal, 30)
        .padding(.vertical, 26)
        .background {
            LinearGradient(
                colors: [Color(red: 0.21, green: 0.18, blue: 0.46), Color(red: 0.32, green: 0.21, blue: 0.65)],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
        }
    }

    private func browserIcon(_ identifier: String) -> some View {
        let workspace = NSWorkspace.shared
        let url = workspace.urlForApplication(withBundleIdentifier: identifier)
        let icon = url.map { Image(nsImage: workspace.icon(forFile: $0.path)) }
        return (icon ?? Image(systemName: "globe"))
            .resizable()
            .renderingMode(.original)
            .interpolation(.high)
            .scaledToFit()
            .frame(width: 64, height: 64)
            .shadow(color: .black.opacity(0.18), radius: 4, y: 2)
    }

    @ViewBuilder
    private var content: some View {
        switch migration.stage {
        case .ready:
            heading("Before you start", "Your current Dia profiles will be saved in a backup folder.")
            VStack(alignment: .leading, spacing: 17) {
                checklistItem("Set up Dia", "Open Dia once, sign in, skip the import offer, then quit.", "macwindow")
                checklistItem("Update both browsers", "Dia needs the same Chromium version as Arc or newer.", "arrow.triangle.2.circlepath")
                checklistItem("Turn off Dia Sync", "In Dia Settings → Sync, turn Sync off and let Dia delete its synced data.", "icloud.slash")
            }
            .padding(17)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(.quaternary.opacity(0.45), in: RoundedRectangle(cornerRadius: 13))
            syncToggle
        case .previewing:
            heading("Checking the migration plan")
            if !migration.output.isEmpty { transcript("Activity") }
        case .planning:
            heading("Preparing the final plan", "Keep Arc and Dia closed while you review the plan.")
            if !migration.output.isEmpty { transcript("Activity") }
        case .migrating:
            heading("Moving your profiles", "Click Allow if macOS asks for Arc Safe Storage or Dia Safe Storage. Keep Arc and Dia closed until the migration finishes.")
            if !migration.output.isEmpty { transcript("Activity") }
        case .cancelling:
            heading("Cancelling the migration")
        case .preview:
            heading("Migration preview", "Review the expected changes. The migration will check the plan again after quitting Arc and Dia.")
            syncToggle
            transcript("Preview")
        case .review(let kind):
            if kind == .replace {
                heading("Replace the current Dia profiles?", "This Dia installation was already migrated. Changes made in Dia since then will move into the backup.")
            } else {
                heading("Review your migration", "Your Arc profiles will be copied to Dia and the current Dia profiles will move into a backup.")
            }
            transcript("Final plan")
        case .cancelled:
            heading("Migration cancelled", "Your Dia profiles stayed in place.")
        case .complete(let warnings):
            heading(warnings ? "Migration finished with warnings" : "Migration complete",
                    "Open Dia and check your profiles before turning Sync back on.")
            if let backup = migration.backup {
                VStack(alignment: .leading, spacing: 7) {
                    Label("Backup of your previous Dia profiles", systemImage: "archivebox")
                        .font(.headline)
                    Text(backup.path)
                        .font(.system(.caption, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                    Button("Open Backup in Finder") {
                        if !NSWorkspace.shared.open(backup) {
                            let alert = NSAlert()
                            alert.messageText = "Couldn’t open the backup folder"
                            if let window = NSApp.keyWindow {
                                alert.beginSheetModal(for: window)
                            } else {
                                alert.runModal()
                            }
                        }
                    }
                }
                .padding(16)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(.quaternary.opacity(0.45), in: RoundedRectangle(cornerRadius: 13))
            }
            transcript("Migration report")
        case .failed:
            heading("Migration couldn’t finish", migration.error)
            if !migration.output.isEmpty { transcript("Activity") }
        }
    }

    private var syncToggle: some View {
        Toggle("Dia Sync is off", isOn: $migration.syncOff)
            .toggleStyle(.checkbox)
            .font(.callout.weight(.semibold))
    }

    private func heading(_ title: String, _ description: String? = nil) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title).font(.title2.weight(.semibold)).accessibilityAddTraits(.isHeader)
            if let description {
                Text(description).foregroundStyle(.secondary)
            }
        }
    }

    private func checklistItem(_ title: String, _ detail: String, _ icon: String) -> some View {
        HStack(alignment: .top, spacing: 15) {
            Image(systemName: icon)
                .font(.system(size: 16, weight: .medium))
                .foregroundStyle(.primary)
                .frame(width: 22, height: 22)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 3) {
                Text(title).font(.callout.weight(.semibold))
                Text(detail).font(.callout).foregroundStyle(.secondary)
            }
        }
    }

    private func transcript(_ title: String) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(title).font(.headline).accessibilityAddTraits(.isHeader)
            Text(migration.output.trimmingCharacters(in: .newlines))
                .font(.system(.callout, design: .monospaced))
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(15)
                .background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 10))
                .overlay {
                    RoundedRectangle(cornerRadius: 10).strokeBorder(.quaternary)
                }
        }
    }

    @ViewBuilder
    private var footer: some View {
        switch migration.stage {
        case .ready, .preview:
            HStack(spacing: 12) {
                if migration.stage == .ready {
                    Button("Preview") { migration.start(preview: true) }
                } else {
                    Button("Back") { migration.reset() }
                }
                Spacer()
                Text("Arc and Dia will quit.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                Button("Prepare Migration") { migration.start(preview: false) }
                    .buttonStyle(.borderedProminent)
                    .disabled(!migration.syncOff)
            }
        case .review(let kind):
            HStack {
                syncToggle
                Spacer()
                Button("Cancel") { migration.cancel() }
                    .keyboardShortcut(.cancelAction)
                Button(kind == .replace ? "Replace Dia Profiles" : "Migrate Profiles",
                       role: kind == .replace ? .destructive : nil) {
                    migration.confirm()
                }
                .buttonStyle(.borderedProminent)
                .disabled(!migration.syncOff)
            }
        case .previewing, .planning, .migrating, .cancelling:
            HStack(spacing: 10) {
                ProgressView().controlSize(.small)
                Text(migration.activity).foregroundStyle(.secondary)
                Spacer()
            }
        case .failed, .cancelled:
            HStack {
                Spacer()
                Button("Back") { migration.reset() }
                    .keyboardShortcut(.defaultAction)
            }
        case .complete:
            HStack {
                Spacer()
                Button("Done") { NSApp.terminate(nil) }
                    .buttonStyle(.borderedProminent)
                    .keyboardShortcut(.defaultAction)
            }
        }
    }
}

@MainActor
private final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private let migration: Migration
    private var window: NSWindow?

    init(migration: Migration) {
        self.migration = migration
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        if let url = Bundle.main.url(forResource: "AppIcon", withExtension: "icns"),
           let icon = NSImage(contentsOf: url) {
            NSApp.applicationIconImage = icon
        }
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 740, height: 550),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = "Arc to Dia"
        window.delegate = self
        window.isReleasedWhenClosed = false
        window.contentMinSize = NSSize(width: 640, height: 510)
        window.contentView = NSHostingView(rootView: AssistantView(migration: migration))
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        self.window = window
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        if !migration.canClose { NSSound.beep() }
        return migration.canClose
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if !migration.canClose { NSSound.beep() }
        return migration.canClose ? .terminateNow : .terminateCancel
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}

@main
private struct ArcToDia {
    @MainActor
    static func main() {
        let arguments = CommandLine.arguments
        let folder: URL
        if arguments.count > 1 {
            folder = URL(fileURLWithPath: arguments[1], isDirectory: true)
        } else if let resources = Bundle.main.resourceURL,
                  FileManager.default.isExecutableFile(atPath: resources.appendingPathComponent("run.sh").path) {
            folder = resources
        } else {
            folder = URL(fileURLWithPath: FileManager.default.currentDirectoryPath, isDirectory: true)
        }
        let migration = Migration(
            folder: folder,
            path: arguments.count > 2 ? arguments[2] : nil
        )
        // A subprocess may exit after showing its plan, leaving no reader on stdin.
        signal(SIGPIPE, SIG_IGN)
        let app = NSApplication.shared
        app.setActivationPolicy(.regular)
        let delegate = AppDelegate(migration: migration)
        app.delegate = delegate

        let menu = NSMenu()
        let appItem = NSMenuItem()
        menu.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "Quit Arc to Dia", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        let editItem = NSMenuItem()
        menu.addItem(editItem)
        let editMenu = NSMenu(title: "Edit")
        editMenu.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editItem.submenu = editMenu
        app.mainMenu = menu

        withExtendedLifetime(delegate) { app.run() }
    }
}
