# AGENTS_monitor.md — Context for AI agents

## What this tool does

`seplos_monitor.py` is a Prometheus exporter + HTTP monitor for a **Seplos BMS v2** connected via USB→RS485 serial adapter. It also serves a live dashboard (`health.html`) and a full BMS settings editor (`settings.html`).

## Architecture

```
BmsSerial (serial layer)
  └── query(code, data) → (frame_str, elapsed_s)
      Holds serial port open. Background thread reconnects every 2s on loss.
      One threading.Lock serialises all serial access.

Cache (two instances: meter_cache, signal_cache)
  └── get_or_fetch(fn) → dict
      Returns cached dict if age < CACHE_TTL_SEC, else calls fn() to refresh.
      Lock held during refresh: concurrent stale requests serialise, only one
      serial query fires.

HTTP endpoints (ThreadingHTTPServer)
  GET  /bms_metrics            → meter_cache → format_prometheus()
  GET  /bms_metrics.json       → meter_cache → JSON
  GET  /bms_signal.json        → signal_cache → JSON
  GET  /health.html            → serves health.html from same directory
  GET  /settings.html          → serves settings.html from same directory
  GET  /settings.json          → read all settings from BMS (CID2=47H)
  PUT  /settings.json          → write all settings to BMS (CID2=A1H)
  PATCH /settings.json         → partial update: read BMS → merge → write back
  GET  /settings/file.json     → read SETTINGS.xml from disk
  PUT  /settings/file.json     → write SETTINGS.xml to disk
  POST /settings/import        → parse uploaded SETTINGS.xml body → return JSON
  GET  /settings/bit-params.json → static flag name schema from XML (no BMS query)
```

Settings endpoints are **not cached** — each call hits the BMS or disk directly.
Settings writes are **not rate-limited** — the caller is responsible for not spamming.

## Key design decisions

- **Request-response only.** Seplos BMS v2 is a poll model — no streaming mode.
- **On-demand queries.** No background polling loop. The BMS is queried when an HTTP request arrives and the cache is stale.
- **CACHE_TTL_SEC = 1** is a freshness window, not a rate limiter.
- **Prometheus gets `bms_up 0` (HTTP 200)** when disconnected — matches exporter conventions.
- **Signal and meter are independent caches.** A signal request never piggybacks a meter query.
- **Settings have no cache.** Config reads/writes are always live; caching stale config would be dangerous.
- **Single-param write is not possible.** The BMS only supports full bulk read (47H) and full bulk write (A1H). PATCH does read-merge-write: one extra RS485 round-trip (~20–50 ms), negligible in practice. Command 49H exists in the protocol spec but is unimplemented and untested.
- **File I/O for settings is client-driven.** `POST /settings/import` accepts raw XML from the browser; the browser handles the OS file picker and download. The server only does parse/serialise.

## BMS serial protocol (Seplos v2)

- Baudrate 19200, 8N1
- Frame format: `~{VER}{ADDR}{CID1}{CID2}{LCHKSUM}{LENID}{INFO}{CHKSUM}\r`
- All bytes are ASCII hex characters
- `~` is the start marker, `\r` (0x0D) is the frame terminator
- `_read_frame()` drains until `~` then reads until `\r` via pyserial `read_until()`
- Error code is at `frame[6:8]`; `"00"` = success
- INFO data field is at `frame[12:-4]`

### Commands used

| Code | Data | Purpose |
|---|---|---|
| `42` | `00` | Meter data: cell voltages, temperatures, current, SOC, SOH, etc. → `MeterReply` |
| `44` | `00` | Signal data: per-cell alarm codes, protection flags, operating mode → `SignalReply` |
| `47` | `00` | Read all settings → `SeplosParams.from_msg_body()` |
| `A1` | body | Write all settings ← `SeplosParams.to_msg_body()` |

### MeterReply parsing note

`StreamReader` starts at offset 4 (skips `DATAFLAG` + `CMDTYPE` prefix in INFO).
After reading cells and temps, there is a 2-char remaining-field-count byte that must be skipped (`s.skip(2)`) before reading the remaining scalar fields.

### SignalReply cell/temp values

Integer codes per cell/sensor: 0 = normal, 1 = first-level warning, 2 = second-level warning/protection. Exposed in `bms_signal.json` as `cells[]` and `temps[]`.

### Signal flags

Decoded from `flag_bytes[]` using `SeplosProtocol` loaded from `16S_V20_ADDR_EN.xml`. Each flag is a named boolean. Uses `teleSignal_Group` section of the XML (last two `teleSignal_block` children: flags + mode map).

## SeplosProtocol — what it loads from 16S_V20_ADDR_EN.xml

`SeplosProtocol.from_file(path)` parses three sections:

