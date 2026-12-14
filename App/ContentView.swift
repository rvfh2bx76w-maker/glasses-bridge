import SwiftUI

struct ContentView: View {
    @EnvironmentObject var glasses: GlassesModel
    @AppStorage("serverURL") private var serverURL = ""
    @State private var token = Keychain.read("deviceToken") ?? ""

    var body: some View {
        NavigationStack {
            Form {
                Section("Glasses") {
                    row("Registration", glasses.registration)
                    row("Glasses seen", "\(glasses.deviceCount)")
                    row("Ready to stream", glasses.glassesReady ? "yes" : "no")
                    Text(glasses.deviceDetail).font(.footnote).foregroundStyle(.secondary)
                    if glasses.needsFirmwareUpdate {
                        Button("Update glasses in Meta AI") { glasses.openFirmwareUpdate() }
                    }
                    row("Session", glasses.sessionState)
                    row("Stream", glasses.streamState)
                    if !glasses.isRegistered {
                        Button("Connect to Meta AI") { glasses.register() }
                    }
                }

                Section("Video test") {
                    row("Frames", "\(glasses.frames)")
                    row("Frames per second", String(format: "%.1f", glasses.fps))
                    row("Data rate", "\(glasses.bytesPerSecond / 1024) KB/s")
                    if glasses.streamRunning {
                        Button("Stop video") { glasses.stopStream() }
                        Button("Take photo") { glasses.takePhoto() }
                    } else {
                        Button("Start video (15 fps)") { Task { await glasses.startStream() } }
                    }
                    if let photo = glasses.lastPhoto {
                        Image(uiImage: photo).resizable().scaledToFit().frame(maxHeight: 220)
                    }
                }

                Section("Read a screen") {
                    Button(glasses.screenBusy ? "Reading..." : "Read screen") { glasses.readScreen() }
                        .disabled(glasses.screenBusy || !glasses.streamRunning || glasses.socketState != "connected")
                    if !glasses.screenState.isEmpty {
                        Text(glasses.screenState).font(.footnote).foregroundStyle(.secondary)
                    }
                    if !glasses.screenText.isEmpty {
                        Text(glasses.screenText).font(.system(.footnote, design: .monospaced)).textSelection(.enabled)
                        Button("Copy text") { UIPasteboard.general.string = glasses.screenText }
                    }
                }

                Section("Server (optional)") {
                    TextField("wss://evo-x1.your-tailnet.ts.net/glasses", text: $serverURL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .keyboardType(.URL)
                    SecureField("Device token", text: $token)
                        .onChange(of: token) { _, new in Keychain.write("deviceToken", new) }
                    row("Link", glasses.socketState)
                    if glasses.socketState == "connected" {
                        Button("Disconnect") { glasses.disconnectServer() }
                    } else {
                        Button("Connect") { glasses.connectServer(url: serverURL, token: token) }
                            .disabled(URL(string: serverURL)?.scheme?.hasPrefix("ws") != true)
                    }
                }

                if let error = glasses.lastError {
                    Section("Last problem") { Text(error).foregroundStyle(.red) }
                }
            }
            .navigationTitle("Glasses Bridge")
        }
    }

    private func row(_ label: String, _ value: String) -> some View {
        HStack { Text(label); Spacer(); Text(value).foregroundStyle(.secondary) }
    }
}
