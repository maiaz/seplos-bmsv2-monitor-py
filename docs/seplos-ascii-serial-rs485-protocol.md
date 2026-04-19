
# Seplos 48V 100A BMS RS485 MODBUS-ASCII Protocol
# MODBUS-ASCII Communication Protocol  
**RS232 and RS485 Interface**


## CONTENT

- SEPLOS Technology ...................................................................................... 1  
- 1. Communication ......................................................................................... 1  
  - 1.1 Interface ............................................................................................. 1  
  - 1.2 Diagram .............................................................................................. 1  
  - 1.3 Data transmission ............................................................................... 1  
- 2. Data structure ......................................................................................... 2  
- 3. Data formats ............................................................................................ 6  
  - 3.1 Data transmission ............................................................................... 6  
  - 3.2 LENGTH .............................................................................................. 6  
  - 3.3 CHKSUM ............................................................................................. 7  
- 4. Communication ......................................................................................... 8  
  - 4.1 Telemetry ........................................................................................... 8  
  - 4.2 Telesignalization ............................................................................... 11  

---

## 1. Communication

EMU10XX series BMS, applying MODBUS ASCII mode as communication protocol, and creating information frame in accordance with YD/T1363.3 standards, communicate and monitor the battery pack FSU, PC or other controllers via RS232 or RS485.

### 1.1 Interface

With 1 start bit, eight data bits, 1 stop bit and no parity bit, EMU10XX series BMS applies asynchronous serial communication interface.

### 1.2 Diagram

(The diagram shows a daisy-chain RS485 bus:  
FSU/PC connected to multiple BMS modules (DIP address 1~15).  
120Ω 1/4W termination resistors at both ends of the bus.)

### 1.3 Data transmission

The communication between monitoring unit (SU) and monitoring module (SM) is point-to-multipoint master-slave communication. SU sends control message to SM through broadcast addresses. SM sends feedback information to SU. If SU doesn’t receive any feedback information from SM, the communication between them is failure.

---

## 2. Data structure

To enable precision data transmission between SU and SM, the data will be organized and managed in a certain format.

**Table 1 – List of data structure**

| Item     | SOI | VER | ADR | CID1 | CID2 | LENGTH | INFO     | CHKSUM | EOI |
|----------|-----|-----|-----|------|------|--------|----------|--------|-----|
| ASCII    | 1   | 2   | 2   | 2    | 2    | 4      | LENID    | 4      | 1   |

**Table 2 – Data structure reference**

| Item            | Reference                                      | Remark                  |
|-----------------|------------------------------------------------|-------------------------|
| Start bits      | Start bits SOI: The beginning of a frame       | SOI = 7EH (~)           |
| Version code high bit / low bit | Version code VER: Communication protocol version, two ASCII codes | V2.0 = 32H 30H          |
| Address code high bit / low bit | Address code ADR: address code recognizing, two ASCII codes | 00-15 available<br>Address 1 = 30H 31H |
| Device code high bit / low bit | Device code CID1: Device recognizing, two ASCII codes | Battery recognizing code = 34H 36H |
| Function code high bit / low bit | Function code CID2: The CMD code that SU send to SM, or the RTN code that SM send to SU, 2 ASCII codes | CMD refers to Table 4<br>RTN refers to Table 5 |
| Length code MSB / 3 / 2 / LSB | Length code: LENGTH<br>The byte length of INFO, including LENID and LCHKSUM, 4 ASCII codes | Refer to 3.2 |
| Data code       | Data code INFO:<br>Includes the command information (COMMAND INFO) that SU send to SM, the feedback information (RTNDATA INFO) that SM send back to SU<br>Consist of LENID and ASCII codes | — |
| Parity code MSB / 3 / 2 / LSB | Parity code CHKSUM:<br>Consist of 4 ASCII codes | Refer to 3.3 |
| Stop bits       | Stop bits EOI: the stop of a frame             | —                       |

**Table 3 – CID1: device code**

| Item | CID1: device code | Reference              |
|------|-------------------|------------------------|
| 1    | 46H               | LiFePO4 Battery BMS    |
| …    | …                 | …                      |

**Table 4 – CID2 command code**

| Item | CID2: command code | Reference                              |
|------|--------------------|----------------------------------------|
| 1    | 42H                | Obtain telemetry information           |
| 2    | 44H                | Obtain remote information              |
| 3    | 45H                | Remote command                         |
| 4    | 47H                | Obtain telemetry information           |
| 5    | 49H                | Set remote adjustment information      |
| 6    | 4FH                | To get communication protocol version  |
| 7    | 51H                | To obtain device details               |
| 8    | 4BH                | To obtain historical data              |
| 9    | 4DH                | To obtain time                         |
| 10   | 4EH                | synchronization time                   |
| 11   | A0H                | Production calibration                 |
| 12   | A1H                | Production settings                    |
| 13   | A2H                | Timed recording                        |

