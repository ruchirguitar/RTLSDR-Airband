#!/usr/bin/env bash
# Starts the Frequency Recorder GUI when the computer boots, before anyone logs in
# (Linux with systemd, e.g. Ubuntu). Turn on "Start the engine when the GUI starts"
# in Process Control as well, so recording resumes by itself after a power cut.
#
#   ./install_linux_service.sh            # this computer only
#   ./install_linux_service.sh --lan      # also phones/laptops on your network
#   PYTHON=/path/to/venv/bin/python3 ./install_linux_service.sh
#
# Remove it again with:  ./install_linux_service.sh --uninstall
set -euo pipefail

UNIT=/etc/systemd/system/frequency-recorder.service

if [[ "${1:-}" == "--uninstall" ]]; then
    sudo systemctl disable --now frequency-recorder.service || true
    sudo rm -f "$UNIT"
    sudo systemctl daemon-reload
    echo "Removed the Frequency Recorder service."
    exit 0
fi

GUI_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-$(command -v python3)}"
RUN_AS="${SUDO_USER:-$USER}"

"$PYTHON" -c "import flask, libconf" 2>/dev/null || {
    echo "$PYTHON can't import the GUI's packages. Run: $PYTHON -m pip install -r $GUI_DIR/requirements.txt" >&2
    exit 1
}

sudo tee "$UNIT" >/dev/null <<EOF
[Unit]
Description=Frequency Recorder (RTLSDR-Airband GUI)
Wants=network-online.target
After=network-online.target

[Service]
User=$RUN_AS
WorkingDirectory=$GUI_DIR
ExecStart=$PYTHON $GUI_DIR/app.py $*
Restart=on-failure
RestartSec=5
# The GUI stops the engine on SIGTERM so the recording in progress is closed cleanly.
KillMode=mixed
TimeoutStopSec=20

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now frequency-recorder.service
echo "Installed. The GUI now starts at boot as $RUN_AS: http://localhost:5050"
echo "Status: systemctl status frequency-recorder   Logs: journalctl -u frequency-recorder -f"
