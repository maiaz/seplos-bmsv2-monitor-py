#!./venv/bin/python3
"""
seplos_monitor.py — Seplos BMS v2 Prometheus exporter + HTTP monitor

Endpoints:
  GET /bms_metrics      Prometheus text format (meter data)
  GET /bms_metrics.json JSON meter data
  GET /bms_signal.json  JSON signal data (flags, mode, per-cell alarm codes)
  GET /health.html      Live dashboard (served from health.html in same directory)
"""

# ─── CONFIG ───────────────────────────────────────────────────────────────────
SERIAL_DEVICE   = '/dev/cu.usbserial-A9BVU4TB'       # macOS: /dev/tty.usbserial-* or /dev/tty.SLAB_USBtoUART
BMS_ADDRESS     = '00'                 # BMS unit address (hex string)
PROTOCOL_FILE   = '16S_V20_ADDR_EN.xml'  # Seplos protocol XML with English names
HTTP_PORT       = 9100
CACHE_TTL_SEC   = 3                    # seconds before re-querying BMS (freshness window)
SETTINGS_FILE   = 'SETTINGS.xml'      # default settings file (relative to this script)
# ──────────────────────────────────────────────────────────────────────────────

import json
import math
import serial
import sys
import threading
import time
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from pydantic import BaseModel


def log(msg, *args):
    ts = time.strftime('%H:%M:%S')
    text = msg % args if args else msg
    print(f'[{ts}] {text}', file=sys.stderr, flush=True)


# ─── PROTOCOL HELPERS ─────────────────────────────────────────────────────────

def fmt_cs(base, l):
    return "{{0:0{0}X}}".format(l).format(-base % (16 ** l))