**Table 5 – CID2 FEEDBACK CODE**

| Item | CID2: feedback code | Reference                  |
|------|---------------------|----------------------------|
| 1    | 00H                 | Normal                     |
| 2    | 01H                 | VER Abnormal               |
| 3    | 02H                 | CHKSUM Abnormal            |
| 4    | 03H                 | LCHKSUM Abnormal           |
| 5    | 04H                 | Invalid CID2 code          |
| 6    | 05H                 | Invalid command            |
| 7    | 06H                 | Invalid data               |
| 8    | 07H                 | No data (Historical record)|
| 9    | E1H                 | Invalid CID1 code          |
| 10   | E2H                 | Command execution failed   |
| 11   | E3H                 | Equipment failure          |
| 12   | E4H                 | Invalid permission         |

---

## 3. Data formats

### 3.1 Data transmission

Except that SOI and EOI are interpreted in hexadecimal as hexadecimal transmission, the rest of the items are interpreted in hexadecimal and transmitted in hexadecimal-ASCII code. Each byte is represented by two ASCII codes.  
Example: When CID2 = 4BH, two bytes of 34H (ASCII code of ‘4’) and 42H (ASCII code of ‘B’) are transmitted.

### 3.2 LENGTH

**LCHKSUM (4 bits) + LENID (12 bits)**

- LENID = number of ASCII code bytes of INFO item. When LENID=0, INFO is empty. LENID is only 12 bits → maximum packet size ≤ 4095 bytes.  
- LCHKSUM calculation: Sum D11D10D9D8 + D7D6D5D4 + D3D2D1D0 → modulo 16 remainder → invert bits → add 1.

**Example**  
INFO = 18 ASCII bytes → LENID = 0000 0001 0010B  
Sum = 0011B → remainder 0011B → invert = 1100B → +1 = 1101B → LCHKSUM = 1101B  
LENGTH = 1101 0000 0001 0010B = D012H  
Transmitted as four ASCII codes (high byte first).

### 3.3 CHKSUM

Sum of all characters (except SOI, EOI and CHKSUM itself) according to their ASCII values → modulo 65536 → invert bits → add 1.  
Result transmitted as four ASCII codes (high byte first).

**Example**  
Frame “~1203400456ABCEFEFC72CR” → CHKSUM calculation yields FC72H → invert & +1 = FC73H (transmitted as high byte first).

---

## 4. Communication

### 4.1 Telemetry

#### 4.1.1 Telemetry command frame

CID2 = 42H  
INFO = 1 byte COMMAND_GROUP  
- 0x01 = first cell group  
- 0x02 = second cell group  
- …  
- 0xFF = battery pack (RS232 only; RS485 checks against DIP address)

**Table 7 – Example of telemetry command (VER=20H, CID1=46H)**

| Address | Telemetry command information frame (ASCII) |
|---------|---------------------------------------------|
| 00      | 7E3230303034363432453030323031464433350D    |
| 01      | 7E3230303134363432453030323031464433350D    |
| 12      | 7E3230304334363432453030323031464432330D    |
| …       | …                                           |

#### 4.1.2 Telemetering feedback frame

CID2 = 00H  
INFO = 75 bytes

**Table 8 – Telemetering feedback frame**

| Item | Content                              | Hexadecimal bytes |
|------|--------------------------------------|-------------------|
| 1    | DATA FLAG                            | 1                 |
| 2    | COMMAND GROUP                        | 1                 |
| 3    | Cell quantity M=16                   | 1                 |
| 4    | Voltage of cell 1 (mV) … Voltage of cell M (mV) | 2 × M            |
| 5    | Temperature sensing points N=6       | 1                 |
| 6    | Temperature of cell 1~4 (0.1℃), Ambient (0.1℃), Components (℃) | 2 × 6 |
| 7    | Charge and discharge current (0.01A) | 2                 |
| 8    | Pack voltage (0.01V)                 | 2                 |
| 9    | Remaining capacity (0.01Ah)          | 2                 |
| 10   | Customize info P=10                  | 1                 |
| 11   | Battery capacity (Ah)                | 2                 |
| 12   | SOC (1‰)                             | 2                 |
| 13   | Rated capacity (0.01Ah)              | 2                 |
| 14   | Cycle life                           | 2                 |
| 15   | SOH (1‰)                             | 2                 |
| 16   | Port voltage (0.01V)                 | 2                 |
| 17~20| Reserved                             | 2 × 4             |

**Table 9 – Data conversion method**

| Parameter       | Format / Unit                                 | Example / Formula |
|-----------------|-----------------------------------------------|-------------------|
| Temperature     | Unsigned integer (0.1K)                       | Actual = (value – 2731)/10 ℃ |
| Pack current    | Signed integer                                | Actual = value/100 A |
| Pack voltage    | Unsigned integer                              | Actual = value/100 V |
| Capacity        | Unsigned integer                              | Actual = value/100 Ah |

