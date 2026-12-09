# Interlocutor Installation and Operator Manual
## Human Radio Interface for Opulent Voice

### Overview

**Interlocutor** is the human-radio interface component of the Open Research Institute's Opulent Voice digital communication system. Think of it as the "radio console" that transforms your computing device (such as  Raspberry Pi or a laptop) into a sophisticated digital voice and data terminal. While traditional amateur radio digital modes often sacrifice audio quality for bandwidth efficiency, Interlocutor enables very high-quality voice communications with seamless integration of keyboard chat, file transfer, and system control messages.

**What Interlocutor Does:**
- Provides high-quality digital voice communication using OPUS codec
- Enables keyboard chat that integrates seamlessly with voice
- Handles file transfer and system control messages
- Offers both command-line and web-based interfaces
- Manages audio devices with sophisticated conflict resolution
- Implements priority-based message queuing (voice always wins)

**System Architecture:**
Interlocutor acts as the bridge between human operators and radio equipment. It processes voice, text, and data into properly formatted frames that can be sent to any Opulent Voice-compatible modem via Ethernet, enabling remote operation and modular system design.

---
# Raspberry Pi Installation

## Hardware Requirements

### Minimum Requirements
- **Raspberry Pi 4 or 5** (recommended: Pi 5 for best performance)
- **8GB+ microSD card** (Class 10 or better)
- **USB audio device** (headset or separate microphone/speakers)
- **Ethernet connection** (for connecting to radio equipment)

### Recommended Setup
- **USB headset with microphone** (dedicated for radio use)
- **HDMI output** (for browser audio, avoiding device conflicts)
- **GPIO PTT button** (momentary switch for push-to-talk control)
- **LED indicator** (for clear visual feedback on transmission status)

### Audio Device Strategy
Think of audio device management like managing multiple receivers in a traditional radio shack. The key principle: **one application per audio device**.

**Best Configuration (No Conflicts):**
- Radio (Interlocutor): USB headset/microphone
- Browser/System: HDMI output to monitor/TV speakers
- Result: Both can work simultaneously, depending on browser and operating system

**Alternative Hardware Solutions:**
- Two USB audio devices (one for radio, one for computer)
- USB hub with multiple audio interfaces
- 3.5mm splitter to share single headset between devices

There is audio device listing and audio device selection support in Interlocutor. Both the microphone and speaker are tested during the selection process. Audio device selection is saved to a local file called `audio_config.yaml`

---

## Software Installation

### Step 1: Prepare the Raspberry Pi Environment

Update your system and install Python environment tools:

```bash
# Update the system
sudo apt update && sudo apt upgrade -y

# Install pyenv for Python version management
curl https://pyenv.run | bash
```

### Step 2: Configure Python Environment

Add pyenv to your shell configuration:

```bash
sudo nano ~/.bashrc
```

Add these lines to the end of `.bashrc`:

```bash
# add pyenv to .bashrc
# this lets terminal know where to look for the pyenv
# versions of Python that we will be using. 
export PYENV_ROOT="$HOME/.pyenv"
export PATH="$PYENV_ROOT/bin:$PATH"
eval "$(pyenv init -)"
eval "$(pyenv virtualenv-init -)"
```

Reload your shell:

```bash
exec $SHELL
```

### Step 3: Install Python Dependencies for pyenv

Install the recommended build dependencies:

```bash
sudo apt-get install --yes libssl-dev zlib1g-dev libbz2-dev libreadline-dev libsqlite3-dev llvm libncurses5-dev libncursesw5-dev xz-utils tk-dev libgdbm-dev lzma lzma-dev tcl-dev libxml2-dev libxmlsec1-dev libffi-dev liblzma-dev wget curl make build-essential openssl
```

### Step 4: Install Audio System Dependencies

```bash
sudo apt install python3-pyaudio build-essential portaudio19-dev python3-dev libopus0 swig liblgpio-dev
```

