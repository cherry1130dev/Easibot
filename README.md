# Easibot: Headless AI Multilingual Assistant Robot 🤖

A lightweight, single-file AI voice assistant robot developed by **Easitronics** for **Raspberry Pi Zero W / Zero 2 W** (512 MB RAM). Detects users at close range (`5–15 cm`) via an ultrasonic sensor, captures multilingual speech (**English, Telugu `తెలుగు`, and Hindi `हिंदी`**) through a **USB mic or Bluetooth neckband**, displays a mobile-style UI with animated eyes and full-screen responses on a **2.8" SPI TFT LCD (ILI9341)**, and automatically launches a **Wi-Fi AP setup portal** if no Wi-Fi is available.

---

## ⚙️ How `main.py` Works (End-to-End Flow)

1. **Startup & Audio Boost (`force_set_volume`):**
   - Immediately unmutes and sets **PipeWire (`wpctl`)**, **PulseAudio (`pactl`)**, and **ALSA (`amixer`)** speaker volume to **`90%`** (`STARTUP_VOLUME_PCT=90`), prioritizing connected Bluetooth speakers/neckbands.
2. **Display & Mobile-Style Status Bar (`SimpleTFT`):**
   - Drives the 320×240 ILI9341 screen directly over `/dev/spidev0.0` using **NumPy RGB565 conversion** and dirty-frame caching for ultra-low CPU usage.
   - **Top Status Bar:** Shows robot state (`READY` / `LISTEN` / `THINK` / `SPEAK` / `ANS`), warning triangle error icon (`⚠ WIFI`, `BT`, `MIC`, `US`, `AI`), live **Time & Date** (`3:31 AM · 27 Nov`), active language (`[EN]` / `[TE]` / `[HI]`), and proximity distance (`12cm`).
   - **Dynamic UI Modes:**
     - **Face Mode** (`idle` / `listening` / `thinking`): Expressive blinking eyes + live listening timeout countdown (`8s → 1s`) with progress bar.
     - **Response Mode** (`speaking` + `8s` hold after speaking): Compact mini-eyes header, question strip (`Q: ...`), and full-screen auto-sized response card.
     - **AP Setup Mode** (`ap_mode`): Displays Wi-Fi Hotspot credentials (`Easibot-Setup`) and setup URL when offline.
3. **Close-Range Ultrasonic Wake & Thinking Interrupt (`ultrasonic_worker`):**
   - Uses `RPi.GPIO` with internal pull-down (`GPIO.PUD_DOWN`) and `time.perf_counter()` microsecond timing.
   - Requires **3 consecutive readings** inside `5.0 – 15.0 cm` (`WAKE_MIN_CM` – `WAKE_DISTANCE_CM`, `15s` cooldown) to prevent false triggers.
   - Can interrupt while **`thinking`** to accept a new command immediately, and **never interrupts while `speaking`** or `listening`.
4. **Continuous Multi-Turn Voice Chat & Auto Re-Attempt (`run_voice_cycle`):**
   - Auto-detects **USB Microphone** (`arecord -D plughw:X,Y`) first, or falls back to **Bluetooth Headset Mic** (`pactl` HFP/HSP + `parecord`) or `sounddevice`.
   - Uses **VAD silence detection**: waits up to **`8.0s`** (`LISTEN_TIMEOUT_SEC`) for speech to begin and records up to **`12.0s`** (`MAX_RECORD_SEC`), stopping `1.0s` after you finish speaking.
   - **Automatic Re-Attempt:** If no speech is heard (`LISTEN_RETRIES=1`), Easibot prompts `"I didn't hear anything. Please speak again."` and opens a second `8s` listening window before returning to `idle`.
   - **Continuous Context:** Remembers the last 6 conversation turns (`chat_history`), plays a `0.12s` chime, and automatically listens for follow-up questions until you say `"bye"` / `"stop"` or stay silent.
5. **Instant Predefined Concepts + Fast AI (`ask_gemini`):**
   - Matches greetings and study concepts locally in `0 ms` (`hi`, `hallo`, `whattup`, `who is your developer` → **Easitronics**, `diode`, `resistor`, `capacitor`, `transistor`, `led`, `raspberry pi`, `arduino`, `ultrasonic`, `mitochondria`, `ohm's law`, `namaskaram`, `namaste`, `bye`).
   - Sends audio directly to `gemini-3.5-flash-lite` (no heavy local STT model needed) with fallback across flash models, and enforces **Easibot** identity.
   - Speaks responses via **`edge-tts`** (`en-IN-NeerjaNeural`, `te-IN-ShrutiNeural`, `hi-IN-SwaraNeural`) → **`gTTS`** → offline **`espeak-ng` / `espeak`** via `pw-play` / `paplay` / `mpg123`.
6. **Offline Wi-Fi AP Setup Portal (`start_wifi_ap_portal`):**
   - `health_monitor_worker` checks connectivity every `6s`. If disconnected for `~18s` (3 failed checks), it automatically starts a Wi-Fi Hotspot (**SSID:** `Easibot-Setup`, **Password:** `easibot123`) via `nmcli` and serves a built-in HTTP setup page at **`http://10.42.0.1:8080`**.
   - Scan nearby networks from any phone/laptop, submit credentials, and Easibot connects automatically and resumes normal operation.
