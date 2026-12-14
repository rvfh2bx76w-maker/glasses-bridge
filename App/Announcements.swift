import Foundation
import UIKit
import UserNotifications
import BridgeCore

/// One voice for everything the person should hear: every `say` from the
/// server and every local failure ("Can't reach EVO-X1", "Glasses not
/// connected"). Short plain words, spoken through the glasses, never repeated
/// within a minute unless the person did something in between, written into
/// the conversation log, and posted as a notification while the app is in the
/// background.
@MainActor
final class Announcements {
    private let voice: VoiceController
    private let jobs: JobsModel
    private var dedupe = SpeechDeduper(window: 60)
    /// True when the server lists its own lines as job steps (welcome feature "jobs").
    var serverListsSteps = false

    init(voice: VoiceController, jobs: JobsModel) {
        self.voice = voice
        self.jobs = jobs
    }

    /// The person tapped, spoke or pressed something: they may want to hear a line again.
    func userActed() { dedupe.noteUserAction() }

    /// A `say` from the server.
    func server(_ text: String, interrupt: Bool) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return }
        jobs.log(.said, t, step: serverListsSteps ? nil : .said)
        guard dedupe.shouldSpeak(t) else {
            blog("say", "skipped repeat: \(t)")
            return
        }
        voice.say(t, interrupt: interrupt)
        notifyIfBackground(t, isProblem: false)
    }

    /// A result the phone produced itself (Read screen when the server didn't speak it).
    func result(_ text: String, jobID: String?) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return }
        jobs.log(.said, t, jobID: jobID)
        voice.say(t, interrupt: true)
        notifyIfBackground(t, isProblem: false)
    }

    /// Something went wrong on the phone side.
    func problem(_ text: String, jobID: String? = nil) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return }
        blog("problem", t)
        jobs.log(.error, t, step: .error, jobID: jobID)
        guard dedupe.shouldSpeak(t) else { return }
        voice.chime("error")
        voice.say(t, interrupt: false)
        notifyIfBackground(t, isProblem: true)
    }

    /// The conductor's `notify`.
    func notify(title: String, body: String, onlyIfBackground: Bool) {
        if onlyIfBackground, UIApplication.shared.applicationState == .active { return }
        post(title: title, body: body)
    }

    private func notifyIfBackground(_ text: String, isProblem: Bool) {
        guard UIApplication.shared.applicationState != .active,
              NotifyPolicy.worthNotifying(text, isProblem: isProblem) else { return }
        post(title: isProblem ? "Glasses Bridge problem" : "Glasses Bridge", body: text)
    }

    private func post(title: String, body: String) {
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        content.sound = .default
        content.threadIdentifier = jobs.ledger.activeJobID() ?? "glasses-bridge"
        let req = UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)
        UNUserNotificationCenter.current().add(req)
    }
}