def len_cs(nlen):
    mid = nlen % 16 + (nlen // 16) % 16 + (nlen // 16**2) % 16
    return "{0:X}".format((-mid + 16) % 16)

def build_cmd(code, data, addr='00'):
    l = len(data)
    cmd = f"20{addr}46{code}{len_cs(l)}{l:03X}{data}"
    csum = sum(ord(c) for c in cmd)
    return f"{cmd}{fmt_cs(csum, 4)}"


# ─── STREAM READER ────────────────────────────────────────────────────────────

class StreamReader:
    def __init__(self, buffer, offset=0):
        self._buffer = buffer
        self._offset = offset

    def read(self, n):
        res = self._buffer[self._offset:self._offset + n]
        self._offset += n
        return res

    def skip(self, n):
        self._offset += n

    def read_hex(self, n):
        return int(self.read(n), 16)

    def remainder(self):
        return self._buffer[self._offset:]

    def remaining(self):
        return len(self._buffer) - self._offset


# ─── DATA MODELS ──────────────────────────────────────────────────────────────

class MeterReply(BaseModel):
    ncells: int
    cell_mv: list[int]
    ntemps: int
    temp_c: list[float]
    charge_discharge_a: float
    total_voltage_v: float
    residual_capacity_ah: float
    batt_capacity_ah: float
    soc_percent: float
    rated_capacity_ah: float
    ncycles: int
    soh_percent: float
    port_voltage_v: float

    @classmethod
    def from_reply(cls, data):
        s = StreamReader(data, 4)  # skip 4-char INFO header (DATAFLAG+CMDTYPE)
        ncells = s.read_hex(2)
        cell_mv = [s.read_hex(4) for _ in range(ncells)]
        ntemps = s.read_hex(2)
        temp_c = [(s.read_hex(4) - 2731) / 10 for _ in range(ntemps)]
        sign_map = lambda v: v if v < 2**15 else v - 2**16
        charge_discharge_a = sign_map(s.read_hex(4)) / 100
        total_voltage_v    = s.read_hex(4) / 100
        residual_cap_ah    = s.read_hex(4) / 100
        s.skip(2)  # remaining-field count byte; advance stream, value not needed
        return cls(
            ncells=ncells,
            cell_mv=cell_mv,
            ntemps=ntemps,
            temp_c=temp_c,
            charge_discharge_a=charge_discharge_a,
            total_voltage_v=total_voltage_v,
            residual_capacity_ah=residual_cap_ah,
            batt_capacity_ah=s.read_hex(4) / 100,
            soc_percent=s.read_hex(4) / 10,
            rated_capacity_ah=s.read_hex(4) / 100,
            ncycles=s.read_hex(4),
            soh_percent=s.read_hex(4) / 10,
            port_voltage_v=s.read_hex(4) / 100,
        )


class SignalReply(BaseModel):
    cells: list[int]
    temps: list[int]
    current: int
    total_voltage: int
    flag_bytes: list[int]
    mode: int

    @classmethod
    def from_reply(cls, data):
        s = StreamReader(data, 4)
        ncells = s.read_hex(2)
        cells = [s.read_hex(2) for _ in range(ncells)]
        ntemps = s.read_hex(2)
        temps = [s.read_hex(2) for _ in range(ntemps)]
        current = s.read_hex(2)
        total_voltage = s.read_hex(2)
        nflag_bytes = s.read_hex(2) - 1  # ByteNumAdjust: subtract 1
        flag_bytes = [s.read_hex(2) for _ in range(nflag_bytes)]
        mode = s.read_hex(2)
        return cls(
            cells=cells, temps=temps, current=current,
            total_voltage=total_voltage, flag_bytes=flag_bytes, mode=mode,
        )


# ─── PROTOCOL (signal flags, mode names, and settings params from XML) ────────

class SeplosProtocol:

    class _SignalParam:
        def __init__(self, name, typ, byte_index, bit_index):
            self.name = name
            self.typ = typ
            self.byte_index = int(byte_index)
            self.bit_index = int(bit_index)

    class _BitParam:
        """One named configuration flag — maps to a specific bit in a byte group."""
        def __init__(self, name, byte_index, bit_index):
            self.name       = name
            self.byte_index = int(byte_index)
            self.bit_index  = int(bit_index)

    class _IntParam:
        """One configurable BMS parameter — knows how to encode/decode its wire format."""
        def __init__(self, name, unit_name, index, byte_num, scale):
            self.name = name
            self.unit_name = unit_name  # e.g. 'V', 'A', '℃'
            self.index = index          # hex ParaIndex from XML, used as list position
            self.byte_num = byte_num    # 1 or 2 wire bytes
            self.scale = scale          # e.g. 0.001 → stored as millivolts

        def encode(self, value: float) -> str:
            """Human value → ASCII-hex wire bytes (uppercase)."""
            if self.unit_name == '℃':
                value += 273.1          # Celsius → 0.1 K offset
            scaled = int(value / self.scale)
            if self.byte_num == 2 and scaled < 0:
                scaled += 2 ** (8 * self.byte_num)   # two's complement
            return f'{scaled:0{self.byte_num * 2}X}'

        def decode(self, encoded: str) -> float:
            """ASCII-hex wire bytes → human value."""
            decoded = int(encoded, 16)
            if self.unit_name == '℃':
                decoded -= 2731
            if self.byte_num == 2 and decoded >= 2 ** (8 * self.byte_num - 1):
                decoded -= 2 ** (8 * self.byte_num)  # two's complement
            return decoded * self.scale

        def from_str(self, svalue: str) -> float:
            """Parse a string value from XML/JSON (respects integer vs float scale)."""
            return int(svalue) if self.scale == 1 else float(svalue)

        def fmt(self, value: float) -> str:
            """Format value with the right number of decimal places for XML output."""
            digits = max(0, round(math.log(self.scale, 0.1))) if self.scale < 1 else 0
            return f'{value:.{digits}f}'

    def __init__(self, signal_params, signal_modes, int_params=None, bit_params=None):
        self.signal_params = signal_params    # list[_SignalParam]
        self.signal_modes  = signal_modes     # dict[int, str]
        self.int_params    = int_params or [] # list[_IntParam], sorted by index
        self.bit_params    = bit_params or [] # list[_BitParam], config flags from bit_para_Group

    def get_int_param(self, name=None, idx=None) -> '_IntParam':
        """Look up a parameter by name and/or numeric index. Raises if not unique."""
        matches = [p for p in self.int_params
                   if (name is None or p.name == name)
                   and (idx is None or p.index == idx)]
        if len(matches) != 1:
            raise ValueError(
                f'No unique int_param matching name={name!r} idx={idx} '
                f'(found {len(matches)})'
            )
        return matches[0]

    @classmethod
    def from_file(cls, path):
        tree = ET.parse(path)
        root = tree.getroot()

        # ── signal flags ──────────────────────────────────────────────────────
        sig_group = root.find('teleSignal_Group')
        blocks = sig_group.findall('teleSignal_block')

        signal_params = []
        for sig in blocks[-2].findall('teleSignal'):
            signal_params.append(cls._SignalParam(
                name=sig.findtext('Name'),
                typ=sig.findtext('Type'),
                byte_index=sig.findtext('ByteIndex'),
                bit_index=sig.findtext('BitIndex'),
            ))

        signal_modes = {}
        for m in blocks[-1].findall('modeText'):
            signal_modes[int(m.findtext('value'), 16)] = m.findtext('text')

        # ── configurable parameters (settings) ────────────────────────────────
        int_params = []
        int_group = root.find('int_para_Group')
        if int_group is not None:
            for ip in int_group.findall('int_para'):
                int_params.append(cls._IntParam(
                    name=ip.findtext('Name'),
                    unit_name=ip.findtext('UnitName'),
                    index=int(ip.findtext('ParaIndex'), 16),  # hex index e.g. 'A'→10
                    byte_num=int(ip.findtext('ByteNum')),
                    scale=float(ip.findtext('Scale')),
                ))
            int_params.sort(key=lambda p: p.index)

        # ── protection flag bit names (settings) ──────────────────────────────
        bit_params = []
        bit_group = root.find('bit_para_Group')
        if bit_group is not None:
            for bp in bit_group.findall('bit_para'):
                bit_params.append(cls._BitParam(
                    name=bp.findtext('Name').strip(),
                    byte_index=bp.findtext('ByteIndex'),
                    bit_index=bp.findtext('BitIndex'),
                ))

        return cls(signal_params, signal_modes, int_params, bit_params)

    def decode(self, signal: SignalReply) -> dict:
        flags = {}
        for sp in self.signal_params:
            if sp.byte_index < len(signal.flag_bytes):
                flags[sp.name] = bool(
                    (signal.flag_bytes[sp.byte_index] >> sp.bit_index) & 1
                )
        return {
            'cells':         signal.cells,
            'temps':         signal.temps,
            'current':       signal.current,
            'total_voltage': signal.total_voltage,
            'flags':         flags,
            'mode':          self.signal_modes.get(signal.mode, f'unknown({signal.mode})'),
        }


# ─── SETTINGS PARAMS ──────────────────────────────────────────────────────────

def _str_decode(s: str) -> str:
    """ASCII-hex string → Python str (e.g. model name on wire)."""
    return ''.join(chr(int(s[i*2:i*2+2], 16)) for i in range(len(s) // 2))

def _str_encode(s: str) -> str:
    """Python str → ASCII-hex string."""
    return ''.join(f'{ord(c):02X}' for c in s)


class SeplosParams:
    """
    Full BMS configuration snapshot: numeric params + bit groups + model name.

    Can be constructed from:
      • from_msg_body()   — BMS reply to CID2=47H (read settings)
      • from_save_file()  — SETTINGS.xml on disk
      • from_json_dict()  — API JSON (for write/merge operations)

    Can be serialised to:
      • to_msg_body()     — wire bytes for CID2=A1H (write settings)
      • to_save_file()    — SETTINGS.xml on disk
      • to_json_dict()    — API JSON response
    """

    def __init__(self, protocol: SeplosProtocol, numeric_params: list,
                 bit_groups: list, model_name: str):
        self.protocol       = protocol
        self.numeric_params = numeric_params  # list[float|None], indexed by ParaIndex
        self.bit_groups     = bit_groups      # list[int]
        self.model_name     = model_name

    # ── from BMS reply ────────────────────────────────────────────────────────

    @classmethod
    def from_msg_body(cls, protocol: SeplosProtocol, body: str) -> 'SeplosParams':
        """Parse the INFO data field from a 47H response."""
        sr = StreamReader(body, 2)  # skip DataFlag byte

        # 2-byte params (high resolution: voltages, temps, etc.)
        n2 = sr.read_hex(2)
        numeric_params: list = [
            protocol.get_int_param(idx=i).decode(sr.read(4))
            for i in range(n2)
        ]
        # 1-byte params (lower resolution: %, counts, etc.)
        base = len(numeric_params)
        n1 = sr.read_hex(2)
        numeric_params.extend([
            protocol.get_int_param(idx=base + i).decode(sr.read(2))
            for i in range(n1)
        ])
        # Bit flag groups
        nbit = sr.read_hex(2)
        bit_groups = [sr.read_hex(2) for _ in range(nbit)]
        # Model name (remaining hex-encoded ASCII)
        model_name = _str_decode(sr.remainder())

        return cls(protocol, numeric_params, bit_groups, model_name)

    # ── from XML file ─────────────────────────────────────────────────────────

    @classmethod
    def from_save_file(cls, protocol: SeplosProtocol, path: str) -> 'SeplosParams':
        """Parse a SETTINGS.xml file."""
        tree = ET.parse(path)
        root = tree.getroot()

        n_params = len(protocol.int_params)
        numeric_params: list = [None] * n_params

        for param in root.findall('parameter'):
            name  = param.findtext('Name')
            value = param.findtext('Value')
            try:
                p = protocol.get_int_param(name=name)
                numeric_params[p.index] = p.from_str(value)
            except ValueError:
                log('WARNING: settings file contains unknown param %r — skipping', name)

        bit_groups = [
            int(bg.findtext('Value'), 16)
            for bg in root.findall('param_bit_group')
        ]
        model_name = root.findtext('modualName') or ''

        return cls(protocol, numeric_params, bit_groups, model_name)

    # ── from XML string (uploaded from client) ───────────────────────────────

    @classmethod
    def from_xml_string(cls, protocol: SeplosProtocol, xml_str: str) -> 'SeplosParams':
        """Parse a SETTINGS.xml uploaded as a raw string (no temp file needed)."""
        root = ET.fromstring(xml_str)

        n_params = len(protocol.int_params)
        numeric_params: list = [None] * n_params

        for param in root.findall('parameter'):
            name  = param.findtext('Name')
            value = param.findtext('Value')
            try:
                p = protocol.get_int_param(name=name)
                numeric_params[p.index] = p.from_str(value)
            except ValueError:
                log('WARNING: imported param %r unknown — skipping', name)

        bit_groups = [
            int(bg.findtext('Value'), 16)
            for bg in root.findall('param_bit_group')
        ]
        model_name = root.findtext('modualName') or ''

        return cls(protocol, numeric_params, bit_groups, model_name)

    # ── from API JSON ─────────────────────────────────────────────────────────

    @classmethod
    def from_json_dict(cls, protocol: SeplosProtocol, d: dict) -> 'SeplosParams':
        """Reconstruct from a JSON dict (as produced by to_json_dict)."""
        n_params = len(protocol.int_params)
        numeric_params: list = [None] * n_params

        for item in d.get('params', []):
            try:
                p = protocol.get_int_param(name=item['name'])
                numeric_params[p.index] = float(item['value'])
            except (ValueError, KeyError):
                pass

        bit_groups = [int(v) for v in d.get('bit_groups', [])]
        model_name = d.get('model_name', '')

        return cls(protocol, numeric_params, bit_groups, model_name)

    # ── to BMS wire format ────────────────────────────────────────────────────

    def to_msg_body(self) -> str:
        """Encode for CID2=A1H (write all settings to BMS)."""
        chunks_2b, chunks_1b = [], []
        for i, value in enumerate(self.numeric_params):
            if value is None:
                raise ValueError(f'Parameter at index {i} has no value')
            p = self.protocol.get_int_param(idx=i)
            chunk = p.encode(value)
            (chunks_2b if p.byte_num == 2 else chunks_1b).append(chunk)

        def le(items):
            return f'{len(items):02X}{"".join(items)}'

        return (
            '00'
            + le(chunks_2b)
            + le(chunks_1b)
            + le([f'{v:02X}' for v in self.bit_groups])
            + _str_encode(self.model_name)
        )

    # ── to XML file ───────────────────────────────────────────────────────────

    def to_save_file(self, path: str) -> None:
        """Write a SETTINGS.xml file."""
        root = ET.Element('paraGroup')
        ET.SubElement(root, 'filetype').text  = 'Parameter'
        ET.SubElement(root, 'modualName').text = self.model_name

        for p in self.protocol.int_params:
            value = self.numeric_params[p.index]
            param_el = ET.SubElement(root, 'parameter')
            ET.SubElement(param_el, 'Name').text  = p.name
            ET.SubElement(param_el, 'Value').text = p.fmt(value)
            ET.SubElement(param_el, 'Unit').text  = p.unit_name

        for i, v in enumerate(self.bit_groups):
            bg_el = ET.SubElement(root, 'param_bit_group')
            ET.SubElement(bg_el, 'Name').text  = f'BitGroup{i}'
            ET.SubElement(bg_el, 'Value').text = f'{v:02X}'

        ET.indent(root)
        with open(path, 'w', encoding='utf-8') as f:
            f.write('<?xml version="1.0" encoding="utf-8"?>\n')
            f.write(ET.tostring(root, encoding='unicode'))

    # ── to API JSON ───────────────────────────────────────────────────────────

    def to_json_dict(self) -> dict:
        """Serialise to a JSON-friendly dict for API responses."""
        return {
            'model_name': self.model_name,
            'params': [
                {
                    'name':  p.name,
                    'value': self.numeric_params[p.index],
                    'unit':  p.unit_name,
                    'index': p.index,
                    'scale': p.scale,
                }
                for p in self.protocol.int_params
            ],
            'bit_groups': self.bit_groups,
        }


# ─── SERIAL LAYER ─────────────────────────────────────────────────────────────

def _read_frame(ser):
    """
    Drain bytes until '~' start marker, then read until '\\r' terminator.
    Returns the frame string (between ~ and \\r, exclusive).
    Raises TimeoutError if BMS does not respond within the serial timeout.
    """
    # Drain until start marker
    while True:
        c = ser.read(1)
        if not c:
            raise TimeoutError("No response from BMS — timed out waiting for '~'")
        if c == b'~':
            break
        log("discarding pre-frame byte: %r", c)

    # Read until \r terminator (safe: frame is ASCII hex, \r never appears in data)
    frame_bytes = ser.read_until(b'\r')
    if not frame_bytes.endswith(b'\r'):
        raise TimeoutError(
            f"BMS frame truncated — no \\r received (got {len(frame_bytes)} bytes)"
        )
    return frame_bytes[:-1].decode('ascii')


class BmsSerial:
    """Manages the RS485 serial connection with automatic reconnection."""

    def __init__(self):
        self._ser = None
        self._lock = threading.Lock()
        self.connected = False
        t = threading.Thread(target=self._reconnect_loop, daemon=True)
        t.start()

    def _open(self):
        if self._ser:
            try:
                self._ser.close()
            except Exception:
                pass
        self._ser = serial.Serial(
            port=SERIAL_DEVICE,
            baudrate=19200,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=2,
        )
        self.connected = True
        log("serial connected: %s", SERIAL_DEVICE)

    def _reconnect_loop(self):
        """Background thread: retry open() every 2 s whenever disconnected."""
        while True:
            if not self.connected:
                try:
                    with self._lock:
                        self._open()
                except Exception as e:
                    log("reconnect failed: %s", e)
                    time.sleep(2)
            else:
                time.sleep(1)

    def query(self, code, data):
        """
        Send a BMS command and return (frame_str, elapsed_seconds).
        Thread-safe. Marks disconnected on any serial error.
        """
        with self._lock:
            if not self.connected:
                raise ConnectionError("BMS not connected")
            cmd = build_cmd(code=code, data=data, addr=BMS_ADDRESS)
            try:
                self._ser.reset_input_buffer()
                t0 = time.monotonic()
                self._ser.write(f'~{cmd}\r'.encode('ascii'))
                frame = _read_frame(self._ser)
                elapsed = time.monotonic() - t0
                return frame, elapsed
            except Exception as e:
                self.connected = False
                log("serial error: %s", e)
                raise


# ─── CACHE ────────────────────────────────────────────────────────────────────

class Cache:
    """
    Freshness-window cache. Returns cached data if younger than CACHE_TTL_SEC,
    otherwise calls fetch_fn() to refresh. Thread-safe: concurrent stale requests
    serialize through the lock — only one serial query fires, the rest get the result.
    """

    def __init__(self):
        self._data = None
        self._ts = 0.0
        self._lock = threading.Lock()

    def get_or_fetch(self, fetch_fn):
        with self._lock:
            age = time.monotonic() - self._ts
            if self._data is not None and age < CACHE_TTL_SEC:
                return self._data
            result = fetch_fn()       # may raise; cache not updated if it does
            self._data = result
            self._ts = time.monotonic()
            return result


# ─── FETCH FUNCTIONS ──────────────────────────────────────────────────────────

# BMS CID2 return codes (from Seplos MODBUS-ASCII protocol spec, Table 5)
_BMS_RTN_CODES = {
    '00': 'Normal',
    '01': 'VER abnormal',
    '02': 'CHKSUM abnormal',
    '03': 'LCHKSUM abnormal',
    '04': 'Invalid CID2 code',
    '05': 'Invalid command',
    '06': 'Invalid data',
    '07': 'No data (historical record empty)',
    'E1': 'Invalid CID1 code',
    'E2': 'Command execution failed',
    'E3': 'Equipment failure',
    'E4': 'Invalid permission',
}

def _extract_data(frame):
    """Validate BMS response frame and return the INFO data field."""
    error_code = frame[6:8].upper()
    if error_code != '00':
        desc = _BMS_RTN_CODES.get(error_code, 'Unknown error')
        raise ValueError(f"BMS error {error_code}: {desc}")
    return frame[12:-4]


def fetch_meter(bms: BmsSerial) -> dict:
    frame, elapsed = bms.query('42', '00')
    meter = MeterReply.from_reply(_extract_data(frame))
    return {
        'connected':          True,
        'cells_mv':           meter.cell_mv,
        'temps_c':            meter.temp_c,
        'current_a':          meter.charge_discharge_a,
        'total_voltage_v':    meter.total_voltage_v,
        'soc_percent':        meter.soc_percent,
        'soh_percent':        meter.soh_percent,
        'residual_capacity_ah': meter.residual_capacity_ah,
        'battery_capacity_ah':  meter.batt_capacity_ah,
        'rated_capacity_ah':    meter.rated_capacity_ah,
        'cycle_count':        meter.ncycles,
        'port_voltage_v':     meter.port_voltage_v,
        'rs485_poll_seconds': round(elapsed, 4),
        'timestamp':          time.time(),
    }


def fetch_signal(bms: BmsSerial, protocol) -> dict:
    frame, elapsed = bms.query('44', '00')
    signal = SignalReply.from_reply(_extract_data(frame))
    if protocol:
        decoded = protocol.decode(signal)
    else:
        # protocol file not loaded — return raw bytes and numeric mode
        decoded = {
            'cells':         signal.cells,
            'temps':         signal.temps,
            'current':       signal.current,
            'total_voltage': signal.total_voltage,
            'flag_bytes':    signal.flag_bytes,
            'mode':          signal.mode,
        }
    decoded['connected']          = True
    decoded['rs485_poll_seconds'] = round(elapsed, 4)
    decoded['timestamp']          = time.time()
    return decoded


# ─── SETTINGS FETCH / WRITE ───────────────────────────────────────────────────

def fetch_settings_from_bms(bms: 'BmsSerial', protocol: SeplosProtocol) -> dict:
    """Read all settings from BMS (CID2=47H). Returns JSON-serialisable dict."""
    frame, _ = bms.query('47', '00')
    data = _extract_data(frame)
    params = SeplosParams.from_msg_body(protocol, data)
    result = params.to_json_dict()
    result['source']    = 'bms'
    result['timestamp'] = time.time()
    return result


def write_settings_to_bms(bms: 'BmsSerial', protocol: SeplosProtocol,
                           settings: dict) -> dict:
    """Write full settings to BMS (CID2=A1H). Returns {"elapsed_ms": n} on success."""
    params = SeplosParams.from_json_dict(protocol, settings)
    body = params.to_msg_body()
    frame, elapsed = bms.query('A1', body)
    reply_data = _extract_data(frame)
    result = {'elapsed_ms': round(elapsed * 1000)}
    if reply_data:
        warning = f'Unexpected reply data ({len(reply_data)} chars): {reply_data}'
        log('WARNING: A1H %s', warning)
        result['warning'] = warning
    return result


def read_settings_file(protocol: SeplosProtocol) -> dict:
    """Read SETTINGS.xml from disk. Returns JSON-serialisable dict."""
    path = Path(__file__).parent / SETTINGS_FILE
    params = SeplosParams.from_save_file(protocol, str(path))
    result = params.to_json_dict()
    result['source']    = 'file'
    result['timestamp'] = time.time()
    return result


def write_settings_file(protocol: SeplosProtocol, settings: dict) -> None:
    """Save settings dict to SETTINGS.xml on disk."""
    path = Path(__file__).parent / SETTINGS_FILE
    params = SeplosParams.from_json_dict(protocol, settings)
    params.to_save_file(str(path))


# ─── PROMETHEUS FORMATTER ─────────────────────────────────────────────────────

def format_prometheus(meter: dict) -> str:
    out = []

    def gauge(name, helptext, value, label_str=''):
        lpart = f'{{{label_str}}}' if label_str else ''
        out.append(f'# HELP {name} {helptext}')
        out.append(f'# TYPE {name} gauge')
        out.append(f'{name}{lpart} {value}')

    def gauge_series(name, helptext, items):
        """items: list of (label_str, value)"""
        out.append(f'# HELP {name} {helptext}')
        out.append(f'# TYPE {name} gauge')
        for label_str, value in items:
            out.append(f'{name}{{{label_str}}} {value}')

    gauge('bms_up', 'BMS connection status (1=connected 0=disconnected)', 1)
    gauge('bms_rs485_poll_seconds', 'RS485 round-trip latency in seconds',
          meter['rs485_poll_seconds'])

    gauge_series('bms_cell_voltage_mv', 'Cell voltage in millivolts',
                 [(f'cell="{i+1}"', mv) for i, mv in enumerate(meter['cells_mv'])])

    gauge_series('bms_temperature_celsius', 'Temperature sensor reading in Celsius',
                 [(f'sensor="{i+1}"', f'{t:.1f}') for i, t in enumerate(meter['temps_c'])])

    gauge('bms_current_amperes',
          'Pack current in amperes (positive=charging negative=discharging)',
          f"{meter['current_a']:.2f}")
    gauge('bms_total_voltage_volts', 'Total pack voltage in volts',
          f"{meter['total_voltage_v']:.2f}")
    gauge('bms_port_voltage_volts', 'Port voltage in volts',
          f"{meter['port_voltage_v']:.2f}")
    gauge('bms_soc_percent', 'State of charge in percent',
          f"{meter['soc_percent']:.1f}")
    gauge('bms_soh_percent', 'State of health in percent',
          f"{meter['soh_percent']:.1f}")
    gauge('bms_residual_capacity_ah', 'Remaining capacity in Ah',
          f"{meter['residual_capacity_ah']:.2f}")
    gauge('bms_battery_capacity_ah', 'Battery capacity in Ah',
          f"{meter['battery_capacity_ah']:.2f}")

    out.append('# HELP bms_cycle_count Total charge/discharge cycles')
    out.append('# TYPE bms_cycle_count counter')
    out.append(f"bms_cycle_count {meter['cycle_count']}")

    return '\n'.join(out) + '\n'


def format_prometheus_down() -> str:
    return '# HELP bms_up BMS connection status (1=connected 0=disconnected)\n# TYPE bms_up gauge\nbms_up 0\n'


# ─── HTTP HANDLER ─────────────────────────────────────────────────────────────

# Global state — set in main()
_bms: BmsSerial = None
_protocol = None
_meter_cache: Cache = None
_signal_cache: Cache = None


class Handler(BaseHTTPRequestHandler):

    def do_GET(self):
        path = self.path.split('?')[0]  # strip query string if any
        if path == '/bms_metrics':
            self._serve_prometheus()
        elif path == '/bms_metrics.json':
            self._serve_json(_meter_cache, lambda: fetch_meter(_bms))
        elif path == '/bms_signal.json':
            self._serve_json(_signal_cache, lambda: fetch_signal(_bms, _protocol))
        elif path == '/health.html' or path == '/':
            self._serve_file('health.html', 'text/html; charset=utf-8')
        elif path == '/settings.html':
            self._serve_file('settings.html', 'text/html; charset=utf-8')
        elif path == '/settings.json':
            self._handle_settings_read_bms()
        elif path == '/settings/file.json':
            self._handle_settings_read_file()
        elif path == '/settings/bit-params.json':
            self._handle_bit_params_schema()
        else:
            self.send_error(404)

    def do_PUT(self):
        path = self.path.split('?')[0]
        if path == '/settings.json':
            self._handle_settings_write_bms()
        elif path == '/settings/file.json':
            self._handle_settings_write_file()
        else:
            self.send_error(404)

    def do_POST(self):
        path = self.path.split('?')[0]
        if path == '/settings/import':
            self._handle_settings_import()
        else:
            self.send_error(404)

    def do_PATCH(self):
        path = self.path.split('?')[0]
        if path == '/settings.json':
            self._handle_settings_patch_bms()
        else:
            self.send_error(404)

    def _serve_prometheus(self):
        try:
            data = _meter_cache.get_or_fetch(lambda: fetch_meter(_bms))
            body = format_prometheus(data).encode('utf-8')
            self._respond(200, 'text/plain; version=0.0.4; charset=utf-8', body)
        except Exception as e:
            log("meter fetch error: %s", e)
            body = format_prometheus_down().encode('utf-8')
            self._respond(200, 'text/plain; version=0.0.4; charset=utf-8', body)

    def _serve_json(self, cache, fetch_fn):
        try:
            data = cache.get_or_fetch(fetch_fn)
            body = json.dumps(data).encode('utf-8')
            self._respond(200, 'application/json', body)
        except Exception as e:
            log("fetch error: %s", e)
            err = json.dumps({'connected': False, 'error': str(e)}).encode('utf-8')
            self._respond(503, 'application/json', err)

    def _serve_file(self, filename, content_type):
        path = Path(__file__).parent / filename
        try:
            body = path.read_bytes()
            self._respond(200, content_type, body)
        except FileNotFoundError:
            self.send_error(404, f'{filename} not found next to seplos_monitor.py')

    def _respond(self, code, content_type, body: bytes):
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-cache')
        self.end_headers()
        self.wfile.write(body)

    # ── settings handlers ─────────────────────────────────────────────────────

    def _check_protocol(self) -> bool:
        """Return True if protocol loaded with int_params; else send 503 and return False."""
        if _protocol is None or not _protocol.int_params:
            self._respond_json(503, {'error': 'Protocol file not loaded or has no int_params'})
            return False
        return True

    def _handle_settings_read_bms(self):
        if not self._check_protocol():
            return
        try:
            data = fetch_settings_from_bms(_bms, _protocol)
            self._respond_json(200, data)
        except Exception as e:
            log('settings BMS read error: %s', e)
            self._respond_json(503, {'error': str(e)})

    def _handle_settings_read_file(self):
        if not self._check_protocol():
            return
        try:
            data = read_settings_file(_protocol)
            self._respond_json(200, data)
        except Exception as e:
            log('settings file read error: %s', e)
            self._respond_json(404, {'error': str(e)})

    def _handle_settings_import(self):
        """POST /settings/import — parse a SETTINGS.xml uploaded from the client."""
        if not self._check_protocol():
            return
        try:
            length = int(self.headers.get('Content-Length', 0))
            xml_str = self.rfile.read(length).decode('utf-8')
            params = SeplosParams.from_xml_string(_protocol, xml_str)
            result = params.to_json_dict()
            result['source']    = 'file'
            result['timestamp'] = time.time()
            self._respond_json(200, result)
        except Exception as e:
            log('settings import error: %s', e)
            self._respond_json(500, {'error': str(e)})

    def _handle_bit_params_schema(self):
        """GET /settings/bit-params.json — static bit-flag name schema from XML."""
        if _protocol is None:
            self._respond_json(503, {'error': 'Protocol file not loaded'})
            return
        data = [
            {'byte_index': bp.byte_index, 'bit_index': bp.bit_index, 'name': bp.name}
            for bp in _protocol.bit_params
        ]
        self._respond_json(200, {'bit_params': data, 'num_bytes': 8})

    def _handle_settings_write_bms(self):
        """PUT /settings.json — write full settings to BMS."""
        if not self._check_protocol():
            return
        try:
            settings = self._read_json_body()
            result = write_settings_to_bms(_bms, _protocol, settings)
            self._respond_json(200, {'ok': True, **result})
        except Exception as e:
            log('settings BMS write error: %s', e)
            self._respond_json(500, {'error': str(e)})

    def _handle_settings_patch_bms(self):
        """PATCH /settings.json — partial update: read BMS → merge → write back."""
        if not self._check_protocol():
            return
        try:
            patch = self._read_json_body()
            # Read current state from BMS
            current = fetch_settings_from_bms(_bms, _protocol)
            # Merge numeric params by name
            patch_params = patch.get('params', {})
            if patch_params:
                for item in current['params']:
                    if item['name'] in patch_params:
                        item['value'] = float(patch_params[item['name']])
            # Merge bit_groups by index (keys may be strings in JSON)
            patch_bits = patch.get('bit_groups', {})
            if patch_bits:
                for idx_str, val in patch_bits.items():
                    current['bit_groups'][int(idx_str)] = int(val)
            # Write merged state back to BMS
            result = write_settings_to_bms(_bms, _protocol, current)
            self._respond_json(200, {'ok': True, **result})
        except Exception as e:
            log('settings BMS patch error: %s', e)
            self._respond_json(500, {'error': str(e)})

    def _handle_settings_write_file(self):
        """PUT /settings/file.json — save settings JSON to SETTINGS.xml."""
        if not self._check_protocol():
            return
        try:
            settings = self._read_json_body()
            write_settings_file(_protocol, settings)
            self._respond_json(200, {'ok': True})
        except Exception as e:
            log('settings file write error: %s', e)
            self._respond_json(500, {'error': str(e)})

    # ── shared helpers ────────────────────────────────────────────────────────

    def _read_json_body(self) -> dict:
        length = int(self.headers.get('Content-Length', 0))
        raw = self.rfile.read(length)
        return json.loads(raw.decode('utf-8'))

    def _respond_json(self, code: int, data: dict):
        body = json.dumps(data).encode('utf-8')
        self._respond(code, 'application/json', body)

    def log_message(self, fmt, *args):
        log(fmt, *args)


# ─── MAIN ─────────────────────────────────────────────────────────────────────

def main():
    global _bms, _protocol, _meter_cache, _signal_cache

    log("starting seplos_monitor (device=%s port=%d ttl=%ss)",
        SERIAL_DEVICE, HTTP_PORT, CACHE_TTL_SEC)

    # Load protocol file for signal flag names
    try:
        _protocol = SeplosProtocol.from_file(PROTOCOL_FILE)
        log("protocol loaded: %s", PROTOCOL_FILE)
    except FileNotFoundError:
        log("WARNING: protocol file not found: %s — signal flags will be raw bytes",
            PROTOCOL_FILE)
    except Exception as e:
        log("WARNING: failed to load protocol: %s", e)

    # Start serial manager (opens port, reconnects on loss)
    _bms = BmsSerial()
    _meter_cache  = Cache()
    _signal_cache = Cache()

    server = ThreadingHTTPServer(('', HTTP_PORT), Handler)
    log("listening on http://localhost:%d", HTTP_PORT)
    log("  /bms_metrics         — Prometheus scrape endpoint")
    log("  /bms_metrics.json    — meter data as JSON")
    log("  /bms_signal.json     — signal/flags as JSON")
    log("  /health.html         — live dashboard")
    log("  /settings.html       — BMS settings UI")
    log("  GET  /settings.json  — read settings from BMS (47H)")
    log("  PUT  /settings.json  — write all settings to BMS (A1H)")
    log("  PATCH /settings.json — partial update (read-merge-write)")
    log("  GET  /settings/file.json     — read %s", SETTINGS_FILE)
    log("  PUT  /settings/file.json     — save %s", SETTINGS_FILE)
    log("  GET  /settings/bit-params.json — flag names schema (static)")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("shutting down")
        server.shutdown()


if __name__ == '__main__':
    main()
