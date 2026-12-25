import QtQuick
import Quickshell
import Quickshell.Io

Item {
    id: root
    visible: false
    property var shell: null
    property bool pending: false

    function schedule() {
        if (worker.running) {
            root.pending = true
            return
        }
        debounce.restart()
    }

    Component.onCompleted: schedule()

    Connections {
        target: DesktopEntries.applications
        function onValuesChanged() { root.schedule() }
    }

    FileView {
        path: Quickshell.env("HOME") + "/.local/state/omarchy/current/icons.name"
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: root.schedule()
    }

    // Also catches icon-only updates and exports arriving after a desktop file.
    Timer {
        interval: 60000
        repeat: true
        running: true
        onTriggered: root.schedule()
    }

    Timer {
        id: debounce
        interval: 1800
        onTriggered: worker.running = true
    }

    Process {
        id: worker
        command: ["/usr/bin/python3", "-B",
                  decodeURIComponent(Qt.resolvedUrl("auto_icons.py").toString().replace(/^file:\/\//, ""))]
        stderr: StdioCollector {
            onStreamFinished: {
                if (text.trim())
                    console.warn("Auto Icons: " + text.trim().slice(0, 4000))
            }
        }
        onExited: function(exitCode) {
            if (exitCode !== 0)
                console.warn("Auto Icons worker exited: " + exitCode)
            if (root.pending) {
                root.pending = false
                root.schedule()
            }
        }
    }
}
