import SwiftUI
import BridgeCore

/// Every job, kept on the phone, newest first and grouped by day.
struct JobsListView: View {
    @EnvironmentObject private var app: AppModel
    @EnvironmentObject private var jobs: JobsModel
    @State private var query = ""

    var body: some View {
        NavigationStack {
            Group {
                if jobs.jobs.isEmpty {
                    ContentUnavailableView {
                        Label("No jobs yet", systemImage: "clock.arrow.circlepath")
                    } description: {
                        Text("Jobs you start with the glasses, Siri or the Now tab show up here and stay here.")
                    }
                } else if filtered.isEmpty {
                    ContentUnavailableView.search(text: query)
                } else {
                    List {
                        ForEach(groups, id: \.day) { group in
                            Section(group.day.formatted(.dateTime.weekday(.wide).month().day())) {
                                ForEach(group.jobs) { job in
                                    NavigationLink(value: job.id) { JobRow(job: job) }
                                }
                            }
                        }
                    }
                    .listStyle(.insetGrouped)
                    .animation(Look.spring, value: filtered.map(\.id))
                }
            }
            .navigationTitle("Jobs")
            .navigationDestination(for: String.self) { JobDetailView(jobID: $0) }
            .searchable(text: $query, prompt: "Search jobs")
            .refreshable { await app.refreshJobs() }
            .task { await app.refreshJobs() }
        }
    }

    private var filtered: [Job] {
        let q = query.trimmingCharacters(in: .whitespaces).lowercased()
        guard !q.isEmpty else { return jobs.jobs }
        return jobs.jobs.filter { job in
            job.title.lowercased().contains(q)
                || (job.result ?? "").lowercased().contains(q)
                || job.timeline.contains { $0.text.lowercased().contains(q) }
        }
    }

    private var groups: [(day: Date, jobs: [Job])] {
        let cal = Calendar.current
        var order: [Date] = []
        var byDay: [Date: [Job]] = [:]
        for job in filtered {
            let d = cal.startOfDay(for: job.started)
            if byDay[d] == nil { order.append(d) }
            byDay[d, default: []].append(job)
        }
        return order.map { ($0, byDay[$0] ?? []) }
    }
}

struct JobRow: View {
    let job: Job

    var body: some View {
        HStack(spacing: 12) {
            if let first = job.images.first {
                RemoteImage(path: first)
                    .frame(width: 52, height: 52)
                    .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
            } else {
                Image(systemName: moduleSymbol(job.module))
                    .font(.title3)
                    .foregroundStyle(job.status.color)
                    .frame(width: 52, height: 52)
                    .background(job.status.color.opacity(0.12), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            }
            VStack(alignment: .leading, spacing: 3) {
                HStack {
                    Text(job.title).font(.headline)
                    Spacer()
                    Text(job.started, format: .dateTime.hour().minute())
                        .font(.caption).foregroundStyle(.secondary)
                }
                Text(subtitle).font(.subheadline).foregroundStyle(.secondary).lineLimit(2)
                StatusBadge(status: job.status).padding(.top, 2)
            }
        }
        .padding(.vertical, 4)
    }

    private var subtitle: String {
        if let r = job.result, !r.isEmpty { return r }
        if let s = job.latest([.heard, .working, .error, .info]) { return s.text }
        return job.status.label
    }
}

/// One job's full timeline: what was heard, each photo, each step and the result.
struct JobDetailView: View {
    let jobID: String
    @EnvironmentObject private var jobs: JobsModel
    @State private var copied = false

