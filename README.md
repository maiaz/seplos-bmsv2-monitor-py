# seplos-bmsv2-monitor-py

WARNING!!! settings save is not really well tested, use on your own risk!


Reads live data from a **Seplos BMS v2** over USB→RS485 and serves it via HTTP as Prometheus metrics, JSON, and a live HTML dashboard. Includes a full BMS settings editor.

Built on top of [ichernev/seplos-bms-tool](https://github.com/ichernev/seplos-bms-tool) — a Python CLI for Seplos BMS settings and status queries. This project extends it into a persistent HTTP monitor/exporter.

---

## Files

| File | Purpose |
|---|---|
| `seplos_monitor.py` | Main script — serial driver, cache, HTTP server |
| `health.html` | Live dashboard, served at `/health.html` |
| `settings.html` | BMS settings editor, served at `/settings.html` |
| `16S_V20_ADDR_EN.xml` | Protocol definition (English names) |
| `docs/` | Protocol documentation |

## Quick start

```bash
# Install dependencies
pip install pyserial pydantic

# macOS — find your serial device first:
ls /dev/tty.usb*
ls /dev/tty.SLAB*

# Edit the CONFIG block at the top of seplos_monitor.py:
#   SERIAL_DEVICE = '/dev/tty.usbserial-0001'   ← your device
#   HTTP_PORT     = 9100                          ← port to expose

python3 seplos_monitor.py
```

Then open: `http://localhost:9100/health.html`

---

## Endpoints

| URL | Format | Description |
|---|---|---|
| `/bms_metrics` | Prometheus text | Scrape target for Prometheus |
| `/bms_metrics.json` | JSON | All meter data |
| `/bms_signal.json` | JSON | Signal data: per-cell alarm codes, mode, flags |
| `/health.html` | HTML | Live auto-refreshing dashboard |
| `/settings.html` | HTML | BMS settings editor |
| `/settings.json` | JSON | Read all settings from BMS (GET) / write all settings (PUT) / partial update (PATCH) |
| `/settings/file.json` | JSON | Read (GET) / write (PUT) `SETTINGS.xml` on disk |
| `/settings/import` | JSON | POST: parse uploaded SETTINGS.xml body → return JSON |
| `/settings/bit-params.json` | JSON | Static flag name schema from XML |

---

## Configuration

All configuration is at the top of `seplos_monitor.py`:

```python
SERIAL_DEVICE   = '/dev/ttyUSB0'         # Linux default; macOS: /dev/tty.usbserial-*
BMS_ADDRESS     = '00'                   # BMS unit address
PROTOCOL_FILE   = '16S_V20_ADDR_EN.xml' # English protocol XML
HTTP_PORT       = 9100
CACHE_TTL_SEC   = 3                      # freshness window — re-queries BMS if data older than this
SETTINGS_FILE   = 'SETTINGS.xml'        # default settings save file
```

The dashboard's cell voltage colour thresholds are configured in `health.html` (top of the `<script>` block):

```javascript
const CELL_THRESHOLDS = [
  { min: 3.60, fg: '#ff5555', bg: '#2e0a0a' },  // red   — over voltage
  { min: 3.50, fg: '#ddaa00', bg: '#2a2000' },  // yellow — high
  { min: 3.10, fg: '#44cc44', bg: '#0a1e0a' },  // green  — nominal
  { min: 2.90, fg: '#ddaa00', bg: '#2a2000' },  // yellow — low
  { min: 0,    fg: '#ff5555', bg: '#2e0a0a' },  // red   — under voltage
];
const REFRESH_MS = 1000; // dashboard poll interval
```

---

## Prometheus scrape config

```yaml
scrape_configs:
  - job_name: bms
    scrape_interval: 1s
    static_configs:
      - targets: ['<host>:9100']
    metrics_path: /bms_metrics
```

## Metrics exposed

| Metric | Type | Description |
|---|---|---|
| `bms_up` | gauge | 1 = connected, 0 = disconnected |
| `bms_rs485_poll_seconds` | gauge | RS485 round-trip latency |
| `bms_cell_voltage_mv{cell="N"}` | gauge | Per-cell voltage in mV |
| `bms_temperature_celsius{sensor="N"}` | gauge | Per-sensor temperature |
| `bms_current_amperes` | gauge | Pack current (+ charge, − discharge) |
| `bms_total_voltage_volts` | gauge | Pack voltage |
| `bms_port_voltage_volts` | gauge | Port voltage |
| `bms_soc_percent` | gauge | State of charge % |
| `bms_soh_percent` | gauge | State of health % |
| `bms_residual_capacity_ah` | gauge | Remaining capacity |
| `bms_battery_capacity_ah` | gauge | Battery capacity |
| `bms_cycle_count` | counter | Charge/discharge cycles |

---

## Serial port reconnection

The script holds the serial port open continuously. If the port disappears (USB unplug, OS reassignment), a background thread retries every 2 seconds. During reconnection, `/bms_metrics` returns `bms_up 0` and JSON endpoints return HTTP 503.

## Moving from macOS to Linux

Only `SERIAL_DEVICE` changes. On Linux it will typically be `/dev/ttyUSB0` or `/dev/ttyACM0`. Everything else is identical.

---

## Screenshots

### monitor main screen ( /health.html )


### monitor BMS settings ( /settings.html )


### grafaba dashboard example



---

## Credits & attribution

This project is built on top of [ichernev/seplos-bms-tool](https://github.com/ichernev/seplos-bms-tool) by [@ichernev](https://github.com/ichernev), which provides:

- The RS485 serial framing and BMS protocol implementation
- Settings encode/decode via the `SeplosProtocol` / `SeplosParams` classes
- The protocol XML format and sample XML files

The original tool is a one-shot CLI for loading/storing BMS settings and querying status. This project wraps and extends that core into a persistent HTTP server with Prometheus export, a live dashboard, and a browser-based settings editor.

---

## License

GNU Affero General Public License v3.0 — see [LICENSE](LICENSE).

Derived from [ichernev/seplos-bms-tool](https://github.com/ichernev/seplos-bms-tool), also AGPL-3.0.