`swig` and `liblgpio-dev` are needed to build the `lgpio` package (the
Raspberry Pi's button and LED), and `portaudio19-dev` to build `pyaudio`.
If any one of them is missing, `pip3 install -r requirements.txt` in the
next step stops with "Failed to build installable wheels" and installs
**nothing**, not even the packages that would have built. Install the
system packages, then run the `pip3` command again.

Not on a Raspberry Pi? Use
[Linux Desktop or Laptop Installation](#linux-desktop-or-laptop-installation)
below instead of these steps.

### Step 5: Clone and Setup Interlocutor

```bash
# Clone the repository
git clone https://github.com/OpenResearchInstitute/interlocutor
cd interlocutor

# Install and activate Python 3.11.2 (or the version of your choice) in a virtual environment
pyenv update
pyenv install 3.11.2
pyenv virtualenv 3.11.2 your_environment_name
pyenv activate your_environment_name

# Install Python packages
pip3 install -r requirements.txt

There may be other Python packages required for your system. requirements.txt will be as updated as possible, but watch for any missing modules and install them. 

```

---


# Linux Desktop or Laptop Installation

For Debian, Ubuntu and similar systems on an ordinary computer. Checked on
Ubuntu 20.04 with Python 3.9 and on Ubuntu 24.04 with Python 3.13.

### 1. Check your Python

Interlocutor needs **Python 3.9 or newer**.

```bash
python3 --version
```

Ubuntu 20.04's own Python is 3.8, which is too old. Install a newer one
first (pyenv, as in the Raspberry Pi steps above, or Miniforge/conda) and
make sure `python3 --version` shows it before going on.

### 2. Install the audio libraries

```bash
sudo apt update
sudo apt install build-essential portaudio19-dev libopus0
```

### 3. Get Interlocutor and make a virtual environment

```bash
git clone https://github.com/OpenResearchInstitute/interlocutor
cd interlocutor
python3 -m venv orbital
source orbital/bin/activate
```

Interlocutor refuses to start outside a Python virtual environment ("You
need to run this code in a virtual environment"). **A conda environment
does not count**, not even a named one. If you use conda, keep it active
so that `python3` is your newer Python, and make the `venv` on top of it
exactly as shown; your prompt will then show both names, for example
`(orbital) (base)`.

Run `source orbital/bin/activate` again in every new terminal.

### 4. Install the Python packages, leaving out the Raspberry Pi one

`requirements.txt` includes `lgpio`, which drives the Raspberry Pi's
button and LED and often will not build on a PC ("command 'swig' failed").
When it fails, `pip` installs nothing at all. A PC does not need it:

```bash
grep -v '^lgpio' requirements.txt > /tmp/requirements-pc.txt
python3 -m pip install -r /tmp/requirements-pc.txt
```

Use `python3 -m pip`, not plain `pip`, so the packages go into the same
Python that will run Interlocutor.

Check that it worked:

```bash
python3 -c "import sounddevice, pyaudio, opuslib_next, multipart; print('packages ready')"
```

If that prints `ModuleNotFoundError`, the install step did not finish;
scroll up through its output for the first error.

### 5. Tell Interlocutor there is no Raspberry Pi hardware

```bash
export GPIOZERO_PIN_FACTORY=mock
```

Add that line to `~/.bashrc` to make it permanent.

### 6. Start it

```bash
python3 interlocutor.py YOURCALL --web-interface
```

Then open `http://localhost:8000`. The first run asks you to choose and
test a microphone and speakers. See
[Connecting to the C++ modem on a PlutoSDR](#connecting-to-the-c-modem-on-a-plutosdr-opv-cxx-demod)
for the options to add when using a radio.

---

# macOS Installation

This guide walks through setting up the Interlocutor radio communication software on macOS systems.

## Prerequisites

Before starting, ensure you have the following installed:

- **Python 3.13+** (recommended via Homebrew)
- **Homebrew** package manager
- **Xcode Command Line Tools** (for compilation)

```bash
# Install Homebrew if you haven't already
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

# Install Python 3.13 (or appropriate)
brew install python@3.13

# Install Xcode Command Line Tools
xcode-select --install
```

## System Dependencies

Install the required system-level audio libraries:

```bash
# Install PortAudio for PyAudio support
brew install portaudio

# Install Opus audio codec (if needed)
brew install opus
```

## Installation Steps

### 1. Clone the Repository

```bash
git clone https://github.com/OpenResearchInstitute/interlocutor
cd interlocutor
```

### 2. Create Virtual Environment

Create an isolated Python environment to avoid conflicts. Use this method or the virtual environment of your choice. 

```bash
python3 -m venv orbital
source orbital/bin/activate
```

> **Note**: The virtual environment name "orbital" is used here to match the project's space theme, but you can use any name you prefer.

### 3. Install Python Dependencies

Install everything in `requirements.txt` except `lgpio`, which is for the
Raspberry Pi's button and LED and does not build on macOS:

```bash
grep -v '^lgpio' requirements.txt > /tmp/requirements-mac.txt
python3 -m pip install -r /tmp/requirements-mac.txt
```

Use `python3 -m pip`, not plain `pip`, so the packages go into the virtual
environment you just activated.

Check that it worked:

```bash
python3 -c "import sounddevice, pyaudio, opuslib_next, multipart; print('packages ready')"
```

If `pyaudio` fails to build, see "PyAudio Installation Issues" below. If
`opuslib_next` cannot find the Opus library on an Apple Silicon Mac, tell
it where Homebrew put it and try again:

```bash
export DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib
```

(Earlier versions of this manual listed the packages one by one. That list
is now too short: the web interface also needs `python-multipart`, for
sending files, and Interlocutor will not start without it.)

### 4. Configure GPIO Mock Mode

Since macOS doesn't have GPIO hardware, set the mock mode environment variable. Otherwise you'll be working a shift in the pin factory. 

```bash
export GPIOZERO_PIN_FACTORY=mock
```

To make this permanent, add it to your shell profile:

```bash
echo 'export GPIOZERO_PIN_FACTORY=mock' >> ~/.zshrc
source ~/.zshrc
```

## Running Interlocutor

### Basic Usage

```bash
# Activate virtual environment
source orbital/bin/activate

# Run with web interface
python3 interlocutor.py QUARTER --web-interface
```

Replace `QUARTER` with your desired station identification.

### Example Usage

```bash
python3 interlocutor.py QUARTER --web-interface --target-type modem -i 172.236.237.16
```
Here we launch our human radio interface with station ID of QUARTER, with a web interface at 127.0.0.1:8000, with the target type set to modem and the target IP address of 172.236.237.16, which is the demonstration Opulent Voice repeater at opulent.openresearch.institute. 

Use --help to see a list of all arguments in Interlocutor. 

### First Run Setup

On first run, you'll be prompted to:

1. **Select audio input device** - Choose your microphone
2. **Test audio input** - Speak to verify microphone works
3. **Select audio output device** - Choose your speakers/headphones
4. **Test audio output** - Listen for test tone

The web interface will be available at `http://localhost:8000`

Ctrl+1 = Switch to Chat tab, the communications page

Ctrl+2 = Switch to Configuration tab, where we build, verify, load, and save configuration files

For full keyboard accessibility:
- Tab through elements in order
- Shift+Tab to go backwards
- Enter/Space on buttons to activate them
- Arrow keys in form controls

Tab order should be:

Skip link → Chat button → Configuration button → PTT button → Message input → Send button → Configuration form fields...

## Troubleshooting

### PyAudio Installation Issues

If PyAudio fails to build with "portaudio.h not found":

```bash
# Ensure PortAudio is installed
brew install portaudio

# Try installing PyAudio again
pip install pyaudio
```

### SWIG/lgpio Errors

These can be safely ignored on macOS since they're Linux-specific libraries:

```bash
# These errors are expected and non-fatal on macOS:
# - "swig command failed"
# - "No module named 'lgpio'"
# - "No module named 'RPi'"
```

### Audio Device Selection

If you need to change audio devices later, delete any saved configuration and restart Interlocutor.

```bash
# Remove saved config (if it exists). It is kept in the directory
# you start Interlocutor from, normally the interlocutor directory.
rm -f audio_config.yaml

# Restart with fresh device selection
python3 interlocutor.py QUARTER --web-interface
```

Or run interlocutor.py with --setup-audio command line argument. See the Audio Device Configuration section below for more information on audio configuration. 


## Network Configuration

For actual radio communication, you'll need to configure network targets. The default configuration attempts to connect to `192.168.2.152:57372`. Modify the configuration through the web interface or command-line arguments as needed.

### Connecting to the C++ modem on a PlutoSDR (opv-cxx-demod)

The [opv-cxx-demod](https://github.com/OpenResearchInstitute/opv-cxx-demod) modem and Interlocutor run on the same computer and talk over two local UDP ports. Interlocutor's defaults do not match the modem's, so give all four settings:

```bash
python3 interlocutor.py YOURCALL --web-interface --target-type modem \
    -i 127.0.0.1 -p 57372 --listen-port 57373
```

| Setting | Value | Why |
|---------|-------|-----|
| `-i` (target IP) | `127.0.0.1` | The modem is on this computer |
| `-p` (target port) | `57372` | Where the modem listens for frames to transmit |
| `--listen-port` | `57373` | Where the modem sends frames it received |
| `--target-type` | `modem` | The modem keeps the transmitter keyed between frames, so Interlocutor does not send keepalives |

The same four settings can go in the `network:` section of a configuration file instead.

Start Interlocutor from inside the `interlocutor` directory. It looks for its web pages (`html5_gui/`) and its saved audio choices (`audio_config.yaml`) relative to the directory you start it from.

To try everything with no radio at all, see `scripts/opv-bench.sh` in opv-cxx-demod.

## Optional: Development Setup

For development work, install additional dependencies:

```bash
pip install -r requirements.txt
```

Note: Some dependencies in `requirements.txt` may fail on macOS (like `lgpio`) but the core functionality will work. Some systems may require manual installation of the packages listed in requirements.txt.

## Success Indicators

When properly installed, you should see:

```
✅ Static files mounted from html5_gui
opuslib ready
pyaudio ready
gpiozero ready and standing by
📡 Station: QUARTER
🌐 Starting Enhanced Opulent Voice Web Interface on http://0.0.0.0:8000
```

The web interface provides a complete control panel for configuration and communication.

## Support

For additional help:
- Check the main project documentation
- Review the `interlocutor_manual.md` file
- Open issues on the GitHub repository

---

## Audio Device Configuration

### Understanding Audio Device Management

Just like a multi-radio station where each radio needs its own antenna connection, each application needs exclusive access to its audio device. Interlocutor includes sophisticated tools to help you manage this.

### Audio Setup Commands

```bash
# Show all available audio devices
python3 interlocutor.py YOUR_CALLSIGN --list-audio

# Interactive audio device selection
python3 interlocutor.py YOUR_CALLSIGN --setup-audio

# Test current audio configuration
python3 interlocutor.py YOUR_CALLSIGN --test-audio
```

### Audio Device Selection Guide

**Device Priority Recommendations:**
1. **USB devices** (better isolation, dedicated for radio use)
2. **Built-in devices** (adequate for testing, may have conflicts)

**Visual Device Discovery Features:**
- Clear indicators showing USB vs built-in devices
- Live microphone level meters during testing
- Speaker test tones with user confirmation
- Smart recommendations based on device type

**Device Testing Process:**
1. Select input device and see real-time level meters
2. Test output device with confirmation tones
3. Save preferences for future sessions
4. Quick re-selection without restarting

---

## Audio Transcription Setup (Optional)

Opulent Voice includes automatic speech-to-text transcription using OpenAI Whisper. This feature:
- Runs completely locally (no internet required)
- Works offline for privacy
- Processes complete transmissions for better accuracy
- Supports multiple languages

**Note:** Transcription is optional. The system works fully without it.

### Installation

**Step 1: Install system dependencies**

FFmpeg is required for audio processing:

```bash
# Ubuntu/Debian
sudo apt update && sudo apt install ffmpeg

# macOS with Homebrew
brew install ffmpeg

# macOS with MacPorts
sudo port install ffmpeg
```

**Step 2: Install Python dependencies**

From your virtual environment:

```bash
# Install transcription dependencies
pip install openai-whisper

# Pre-download the recommended model (saves time on first use)
python -c "import whisper; whisper.load_model('base')"
```

**System Requirements:**
- Additional ~500MB disk space for models
- Adequate CPU for real-time processing
- Works on CPU (GPU optional for faster processing)

### Configuration

**Configuration Tab in Web Interface** Audio Transcription can be enabled with a check box and the Confidence Threshold slider can be adjusted. Confidence Threshold means that above the level selected, the transcriptrion is in normal text. Below this level, it is in italics. The italics are a sign that the transcription is below the confidence level that you have set. The default is 70%, or 0.7 in code. 

All of the Transcription settings are included in the default configuration. If you need to create or update your configuration file, then create it as follows.

```
# Create config with transcription settings included
python3 interlocutor.py --create-config opulent_voice.yaml
```

The transcription section will look like:
```yaml
gui:
  transcription:
    enabled: true                 # Enable transcription (true or false) 
    method: "auto"                # Processing method (auto, client-only, server-only, disabled)
    language: "auto"              # Target language (e.g  Japanese, English, German)
    confidence_threshold: 0.7     # Min confidence (0.0-1.0)
    model_size: "base"            # Model size (tiny, base, small, medium, large)
```

The processing **method** will be set to "disabled" when audio transcription is turned off (enabled = false). Method is set to "auto" automatically when audio transcription is turned on (enabled = true). If you want to specify the other options in the connfiguration file, then you can edit these values in the config file with a text editor. Here are the values for method:

"auto" - Let system choose best option. Selected as the default when transcription is enabled. 
"client-only" - Browser speech recognition
"server-only" - Pi's local Whisper model
"disabled" - Turns off transcription (same as enabled: false)

**To modify transcription configuration:** Edit the transcription values in your existing config file with a text editor. Transcription Enabled and the Confidence Threshold are in the web interface configuration tab. Method, language, and model_size are in the configuration file. 
**Recommended:** Start with `model_size: "base"` for best balance of speed and accuracy. 


### Model Sizes

| Model | Size | Speed | Accuracy | Use Case |
|-------|------|-------|----------|----------|
| tiny  | ~39 MB | Fastest | Lower | Testing, low-power devices |
| base  | ~74 MB | Fast | Good | **Recommended default** |
| small | ~244 MB | Medium | Better | Higher accuracy needed |
| medium | ~769 MB | Slow | High | Professional use |
| large | ~1550 MB | Slowest | Best | Maximum accuracy |

### Testing

Test transcription with a simple transmission:

```bash
# Start with web interface
python3 interlocutor.py YOURCALL --web-interface

# Or CLI mode  
python3 interlocutor.py YOURCALL
```

Transcriptions appear:
- **Web interface:** Below audio message bubbles
- **CLI mode:** In terminal with confidence scores

**First run:** May take 30-60 seconds to load the model initially.

### Common Issues

**"FP16 is not supported" warning:**
```
✅ Normal on CPU systems - performance is still good
```

**No transcription text:**
```bash
# Check if transcription is enabled
grep -A5 "transcription:" opulent_voice.yaml

# Very short transmissions (< 1 second) may not transcribe
# Try longer test transmissions
```

**Slow performance:**
```yaml
# Use smaller model in config
gui:
  transcription:
    model_size: "tiny"  # Fastest option
```

**Disable transcription:**
```yaml
gui:
  transcription:
    enabled: false
```

---

## Configuration Management

### Web-Based Configuration System

Interlocutor features a modern glassmorphism-styled web interface for complete system configuration:

```bash
# Launch with web interface
python3 interlocutor.py YOUR_CALLSIGN --web-interface

# With specific config file
python3 interlocutor.py YOUR_CALLSIGN -c myconfig.yaml --web-interface
```
The purpose of the Configuration System is to create, validate, and save one or more configuration files so that an operator can start the radio in a fully configured state. 

**Access URLs:**
- Main interface: http://localhost:8000

### Configuration Sections

**Station Configuration:**
- Callsign and identification settings
- Operator preferences

**Network Settings:**
- IP addresses and port configuration
- Protocol settings

**GPIO Settings:**
- Raspberry Pi pin assignments
- PTT button and LED configuration

**Debug & Logging:**
- Verbose modes and diagnostic options
- Performance monitoring

### Configuration File Management

**Smart File Handling:**
- Saves back to original config file when specified with `-c`
- Auto-discovery follows CLI search order when no config specified
- Create/Load/Save/Test configurations through web interface

---

## Operation Modes

### Command Line Interface (CLI) Mode

Traditional terminal-based operation with full keyboard chat capabilities:

```bash
python3 interlocutor.py YOUR_CALLSIGN
```

**CLI Features:**
- Real-time voice transmission with PTT control
- Keyboard chat interface
- Message priority management
- Debug output and system status

### Web Interface Mode

Modern browser-based interface with visual controls:

```bash
python3 interlocutor.py YOUR_CALLSIGN --web-interface
```

**Web Interface Features:**
- Glassmorphism UI with responsive design
- Detailed configuration management in Configuration tab
- Live status indicators
- Real-time voice transmission with PTT control
- Keyboard chat interface
- Message priority management
- Debug output and system status
- Sent and received audio can be replayed from the message history window
- Notification system for important events

### Dual-Mode Operation

Both interfaces can run simultaneously, providing flexibility for different operational scenarios:
- Web interface for configuration, audio replay, and monitoring
- CLI for keyboard-to-keyboard chat operations
- Instant updates between interfaces via WebSocket communication

---

## Protocol and Network Configuration

### Understanding Opulent Voice Protocol

Interlocutor implements the Opulent Voice protocol with sophisticated frame management:

**Frame Types and Priorities:**
1. **VOICE** (Priority 1): OPUS-encoded audio, immediate transmission
2. **CONTROL** (Priority 2): PTT state changes, high priority queue, A5 messages
3. **TEXT** (Priority 3): Keyboard chat, normal priority queue
4. **DATA** (Priority 4): File transfers, low priority queue

**Network Ports:**

There are two different sets of port numbers, and they are easy to confuse.

*Between Interlocutor and the modem or other computer* (set with `-p` and `--listen-port`):
- **57372**: where Interlocutor sends complete frames (configurable)
- **57372** by default, **57373** with the C++ PlutoSDR modem: where Interlocutor listens for received frames (configurable)

*Inside each frame*, the UDP destination port says what kind of traffic the frame carries (fixed by the protocol):
- **57373**: Voice
- **57374**: Text
- **57375**: Control
- **57376**: Datagram (a provisional name): general data. Interlocutor adds nothing to these packets and does not look inside them. They go in and out through the network interface.
- **57377**: File transfer (Send File), which adds its own header and checksums inside the packet
- anything else, and anything that is not UDP: also carried as data, through the network interface

Datagram, file transfer and all other network traffic share the lowest priority.

### Frame Structure

All frames follow the Opulent Voice protocol format:
- **Header**: 12 bytes (station identifier 6 bytes + token 3 bytes + reserved 3 bytes)
- **Payload**: 122 bytes, sent every 40 ms
- **Encoding**: COBS (Consistent Overhead Byte Stuffing) framing
- **Transport**: UDP over IP with RTP headers for audio, UDP over IP for control, text, and data

### Network Integration

```bash
# Basic operation (connects to default target with default values)
python3 interlocutor.py YOUR_CALLSIGN

# Specify target IP and port
python3 interlocutor.py YOUR_CALLSIGN --target-ip 192.168.1.100 --target-port 57372

# Load specific configuration
python3 interlocutor.py YOUR_CALLSIGN -c mystation.yaml
```

---

## Audio System Operation

### Voice Communication

**Push-to-Talk (PTT) Operation:**
- **GPIO Button**: Physical button connected to Raspberry Pi GPIO
- **Web PTT**: Additional click/touch controls in web interface

**Audio Processing Pipeline:**
1. Microphone input → PyAudio capture
2. Audio validation and level checking
3. OPUS encoding (40ms frames, 16,000 bps bitrate)
4. RTP header addition
5. UDP header addition
6. IP header addition
7. COBS encoding
8. Opulent Voice header addition
9. Network transmission

**Quality Settings:**
- Default: 16kbps OPUS encoding (path to 32kbps in future version)
- Frame size: 40ms (optimized for real-time performance)

### Chat Integration

**Message Priority Logic:**
- Voice transmission has absolute priority
- Text messages typed during PTT are buffered
- Buffered messages transmit immediately when PTT releases
- Control messages maintain high priority for system functions

**Chat Modes:**
- **Voice + Chat**: Normal operation with seamless integration
- **Chat Only**: Keyboard-to-keyboard communication (similar to RTTY)
- **Mixed Mode**: Operators can choose voice or text as appropriate

---

## Sending Data

Opulent Voice carries data as well as voice and keyboard chat. Data has the lowest priority of the four kinds of traffic: it uses only the 40 ms frames that voice, control messages and chat are not using. With the channel to itself, data moves at roughly 2,500 to 3,000 bytes per second. That is slow by modern standards. A 100 kB file takes about 40 seconds; a 1 MB file takes about 7 minutes.

Interlocutor offers two ways to send data. **Send File** needs no set-up and works on every platform. The **network interface** is for people who want ordinary network programs to use the radio link, and is Linux only.

### You are responsible for what your station sends

*(This section is for ORI to review and word as it sees fit.)*

Interlocutor gives you a way to send data over amateur radio. What you send, to whom, and whether your licence and your country's rules permit it, is your decision and your responsibility as the station operator, exactly as it is for voice. Some facts about what the software does and does not do, to help you decide:

- Every frame, including every data frame, carries your station identifier in the clear.
- Interlocutor does not encrypt anything. File contents and file names are transmitted as they are.
- The network interface transmits whatever IP packets your operating system and programs hand it. Many common programs encrypt their own traffic (web browsers using HTTPS, SSH, most messaging and software-update tools). Interlocutor cannot tell and does not check.
- A file transfer keeps your transmitter on for as long as the transfer takes.

### Send File (web interface)

1. On the **Chat** tab, press **Send File** (next to **Send Message**) and choose a file. You can also drag a file onto the chat area.
2. A panel appears saying what will be sent and about how long it will keep your transmitter on. **Nothing is transmitted yet.** Press **Send this file** to go ahead, or **Cancel** (or the Escape key).
3. The transfer appears in the message history with a progress bar and a **Cancel sending** button.

On the receiving stations the file appears in the message history as it arrives. When it finishes, the entry says one of:

| It says | Meaning |
|---------|---------|
| **Verified** | Every piece arrived and the whole file matches the one that was sent. The file has already been saved, in `received_files/<sending station>/` on the computer running Interlocutor, and the entry says exactly where. |
| **Incomplete** | Some pieces were lost on the air. The entry says how many. Nothing is saved yet. |
| **Failed** | All the pieces arrived but the file did not match. This should be very rare. Nothing is saved. |
| **Cancelled** | The sender stopped the transfer. |

**Where received files go.** Interlocutor saves every verified file by itself, in the `received_files` folder inside the directory it was started from, with one folder per sending station. You do not have to do anything to keep a file. The **Download a copy to this device** link in the entry is for when your browser is on a different device from Interlocutor (a phone or laptop talking to a Raspberry Pi at the radio, say): it puts a second copy in that device's downloads folder. When the browser and Interlocutor are on the same computer you do not need it.

**If a file arrives Incomplete:** ask the sender to send it again. The receiver keeps the good pieces for 30 minutes, so the second attempt only has to fill in the holes, and a file can be completed over several attempts on a poor link.

**"Sent" does not mean "received".** The sending station's entry says that all the pieces went out. There is no automatic acknowledgement in this version. Ask the other operator, by voice or chat, whether it arrived.

**Voice still comes first.** If you press Push to Talk during a transfer, the file pauses and carries on when you release. Chat messages also go ahead of file data.

**Changing the station identifier during a transfer.** If the station identifier is changed on the Configuration tab while a file is being sent (a new operator taking over, for example), that file finishes under the identifier it started with. Files that start afterwards, including any already waiting in line, go out under the new identifier.

**Using it with a keyboard or screen reader.** Send File, the confirmation panel, Cancel sending, and Download a copy are ordinary buttons and links, reachable with Tab and operated with Enter or Space. When you choose a file, focus moves to the confirmation panel; Escape cancels and returns focus to Send File. Progress is announced at the start, at each quarter, and at the end, not continuously. Every state is given in words as well as by appearance.

**Limits and settings** (in the `data:` section of the configuration file):

```yaml
data:
  file_transfer:
    receive_dir: "received_files" # Where verified received files are saved
    max_file_bytes: 1048576       # Largest file to send or accept
    frames_per_chunk: 2           # 40 ms frames per file piece
```

Files larger than `max_file_bytes` are refused when sending and ignored when receiving. `--receive-dir DIR` on the command line overrides `receive_dir`.

Received files come from other stations. They are never opened or run by Interlocutor, and the download link always saves rather than displays them. Treat them with the same care as any file from someone else.

### Network interface (Linux only)

With the network interface on, the radio link appears to Linux as a network interface called `opv0`. Any program that speaks IP can then use the link: `ping`, `nc`, your own programs, TCP or UDP. TCP brings its own acknowledgement and retransmission, so programs using TCP get reliable delivery even though the radio link can lose frames.

Turn it on with `--tun`, or `data: tun: enabled: true` in the configuration file:

```bash
sudo -E "$(which python3)" interlocutor.py YOURCALL --web-interface --tun --target-type modem \
    -i 127.0.0.1 -p 57372 --listen-port 57373
```

(`"$(which python3)"` makes `sudo` use the Python from your virtual environment. See "Running without root" below for a way to avoid `sudo` altogether.)

Interlocutor prints the address it gave the interface, for example `10.87.201.14`. The first time you turn the interface on, Interlocutor chooses an address at random and saves it in `tun_address.yaml`, in the directory you start Interlocutor from. Every later start uses the same address. (If you copy the Interlocutor directory to another computer, delete `tun_address.yaml` on the copy, or both computers will use the same address.) To choose your own, use `--tun-address 10.1.2.3/8` or `data: tun: address:` in the configuration file.

The address belongs to the computer, not to the operator. Changing the station identifier, even while Interlocutor is running, does not change the address, so network connections carry on when a new operator takes over. It also means you cannot work out a station's address from its call sign: ask the other operator, by voice or chat, what their address is. **This addressing is a placeholder**; Opulent Voice does not yet have an agreed IP address plan.

Then, from another station that also has it on:

```bash
ping -i 2 10.87.201.14
```

**Running without root.** Creating a network interface needs administrator rights, but only once. Create the interface as an administrator, owned by your user, and Interlocutor can then use it as an ordinary user with `configure: false`:

```bash
sudo ip tuntap add dev opv0 mode tun user $USER
sudo ip addr add 10.1.2.3/8 dev opv0
sudo ip link set dev opv0 mtu 576 txqueuelen 20 multicast off up
```

Use the address Interlocutor chose (it is in `tun_address.yaml`, and is printed if Interlocutor cannot configure the interface itself) or one of your own, and give Interlocutor the same one.

**What to expect on a link this slow:**

- The interface uses a small maximum packet size (MTU 576 bytes). Leave it small. A small MTU also stops Linux using IPv6 on this interface, which avoids a lot of automatic background traffic.
- Interlocutor holds at most about five seconds' worth of packets (`max_backlog_bytes`). When that is full, new packets are dropped. This is deliberate: it is how TCP learns to slow down.
- Multicast and broadcast packets are not transmitted, and neither are UDP packets addressed to the ports Interlocutor handles itself (57373 voice, 57374 text, 57375 control, 57377 file transfer). Port 57376, the datagram port, is for your own programs and does pass through.
- Nothing is sent while you are transmitting voice.
- All stations on a simplex frequency share the channel and there is no automatic channel access. Two stations sending at once will interfere. TCP's acknowledgements are transmissions too.
- The network interface is available in web interface mode and normal command-line mode, not in `--chat-only` mode.

---

## Network Reconnection and Error Handling

### Automatic Reconnection System

Interlocutor implements intelligent reconnection logic for the web interface.

**Reconnection Timing:**
1. First retry: 1 second delay
2. Subsequent retries: Exponential backoff (1.5x increase)
3. Maximum delay: 30 seconds
4. Maximum attempts: 10 attempts
5. Total auto-retry time: 2-3 minutes

**Retry Sequence:**
```
Attempt 1: 1.0 seconds
Attempt 2: 1.5 seconds  
Attempt 3: 2.25 seconds
Attempt 4: 3.4 seconds
Attempt 5: 5.1 seconds
Attempt 6: 7.6 seconds
Attempt 7: 11.4 seconds
Attempt 8: 17.1 seconds
Attempt 9: 25.6 seconds
Attempt 10: 30.0 seconds (max reached)
```

**Manual Recovery Options:**
- Manual retry button (appears after auto-retry exhaustion)
- Page visibility recovery (switching browser tabs triggers reconnect)
- Browser refresh (restarts connection process)
- Connection timeout: 5 seconds per attempt

---

## Troubleshooting Guide

### Audio Issues

**Problem: No audio output/input**
- Check device selection with `--setup-audio`
- Verify device isn't in use by another application
- Test with `--test-audio` command
- Check USB device connections

**Problem: Browser audio conflicts**
- Use different audio devices for radio vs browser
- Set browser to HDMI output, radio to USB headset
- Stop radio application to release audio device
- Refresh browser tabs if audio doesn't resume

**Problem: Poor audio quality**
- Check microphone input levels
- Verify network connectivity to target
- Monitor for packet loss in debug mode
- Ensure adequate CPU resources

### Network Issues

**Problem: Connection failures**
- Verify target IP address and port settings
- Check network connectivity with ping
- Monitor firewall settings
- Review configuration file network settings

**Problem: Frame transmission errors**
- Enable verbose mode for detailed logging
- Check protocol version compatibility
- Verify station ID encoding
- Monitor frame statistics

### Web Interface Issues

**Problem: The browser shows a different web page, not Interlocutor**
- Port 8000 is a popular choice for web development, and another program may be using it, or your browser may have saved an offline copy of another web app for `localhost:8000`. (Web apps that work offline do this; the tell-tale sign is requests for `/service-worker.js` ending in `404 Not Found` in Interlocutor's terminal output.)
- Start Interlocutor on another port and open that address instead: `python3 interlocutor.py YOURCALL --web-interface --web-port 8010`, then `http://localhost:8010`.
- To see what is using port 8000: `ss -ltnp | grep ':8000'`.

**Problem: "You need to run this code in a virtual environment"**
- Make and activate a Python virtual environment: `python3 -m venv orbital` then `source orbital/bin/activate`. A conda environment on its own is not accepted.

### Raspberry Pi Issues

**Problem: on a Raspberry Pi 5, Interlocutor stops at start-up with `Falling back from lgpio: 'can not open gpiochip'` and `Cannot determine SOC peripheral base address`**
- This appeared after a Raspberry Pi operating system update. The update changed the device number of the chip that drives the 40-pin header, and the `gpiozero` library looked for the old number.
- Interlocutor now finds the header pins by their label, whatever number they have, so this should no longer happen. At start-up it prints, for example, `Raspberry Pi 5: using the header pins on /dev/gpiochip15`.
- If you still see the error, check that your user is in the `gpio` group (`groups`), and that the `lgpio` Python package is installed in your environment (`pip show lgpio`).
- Other programs on the same Raspberry Pi that use `gpiozero` may still fail. That is outside Interlocutor.

### Data Issues

**Problem: Send File button stays greyed out**
- The page is not connected to Interlocutor. Check the connection indicator at the top of the page.

**Problem: Files always arrive Incomplete**
- The link is losing frames. Check signal levels and frequency, then have the sender send the file again; only the missing pieces are needed.
- Start Interlocutor with `-v` on both ends and compare frames sent with frames received.

**Problem: "Could not open network interface opv0"**
- Run with `sudo`, or create the interface once as shown under "Running without root".
- The network interface is Linux only. Send File works on every platform.

**Problem: ping works but everything else is very slow**
- That is the speed of the link: about 3,000 bytes per second at best. Use Send File for files; it has less overhead than TCP.

### Configuration Issues

**Problem: Settings not saving**
- Check file permissions on configuration directory
- Verify YAML file syntax
- Use web interface for validated configuration
- Check for configuration file conflicts

---

## Getting Help and Contributing

### Documentation Resources
- Project repository: https://github.com/OpenResearchInstitute/interlocutor
- Open Research Institute: https://www.openresearch.institute/getting-started
- Community forums and discussions on our Slack (see getting-started above)
- Opulent Voice Protocol documentation: 

### Support Channels
- GitHub Issues for bug reports
- ORI community forums (ORI Slack) for general discussion

### Running the tests

```bash
pip install pytest
python3 -m pytest test_commands.py test_data_channel.py -v
```

The tests need no radio, modem or audio device.

### Contributing
- Code contributions welcome via GitHub pull requests
- Documentation improvements welcome and encouraged
- Testing and feedback valuable for development
- Hardware testing on different platforms welcome and encouraged

---

*This manual represents the current state of Interlocutor development. The system is actively developed open-source software, and features may evolve. Check the project repository for the latest updates and documentation.*

**73 de Open Research Institute**