### 4.2 Telesignalization

#### 4.2.1 Telesignalization Command Frame

CID2 = 44H  
INFO = 1 byte COMMAND_GROUP (same rules as telemetry)

**Table 10 – Example of telesignalization command (VER=20H, CID1=46H)**

| Address | Command frame (ASCII) |
|---------|-----------------------|
| 00      | 7E3230303034363434453030323031464432450D |
| 01      | 7E3230303134363434453030323031464433350D |
| 12      | 7E3230304334363434453030323031464432310D |
| …       | …                     |

#### 4.2.2 Telesignalization feedback frame

CID2 = 00H  
INFO = 49 bytes

**Table 11 – Telesignalization feedback frame**

| Item | Reference                          | Hex bytes |
|------|------------------------------------|-----------|
| 1    | DATA FLAG                          | 1         |
| 2    | COMMAND GROUP                      | 1         |
| 3    | Cell quantity M=16                 | 1         |
| 4    | Warnings of cell 1 … cell M        | 1 × M     |
| 5    | Temperature sensing points         | 1         |
| 6    | Cell temperature warnings 1~4, Ambient, Component | 1 × 6 |
| 7    | Charging and discharging current warnings | 1 |
| 8    | Pack voltage warnings              | 1         |
| 9    | Customize warnings P=20            | 1         |
| 10   | Warning 1 … Warning 8, Power status, Equalization status 1~2, System status, Disconnection status 1~2, Reserved | 1 × 20 |

**Table 12 – Bytes warnings reference**

| Warning value | Reference                     |
|---------------|-------------------------------|
| 0x00          | Normal, no warnings           |
| 0x01          | Analog value trigger the lowest limits |
| 0x02          | Analog value trigger the highest limits |
| 0xF0          | Others                        |

**Table 13 – Bits warning reference** (1 = warning/active, 0 = normal/off)

**Warning 1**  
0: Voltage sensing failure  
1: Temperature sensing failure  
2: Current sensing failure  
3: Power switch failure  
4: Cell voltage difference sensing failure  
5: Charging switch failure  
6: Discharging switch failure  
7: Current limit switch failure  

**Warning 2**  
0: Cell over voltage warning  
1: Cell over voltage protection  
2: Cell low voltage warning  
3: Cell low voltage protection  
4: Pack over voltage warning  
5: Pack over voltage protection  
6: Pack low voltage warning  
7: Pack low voltage protection  

**Warning 3** (Cell temperature)  
0: Charging high temperature warning  
1: Charging high temperature protection  
2: Charging low temperature warning  
3: Charging low temperature protection  
4: Discharging high temperature warning  
5: Discharging high temperature protection  
6: Discharging low temperature warning  
7: Discharging low temperature protection  

**Warning 4**  
0-3: Ambient temperature warnings/protections  
4-5: Component temperature warnings/protections  
6: Heating  
7: Reserved  

**Warning 5**  
0: Charging over current warning  
1: Charging over current protection  
2: Discharging over current warning  
3: Discharging over current protection  
4: Transient over current protection  
5: Output short circuit protection  
6: Transient over current lock  
7: Output short circuit lock  

**Warning 6**  
0: Charging high voltage protection  
1: Intermittent power supplement waiting  
2: Remaining capacity warning  
3: Remaining capacity protection  
4: Cell low voltage forbidden charging  
5: Output reverse connection protection  
6: Output connection failure  
7: Internal bit  

**Power status** (1=ON, 0=OFF)  
0: Discharge switch  
1: Charge switch  
2: Current limit switch  
3: Heating switch  
4-7: Reserved  

**Equalization status 1** (1=ON, 0=OFF)  
0-7: Equalization of cell 01~08  

**Equalization status 2** (1=ON, 0=OFF)  
0-7: Equalization of cell 09~16  

**System status** (1=ON, 0=OFF)  
0: Discharge  
1: Charge  
2: Floating charge  
3: Reserved  
4: Standby  
5: Power off  
6-7: Reserved  

**Disconnection 1** (1=warning, 0=normal)  
0-7: Disconnection of cell 01~08  

**Disconnection 2** (1=warning, 0=normal)  
0-7: Disconnection of cell 09~16  

**Warning 7**  
0-3: Internal bits  
4: Auto charging wait  
5: Manual charging wait  
6-7: Internal bits  

**Warning 8**  
0: EEP Storage failure  
1: RTC clock failure  
2: No calibration of voltage  
3: No calibration of current  
4: No calibration of null point  
5-7: Internal bits  

---


*Seplos 48V 100A BMS RS485 MODBUS-ASCII Protocol