    var body: some View {
        Group {
            if let job = jobs.job(id: jobID) {
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        header(job)
                        if let result = job.result, !result.isEmpty { resultCard(result) }
                        if !job.images.isEmpty { photos(job) }
                        timeline(job)
                    }
                    .padding()
                    .animation(Look.spring, value: job.timeline.count)
                    .animation(Look.spring, value: job.status)
                }
                .navigationTitle(job.title)
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    if let r = job.result, !r.isEmpty {
                        ToolbarItem(placement: .primaryAction) {
                            ShareLink(item: r) { Image(systemName: "square.and.arrow.up") }
                        }
                    }
                }
            } else {
                ContentUnavailableView("Job not found", systemImage: "questionmark.folder",
                                       description: Text("It may have been cleared from history."))
            }
        }
        .sensoryFeedback(.success, trigger: copied) { _, new in new }
    }

    private func header(_ job: Job) -> some View {
        Card {
            HStack {
                StatusBadge(status: job.status)
                Spacer()
                Text(job.started, format: .dateTime.month().day().hour().minute())
                    .font(.subheadline).foregroundStyle(.secondary)
            }
            ProgressTrack(status: job.status)
            HStack {
                Label(duration(job), systemImage: "timer")
                Spacer()
                if job.isLocal { Label("On this iPhone", systemImage: "iphone") }
            }
            .font(.caption).foregroundStyle(.secondary)
        }
    }

    private func resultCard(_ text: String) -> some View {
        Card {
            Label("Result", systemImage: "checkmark.seal.fill").font(.headline).foregroundStyle(.green)
            Text(text).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
            Button {
                UIPasteboard.general.string = text
                withAnimation { copied = true }
                Task {
                    try? await Task.sleep(nanoseconds: 1_500_000_000)
                    withAnimation { copied = false }
                }
            } label: {
                Label(copied ? "Copied" : "Copy", systemImage: copied ? "checkmark" : "doc.on.doc")
                    .contentTransition(.symbolEffect(.replace))
            }
            .buttonStyle(.bordered)
        }
    }

    private func photos(_ job: Job) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Photos (\(job.images.count))").font(.headline)
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 96), spacing: 8)], spacing: 8) {
                ForEach(job.images, id: \.self) { Thumbnail(path: $0, size: 96) }
            }
        }
    }

    private func timeline(_ job: Job) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            Text("Timeline").font(.headline).padding(.bottom, 8)
            let steps = job.timeline
            ForEach(Array(steps.enumerated()), id: \.element.id) { index, step in
                TimelineRow(step: step, isLast: index == steps.count - 1, start: job.started)
            }
            if steps.isEmpty {
                Text("No steps recorded.").font(.subheadline).foregroundStyle(.secondary)
            }
        }
    }

    private func duration(_ job: Job) -> String {
        let s = max(0, Int(job.updated.timeIntervalSince(job.started)))
        if s < 60 { return "\(s) s" }
        return "\(s / 60) min \(s % 60) s"
    }
}

struct TimelineRow: View {
    let step: JobStep
    let isLast: Bool
    let start: Date

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(spacing: 0) {
                Image(systemName: step.kind.symbol)
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(step.kind.color)
                    .frame(width: 30, height: 30)
                    .background(step.kind.color.opacity(0.14), in: Circle())
                if !isLast {
                    Rectangle().fill(Color.secondary.opacity(0.25)).frame(width: 2).frame(maxHeight: .infinity)
                }
            }
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text(step.kind.label).font(.caption.weight(.semibold)).foregroundStyle(step.kind.color)
                    if step.origin == .phone {
                        Image(systemName: "iphone").font(.caption2).foregroundStyle(.tertiary)
                            .accessibilityLabel("from this iPhone")
                    }
                    Spacer()
                    Text(offset).font(.caption2).foregroundStyle(.tertiary).monospacedDigit()
                }
                if !step.text.isEmpty {
                    Text(step.text).font(.subheadline).textSelection(.enabled)
                }
                if let img = step.image {
                    Thumbnail(path: img, size: 140)
                }
            }
            .padding(.bottom, isLast ? 0 : 16)
        }
        .accessibilityElement(children: .combine)
    }

    private var offset: String {
        let s = max(0, Int(step.at.timeIntervalSince(start)))
        return s < 60 ? "+\(s)s" : "+\(s / 60)m\(s % 60)s"
    }
}
