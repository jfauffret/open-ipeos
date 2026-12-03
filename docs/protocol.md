# Meian / iAlarm protocol (as seen on an Atlantic'S IPEOS panel)

What open-ipeos knows about the protocol, learned by reverse engineering one Atlantic'S
IPEOS panel (a rebadged **Meian** panel built around an ESP8266) and from earlier open
source work ([pyialarm](https://github.com/RyuzakiKK/pyialarm), node-ialarm,
meian-client). The reference implementation is [`ipeos/protocol.py`](../ipeos/protocol.py)
and [`ipeos/connector.py`](../ipeos/connector.py).

Anything marked ✅ was confirmed on a real panel. Other Meian firmware may differ:
[compatibility reports](../.github/ISSUE_TEMPLATE/compatibility.yml) are welcome.

## 1. Two modes

| Mode | Who connects | Used by |
|---|---|---|
| **LAN direct** | the client connects to the panel on TCP 18034 | pyialarm, node-ialarm |
| **App server** ("cloud") | the **panel** connects to a server on TCP 18034 | the original app's cloud, **open-ipeos** |

✅ Once on Wi-Fi, the IPEOS panel accepts **no** incoming connection: it only calls the
"app server" set on its keypad (admin menu **SMS-Tél-APP** → *IP serveur Appli*, port
18034). open-ipeos therefore plays the role of the dead cloud. The QR code shown by the
panel contains the same data as JSON: `{"Ip", "Port", "Id", "Pwd"}`.

## 2. Frames

Every message is XML, **XOR-encrypted** with a fixed 128-byte key (byte `i` of the body is
XORed with `KEY[i & 0x7f]`; the key is in `protocol.py`). Encryption is symmetric.

```
magic(4) | length(4 ASCII digits) | mid(8) | body(length bytes, XOR) | trailer(4)
```

| Magic | Direction | `mid` | Trailer | Meaning |
|---|---|---|---|---|
| `@ieM` | both | `seq(4)` + `0000` | `seq(4)` | command / answer |
| `@naP` | panel → server | `00000000` | `0000` | pairing announce |
| `@alA` | panel → server | `00000000` | `FFFF` | event push |
| `%maI` | server → panel | — | — | keepalive, 4 raw bytes, no body |

- `length` is the body length **in bytes**, 4 digits; `seq` is 4 digits and must wrap
  from 9999 back to 1 ✅.
- Several frames can arrive in one TCP segment, and a frame can be split across segments:
  buffer and parse incrementally (`parse_frames`).
- An answer carries the `seq` of the command it answers.

## 3. Pairing and keeping the link ✅

1. The panel connects and sends `@naP`:
   ```xml
   <Root><Pair><Device><Id>STR,10|XXXXXXXXXX</Id><Pwd>…</Pwd>
   <DevVersion>…</DevVersion><DevType>…</DevType></Device></Pair></Root>
   ```
2. The **only** accepted acknowledgement is an **`@ieM`** frame (seq 0) echoing the Id:
   ```xml
   <Root><Pair><Device><Id>STR,10|XXXXXXXXXX</Id><Err>ERR|00</Err></Device></Pair></Root>
   ```
   An `@naP` answer, a `Client/Login` command, a keepalive alone or silence: the panel
   closes the connection after about 10 s.
3. Send `%maI` regularly (open-ipeos: every **8 s**). Without traffic from the server the
   panel closes the link after about 30 s.
4. Once paired, the panel answers `@ieM` commands, and pushes an `@alA` heartbeat every
   ~10 s (`Cid` 3301, "Secteur OK", `Time` as `DTA|YYYY.MM.DD.HH.MM.SS`).

⚠️ **Do not acknowledge `@alA` pushes with an `@ieM` frame**: the panel reads it as a
command.

✅ The panel pushes **only** the heartbeat: no arming, disarming or alarm event, even with
`ArmReport` enabled. open-ipeos therefore **deduces** events from state changes it reads
every ~2 s (`GetAlarmStatus`, `GetByWay`, `GetSys`).

## 4. Field encoding

Every field is `<Tag>TYPE,meta|value</Tag>`:

| Type | Example | Meaning |
|---|---|---|
| `STR,n` | `STR,16\|Living room` | string, capacity `n` (bytes) |
| `S32,min,max` | `S32,0,255\|180` | integer with bounds |
| `TYP,LABEL` | `TYP,DISARM\|1` | enumeration: label + value |
| `BOL` | `BOL\|T` | boolean `T` / `F` |
| `DTA` | `DTA\|2026.01.31.12.00.00` | date and time |
| `ERR` | `ERR\|00` | error code, `00` = OK |

Commands use the envelope `<Root><Host><Cmd>…<Err></Err></Cmd></Host></Root>`; requested
fields are sent **empty** and come back filled in. Answers repeat the envelope with
`<Err>ERR|00</Err>`.

## 5. Paginated lists

List commands take `<Total/><Offset>S32,0,40|n</Offset><Ln/>` and answer
`Total`, `Offset`, `Ln` (count in this page) and items `<L0>…</L0>`, `<L1>…</L1>`
relative to the offset.

✅ Page sizes differ per command and must **not** be assumed: `GetByWay` returns 10
items, `GetZone` only **2** (blocks are bigger). Follow `Offset + count` until `Total`
(`next_page_offset`).

## 6. Commands

| Command | Status | Notes |
|---|---|---|
| `GetAlarmStatus` | ✅ | `DevStatus` = `TYP,ARM\|0`, `DISARM\|1`, `STAY\|2`, `CLEAR\|3` (some firmware use aliases `ARMED_AWAY`, `DISARMED`, `ARMED_HOME`, `CANCEL`) |
| `SetAlarmStatus` | ✅ | same `DevStatus` token; `STAY` = partial arming |
| `GetByWay` | ✅ | one integer per zone, bit flags: 1 in use, 2 alarm, 4 bypass, 8 fault, 16 low battery, 32 radio loss. 40 slots |
| `GetZone` | ✅ | per zone: `Type`, `Voice`, `Name`, `Bell` |
| `SetZone` | ✅ | `Pos` (**0-based**: zone 1 → 0), then `Type`, `Voice`, `Name`, never `Bell` |
| `GetSys` / `SetSys` | ✅ | system settings, see below |
| `GetTemperature` | ✅ | must send `<Temperature/><Unit/>`; answers `STR,4\|20.4`, empty unit = °C |
| `GetSensor` | ✅ | radio codes of the detectors (paginated) |
| `GetRemote` | ✅ | radio codes of the remote controls (paginated form only; 8 slots) |
| `GetLog`, `GetEvents` | ❌ | no usable time-stamped log (`ERR\|01` or codes without dates) |
| `GetWlsList`, `GetSendby` | ❌ | empty echo: not supported on this firmware |
| `GetWifiAp` / `SetWifiAp` | ⚠️ | Wi-Fi provisioning, only in the panel's own access-point mode (see `tools/`) |

### Zone fields ✅

- **Type** (keypad order): 0 inactive, 1 delay `TYP,DE|1`, 2 perimeter `TYP,SI|2`,
  3 interior `TYP,IN|3`, 4 emergency, 5 24h. Only the three tokens above were observed;
  open-ipeos refuses to write any other.
- **Voice** (siren sound): `TYP,CX|1` continuous, `TYP,MC|2` pulsed, `TYP,NO|3` silent.
  Decode by **label**, not by value.
- **Name**: `STR,16|…`, 16 bytes at most; `< > & |` would break the frame.
- Partial arming ✅: interior zones are ignored, perimeter zones stay active.

### System settings (`GetSys` / `SetSys`) ✅

Fields, in the order the panel requires: `InDelay`, `OutDelay`, `AlarmTime` (siren
duration, 0 = silent), `WlLoss`, `AcLoss`, `ComLoss` (`S32`), then `ArmVoice`,
`ArmReport`, `ForceArm`, `DoorCheck`, `BreakCheck`, `AlarmLimit` (`BOL`).

`SetSys` needs **every** field. Always **read, modify one value, write everything back
verbatim** (keep the `TYPE,meta` prefix as received). The same rule applies to `SetZone`.

## 7. Safety rules for implementers

- Space commands (open-ipeos: 0.5 s) and send one at a time; the panel is slow.
- Never poll rare commands (temperature…) in a loop: read on demand only.
- Check the announced Id before pairing, and restrict the panel port to the panel's IP:
  the protocol has no real authentication, and the key is public.
- Never invent a token or a field: add one only once observed on a real panel.

## 8. Try it without hardware

[`tools/fake_panel.py`](../tools/fake_panel.py) implements the panel side of everything
above (pairing, heartbeat, paginated answers, writes) with fictional zones. See
[CONTRIBUTING.md](../CONTRIBUTING.md).
