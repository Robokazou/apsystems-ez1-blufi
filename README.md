# apsystems-ez1-blufi

**Change the Wi-Fi network of an APsystems EZ1 micro-inverter over Bluetooth, from Linux, without the AP EasyPower app.**

> 🇫🇷 [Version française plus bas](#-en-français)

The APsystems EZ1 (EZ1-M, EZ1-H…) can only be moved to another Wi-Fi network with the
official *AP EasyPower* smartphone app. That's a pain when you segment your home network
(e.g. moving all IoT devices to a dedicated VLAN/SSID), when the inverter sits on a roof,
or when you simply don't want to install a vendor app.

This project is a small, dependency-light Python tool that talks to the inverter's
Bluetooth LE interface directly. Run it on any Linux machine with Bluetooth (a Raspberry Pi
next to the panels works great) and the inverter joins the new network in a few seconds.

```
$ ./ez1_blufi.py scan
80:64:6F:XX:XX:XX  EZ1_E0700000XXXX

$ ./ez1_blufi.py set-wifi 80:64:6F:XX:XX:XX --ssid "MyHome_IoT"
Wi-Fi password:
Secure session established.
Current Wi-Fi: opmode=STA, sta_state=connected, bssid=..., ssid=MyHome
Credentials for 'MyHome_IoT' sent, waiting for the inverter to connect ...
   opmode=STA, sta_state=connected, bssid=..., ssid=MyHome_IoT
Done: the inverter is connected to MyHome_IoT
```

---

## Contents

- [Features](#features)
- [Tested hardware](#tested-hardware)
- [Requirements](#requirements)
- [Installation](#installation)
- [Usage](#usage)
- [After the switch: local API, Home Assistant, Jeedom](#after-the-switch-local-api-home-assistant-jeedom)
- [How it works: the protocol](#how-it-works-the-protocol)
- [Troubleshooting](#troubleshooting)
- [Safety and disclaimer](#safety-and-disclaimer)
- [License](#license)

## Features

- 🔍 `scan`: find EZ1 inverters in Bluetooth range
- 📶 `status`: read the current Wi-Fi state (mode, SSID, BSSID, connection state), **read-only**
- 🔁 `set-wifi`: send a new SSID/password and wait until the inverter confirms the connection
- 🔐 Full implementation of the encrypted session (Diffie-Hellman + AES-128-CFB + CRC16), same as the official app
- 🤫 The password is never shown: asked interactively, or read from stdin for scripting
- 🐞 `--debug` prints every BLE frame (hex) for troubleshooting

## Tested hardware

| Device | Firmware | Result |
|---|---|---|
| APsystems EZ1-M | EZ1 1.7.1 | ✅ `scan`, `status`, `set-wifi` |

Bluetooth host used for testing: Raspberry Pi 3 (built-in BCM43438), Raspberry Pi OS (Debian 13 "Trixie"), BlueZ 5.

Other EZ1 variants (EZ1-H, EZ1-D…) very likely use the same protocol since they share the app code.
Reports (working or not) are welcome in the issues. Please include `--debug` output **with your password removed**.

## Requirements

- Linux with BlueZ and a Bluetooth 4.0+ adapter (Bluetooth LE), within ~10 m of the inverter
- Python ≥ 3.9
- Python packages: [`bleak`](https://github.com/hbldh/bleak) and [`cryptography`](https://cryptography.io)
- The inverter must be **powered**. The EZ1 is powered by the panels, so it only answers **during daylight**.
- The target network must be **2.4 GHz** and **WPA2-PSK** (or WPA2/WPA3 mixed). The EZ1 Wi-Fi chip cannot join 5 GHz-only or WPA3-only networks.

## Installation

```bash
git clone https://github.com/Robokazou/apsystems-ez1-blufi.git
cd apsystems-ez1-blufi
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

On Debian/Raspberry Pi OS you can also use the system package for cryptography
(`sudo apt install python3-cryptography`) and create the venv with `--system-site-packages`.

## Usage

All commands may need `sudo` depending on your BlueZ permissions. Being in the `bluetooth` group is usually enough.

### 1. Find the inverter

```bash
.venv/bin/python ez1_blufi.py scan
```

The Bluetooth name is `EZ1_<serial number>`. Note that the **Bluetooth MAC differs from the Wi-Fi MAC**
(on the tested unit it was the Wi-Fi MAC + 2).

### 2. Check the current state (read-only, safe)

```bash
.venv/bin/python ez1_blufi.py status 80:64:6F:XX:XX:XX
```

`sta_state` values: `connected`, `disconnected`, `connecting`, `connected (no IP)`.

### 3. Move it to another network

Interactive (password prompt, nothing echoed):

```bash
.venv/bin/python ez1_blufi.py set-wifi 80:64:6F:XX:XX:XX --ssid "MyHome_IoT"
```

Scripted (password from a file, never on the command line or in the shell history):

```bash
.venv/bin/python ez1_blufi.py set-wifi 80:64:6F:XX:XX:XX --ssid "MyHome_IoT" --password-stdin < iot-password.txt
```

Options:

| Option | Default | Meaning |
|---|---|---|
| `--debug` | off | hex dump of every frame (put it **before** the command) |
| `--timeout S` | 20 | BLE scan/connect timeout |
| `--frame-size N` | 20 | max BLE frame size; 20 always works |
| `--wait S` | 30 | how long to wait for the connection confirmation |

💡 **Tip: prepare the router first.** If you use DHCP reservations, create the reservation for the
inverter's Wi-Fi MAC on the new network *before* running `set-wifi`, so it gets its final IP right away.

**Going back** is the same command with the old SSID. The Bluetooth interface stays available whatever the
Wi-Fi state, so you can't lock yourself out.

## After the switch: local API, Home Assistant, Jeedom

The EZ1 exposes a local HTTP API on port **8050** (enable "Local mode" once in the app if you never did):

```bash
curl http://<inverter-ip>:8050/getDeviceInfo   # shows the new ssid and ipAddr
curl http://<inverter-ip>:8050/getOutputData   # live power p1/p2, energy e1/e2, lifetime te1/te2
```

Don't forget to update the IP in your integrations:

- **Home Assistant**: built-in [APsystems integration](https://www.home-assistant.io/integrations/apsystems/).
  If it has no "Reconfigure" option in your version, delete and re-add it, or update `ip_address` in
  `.storage/core.config_entries` while HA is stopped.
- **Jeedom**: the `apsez1m` plugin, field *IP address* of the equipment.

**IoT VLAN without internet?** That works. Local API, Home Assistant and Jeedom only need LAN access to TCP
8050. Without internet, only the APsystems cloud (EMA app) stops receiving data.

## How it works: the protocol

The EZ1 uses **[Espressif BluFi](https://docs.espressif.com/projects/esp-idf/en/latest/esp32/api-guides/ble/blufi.html)**,
the standard Wi-Fi provisioning protocol of ESP32 chips, with two APsystems-specific changes:
a custom GATT service, and a custom Diffie-Hellman prime.
These details were obtained by analysing the Android app for interoperability purposes.

### GATT

| Role | UUID | Properties |
|---|---|---|
| Service | `0000fffe-0000-1000-8000-00805f9b34fb` | |
| App → inverter | `0000ff0a-0000-1000-8000-00805f9b34fb` | write (with response) |
| Inverter → app | `0000ff0b-0000-1000-8000-00805f9b34fb` | notify |

(Stock BluFi uses service `0xFFFF` with `0xFF01`/`0xFF02`.)

### Frame format

```
+--------+---------+----------+--------+-------------------------+-----------+
| type   | control | sequence | length | data (≤ length bytes)   | CRC16 LE  |
| 1 byte | 1 byte  | 1 byte   | 1 byte | [2-byte total if frag]  | optional  |
+--------+---------+----------+--------+-------------------------+-----------+
type    = (subtype << 2) | kind        kind: 0 = control, 1 = data
control = 0x01 encrypted | 0x02 checksum | 0x04 device->app | 0x08 ack required | 0x10 fragment
```

- Separate sequence counters per direction, starting at 0 and incrementing on every frame (mod 256).
- Frames are at most 20 bytes. Longer payloads are fragmented: every fragment except the last has the `0x10`
  flag and starts with the remaining total length (2 bytes, little endian).
- **CRC16**: CRC-16/CCITT (poly `0x1021`, init and output inverted), computed over `[seq, length] + plaintext data`.
- **Encryption**: AES-128-CFB128 on the data field only. Key = `MD5(DH shared secret)`. IV = 16 bytes, all zero
  except byte 0 = frame sequence number.

### Session sequence

| # | Direction | Frame | Content |
|---|---|---|---|
| 1 | → | data/0 (negotiate) | `00` + total length (2 bytes BE) |
| 2 | → | data/0 (negotiate), fragmented | `01`, len+P (128 bytes), len+G (`02`), len+public key Y (128 bytes) |
| 3 | ← | data/0 | inverter's DH public key (128 bytes) |
| 4 | → | ctrl/1 (set security) | `03` = encrypt + checksum from now on |
| 5 | → | ctrl/5 (get status) | – |
| 6 | ← | data/15 (Wi-Fi status) | opmode, sta state, softAP count, TLVs (1 = BSSID, 2 = SSID) |
| 7 | → | ctrl/2 (opmode), ack required | `01` = station |
| 8 | ← | ctrl/0 (ack) | sequence of acked frame |
| 9 | → | data/2 (STA SSID) | SSID bytes |
| 10 | → | data/3 (STA password) | password bytes |
| 11 | → | ctrl/3 (connect AP) | – |

DH parameters: `G = 2`, `P` = the 1024-bit prime `b3fab15a…3a4029` (see `DH_P` in [`ez1_blufi.py`](ez1_blufi.py)).

## Troubleshooting

| Symptom | Fix |
|---|---|
| `scan` finds nothing | Is the sun up? Is the inverter within range? Try `bluetoothctl scan le`. Close the AP EasyPower app on nearby phones, since only one BLE connection is allowed at a time. |
| `timeout waiting for frame…` during negotiation | Retry. Move the Bluetooth adapter closer. Run with `--debug`. |
| Status stays `disconnected` / `connecting` after `set-wifi` | Wrong password, a 5 GHz or WPA3-only network, MAC filtering, or no DHCP on that network. |
| Connected but no IP / API unreachable | Check DHCP on the new VLAN and the firewall rules from your LAN to TCP 8050. |
| `org.bluez.Error.*` / permission denied | Run with `sudo` or add your user to the `bluetooth` group. |
| It works alongside an ESPHome Bluetooth proxy? | Yes. The connection is short and BlueZ shares the adapter. |

## Safety and disclaimer

- This tool only changes the **Wi-Fi settings** of the inverter. It doesn't touch power limits, grid
  parameters or firmware.
- It uses the same messages as the official app, but it is **not affiliated with or endorsed by APsystems**.
  Use it at your own risk.
- "APsystems", "EZ1" and "AP EasyPower" are trademarks of their respective owners.

## License

[MIT](LICENSE)

---

## 🇫🇷 En français

**Changer le réseau Wi-Fi d'un micro-onduleur APsystems EZ1 par Bluetooth, depuis Linux, sans l'appli AP EasyPower.**

Normalement, seule l'appli *AP EasyPower* permet de faire passer un EZ1 sur un autre réseau Wi-Fi. Ce script
fait la même chose depuis n'importe quelle machine Linux équipée du Bluetooth, par exemple un Raspberry Pi
près des panneaux. C'est pratique pour isoler ses objets connectés sur un VLAN ou un SSID IoT.

### Installation rapide

```bash
git clone https://github.com/Robokazou/apsystems-ez1-blufi.git
cd apsystems-ez1-blufi
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

### Utilisation

```bash
.venv/bin/python ez1_blufi.py scan                                   # trouver l'onduleur (nom EZ1_<n° de série>)
.venv/bin/python ez1_blufi.py status   80:64:6F:XX:XX:XX             # lire l'état Wi-Fi (sans rien modifier)
.venv/bin/python ez1_blufi.py set-wifi 80:64:6F:XX:XX:XX --ssid "MaMaison_IoT"   # mot de passe demandé, masqué
```

### À savoir

- L'onduleur n'est alimenté que par les panneaux : **il ne répond qu'en journée**.
- Le réseau cible doit être en **2,4 GHz** et en **WPA2** (ou WPA2/WPA3 mixte).
- L'adresse Bluetooth n'est pas l'adresse Wi-Fi (sur l'onduleur testé : adresse Wi-Fi + 2).
- Le Bluetooth reste actif quel que soit l'état du Wi-Fi : on peut toujours revenir en arrière avec la même commande.
- Pensez à mettre à jour l'IP dans Home Assistant (intégration APsystems) ou Jeedom (plugin apsez1m).
  L'API locale répond sur le port **8050**.
- Un VLAN IoT sans internet convient : seul le cloud APsystems (appli EMA) ne reçoit plus les données.

Le détail du protocole (Espressif BluFi avec un service GATT et un nombre premier Diffie-Hellman propres
à APsystems) est décrit dans la partie anglaise ci-dessus.

Projet non affilié à APsystems, à utiliser à vos risques.