| XML section | Stored as | Used for |
|---|---|---|
| `teleSignal_Group` | `signal_params`, `signal_modes` | Decoding `SignalReply` flag bytes and mode string |
| `int_para_Group` | `int_params` (list of `_IntParam`) | Settings encode/decode; 87 params, sorted by hex `ParaIndex` |
| `bit_para_Group` | `bit_params` (list of `_BitParam`) | Named flag schema for settings UI; 64 flags across 8 byte-groups |

### `_IntParam` fields

`name`, `unit_name`, `index` (int, from hex ParaIndex), `byte_num` (1 or 2), `scale` (float).

- `encode(value)` — human float → ASCII-hex wire bytes. Handles ℃→K offset and two's complement.
- `decode(encoded)` — wire bytes → human float. Reverse of above.
- `from_str(s)` — parse string from XML (int if scale==1, float otherwise).
- `fmt(value)` — format float for XML output with correct decimal places.

### `_BitParam` fields

`name`, `byte_index` (0–7), `bit_index` (0–7).

## SeplosParams — settings snapshot

Holds `numeric_params` (list indexed by `ParaIndex`), `bit_groups` (8 ints), `model_name`.

| Constructor | Source |
|---|---|
| `from_msg_body(protocol, body)` | BMS reply to 47H |
| `from_save_file(protocol, path)` | SETTINGS.xml on disk |
| `from_xml_string(protocol, xml_str)` | Raw XML string (uploaded from browser) |
| `from_json_dict(protocol, d)` | API JSON dict |

| Serialiser | Destination |
|---|---|
| `to_msg_body()` | Wire bytes for A1H write |
| `to_save_file(path)` | SETTINGS.xml on disk |
| `to_json_dict()` | API JSON response (includes `scale` per param) |

### Settings JSON format

```json
{
  "model_name": "1101-SP118",
  "params": [
    {"name": "Monomer high voltage alarm", "value": 3.5, "unit": "V", "index": 0, "scale": 0.001},
    ...
  ],
  "bit_groups": [255, 191, 255, 255, 255, 255, 255, 255],
  "source": "bms",
  "timestamp": 1234567890.0
}
```

PATCH body: `{"params": {"Monomer high voltage alarm": 3.55}, "bit_groups": {"0": 255}}`

## Files

| File | Role |
|---|---|
| `seplos_monitor.py` | Main script — do not split into modules without good reason |
| `health.html` | Live monitor dashboard — must be in same directory as .py |
| `settings.html` | BMS settings editor — must be in same directory as .py |
| `16S_V20_ADDR_EN.xml` | Protocol XML — `PROTOCOL_FILE` config; drives settings schema |
| `SETTINGS.xml` | Default settings file — `SETTINGS_FILE` config; read/written by server |
| `seplos.py` | Original one-shot CLI tool — kept for reference, not used by monitor |

## Config block (top of seplos_monitor.py)

```python
SERIAL_DEVICE   = '/dev/ttyUSB0'
BMS_ADDRESS     = '00'
PROTOCOL_FILE   = '16S_V20_ADDR_EN.xml'
HTTP_PORT       = 9100
CACHE_TTL_SEC   = 3
SETTINGS_FILE   = 'SETTINGS.xml'
```

## Common modification patterns

**Change serial device (macOS):** set `SERIAL_DEVICE = '/dev/tty.usbserial-XXXX'`

**Add a new metric:** add field to `MeterReply`, parse in `from_reply()`, include in `fetch_meter()` dict, add `gauge()` call in `format_prometheus()`.

**Add a new endpoint:** add branch in `Handler.do_GET()` (or `do_PUT`/`do_POST`/`do_PATCH`), add fetch function if needed.

**Change dashboard refresh rate:** edit `REFRESH_MS` constant at top of `<script>` in `health.html`.

**Change cell colour thresholds:** edit `CELL_THRESHOLDS` array in `health.html`. Must be sorted descending by `min`.

**Add a new settings field to the UI:** it comes automatically from the XML — no code change needed as long as `16S_V20_ADDR_EN.xml` has the entry in `int_para_Group`.

## Known quirks

- `MeterReply` drops the `_extra` field from `seplos.py` (Pydantic anti-pattern). Stream position advanced with `s.skip(2)` instead.
- If `PROTOCOL_FILE` is not found, `/bms_signal.json` still works but returns raw `flag_bytes` and numeric `mode`. Settings endpoints return 503.
- `ThreadingHTTPServer` used so Prometheus and browser can hit concurrently. Serial lock inside `BmsSerial` ensures only one RS485 query at a time.
- `SeplosParams.to_msg_body()` groups params into 2-byte then 1-byte chunks, matching the BMS wire format. Order within each group must match `int_para_Group` order in the XML.
- `_IntParam.fmt()` uses `math.log(scale, 0.1)` to determine decimal places. `scale=1` is handled separately (returns integer string).
- Settings inputs use `step=scale` so browser up/down arrows increment by the parameter's minimum meaningful unit. Values are normalised (comma→dot) before `parseFloat` to handle locale decimal separators.
