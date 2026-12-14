import SwiftUI
import BridgeCore

/// The setup checklist: every piece the bridge needs, its live state, what to
/// do about it in plain words, and one button that does it.
struct SetupView: View {
    @EnvironmentObject private var setup: SetupModel
    @EnvironmentObject private var connection: ConnectionManager

    var body: some View {
        NavigationStack {
            List {
                Section {
                    summary
                }
                Section("Checklist") {
                    ForEach(setup.rows) { row in
                        ChecklistRowView(row: row, busy: setup.busyRow == row.id) {
                            Task { await setup.perform(row) }
                        }
                    }
                }
                if let warnings = connection.reach.report?.serverWarnings, !warnings.isEmpty {
                    Section("EVO-X1 reports") {
                        ForEach(warnings, id: \.self) { w in
                            Label(w, systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
                        }
                    }
                }
                Section {
                    Button {
                        connection.reconnectNow()
                        connection.checkHealth()
                        Task { await setup.refresh() }
                    } label: {
                        Label("Check again", systemImage: "arrow.clockwise")
                    }
                } footer: {
                    if let at = connection.lastHealthCheck {
                        Text("EVO-X1 last checked \(at.formatted(.relative(presentation: .named))).")
                    }
                }
            }
            .listStyle(.insetGrouped)
            .animation(Look.spring, value: setup.rows)
            .navigationTitle("Setup")
            .refreshable {
                connection.checkHealth()
                await setup.refresh()
            }
            .task { await setup.refresh() }
            .sensoryFeedback(.success, trigger: setup.ready) { old, new in !old && new }
        }
    }

    private var summary: some View {
        HStack(spacing: 14) {
            Image(systemName: setup.ready ? "checkmark.seal.fill" : "wrench.and.screwdriver.fill")
                .font(.system(size: 34))
                .foregroundStyle(setup.ready ? .green : .orange)
                .contentTransition(.symbolEffect(.replace))
            VStack(alignment: .leading, spacing: 4) {
                Text(setup.ready ? "Ready" : "Not ready yet").font(.title3.weight(.semibold))
                Text(setup.summary).font(.subheadline).foregroundStyle(.secondary)
            }
        }
        .padding(.vertical, 6)
        .accessibilityElement(children: .combine)
    }
}

extension RowStatus {
    var symbol: String {
        switch self {
        case .ok: return "checkmark.circle.fill"
        case .problem: return "xmark.octagon.fill"
        case .warning: return "exclamationmark.triangle.fill"
        case .checking: return "arrow.triangle.2.circlepath"
        case .waiting: return "clock.fill"
        }
    }

    var color: Color {
        switch self {
        case .ok: return .green
        case .problem: return .red
        case .warning: return .orange
        case .checking: return .blue
        case .waiting: return .gray
        }
    }

    var words: String {
        switch self {
        case .ok: return "OK"
        case .problem: return "Needs fixing"
        case .warning: return "Check"
        case .checking: return "Checking"
        case .waiting: return "Waiting"
        }
    }
}

struct ChecklistRowView: View {
    let row: ChecklistRow
    let busy: Bool
    let action: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                Image(systemName: row.status.symbol)
                    .foregroundStyle(row.status.color)
                    .symbolEffect(.pulse, options: .repeating, isActive: row.status == .checking)
                    .contentTransition(.symbolEffect(.replace))
                    .accessibilityLabel(row.status.words)
                VStack(alignment: .leading, spacing: 3) {
                    Text(row.title).font(.headline)
                    Text(row.detail).font(.subheadline).foregroundStyle(.secondary)
                    if let fix = row.fix, row.status != .ok {
                        Text(fix).font(.subheadline).foregroundStyle(.primary)
                            .padding(.top, 2)
                    }
                }
            }
            if let title = row.actionTitle, row.action != nil, row.status != .ok {
                Button(action: action) {
                    HStack {
                        if busy { ProgressView().controlSize(.small) }
                        Text(title)
                    }
                    .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .tint(row.status == .problem ? .accentColor : .secondary)
                .disabled(busy)
                .padding(.leading, 30)
            }
        }
        .padding(.vertical, 4)
    }
}