7. **Live GitHub Auto-Update (`auto_update_worker` + `scripts/run_service.sh`):**
   - Checks `origin/main` on boot and every `60s` while `idle`. If new code is pushed to GitHub, Easibot pulls it (`git reset --hard origin/main`, keeping `.env` untouched) and restarts automatically via `os.execv`.

---

## 📐 Raspberry Pi GPIO Pinout

| Peripheral | Pin | Raspberry Pi Pin | BCM GPIO | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **2.8" TFT LCD** (`ILI9341`) | `VCC` | Pin 1 | 3.3V | Power |
| | `GND` | Pin 6 | GND | Common Ground |
| | `CS` | Pin 24 | GPIO 8 | SPI CE0 |
| | `RESET` | Pin 22 | GPIO 25 | Hardware Reset |
| | `DC / RS` | Pin 18 | GPIO 24 | Data / Command |
| | `MOSI` | Pin 19 | GPIO 10 | SPI MOSI |
| | `SCK` | Pin 23 | GPIO 11 | SPI Clock |
| | `LED` | Pin 12 | GPIO 18 | Backlight (or 3.3V) |
| **HC-SR04 Ultrasonic** | `VCC` | Pin 2 | 5.0V | Must be 5V |
| | `GND` | Pin 9 | GND | Common Ground |
| | `TRIG` | Pin 16 | GPIO 23 | Configurable via `PIN_TRIG` (e.g., `13` = Pin 33) |
| | `ECHO` | Pin 13 | GPIO 27 | **Via 1kΩ / 2kΩ voltage divider to GND!** Configurable via `PIN_ECHO` (e.g., `16` = Pin 36) |

---

## 🔧 Environment Configuration (`.env`)

Copy [`.env.example`](file:///c:/Users/chara/Desktop/Easibot/.env.example) to `.env` and customize as needed:

| Variable | Default | Description |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | — | Your AI API key |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Primary multimodal model |
| `MOCK_HARDWARE` | `false` *(Linux)* / `true` *(Win)* | Set `true` for laptop testing without GPIO/SPI |
| `PIN_TRIG` / `PIN_ECHO` | `23` / `27` | BCM GPIO pins for HC-SR04 |
| `WAKE_MIN_CM` / `WAKE_DISTANCE_CM` | `5.0` / `15.0` | Close-range ultrasonic trigger window (cm) |
| `ULTRASONIC_COOLDOWN_SEC` | `15.0` | Cooldown between idle wake triggers |
| `LISTEN_TIMEOUT_SEC` / `RECORD_DURATION_SEC` | `8.0` / `12.0` | Wait-for-speech timeout & max recording length |
| `LISTEN_RETRIES` | `1` | Automatic re-attempts if nothing is heard |
| `DEFAULT_LANGUAGE` | `auto` | `auto`, `en`, `te`, or `hi` |
| `STARTUP_VOLUME_PCT` | `90` | Forced speaker volume percentage on startup |
| `AUTO_UPDATE` / `AUTO_UPDATE_INTERVAL_SEC` | `true` *(Pi)* / `60` | Auto-pull & restart from `origin/main` |
| `WIFI_AP_SSID` / `WIFI_AP_PASS` / `WIFI_AP_PORT` | `Easibot-Setup` / `easibot123` / `8080` | Offline AP Wi-Fi Hotspot & Setup Portal |

---

## 📁 Project Structure

```text
Easibot/
├── .env.example                 # Environment configuration template
├── .gitignore
├── README.md
├── main.py                      # Primary single-file headless robot application
├── demo.py                      # Development copy of single-file robot
├── easibot_simple.py            # Web-enabled single-file variant
├── requirements.txt             # Minimal Python dependencies
├── scripts/
│   ├── setup_rpi.sh             # Raspberry Pi OS setup (SPI, Indic fonts, ZRAM, audio)
│   ├── setup_bluetooth.sh       # Bluetooth speaker/neckband pairing helper
│   ├── test_hardware.py         # Standalone TFT, ultrasonic, and audio diagnostic
│   ├── run_service.sh           # Boot wrapper with pre-launch git update check
│   ├── install_autostart.sh     # One-command systemd auto-start + PipeWire linger installer
│   └── easibot.service          # systemd unit template
└── tests/
    └── test_easibot.py          # Unit tests (predefined, TFT modes, AP server, interrupts)
```

---

## 🚀 Setup & Deployment on Raspberry Pi

### 1. Clone & Install System Dependencies
```bash
git clone https://github.com/cherry1130dev/Easibot.git
cd Easibot
chmod +x scripts/*.sh
./scripts/setup_rpi.sh
```

### 2. Configure `.env`
```bash
cp .env.example .env
nano .env   # Add GEMINI_API_KEY and confirm MOCK_HARDWARE=false
```

### 3. Pair Bluetooth Speaker / Neckband & Test Hardware
```bash
./scripts/setup_bluetooth.sh
source venv/bin/activate
python scripts/test_hardware.py
```

### 4. Run Manually or Enable 24/7 Auto-Start + Auto-Update
* **Run manually:**
  ```bash
  source venv/bin/activate
  python main.py
  ```
* **Install auto-start on boot (systemd):**
  ```bash
  ./scripts/install_autostart.sh
  ```
  View live logs anytime with `journalctl -u easibot -f`.

### 5. Run Unit Tests
```bash
python -m unittest discover -s tests -v
```
